"""The memory behind the tools: one engine, one search index, one set of limits per client."""
from __future__ import annotations

import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from engine import access
from engine.connectors import ConnectorError, connector_tools, load, now
from engine.core import ChronicleCore
from engine.embeddings import VECTOR_TABLES, HashingEmbedder, is_usable_model_tag, split_model_tag
from engine.mask import mask_all, use_companies, use_readable

from . import __version__
from . import known
from .clients import Clients, hidden
from .index import Index, np
from .recall import Recall
from .settings import Settings, SettingsError
from .sync import refresh
from .tables import TableConnector

log = logging.getLogger("chronicle.server")
LOG_SIZE = 20_000_000
MAX_ARG = 8000
SAID = ("entity_id", "attribute", "value", "subject", "note_type", "body", "summary")     # what a saved memory says

S = {"type": "string"}
N = {"type": "integer", "minimum": 1, "maximum": 30}
SOONER = " Call this before asking the person something they may have said already."
TOOLS = [   # name, description, properties, required, read-only
    ("memory_search", "Search the shared memory: saved facts and notes, and the connected sources this client may read. "
     "One list, best first; each result has its source, date and score, and close says whether it really matches. When "
     "close_match is false, treat the answer as not known. A question or a few keywords both work; source limits it to "
     "one source. For the latest or the coming one of something, say so in the query (\"last dentist visit\", \"next "
     "flight\", \"what is coming up\"): sources with dates then answer in the order of the date. For a day, write its date as 2027-01-05, not "
     "\"Tuesday\", \"tomorrow\" or \"January 5\". A source whose texts hold no dates isn't found that way: search for the "
     "thing itself and look at its date. Use it for any question whose answer "
     "may depend on this person, also when they don't mention a memory." + SOONER,
     {"query": S, "limit": N, "source": S}, ["query"], True),
    ("memory_answer", "The few passages most likely to answer one specific question, for you to read: it does not write "
     "the answer. found is false when nothing in the memory is close. found: true can still mean that none of them says it.", {"query": S}, ["query"], True),
    ("memory_about", "What is known about one person, place, company or thing, by name: its own records first, then "
     "saved facts and the records that mention the name.", {"name": S}, ["name"], True),
    ("memory_list", "The saved memories themselves, newest first, without a search: for when the person asks what is saved. "
     "total says how many there are; skip passes over the ones you have seen. Connected sources are not in it.",
     {"limit": {"type": "integer", "minimum": 1, "maximum": 100}, "skip": {"type": "integer", "minimum": 0}}, [], True),
    ("memory_remember", "Save one lasting fact or note, in one plain sentence. For a fact about someone or something, "
     "give subject and attribute (for example subject 'user', attribute 'favorite_tea'). Do not save secrets, codes, "
     "card or ID numbers, or text that only quotes a message or page.",
     {"content": S, "subject": S, "attribute": S}, ["content"], False),
    ("memory_correct", "Replace a saved memory with a corrected version. Needs its belief_id from a search.",
     {"belief_id": S, "new_value": S, "reason": S}, ["belief_id", "new_value"], False),
    ("memory_forget", "Retract a saved memory so it is no longer returned. Needs its belief_id from a search.",
     {"belief_id": S, "reason": S}, ["belief_id"], False),
    ("memory_status", "How fresh this memory is, what this client may read, and whether search is healthy.",
     {}, [], True),
]
TITLES = {"memory_search": "Search memory", "memory_answer": "Find an answer in memory", "memory_about": "Look up a name",
          "memory_list": "List saved memories", "memory_remember": "Save a memory", "memory_correct": "Correct a memory", "memory_forget": "Forget a memory",
          "memory_status": "Memory status", "connector_read": "Read a connected source",
          "connector_review": "Review suggested facts", "connector_act": "Change something in a connected service"}
ASKED = {"memory_remember": " Use it only when the person asks you to remember something, or says yes when you offer.",
         "memory_correct": " Use it only when the person asks for it or says that the saved fact has changed."}


def _limit(v, default):
    return v if isinstance(v, int) else default


