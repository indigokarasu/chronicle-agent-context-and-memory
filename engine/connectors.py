"""
Chronicle — connectors: one small interface for every store Chronicle reads.

A connector is one Python file, kept in the project whose data it reads (a contacts
store, a calendar tool, a file index). It defines

    def connector(options: dict): ...     # returns an object with the methods below

and imports nothing from Chronicle, so that project works without Chronicle and
Chronicle works without it. Interface version 1:

    describe()                 what it is: {interface: 1, name, version, title, about,
                               record_types: [...], supports: [...], actions: [...], suggest: {...}}
    health()                   {ok, detail, as_of, records, coverage: {...}}
    get(id)                    one record, or None
    search(query, limit, type) records that match, best first
    changes(since, limit)      {records, deleted, next, more, full, partial}   optional
    propose(since, limit)      {facts, next, more}                       optional
    act(action, args)          a change in the outside service           optional

    record = {id, type, title, text, when, updated, link, source_ref, group}
    fact   = {subject, attribute, value, record_id, confidence, quote, valid_from, valid_until}

`changes` with `full: true` lists everything there is, for a store that cannot say what
changed; the caller works out the difference. Otherwise `next`, passed back as `since`
after the last page, returns only what changed after that page. `partial: true` says that
something could not be read this time: what is missing from the list is then not gone.

What this module adds around a connector, whoever calls it:

  * only the methods `describe` names under `supports` can be called;
  * every record is checked, cut to size, given its `source`, and has its secrets hidden
    (engine/mask.py);
  * `suggest`, how the connector would like its records to be searched, is checked by the rules of
    the config (`TREATMENT`) and used only where the config says nothing;
  * `propose` never writes a memory. Proposed facts wait in a queue of their own, outside
    the store, where no search finds them, until `review` accepts them one by one;
  * `act` is refused unless the config lists that action by name for that connector.

docs/connectors.md is the guide for writing one, `conformance.py` the test.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from .access import DEFAULT_ACL, validate_subject_grounding
from .config import INFERENCE_TRUST
from .federation import CapabilityProvider
from .mask import again, mask, mask_all
from .mask import version as mask_version
from .substance import refusal

logger = logging.getLogger("chronicle.connectors")

INTERFACE = 1
READS = ("describe", "health", "get", "search", "changes")
REQUIRED = ("describe", "health", "get", "search")
METHODS = READS + ("propose", "act")
MAX_LIMIT = 500
MAX_TEXT = 900_000                    # as much as 1000 passages of the memory server can hold
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}.*)?$")
COVERAGE = ("cut", "without_text", "unnamed", "left_out")            # whole numbers, beside `from`, a day
_RECORD_TEXT = {"title": 500, "text": MAX_TEXT, "source_ref": 500, "group": 300}
_FACT_TEXT = {"subject": 200, "attribute": 80, "value": 2000, "quote": 500}


class ConnectorError(Exception):
    """A refusal or a failure, in words the caller may see."""


def _pattern(v) -> bool:
    try:
        return isinstance(v, str) and bool(v) and bool(re.compile(v))
    except (re.error, OverflowError, RecursionError):       # "x{99999999999}", and brackets a thousand deep
        return False


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < float("inf")


# How a source is searched and refreshed: what a config may set and a connector may suggest. (is it right, what it is)
TREATMENT = {
    "by_date": (lambda v: isinstance(v, bool), "true or false"),
    "cards": (lambda v: isinstance(v, bool), "true or false"),
    "one_per_title": (lambda v: isinstance(v, bool), "true or false"),
    "demote": (_pattern, "a valid pattern"),
    "passages": (lambda v: isinstance(v, int) and _number(v) and 1 <= v <= 1000,
                 "how many passages to keep of one record, 1 to 1000"),
    "min_keep": (lambda v: _number(v) and v <= 1, "a number from 0 to 1"),
    "stale_days": (_number, "a number of days, or 0 for never"),
}


def split_suggest(raw) -> tuple:
    """(what of a connector's `suggest` can be used, a sentence on each thing that cannot)"""
    if raw is None:
        return {}, []
    if not isinstance(raw, dict):
        return {}, ["suggest must be an object"]
    good, bad = {}, []
    for k, v in raw.items():
        if k not in TREATMENT:
            bad.append("suggest has an unknown key: %s" % str(k)[:40])
        elif not TREATMENT[k][0](v):
            bad.append("suggest: %s is %s" % (k, TREATMENT[k][1]))
        else:
            good[k] = v
    return good, bad


def split_coverage(raw) -> tuple:
    """(what of a connector's `coverage` can be used, a sentence on each thing that cannot)"""
    if raw is None:
        return {}, []
    if not isinstance(raw, dict):
        return {}, ["coverage must be an object"]
    good, bad = {}, []
    for k, v in raw.items():
        if k == "from":
            if isinstance(v, str) and DATE.match(v):
                good[k] = v[:10]
            else:
                bad.append("coverage: from is a day, YYYY-MM-DD")
        elif k not in COVERAGE:
            bad.append("coverage has an unknown key: %s" % str(k)[:40])
        elif isinstance(v, bool) or not isinstance(v, int) or v < 0:
            bad.append("coverage: %s is a whole number" % k)
        else:
            good[k] = v
    return good, bad


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _limit(n, default=20) -> int:
    try:
        return max(1, min(MAX_LIMIT, int(n)))
    except (TypeError, ValueError):
        return default


def load(path, options=None):
    """The connector object a file provides. This runs the file: only ever a path from config."""
    path = Path(str(path)).expanduser()
    if not path.is_file():
        raise ConnectorError("no such connector file: %s" % path)
    name = "chronicle_connector_" + hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:12]
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    make = getattr(module, "connector", None)
    if not callable(make):
        raise ConnectorError("%s defines no connector(options) function" % path.name)
    return make(dict(options or {}))


