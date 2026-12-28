"""One ranked list over everything a client may read: saved memories and connected sources.

Each record, passage and saved memory is scored the same way:

  score = meaning (cosine) + words x (share of the question's rare words it holds) + small nudges

The nudges: words in the title, how recent it is, down for a source's own bulk pattern
(`demote`) and for memories nobody confirmed. Without an embedding model the meaning part
drops out and `close` goes by words alone. The numbers are settings (`recall`), because
`close_meaning` belongs to a model. A question about the latest of something puts the good
matches from a table with dates newest first; every other question is ranked by match. Who may see what is the caller's decision: `sources`
for records, `readable(owner, acl)` for memories.
"""
from __future__ import annotations

import math
import re
import threading
from datetime import date
from itertools import islice

from engine.mask import mask

from .index import np
from .sync import meaning_tag

STOP = set("a an and any are as at be been but by can could did do does doing for from get got had has have he her him "
           "his how i in is it its just last me my of on or our she should so some tell than that the their them then "
           "there these they this those to us was we were what when where which who whom whose why will with would you "
           "your about most recent ever s t please know name called".split())
# "the latest", "most recently", "when did I last", "my last order", but not "last name", "last week" or "at last"
_SPAN = (r"(?! (?:name|year|month|week|night|minute|resort|spring|summer|fall|autumn|winter|few|couple|two|three|four|five|six|ten|\d+"
         r"|days?|weeks?|months?|years?|\w+day)\b)")                    # "the last two months" is a time, not an order
LATEST = re.compile(r"(?i)\b(?:latest|newest|most recent(?:ly)?)\b|\b(?:did|have|has|had|was|were) (?:[\w'\u2019]+ ){1,3}last\b" + _SPAN
                    + r"|\b(?:my|our|the|his|her|their|\w+['\u2019]s) last\b" + _SPAN + r" \w")
NEARLY = 0.08                       # scores this close to a source's best count as equally good when the newest is asked for
CONFIRMED = ("user_direct", "user_directive", "agent_tool_remember", "correction", "connector")
SAVED = (("facts", "fact", "entity_id, attribute, value", "valid_from"),
         ("notes", "note", "subject, note_type, body", "valid_from"),
         ("episodes", "episode", "'', '', summary", "occurred_at"))


def terms(q) -> list:
    out = []
    for t in re.findall(r"[^\W_]+(?:-[^\W_]+)*", re.sub(r"['\u2019]s\b", " ", q.lower())):
        if t not in STOP and t not in out and (len(t) > 1 or t.isdigit()):
            out.append(t)
    return out[:16]


def phrase(s) -> str:
    """text as an FTS5 phrase; empty when it holds no word"""
    words = re.findall(r"\w+", str(s))
    return '"%s"' % " ".join(words) if words else ""


def window(text, words, size, about="") -> str:
    """the part of a long text around the question's words"""
    text = mask((text or "").strip(), about=about or "")            # before cutting: a secret's label may lie outside the window
    if len(text) <= size:
        return text
    low, best = text.lower(), 0
    hits = sorted(m.start() for w in words for m in list(re.finditer(re.escape(w[:6]), low))[:20])
    if hits:
        best = max(hits, key=lambda h: (sum(1 for x in hits if h <= x < h + size - 80), -h))
    start = max(0, min(best - 80, len(text) - size))
    return ("... " if start else "") + text[start:start + size].strip() + (" ..." if start + size < len(text) else "")


def stem(w):
    """a word's pattern in saved text: plural or not"""
    return re.compile(r"\b" + re.escape(w[:-1] if len(w) > 4 and w.endswith("s") else w), re.I)