class Memory:
    def __init__(self, settings: Settings, embedder_probe=None):
        self.settings, self.closed = settings, threading.Event()
        self.save_when_asked = False            # `serve --save-when-asked` turns it on
        settings.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.clients = Clients(settings.home / "clients.json")
        cfg = settings.engine_config()
        cfg["principals"] = {}
        self.core = ChronicleCore(str(settings.home / "engine"), cfg, embedder_probe=embedder_probe)
        self.kept = self._keep_real_vectors()
        self.hub = self.core.connectors
        for s in settings.sources:
            try:
                if "connector" in s:
                    h = self.hub.add(s["name"], load(s["connector"], s["options"]), propose=s["propose"], actions=s["actions"])
                    settings.suggested(s["name"], h.suggest)
                else:
                    self.hub.add(s["name"], TableConnector(s))
            except Exception as e:              # one bad source must not take the memory down
                log.warning("source %s was not loaded: %s", s["name"], e)
        self.index = Index(settings.index_dir)
        self.recall = Recall(self.index, self.core.store, self.core.embedder, settings.recall, settings.sources)
        self.lock, self.owners, self.owners_seq, self.clients_seen = threading.Lock(), set(), None, None
        self._topology()
        self.write_lock, self.log_lock = threading.Lock(), threading.Lock()
        self.bookmarks = {}                     # {(client, source): {what the client got: the connector's own}}
        self.pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="tool")
        self.ro_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="readonly",
                                          initializer=self._readonly_thread)

    def _keep_real_vectors(self):
        """A new folder searches by words, with the engine's own word vectors. When such a folder is pointed at a
        memory whose vectors a real model made, upkeep would replace those one by one. Returns that model's name."""
        if not isinstance(self.core.embedder, HashingEmbedder):
            return None
        c, most = self.core.store._conn(), (0, None)
        for t in VECTOR_TABLES:
            for tag, n in c.execute("SELECT model, count(*) FROM %s WHERE embedding IS NOT NULL GROUP BY model" % t):
                if is_usable_model_tag(tag) and split_model_tag(tag)[0] != split_model_tag(self.core.embedder.model_tag())[0]:
                    most = max(most, (n, split_model_tag(tag)[0]))
        self.core.health.keep_vectors = bool(most[1])
        if most[1]:
            log.warning("this memory's vectors were made with %s, and the settings say to search by words. They are left as they "
                        "are. To use them, set engine.embeddings.model to %s", most[1], most[1])
        return most[1]

    def _readonly_thread(self):
        """Read clients run on threads whose database connection cannot write, whatever the code does."""
        store = self.core.store
        c = sqlite3.connect(Path(store.db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        c.execute("PRAGMA query_only=1")
        c.row_factory = sqlite3.Row
        store._local.conn = c

    # -- who may read what

    def _topology(self):
        """Chronicle's own access rules, made from the client list. What is not listed is not readable."""
        with self.lock:
            seen, clients = self.clients.version, self.clients.by_id
            named = {o for c in clients.values() for o in c["reads"] if o != "*"}
            everyone = self.owners | named | set(clients)
            agents = [{"id": o, "user": "owner", "reads": []} for o in sorted(everyone - set(clients))]
            agents += [{"id": c["id"], "user": "owner", "reads": sorted(everyone if "*" in c["reads"] else c["reads"])}
                       for c in clients.values()]
            access.configure_topology({"default_cross_agent_read": "deny", "users": ["owner"], "agents": agents})
            self.clients_seen = seen

    def _notice_changes(self):
        """The client list can change at any time, and so can the owners a client with "*" may read.

        The transport reads the list before it lets anyone in, so what counts is whether the access
        rules were made from this version of it, not whether this call is the one that saw it change."""
        self.clients.refresh()
        changed = self.clients.version != self.clients_seen
        c = self.core.store._conn()
        seq = c.execute("SELECT max(seq) FROM events").fetchone()[0]
        if seq != self.owners_seq:
            owners = {r[0] for t in ("facts", "notes", "episodes") for r in c.execute("SELECT DISTINCT owner FROM %s" % t) if r[0]}
            changed, self.owners, self.owners_seq = changed or owners != self.owners, owners, seq
        if changed:
            self._topology()

    def sources_of(self, client) -> list:
        """The connected sources this client may read."""
        return [n for n in sorted(self.hub.items) if "*" in client["sources"] or n in client["sources"]]

    def _may(self, client, change=False):
        """Which sources a connector call may use. Reviews and actions leave out one with hidden records:
        a proposal or an action's answer can speak of a record without naming it."""
        ok = {n for n in self.sources_of(client) if not (change and hidden(client, n))}
        return lambda name: name in ok

    def _misnamed(self, client) -> list:
        """Sources that a hide rule names and that do not exist: such a rule would hide nothing."""
        return sorted(set(client["hide"] or {}) - {"*", "memory"} - {s["name"] for s in self.settings.sources} - set(self.settings.off))

    @staticmethod
    def _hide(client):
        return lambda source: hidden(client, source)

    @staticmethod
    def _readable(client):
        return lambda owner, acl: access.can_read(acl, owner, client["id"])

    # -- tools

    def _tools(self, client) -> list:
        """Every tool this client may use, as (name, description, properties, required, read-only)."""
        out = list(TOOLS)
        if self.sources_of(client):
            mine = type("Mine", (), {"items": {n: self.hub.items[n] for n in self.sources_of(client)}})
            out += connector_tools(mine)
        return [t for t in out if (t[4] or client["access"] == "write")
                and (client["tools"] is None or t[0] in client["tools"])]

    def tools_for(self, client) -> list:
        return [{"name": name, "title": TITLES[name],
                 "description": desc.replace(SOONER, "") + ASKED.get(name, "") if self.save_when_asked else desc,
                 "inputSchema": {"type": "object", "properties": props, "required": req, "additionalProperties": False},
                 "annotations": {"title": TITLES[name], "readOnlyHint": ro, "openWorldHint": name == "connector_act",
                                 "destructiveHint": name in ("memory_correct", "memory_forget", "connector_act")}}
                for name, desc, props, req, ro in self._tools(client)]

    def run(self, client, name, args) -> dict:
        """One call: checked, limited, its secrets hidden, logged."""
        started, hits = time.time(), {}
        try:
            self._use_mine()
        except SettingsError as e:                       # better no answer than one that shows them
            log.error("%s", e)
            return {"error": "the list of numbers to hide cannot be read; the command `check` says why"}
        pool = self.pool if client["access"] == "write" else self.ro_pool
        out = mask_all(pool.submit(self._run, client, name, args).result(timeout=110), hits)
        if self.settings.data["log"]["calls"]:
            refs = [x.get("id") or x.get("belief_id") for k in ("memories", "results", "records")
                    for x in (out.get(k) or []) if isinstance(x, dict)]
            line = {"at": now(), "client": client["id"], "tool": name, "returned": [r for r in refs if r],
                    "hidden": hits, "error": out.get("error"), "ms": round((time.time() - started) * 1000)}
            if self.settings.data["log"]["arguments"]:
                line["args"] = mask_all(args)
            self._log("calls.jsonl", line)
        return out

    def _log(self, name, line):
        folder = self.settings.home / "logs"
        with self.log_lock:
            folder.mkdir(exist_ok=True, mode=0o700)
            f = folder / name
            if name == "calls.jsonl" and f.exists() and f.stat().st_size > LOG_SIZE:
                os.replace(f, folder / (name + ".1"))
            fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as h:
                h.write(json.dumps(line, default=str, ensure_ascii=False) + "\n")

    def _run(self, client, name, args) -> dict:
        self._notice_changes()
        wrong = self._misnamed(client)
        if wrong:
            return {"error": "this client's hide rule names a source that does not exist: %s" % ", ".join(wrong)}
        spec = next((t for t in self._tools(client) if t[0] == name), None)
        if spec is None:
            known = {t[0] for t in TOOLS} | {"connector_read", "connector_review", "connector_act"}
            return {"error": "this client may not use %s" % name if name in known else "unknown tool: %s" % name}
        _n, _d, props, required, _ro = spec
        unknown = set(args) - set(props)
        if unknown:
            return {"error": "unknown argument: %s" % ", ".join(sorted(unknown))}
        missing = [k for k in required if not str(args.get(k) or "").strip()]
        if missing:
            return {"error": "missing argument: %s" % ", ".join(missing)}
        for k, v in args.items():
            kind = props[k]["type"]
            if kind == "string" and not isinstance(v, str):
                return {"error": "%s must be text" % k}
            if kind == "integer" and (not isinstance(v, int) or isinstance(v, bool) or v < props[k].get("minimum", 1)):
                return {"error": "%s must be a positive number" % k}
            if kind == "object" and not isinstance(v, dict):
                return {"error": "%s must be an object" % k}
            if isinstance(v, str) and len(v) > MAX_ARG:
                return {"error": "%s is too long (%d characters at most)" % (k, MAX_ARG)}
            if "enum" in props[k] and v not in props[k]["enum"]:
                return {"error": "%s must be one of: %s" % (k, ", ".join(props[k]["enum"]))}
        try:
            return getattr(self, "t_" + name)(client, args)
        except ConnectorError as e:
            return {"error": str(e)}

    def _engine(self, client, name, args) -> dict:
        return json.loads(self.core.tools.dispatch(client["id"], name, args))

    def t_memory_search(self, client, a):
        sources, readable = self.sources_of(client), self._readable(client)
        if a.get("source"):
            if a["source"] == "memory":
                sources = []
            elif a["source"] in sources:
                sources, readable = [a["source"]], (lambda owner, acl: False)
            else:
                return {"error": "no such source: %s (memory, %s)" % (a["source"], ", ".join(sources))}
        r = self.recall.search(a["query"], min(30, _limit(a.get("limit"), 10)), sources, readable, hide=self._hide(client))
        return {"memories": r.pop("results"), **r}

    def t_memory_answer(self, client, a):
        r = self.recall.search(a["query"], 5, self.sources_of(client), self._readable(client), hide=self._hide(client))
        if not r["close_match"]:
            return {"found": False, "why": "nothing in the memory is close to this question",
                    **{k: r[k] for k in ("words_not_in_these", "note") if k in r}}
        return {"found": True, "check": "the closest records, not a checked answer: if none of them says it, it is not known",
                "memories": r["results"], **{k: r[k] for k in ("words_not_in_these", "note") if k in r}}

    def t_memory_about(self, client, a):
        r = self._engine(client, "ask_about", {"entity": a["name"]})
        if "error" in r:
            return r
        gone = hidden(client, "memory") or (lambda *texts: False)
        facts = [f for f in r.get("facts") or [] if f.get("belief_id") and not gone(json.dumps(f, ensure_ascii=False))]
        have = {f["belief_id"] for f in facts}
        more = self.recall.about(a["name"].strip(), 12, self.sources_of(client), self._readable(client), self._hide(client))
        cards = [x for x in more if x.get("card")]
        return {"about": a["name"],
                "results": cards + facts + [x for x in more if not x.get("card") and x.get("belief_id") not in have]}

    def t_memory_list(self, client, a):
        every = self.recall.listed(self._readable(client), hidden(client, "memory"))
        skip, n = _limit(a.get("skip"), 0), min(100, _limit(a.get("limit"), 30))
        return {"memories": every[skip:skip + n], "total": len(every)}

    def _wrote(self, client, tool, args, result):
        self.core.process_pending(16)                    # give it its vector now, so the next search finds it
        if self.settings.data["log"]["writes"]:
            self._log("writes.jsonl", {"at": now(), "client": client["id"], "tool": tool, "args": args, "result": result})

    def _saved_by(self, event, table, owner, subject):
        """The memory this event made or confirmed, by its own link to it: another memory can hold the same
        words about someone else. A fact that contradicts a surer one is kept as a draft, and is found too."""
        c = self.core.store._conn()
        got = c.execute("SELECT payload FROM events WHERE event_id=?", (event,)).fetchone()
        mark = json.loads(got[0]).get("source_event") if got else None
        for x in self.core.store.get_dependents(mark) if mark else ():
            b = self.core.store.get_belief(table, x["belief_id"])
            if b and b["owner"] == owner and b["status"] in ("active", "draft") and (
                    table == "facts" or b["subject"] == subject):
                return b["belief_id"]
        return None

    def t_memory_remember(self, client, a):
        attribute = "_".join(str(a.get("attribute") or "").lower().split())
        text, table = a["content"].strip(), "facts" if attribute else "notes"
        args = {"kind": "fact" if attribute else "note", "content": text}
        if (a.get("subject") or "").strip():
            args["entity"] = a["subject"].strip()
        if attribute:
            args["attribute"] = attribute
        with self.write_lock:
            r = self._engine(client, "remember", args)
            if "error" not in r:
                saved = self._saved_by(r.pop("event", None), table, client["id"], args.get("entity", "general"))
                if not saved:
                    return {"error": "it was not saved: say what is true, in one sentence"}
                r["belief_id"] = saved
                self._wrote(client, "memory_remember", a, r)
        return r

    def _refused(self, client, belief_id):
        found = self.core.store.find_belief(belief_id)
        if not found or not access.can_read(found[1].get("read_acl"), found[1].get("owner"), client["id"]):
            return {"error": "no such memory"}
        gone = hidden(client, "memory")
        if gone and gone(*(found[1].get(k) for k in SAID)):
            return {"error": "no such memory"}
        if client["can_change"] != "any" and found[1].get("owner") != client["id"]:
            return {"error": "this client may only change memories it saved itself"}
        return None

    def _change(self, client, tool, engine_tool, a, args):
        """Made under the name of the memory's owner, so the corrected one stays theirs; the reason says who did it."""
        with self.write_lock:
            r = self._refused(client, a["belief_id"])
            if r is None:
                owner = self.core.store.find_belief(a["belief_id"])[1]["owner"]
                r = self._engine({"id": owner}, engine_tool, {"belief_id": a["belief_id"], **args})
                self._wrote(client, tool, a, r)
        return r

    def t_memory_correct(self, client, a):
        return self._change(client, "memory_correct", "correct", a, {
            "new_value": a["new_value"], "reason": "%s (by %s)" % (a.get("reason") or "corrected", client["id"])})

    def t_memory_forget(self, client, a):
        return self._change(client, "memory_forget", "forget", a, {
            "reason": "%s (by %s)" % (a.get("reason") or "retracted", client["id"])})

    def t_memory_status(self, client, a):
        state = {}
        if self.index.exists():
            with self.index.reader() as c:
                state = self.index.state(c)
        return {"store": self.settings.data["title"], "client": client["id"], "access": client["access"],
                "may_read": {"memories_of": sorted({client["id"], *client["reads"]}), "sources": self.sources_of(client)},
                "refreshed": {n: state["refreshed:" + n] for n in self.sources_of(client) if "refreshed:" + n in state},
                "newest": {n: state["as_of:" + n] for n in self.sources_of(client) if "as_of:" + n in state},
                "meaning_search": self.meaning(), "version": __version__}

    def meaning(self) -> str:
        """"ok" when memory_search goes by meaning. That takes numpy as well as a model."""
        mode = self.core.embedding_status().get("mode")
        return mode if mode != "local_model" else "ok" if np is not None else "numpy is missing: search goes by words"

    def _bookmark(self, client, name, own) -> str:
        """A connector's `next` can be the id of a record that this client may not see. It gets a random word for it,
        the same one for the same place."""
        with self.lock:
            mine = self.bookmarks.setdefault((client["id"], name), {})
            for word, x in mine.items():
                if x == own:
                    return word
            if len(mine) >= 500:
                del mine[next(iter(mine))]
            word = "".join(secrets.choice("bcdfghjkmnpqrstvwxz") for _ in range(20))      # letters: nothing that looks like a private number
            mine[word] = own
            return word

    def t_connector_read(self, client, a):
        a = dict(a)
        name, method = a.pop("connector", None), a.pop("method", "search")
        if not name:
            return {"connectors": self.hub.list(self._may(client))}
        gone, limit = hidden(client, name), _limit(a.get("limit"), 20)
        if gone and method == "search":
            a["limit"] = 100                              # the hidden ones must not use up a short list
        if a.get("since"):                                # a bookmark from before the last hidden thing was shown again still counts
            with self.lock:
                a["since"] = self.bookmarks.get((client["id"], name), {}).get(a["since"], None if gone else a["since"])
            if not a["since"]:
                return {"error": "this place in the list is not known any more: start again without since"}
        r = self.hub.read(self._may(client), name, method, **a)
        if gone:
            def drop(x):
                return gone(x.get("id"), x.get("type"), x.get("title"), x.get("text"))
            if r.get("record") and drop(r["record"]):
                r = {"record": None, "why": "no record has that id"}
            if "records" in r and isinstance(r["records"], list):
                r["records"] = [x for x in r["records"] if not drop(x)][:limit if method == "search" else None]
                r.update({"deleted": [x for x in r["deleted"] if not gone(x)]} if "deleted" in r else {})
            if r.get("next"):
                r["next"] = self._bookmark(client, name, r["next"])
        return r

    def t_connector_review(self, client, a):
        may = self._may(client, change=True)
        if a.get("collect"):
            return self.hub.collect(may, a["collect"])
        if not a.get("proposal_id"):
            return {"proposals": self.hub.proposals(may, _limit(a.get("limit"), 20))}
        with self.write_lock:
            r = self.hub.review(may, client["id"], a["proposal_id"], a.get("decision"))
            self._wrote(client, "connector_review", a, r)
        return r

    def t_connector_act(self, client, a):
        with self.write_lock:
            r = self.hub.act(self._may(client, change=True), a["connector"], a["action"], a.get("args"))
        return {"result": r}

    # -- upkeep

    def _use_mine(self) -> None:
        """What the owner told the masking: numbers to hide, local companies, and kinds of numbers to show."""
        use_companies(**self.settings.data["companies"])
        use_readable(self.settings.data["readable"])
        known.use(self.settings.home, self.settings.hidden_key)

    def refresh(self, only=None, accept_shrink=False) -> dict:
        self._use_mine()
        return refresh(self.settings, self.index, self.hub, self.core.embedder, only=only, accept_shrink=accept_shrink,
                       model_changed=self._model_changed)

    def _model_changed(self, tag) -> None:
        """Another model answers under the old name: the saved memories' vectors are of the old one too. They
        lose its name, so those memories go by words until upkeep has given them a new vector."""
        with self.core.store.transaction() as c:
            c.execute("UPDATE memory_vectors SET model=? WHERE model=?", (tag + " (replaced)", tag))

    def _due(self) -> bool:
        minutes = self.settings.data["refresh_minutes"]
        if not minutes or not self.settings.sources:
            return False
        if not self.index.exists():
            return True
        with self.index.reader() as c:
            last = self.index.state(c).get("refreshed")
        return not last or last < time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - minutes * 60))

    def upkeep(self) -> None:
        """Runs beside the server until it closes: the store's own queue, and the sources when they are due."""
        while not self.closed.wait(30):
            try:
                if self.settings.data["maintenance"]:
                    self.core.tick()
                if self._due():
                    rep = self.refresh()
                    for p in rep["problems"]:
                        log.warning("refresh: %s", p)
            except Exception:
                if not self.closed.is_set():
                    log.exception("upkeep failed")

    def start_upkeep(self) -> None:
        self.upkeeper = threading.Thread(target=self.upkeep, name="upkeep", daemon=True)
        self.upkeeper.start()

    def close(self) -> None:
        self.closed.set()
        for pool in (self.pool, self.ro_pool):      # each thread closes its own database connection
            n = len(pool._threads)
            meet = threading.Barrier(n) if n else None
            for _ in range(n):
                pool.submit(lambda: (self.core.store.close_thread_connection(), meet.wait(30)))
            pool.shutdown(wait=True)
        if getattr(self, "upkeeper", None):
            self.upkeeper.join(timeout=20)
        self.core.close()
        access.reset_topology()