def clean_record(raw, source: str, types=()) -> dict:
    """One record as every caller sees it. Raises ValueError for one that cannot be used."""
    if not isinstance(raw, dict):
        raise ValueError("a record must be an object")
    rid = raw.get("id")
    if not isinstance(rid, str) or not rid.strip() or len(rid) > 300:
        raise ValueError("a record needs a text id of at most 300 characters")
    rtype = raw.get("type")
    if not isinstance(rtype, str) or (types and rtype not in types):
        raise ValueError("record %r has a type describe() does not list: %r" % (rid, rtype))
    out, seen = {"id": rid, "type": rtype, "source": source}, {"hid": {}, "ok": set(), "sure": set()}
    for k, size in _RECORD_TEXT.items():
        v = raw.get(k)
        if v is None or v == "":
            continue
        if not isinstance(v, str):
            raise ValueError("record %r: %s must be text" % (rid, k))
        if len(v) > size:                                   # not half a number at the end
            v = re.sub(r"\d[\d\W_]{0,60}\Z", "", v[:size])
        out[k] = mask(v, about=str(raw.get("title") or ""), seen=seen)
    link = raw.get("link")
    found = {"hid": {}, "ok": set(), "sure": set()}
    if isinstance(link, str) and mask(link, seen=found) != link:        # a number that only the link calls an account
        seen["hid"].update({v: kind for v, kind in found["hid"].items() if kind in ("card number", "government ID number", "bank account or routing number")})
    for k in _RECORD_TEXT if seen["hid"] else ():           # a code named in the text may stand bare in the title
        if k in out:
            out[k] = again(out[k], seen)
    for k in ("when", "updated"):
        v = raw.get(k)
        if v:
            if not isinstance(v, str) or not DATE.match(v):
                raise ValueError("record %r: %s must start YYYY-MM-DD" % (rid, k))
            out[k] = v
    if isinstance(link, str) and re.match(r"https?://\S+$", link) and mask(link) == link == again(link, seen):
        out["link"] = link
    return out


def clean_fact(raw, source: str) -> dict:
    """One proposed fact. Raises ValueError for one that cannot be reviewed."""
    if not isinstance(raw, dict):
        raise ValueError("a fact must be an object")
    out = {"source": source}
    for k, size in _FACT_TEXT.items():
        v = raw.get(k)
        if v is None and k == "quote":
            continue
        if not isinstance(v, str) or not v.strip():
            raise ValueError("a fact needs %s" % k)
        out[k] = mask(" ".join(v.split())[:size])
    out["subject"] = out["subject"].replace(".", "")          # a dot marks a composite key (engine/access.py)
    out["attribute"] = re.sub(r"[^a-z0-9]+", "_", out["attribute"].lower()).strip("_")
    validate_subject_grounding(out["subject"], out["attribute"])
    why = refusal(out["value"], out["attribute"])
    if why:                                     # memory would drop it after someone accepted it
        raise ValueError(why)
    rid = raw.get("record_id")
    if not isinstance(rid, str) or not rid.strip():
        raise ValueError("a fact needs the record_id it came from")
    out["record_id"] = rid[:300]
    c = raw.get("confidence", 0.5)
    if isinstance(c, bool) or not isinstance(c, (int, float)) or not 0 <= c <= 1:
        raise ValueError("confidence is a number from 0 to 1")
    out["confidence"] = float(c)
    for k in ("valid_from", "valid_until"):
        v = raw.get(k)
        if v:
            if not isinstance(v, str) or not DATE.match(v):
                raise ValueError("%s must start YYYY-MM-DD" % k)
            out[k] = v
    return out