class Recall:
    def __init__(self, index, store, embedder, numbers: dict, specs: list):
        self.index, self.store, self.embedder, self.k = index, store, embedder, numbers
        self.skip = re.compile(numbers["skip"], re.I)
        self.demote = {s["name"]: re.compile(s["demote"], re.I) for s in specs if s["demote"]}
        self.dated = {s["name"] for s in specs if s.get("date_column")}
        self.cards = [s["name"] for s in specs if s["cards"]]
        self.lock, self.saved, self.stamp = threading.Lock(), None, None

    # -- saved memories

    @staticmethod
    def _corrected(c, belief_id) -> bool:
        """whether this is the new version that a correction saved. What is saved or corrected with a tool is
        there on purpose, so it is never taken for machine output"""
        return c.execute("SELECT 1 FROM justifications WHERE belief_id=? AND rule='correction' LIMIT 1", (belief_id,)).fetchone() is not None

    def _memories(self, tag):
        """saved facts, notes and episodes with their vectors, read again after any change"""
        c = self.store._conn()
        stamp = (tag, c.execute("SELECT max(seq) FROM events").fetchone()[0],
                 *c.execute("SELECT count(*), max(rowid), total(model=?) FROM memory_vectors", (tag,)).fetchone()[:3])
        with self.lock:
            if self.saved is not None and self.stamp == stamp:
                return self.saved
        vec = {} if not tag else dict(tuple(r) for r in c.execute(
            "SELECT belief_id, embedding FROM memory_vectors WHERE model=?", (tag,)))
        rows = []
        for table, kind, cols, when in SAVED:
            for r in c.execute("SELECT belief_id, %s, owner, read_acl, status, coalesce(%s, created_at), "
                               "json_extract(provenance, '$.source_type'), created_at FROM %s "
                               "WHERE status IN ('active', 'draft')" % (cols, when, table)):
                text = r[3] or ""
                if text.strip() and (not self.skip.search(text) or r[8] == "agent_tool_remember" or self._corrected(c, r[0])):
                    rows.append({"belief_id": r[0], "about": r[1] or "", "attribute": r[2] or "", "text": text,
                                 "owner": r[4], "acl": r[5], "status": r[6], "day": (r[7] or "")[:10],
                                 "origin": r[8] or "", "saved": (r[9] or "")[:10], "at": r[9] or "", "kind": kind})
        m = None
        width = max((len(v) for v in vec.values()), default=0)
        if np is not None and width:
            m = np.zeros((len(rows), width // 4), dtype=np.float32)
            for i, r in enumerate(rows):
                v = vec.get(r["belief_id"])
                if v and len(v) == width:
                    x = np.frombuffer(v, dtype=np.float32)
                    m[i] = x / (float(np.linalg.norm(x)) or 1.0)
        for r in rows:
            r["hay"] = "%s %s %s" % (r["about"], r["attribute"].replace("_", " "), r["text"])
        with self.lock:
            self.saved, self.stamp = (rows, m), stamp
        return rows, m

    # -- ranking

    def _query_vector(self, query):
        """(vector or None, the model's tag or None, a note for the reader or None)"""
        tag = meaning_tag(self.embedder)
        if not tag:
            return None, None, "no embedding model: matched by words only"
        try:
            q = np.array(self.embedder.embed_query(query), dtype=np.float32)
            return q / (float(np.linalg.norm(q)) or 1.0), tag, None
        except Exception as e:                           # the model is down: words still work
            return None, tag, "meaning search unavailable (%s): matched by words only" % type(e).__name__

    def _gone(self, c, sources, hide) -> set:
        """the rows a client's hide rules leave out: every passage of a record that holds one of the words"""
        out = set()
        for source in sources:
            rule = hide(source) if hide else None
            if rule is None:
                continue
            rows, texts, at = [], [], None
            for n, rid, typ, title, body in c.execute(
                    "SELECT n, rid, type, title, body FROM docs WHERE source=? ORDER BY rid, n", (source,)):
                if rid != at:
                    out.update(rows if rows and rule(*texts) else ())
                    rows, texts, at = [], [rid, typ, title, "", ""], rid
                rows.append(n)
                texts[3] += " " + (body or "")       # a long text is cut between words where it can be,
                texts[4] += body or ""               # and inside a word where it cannot
            out.update(rows if rows and rule(*texts) else ())
        return out

    def search(self, query, limit, sources, readable, *, exact=None, hide=None) -> dict:
        """-> {"results", "close_match"}; `exact` keeps only what contains that phrase, `hide(source)` gives
        the rule for what must be left out"""
        dated = self.dated.intersection(sources) if not exact and LATEST.search(query) else set()
        words, have = [w for w in terms(query) if not (dated and w in ("latest", "newest", "recently"))], {}      # these say the order
        q, tag, note = self._query_vector(query)
        rows, m = self._memories(tag)
        found, best, total, hold = [], [], len(rows), {w: {i for i, r in enumerate(rows) if stem(w).search(r["hay"])} for w in words}
        if self.index.exists():
            with self.index.reader() as c:
                ix = self.index.loaded(c, tag)
                total += ix["rows"]
                have = {w: {r[0] for r in c.execute("SELECT rowid FROM words WHERE words MATCH ?", (phrase(w),))}
                        for w in words if phrase(w)}
                weight = self._weights(words, have, hold, total)
                found, best = self._records(c, ix, q, have, weight, sources, exact, self._gone(c, sources, hide), dated)
        else:
            weight = self._weights(words, {}, hold, total)
        saved = self._saved(rows, m, q, hold, weight, words, readable, exact, hide("memory") if hide else None)
        found = sorted(found + saved, key=lambda r: -r["score"])
        top = sorted(best + saved, key=lambda r: -r["score"])[:5]          # whether anything matches does not depend on the order asked for
        self._newest_first(found, dated)
        out = self._mix(found, limit)
        absent = [w for w in words if not any(self._holds(r, w) for r in out)]
        share = self._share(query, words, {w for w in words if have.get(w) or hold[w]}, weight, top)
        # near only by the names in the question: not one of them speaks of what was asked
        close = any(r["close"] for r in top) and not (share is not None and share < 0.3)
        for r in out:
            r["text"] = r.pop("_head", "") + window(r["text"], words, self.k["text_chars"], r.get("title"))
            r.pop("_words", None)
        return {"results": [{k: v for k, v in r.items() if v not in (None, "")} for r in out], "close_match": close,
                **({"words_not_in_these": absent} if absent else {}), **({"note": note} if note else {})}

    def _weights(self, words, have, hold, total) -> dict:
        """how much each word of the question says: rare words more, words in every tenth row nothing"""
        out = {}
        for w in words:
            n = len(have.get(w, ())) + len(hold[w])
            if n <= max(20, self.k["common"] * total):
                out[w] = math.log(1 + total / (1 + n))
        return out

    def _score(self, cos, cov, day):
        """(score, close). cos is None where meaning is not known: then words alone decide"""
        k = self.k
        if cos is None:
            return 0.5 + k["words"] * cov + self._age(day), cov >= k["close_words_only"]
        return (cos + k["words"] * cov + self._age(day),
                cos >= k["close_meaning"] or (cov >= k["close_words"] and cos >= k["close_floor"]))

    def _age(self, day):
        try:
            years = (date.today().toordinal() - date.fromisoformat(day).toordinal()) / 365.25
            return self.k["recent"] * math.exp(-max(0.0, years) / 2)
        except (TypeError, ValueError):
            return self.k["recent"] / 2

    @staticmethod
    def _newest_first(rows, dated, of=lambda r: r):
        """Among the rows of each dated source that match about equally well, the newest first. What lies ahead, such
        as next month's appointment, comes after them. Other rows keep their place."""
        today = date.today().isoformat()
        for source in dated:
            at = [i for i, x in enumerate(rows) if of(x)["source"] == source and of(x)["when"]]
            if at:
                best = max(of(rows[i])["score"] for i in at)
                at = [i for i in at if of(rows[i])["score"] >= best - NEARLY]
                for i, x in zip(at, sorted((rows[i] for i in at), key=lambda x: (of(x)["when"] <= today, of(x)["when"]), reverse=True)):
                    rows[i] = x

    def _records(self, c, ix, q, have, weight, sources, exact, gone=frozenset(), dated=()) -> tuple:
        """(the rows to show, the five that match best): with an order by date the two can differ"""
        k, m = self.k, ix["m"]
        allowed = {ix["code"][s] for s in sources if s in ix["code"]}
        if not allowed:
            return [], []
        sims = m @ q if m is not None and q is not None and m.shape[1] == len(q) else None

        def cos(n):
            i = ix["at"].get(n) if sims is not None else None
            return None if i is None else float(sims[i])
        total = sum(weight.values()) or 1.0
        rare = max(weight, key=weight.get, default=None)
        cand = set()
        if exact:
            cand = {r[0] for r in c.execute("SELECT rowid FROM words WHERE words MATCH ?", (exact,))
                    if ix["src"].get(r[0]) in allowed and r[0] not in gone}
            if len(cand) > 600:
                cand = set(sorted(cand, key=lambda n: (-(cos(n) or 0), -n))[:600])
        else:
            if sims is not None:
                for s in allowed:
                    idx = np.nonzero(ix["codes"] == s)[0]
                    if gone and len(idx):
                        idx = idx[~np.isin(ix["ids"][idx], list(gone))]
                    if len(idx):
                        top = min(k["per_source"], len(idx))
                        cand.update(int(ix["ids"][i]) for i in idx[np.argpartition(-sims[idx], top - 1)[:top]])
            share = {}
            for w in weight:
                for n in have.get(w, ()):
                    if ix["src"].get(n) in allowed and n not in gone:
                        share[n] = share.get(n, 0.0) + weight[w]
            # the best few of every source, so one large source cannot crowd out the rest
            per = {}
            for n in sorted(share, key=lambda n: (-share[n], -(cos(n) or 0), -n)):
                s = ix["src"][n]
                if per.get(s, 0) < k["word_rows"]:
                    per[s] = per.get(s, 0) + 1
                    cand.add(n)
            for s in dated:                              # the newest are looked at too, however many match as well
                newest = (n for (n,) in c.execute("SELECT n FROM docs WHERE source=? AND day<>'' AND day<=? ORDER BY day DESC, n DESC",
                                                  (s, date.today().isoformat())) if n not in gone and n in ix["src"])
                cand.update(islice(newest, k["per_source"]))
        out, ids = [], sorted(cand)
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            for n, source, rid, passage, typ, day, title, body, grp, link, ref in c.execute(
                    "SELECT n, source, rid, passage, type, day, title, body, grp, link, ref FROM docs WHERE n IN (%s)"
                    % ",".join("?" * len(part)), part):
                cov = sum(weight[w] for w in weight if n in have.get(w, ())) / total
                if sims is None and not cov and not exact:
                    continue
                s, close = self._score(cos(n), cov if rare and n in have.get(rare, ()) else 0.0, day)
                s += k["words"] * cov * (0 if rare and n in have.get(rare, ()) else 1)
                low = title.lower()
                s += k["title"] * sum(weight[w] for w in weight if w in low) / total
                if source in self.demote and self.demote[source].search("%s\n%s" % (title, body[:600])):
                    s -= k["demote"]
                out.append((s, rid, grp, {
                    "source": source, "type": typ, "title": title, "when": day, "text": body, "score": round(s, 3),
                    "close": close, "id": rid, "link": link, "source_ref": ref,
                    "passage": None if passage is None else passage + 1, "_words": {w for w in have if n in have[w]}}))
        out.sort(key=lambda x: (-x[0], x[1]))
        best = self._one_each(out)[:5]
        self._newest_first(out, dated, lambda x: x[3])
        res = self._one_each(out)[:120]
        for r in res:
            if (r["passage"] or 1) > 1:
                r["_head"] = self._head(c, r)
        return res, best

    @staticmethod
    def _one_each(rows) -> list:
        """the first row of every group"""
        seen = {}
        for _s, _rid, grp, r in rows:
            seen.setdefault(grp, r)
        return list(seen.values())

    def _saved(self, rows, m, q, hold, weight, words, readable, exact, gone=None) -> list:
        k = self.k
        sims = m @ q if m is not None and q is not None and m.shape[1] == len(q) else None
        total = sum(weight.values()) or 1.0
        rare, needle = max(weight, key=weight.get, default=None), exact.strip('"').lower() if exact else None
        may, out = {}, []
        for i, r in enumerate(rows):
            key = (r["owner"], r["acl"])
            if key not in may:
                may[key] = readable(*key)
            if not may[key] or (needle and needle not in " ".join(re.findall(r"\w+", r["hay"].lower()))) \
                    or (gone and gone(r["kind"], r["about"], r["attribute"], r["text"])):
                continue
            cov = sum(weight[w] for w in weight if i in hold[w]) / total
            cos = float(sims[i]) if sims is not None and sims[i] else None
            if not exact and ((cos is None and not cov) or (cos is not None and cos < 0.5 and cov < 0.4)):
                continue
            has_rare = bool(rare) and i in hold[rare]
            s, close = self._score(cos, cov if has_rare else 0.0, r["day"])
            s += 0 if has_rare else k["words"] * cov
            s += 0.05 if r["origin"] in CONFIRMED else 0
            s -= 0.06 if r["status"] == "draft" or r["kind"] == "episode" else 0
            out.append((s, close, r))
        out.sort(key=lambda x: (-x[0], x[2]["belief_id"]))
        res, seen = [], set()
        for s, close, r in out:
            t = " ".join(re.findall(r"\w+", r["text"].lower()))[:200]
            if t in seen:
                continue
            seen.add(t)
            res.append({"source": "memory", "type": "unconfirmed " + r["kind"] if r["status"] == "draft" else r["kind"],
                        "about": r["about"] if r["about"] not in ("general", "") else None,
                        "attribute": r["attribute"] if r["kind"] == "fact" else None, "when": r["day"],
                        "saved": r["saved"] if r["saved"] != r["day"] else None, "text": r["text"],
                        "score": round(s, 3), "close": close, "belief_id": r["belief_id"], "saved_by": r["owner"]})
        return res[:40]

    @staticmethod
    def _holds(r, word) -> bool:
        """whether a result speaks of a word, also in another form of it: \"signed\" for \"sign\""""
        root = re.sub(r"(?<=\w{4})(?:ing|ed|es|s|e)$", "", word)
        return word in r.get("_words", ()) or bool(re.search(
            r"\b" + re.escape(root), "%s %s %s" % (r.get("title") or r.get("about") or "", r.get("attribute") or "", r["text"]), re.I))

    def _share(self, query, words, known, weight, top):
        """how much of what was asked the best of the closest records holds, for a question that names someone or something

        The names are left out: "which bus did Pat Testley take" is close to everything about Pat Testley. The share goes
        by the words that the memory uses somewhere (`known`), because a question may be asked in other words than
        the records, or in another language. None without a name, or with fewer than four other known words: too little
        to judge by."""
        names = {w.lower() for w in re.findall(r"(?<=\s)[A-Z][\w'\u2019-]+", query)}
        names |= {re.sub(r"['\u2019]s$", "", w) for w in names}
        judge = [w for w in words if w in known and w not in names]
        total = sum(weight.get(w, 0.0) for w in judge)
        if not names.intersection(words) or len(judge) < 4 or not total or not top:
            return None
        return max(sum(weight.get(w, 0.0) for w in judge if self._holds(r, w)) for r in top) / total

    @staticmethod
    def _head(c, r) -> str:
        """the first lines of the record that a later passage is from, such as who wrote the mail and when"""
        row = c.execute("SELECT body FROM docs WHERE source=? AND rid=? AND passage=0", (r["source"], r["id"])).fetchone()
        body = (row and row[0] or "").strip()
        # "from: ..." and "date: ..." as far as they go, or else the first line
        m = re.match(r"(?:[A-Za-z][A-Za-z -]{0,24}: [^\n]{1,200}(?:\n|$)){1,8}|[^\n]{1,200}(?!\S)", body)
        if not m or m[0].split("\n", 1)[0] in r["text"]:
            return ""
        return mask(m[0], about=r["title"] or "").rstrip() + "\n"

    @staticmethod
    def _mix(res, limit) -> list:
        """at most about 60% of a short list from one source, unless nothing else is left"""
        cap, n, first, rest = max(2, math.ceil(limit * 0.6)), {}, [], []
        for r in res:
            n[r["source"]] = n.get(r["source"], 0) + 1
            (first if n[r["source"]] <= cap else rest).append(r)
        return (first[:limit] + rest[:max(0, limit - len(first))])[:limit]

    # -- everything

    def listed(self, readable, gone=None) -> list:
        """every saved memory this reader may see, the newest first"""
        rows, _m = self._memories(meaning_tag(self.embedder))
        rows = [r for r in rows if readable(r["owner"], r["acl"])
                and not (gone and gone(r["kind"], r["about"], r["attribute"], r["text"]))]
        return [{"type": "unconfirmed " + r["kind"] if r["status"] == "draft" else r["kind"],
                 **({"about": r["about"]} if r["about"] not in ("general", "") else {}),
                 **({"attribute": r["attribute"]} if r["attribute"] and r["kind"] == "fact" else {}),
                 "text": window(r["text"], [], self.k["text_chars"]), "saved": r["saved"], "belief_id": r["belief_id"], "saved_by": r["owner"]}
                for r in sorted(rows, key=lambda r: (r["at"], r["belief_id"]), reverse=True)]

    # -- one name

    def about(self, name, limit, sources, readable, hide=None) -> list:
        """cards with that name first (the sources marked `cards`), then what mentions it"""
        exact, cards = phrase(name), []
        if not exact:
            return []
        if self.index.exists():
            with self.index.reader() as c:
                gone = self._gone(c, [s for s in self.cards if s in sources], hide)
                for source in self.cards:
                    if source not in sources:
                        continue
                    found = 0
                    for n, rid, typ, day, title, body, link in c.execute(
                            "SELECT d.n, d.rid, d.type, d.day, d.title, d.body, d.link FROM words w JOIN docs d ON d.n=w.rowid "
                            "WHERE words MATCH ? AND d.source=? AND coalesce(d.passage, 0)=0 "
                            "ORDER BY length(d.title), d.day DESC", ("title : " + exact, source)):
                        if n in gone:
                            continue
                        if found == 4:
                            break
                        found += 1
                        cards.append({"source": source, "type": typ, "card": True, "title": title, "when": day,
                                      "text": window(body, [], self.k["text_chars"], title), "id": rid, "link": link})
        have = {(x["source"], x["id"]) for x in cards}
        rest = [r for r in self.search(name, limit, sources, readable, exact=exact, hide=hide)["results"]
                if (r["source"], r.get("id")) not in have]
        return [{k: v for k, v in x.items() if v not in (None, "")} for x in cards] + rest