class Hosted:
    """One connector with its limits around it."""

    def __init__(self, name: str, impl, *, propose=False, actions=(), read_acl=DEFAULT_ACL):
        if not NAME.match(str(name or "")):
            raise ConnectorError("%r cannot be used as a connector name" % (name,))
        self.name, self.impl = name, impl
        self.may_propose, self.may_act = bool(propose), frozenset(actions or ())
        self.read_acl = read_acl or DEFAULT_ACL
        self.info = self._describe()

    def _describe(self) -> dict:
        d = self._run("describe")
        if not isinstance(d, dict) or d.get("interface") != INTERFACE:
            raise ConnectorError("%s: describe() must report interface %d" % (self.name, INTERFACE))
        supports, types = d.get("supports"), d.get("record_types")
        for k, v in (("supports", supports), ("record_types", types)):
            if not isinstance(v, list) or not v or not all(isinstance(x, str) for x in v):
                raise ConnectorError("%s: describe() needs %s, a list of names" % (self.name, k))
        missing = [m for m in REQUIRED if m not in supports]
        unknown = [m for m in supports if m not in METHODS]
        absent = [m for m in supports if not callable(getattr(self.impl, m, None))]
        if missing or unknown or absent:
            raise ConnectorError("%s: supports is wrong (missing %s, unknown %s, not implemented %s)" % (
                self.name, missing or "none", unknown or "none", absent or "none"))
        actions = [a for a in d.get("actions") or [] if isinstance(a, dict) and isinstance(a.get("name"), str)]
        out = {"connector": self.name, "interface": INTERFACE, "name": str(d.get("name") or self.name)[:80],
               "version": str(d.get("version") or "")[:40], "title": str(d.get("title") or self.name)[:120],
               "about": str(d.get("about") or "")[:500], "record_types": types, "supports": supports}
        self.suggest, wrong = split_suggest(d.get("suggest"))      # for whoever sets the source up; not part of what an agent is told
        for w in wrong:
            logger.warning("connector %s: %s. It is not used", self.name, w)
        if actions:
            out["actions"] = [{"name": a["name"], "description": str(a.get("description") or "")[:300],
                               "args": a.get("args") or {}, "enabled": a["name"] in self.may_act} for a in actions]
        return out

    def _run(self, method, *args):
        """Call the connector; a failure names the method, never the data or a path."""
        try:
            return getattr(self.impl, method)(*args)
        except ConnectorError:
            raise
        except Exception as e:
            logger.warning("connector %s: %s failed: %s", self.name, method, type(e).__name__, exc_info=True)
            raise ConnectorError("%s: %s failed (%s)" % (self.name, method, type(e).__name__)) from e

    def _check(self, method):
        if method not in self.info["supports"]:
            raise ConnectorError("%s does not offer %s" % (self.name, method))

    def _records(self, rows, where) -> list:
        out = []
        for r in rows or []:
            try:
                out.append(clean_record(r, self.name, self.info["record_types"]))
            except ValueError as e:
                logger.warning("connector %s: %s returned a record that was left out: %s", self.name, where, e)
        return out

    def health(self) -> dict:
        try:
            h = self._run("health")
        except ConnectorError as e:
            return {"ok": False, "detail": str(e)}
        h = h if isinstance(h, dict) else {}
        out = {"ok": h.get("ok") is True}
        for k in ("detail", "as_of"):
            if h.get(k):
                out[k] = mask(str(h[k])[:300])
        if isinstance(h.get("records"), int):
            out["records"] = h["records"]
        coverage, wrong = split_coverage(h.get("coverage"))
        for w in wrong:
            logger.warning("connector %s: %s. It is left out", self.name, w)
        return {**out, **({"coverage": coverage} if coverage else {})}

    def get(self, rid):
        got = self._run("get", str(rid))
        return None if got is None else next(iter(self._records([got], "get")), None)

    def search(self, query, limit=20, type=None) -> list:
        if type and type not in self.info["record_types"]:
            raise ConnectorError("%s has no records of type %s (it has %s)" % (
                self.name, type, ", ".join(self.info["record_types"])))
        n = _limit(limit)
        return self._records(self._run("search", str(query), n, type or None), "search")[:n]

    def changes(self, since=None, limit=100, known=None) -> dict:
        """One page. `known` maps ids to the fingerprint an earlier page gave: a record that is
        still the same is then only named, under `same`, which spares checking its text again."""
        self._check("changes")
        r = self._run("changes", since or None, _limit(limit, 100))
        if not isinstance(r, dict) or not isinstance(r.get("records"), list):
            raise ConnectorError("%s: changes() must return an object with records" % self.name)
        nxt = r.get("next")
        if r.get("more") and (not isinstance(nxt, str) or nxt == since):
            raise ConnectorError("%s: changes() says there is more but does not say where" % self.name)
        rows, prints, same = r["records"], {}, []
        if known is not None:
            rows = []
            for x in r["records"]:
                rid = str(x.get("id")) if isinstance(x, dict) else ""
                prints[rid] = hashlib.sha256(json.dumps([mask_version(), x], sort_keys=True, default=str).encode(
                    "utf-8", "replace")).hexdigest()[:32]
                if known.get(rid) == prints[rid]:
                    same.append(rid)
                else:
                    rows.append(x)
        return {"records": self._records(rows, "changes"), **({"same": same, "fingerprints": prints} if known is not None else {}),
                "deleted": [str(x) for x in r.get("deleted") or []],
                "next": nxt if isinstance(nxt, str) else None, "more": bool(r.get("more")),
                "full": bool(r.get("full")), "partial": bool(r.get("partial"))}

    def propose(self, since=None, limit=100) -> dict:
        self._check("propose")
        r = self._run("propose", since or None, _limit(limit, 100))
        if not isinstance(r, dict) or not isinstance(r.get("facts"), list):
            raise ConnectorError("%s: propose() must return an object with facts" % self.name)
        facts = []
        for f in r["facts"]:
            try:
                facts.append(clean_fact(f, self.name))
            except ValueError as e:
                logger.warning("connector %s: a proposed fact was left out: %s", self.name, e)
        nxt = r.get("next")
        if r.get("more") and (not isinstance(nxt, str) or nxt == since):
            raise ConnectorError("%s: propose() says there is more but does not say where" % self.name)
        return {"facts": facts, "next": nxt if isinstance(nxt, str) else None, "more": bool(r.get("more"))}

    def act(self, action, args=None) -> dict:
        self._check("act")
        known = {a["name"] for a in self.info.get("actions", [])}
        if action not in known:
            raise ConnectorError("%s has no action %s" % (self.name, action))
        if action not in self.may_act:
            raise ConnectorError("%s: the action %s is turned off in the config" % (self.name, action))
        return mask_all(self._run("act", action, dict(args or {})) or {})


class Queue:
    """Proposed facts that wait for a decision, in a small database beside the store.

    Outside the store on purpose: a belief there, even a draft, can reach a reader. A
    rejected proposal is kept, so the same one is not proposed again."""

    def __init__(self, path):
        self.path, self.lock = str(path), threading.Lock()

    def _db(self):
        fresh = not os.path.exists(self.path)
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        if fresh:
            os.chmod(self.path, 0o600)
        c.executescript(
            "CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY, connector TEXT, fact TEXT, proposed_at TEXT,"
            " status TEXT DEFAULT 'pending', decided_at TEXT, decided_by TEXT);"
            "CREATE TABLE IF NOT EXISTS cursors(connector TEXT PRIMARY KEY, since TEXT);")
        return c

    def since(self, name):
        with self.lock:
            c = self._db()
            try:
                r = c.execute("SELECT since FROM cursors WHERE connector=?", (name,)).fetchone()
                return r[0] if r else None
            finally:
                c.close()

    def put(self, name, facts, since) -> int:
        with self.lock:
            c = self._db()
            try:
                before = c.total_changes
                for f in facts:
                    pid = hashlib.sha256(json.dumps([name] + [f[k] for k in (
                        "record_id", "subject", "attribute", "value")]).encode("utf-8", "replace")).hexdigest()[:20]
                    c.execute("INSERT OR IGNORE INTO proposals(id, connector, fact, proposed_at) VALUES(?,?,?,?)",
                              (pid, name, json.dumps(f), now()))
                new = c.total_changes - before
                if since:
                    c.execute("INSERT OR REPLACE INTO cursors VALUES(?,?)", (name, since))
                c.commit()
                return new
            finally:
                c.close()

    def rows(self, names, status="pending", limit=20) -> list:
        if not names or not os.path.exists(self.path):
            return []
        with self.lock:
            c = self._db()
            try:
                return [{"proposal_id": r["id"], **json.loads(r["fact"]), "proposed_at": r["proposed_at"]}
                        for r in c.execute("SELECT * FROM proposals WHERE status=? AND connector IN (%s) "
                                           "ORDER BY proposed_at, id LIMIT ?" % ",".join("?" * len(names)),
                                           (status, *names, limit))]
            finally:
                c.close()

    def waiting(self, pid, names):
        """The fact of a proposal that still waits, or None."""
        if not os.path.exists(self.path):
            return None
        with self.lock:
            c = self._db()
            try:
                r = c.execute("SELECT connector, fact FROM proposals WHERE id=? AND status='pending'", (pid,)).fetchone()
                return json.loads(r["fact"]) if r and r["connector"] in names else None
            finally:
                c.close()

    def decide(self, pid, status, who) -> None:
        with self.lock:
            c = self._db()
            try:
                c.execute("UPDATE proposals SET status=?, decided_at=?, decided_by=? WHERE id=? AND status='pending'",
                          (status, now(), who, pid))
                c.commit()
            finally:
                c.close()


class ConnectorProvider(CapabilityProvider):
    """A connector as the capability provider the registry already knows (engine/federation.py)."""

    def __init__(self, hosted: Hosted):
        self.hosted = hosted
        self.name = self.capability = hosted.name

    def is_available(self) -> bool:
        return self.hosted.health()["ok"]

    def resolve(self, ref):
        ref = str(ref)
        mark = self.name + ":"
        return self.hosted.get(ref[len(mark):] if ref.startswith(mark) else ref) or {}

    def query(self, params) -> list:
        params = params if isinstance(params, dict) else {}
        words = params.get("query") or " ".join(str(t) for t in params.get("tokens") or [])
        return self.hosted.search(words, params.get("limit", 20), params.get("type")) if words.strip() else []


class ConnectorHub:
    """Every connector of one Chronicle, and the one way to call them.

    `may(name)` is the caller's own access check: a connector it refuses does not exist
    for that caller."""

    def __init__(self, queue_path, write_fact=None):
        self.items: dict = {}
        self.queue, self.write_fact = Queue(queue_path), write_fact

    def add(self, name, impl, **limits) -> Hosted:
        if name in self.items:
            raise ConnectorError("two connectors are named %s" % name)
        self.items[name] = Hosted(name, impl, **limits)
        return self.items[name]

    def load(self, entries) -> None:
        """`federation.connectors`: [{name, path, options, propose, actions, read_acl}].

        One that cannot be loaded is logged and left out; the others still load."""
        for e in entries or []:
            try:
                if not isinstance(e, dict) or not e.get("name") or not e.get("path"):
                    raise ConnectorError("an entry needs a name and a path")
                self.add(str(e["name"]), load(e["path"], e.get("options")), propose=e.get("propose", False),
                         actions=e.get("actions") or (), read_acl=e.get("read_acl"))
            except Exception as err:
                logger.warning("connector %s was not loaded: %s", (e.get("name") if isinstance(e, dict) else e), err)

    def _get(self, name, may) -> Hosted:
        h = self.items.get(str(name))
        if h is None or not may(h.name):
            raise ConnectorError("no such connector: %s" % name)
        return h

    def list(self, may) -> list:
        return [{**h.info, "health": h.health()} for n, h in sorted(self.items.items()) if may(n)]

    def read(self, may, name, method="search", *, id=None, query=None, limit=20, type=None, since=None) -> dict:
        """One read, in the shape every caller gets: a tool in Hermes, a tool over MCP, or Python."""
        h = self._get(name, may)
        if method not in READS:
            raise ConnectorError("read offers %s" % ", ".join(READS))
        if method == "describe":
            return dict(h.info)
        if method == "health":
            return h.health()
        if method == "get":
            if not str(id or "").strip():
                raise ConnectorError("get needs an id")
            got = h.get(id)
            return {"record": got} if got else {"record": None, "why": "no record has that id"}
        if method == "search":
            if not str(query or "").strip():
                raise ConnectorError("search needs a query")
            return {"records": h.search(query, limit, type)}
        return h.changes(since, limit)

    def collect(self, may, name, limit=100) -> dict:
        """Ask one connector for proposed facts and queue the new ones."""
        h = self._get(name, may)
        if not h.may_propose:
            raise ConnectorError("%s: proposing facts is turned off in the config" % name)
        since, new, pages = self.queue.since(h.name), 0, 0
        while True:
            r = h.propose(since, limit)
            new += self.queue.put(h.name, r["facts"], r["next"])
            since, pages = r["next"] or since, pages + 1
            if not r["more"] or pages >= 50:
                return {"queued": new, "more": r["more"]}

    def proposals(self, may, limit=20) -> list:
        return self.queue.rows([n for n in self.items if may(n)], limit=_limit(limit))

    def review(self, may, who, proposal_id, decision) -> dict:
        """Accept a proposed fact into memory, or reject it for good."""
        if decision not in ("accept", "reject"):
            raise ConnectorError("decision is accept or reject")
        fact = self.queue.waiting(proposal_id, {n for n in self.items if may(n)})
        if fact is None:
            raise ConnectorError("no such proposal is waiting")
        if decision == "reject":
            self.queue.decide(proposal_id, "rejected", who)
            return {"status": "rejected"}
        wrote = self.write_fact(who, fact) or {}     # first: writing the same fact twice leaves one
        self.queue.decide(proposal_id, "accepted", who)
        return {"status": "accepted", **wrote}

    def act(self, may, name, action, args=None) -> dict:
        return self._get(name, may).act(action, args)


def fact_payload(fact: dict, owner: str) -> dict:
    """An accepted proposal as the `asserted` event `remember` would write, with its source on it."""
    ref = "%s:%s" % (fact["source"], fact["record_id"])
    mark = hashlib.sha256(json.dumps([ref, fact["attribute"], fact["value"]]).encode("utf-8", "replace")).hexdigest()[:16]
    p = {"kind": "fact", "body": fact["value"], "domain": "user", "salience": "normal",
         "key": {"entity_id": fact["subject"], "predicate_canonical": fact["attribute"],
                 "attribute": fact["attribute"], "qualifiers_hash": "", "qualifiers": {},
                 "owner": owner, "domain": "user"},
         "confidence": fact["confidence"], "source_type": "connector",
         "source_event": "connector_%s" % mark, "provenance_source": ref, "source_ref": ref}
    for k in ("valid_from", "valid_until"):
        if fact.get(k):
            p[k] = fact[k]
    return p


def hub_for(core) -> ConnectorHub:
    """The hub of one ChronicleCore: its queue beside the store, its accepted facts written by capture."""
    def write_fact(who, fact):
        core.capture.append("asserted", fact_payload(fact, who), owner=who, actor="agent",
                            trust_level=INFERENCE_TRUST)
    db = str(core.store.db_path)                # named after the store: two stores can share a folder
    return ConnectorHub((db[:-3] if db.endswith(".db") else db) + ".connector_proposals.db", write_fact)


def connector_tools(hub: ConnectorHub) -> list:
    """The agent tools over a hub: (name, description, properties, required, read-only).

    One list for the Hermes plugin and the MCP server, so the methods are the same in both.
    `connector_review` appears only when a connector may propose, `connector_act` only when
    an action is turned on."""
    text, number = {"type": "string"}, {"type": "integer"}
    out = [("connector_read", "Read a connected store directly (%s). Leave out connector to list them with what each "
            "offers and whether it is up. Methods: search (query, type), get (id), changes (since: the next value of "
            "the last call), describe, health." % ", ".join(sorted(hub.items)),
            {"connector": text, "method": {"type": "string", "enum": list(READS)}, "query": text, "id": text,
             "type": text, "since": text, "limit": number}, [], True)]
    if any(h.may_propose for h in hub.items.values()):
        out.append(("connector_review", "Facts that connected stores propose for memory. With no arguments, list the "
                    "ones waiting. collect: a connector's name, to ask it for new ones. proposal_id with decision "
                    "accept or reject settles one. Accept only what the person confirms or the source plainly shows.",
                    {"collect": text, "proposal_id": text,
                     "decision": {"type": "string", "enum": ["accept", "reject"]}, "limit": number}, [], False))
    acts = ["%s: %s" % (n, a) for n, h in sorted(hub.items.items()) for a in sorted(h.may_act)]
    if acts:
        out.append(("connector_act", "Change something in a connected service (%s). Ask the person first."
                    % "; ".join(acts), {"connector": text, "action": text, "args": {"type": "object"}},
                    ["connector", "action"], False))
    return out
