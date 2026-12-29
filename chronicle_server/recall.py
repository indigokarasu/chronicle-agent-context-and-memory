"""One ranked list over everything a client may read: saved memories and connected sources.

Each record, passage and saved memory is scored the same way:

  score = meaning (cosine) + words x (share of the question's rare words it holds) + small nudges

The nudges: words in the title, how recent it is, down for a source's own bulk pattern
(`demote`) and for memories nobody confirmed. Without an embedding model the meaning part
drops out and `close` goes by words alone. The numbers are settings (`recall`), because
`close_meaning` belongs to a model. In a source that goes `by_date`, a question about the last of
something puts the good matches newest first, and one about the next of something puts what lies
ahead soonest first; every other question is ranked by match. Who may see what is the caller's
decision: `sources` for records, `readable(owner, acl)` for memories.
"""
from __future__ import annotations

import math
import re
import threading
from datetime import date, timedelta
from itertools import islice
from types import MappingProxyType

from engine.mask import mask

from .index import np
from .sync import has_model, meaning_tag

STOP = set("a an and any are as at be been but by can could did do does doing for from get got had has have he her him "
           "his how i in is it its just last me my of on or our she should so some tell than that the their them then "
           "there these they this those to us was we were what when where which who whom whose why will with would you "
           "your about most recent ever s t please know name called".split())
# "the latest", "most recently", "when did I last", "my last order", "last order", but not "last name", "last week" or "at last"
_SPAN = (r"(?! (?:name|year|month|week|night|minute|resort|spring|summer|fall|autumn|winter|few|couple|two|three|four|five|six|ten|\d+"
         r"|days?|weeks?|months?|years?|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b)")                    # "the last two months" is a time, not an order
LATEST = re.compile(r"(?i)\b(?:latest|newest|most recent(?:ly)?)\b|\b(?:did|have|has|had|was|were) (?:[\w'\u2019]+ ){1,3}last\b" + _SPAN
                    + r"|\b(?:my|our|the|his|her|their|\w+['\u2019]s) last\b" + _SPAN + r" \w"
                    + r"|^\W*last\b" + _SPAN + r" \w")
# "my next visit", "what is coming up", "when do I fly next", but not "next door", "the next two months" or a shop named Next
_UNIT = r"(?:second|minute|hour|day(?! off)|night|week|weekend|month|quarter|year)s?"
_WHOLE = (r"(?!(?i: (?:" + _UNIT + r"|(?:few|couple(?: of)?|several|two|three|four|five|six|seven|eight|nine|ten|\d+) " + _UNIT
          + r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day|morning|afternoon|evening|spring|summer|fall|autumn|winter"
          r"|january|february|march|april|may|june|july|august|september|october|november|december"
          r"|door|to|of|steps?|page|level|generation|best)\b))")
_NEXT = r"\b(?:next|NEXT)\b" + _WHOLE
_ISNT_PAST = r"(?!.*\b(?i:did|was|were|had)\b)"
NEXT = re.compile(r"(?i:\bupcoming\b|\bcoming up\b(?! with\b)|\bsoonest\b)"
                  r"|(?i:\b(?:my|our|his|her|their|\w+['\u2019]s) )" + _NEXT + r"(?: \w|\W*$)"
                  r"|^" + _ISNT_PAST + r".*(?i:\b(?:the|any|what is|who is) )" + _NEXT + r"(?: \w|\W*$)"
                  r"|(?i:\bwhen (?:is|are|am|do|does|will|can|should) )(?:[\w'\u2019]+ ){1,6}" + _NEXT +
                  r"|^\W*" + _NEXT + r" \w"
                  r"|^\W*Next (?:[\w'\u2019-]+ ){0,3}(?i:appointment|meeting|flight|trip|visit|class|lesson|session|event|birthday|holiday|concert|game|call|payment|bill)s?\b")
# "when is my ..." means the coming one, if there is one
WHEN = re.compile(r"(?i)^\W*when(?:['\u2019]s| is| are| am| do| does| will)\b")
ORDER = re.compile(r"\b(?:next|NEXT|(?i:upcoming|coming up|soonest))\b")          # these say the order, not what is looked for
ANYTHING = set("today tonight tomorrow week weekend month year soon time event events thing things anything something calendar "
               "schedule scheduled agenda plan plans planned happening going else".split())     # a question of only these names no topic
NEARLY = 0.08                       # scores this close to a source's best count as equally good when the order goes by date
RELATED = 0.2                       # a coming record this much below the source's best match is still about what was asked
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
        self.dated = {s["name"] for s in specs if s["by_date"]}
        self.cards = [s["name"] for s in specs if s["cards"]]
        self.lock, self.saved, self.stamp = threading.Lock(), None, None
        self.left_out = (None, {})          # the index it belongs to, and {(source, words): rows}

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
            return None, None, "%s: matched by words only" % ("numpy is missing" if has_model(self.embedder) else "no embedding model")
        try:
            q = np.array(self.embedder.embed_query(query), dtype=np.float32)
            return q / (float(np.linalg.norm(q)) or 1.0), tag, None
        except Exception as e:                           # the model is down: words still work
            return None, tag, "meaning search unavailable (%s): matched by words only" % type(e).__name__

    def _gone(self, c, sources, hide) -> set:
        """the rows a client's hide rules leave out: every passage of a record that holds one of the words.
        Finding them means reading every text of the source, so they are kept until the index changes."""
        out, stamp = set(), None
        for source in sources:
            rule = hide(source) if hide else None
            if rule is None:
                continue
            stamp = stamp or self.index.stamp(c)
            key = (source, rule.words)
            with self.lock:
                if self.left_out[0] != stamp:
                    self.left_out = (stamp, {})
                kept = self.left_out[1]
                rows = kept.get(key)
            if rows is None:
                rows = self._find_gone(c, source, rule)
                with self.lock:                          # `kept` belongs to the index as this search sees it
                    if len(kept) >= 64:
                        kept.clear()
                    kept[key] = rows
            out |= rows
        return out

    @staticmethod
    def _find_gone(c, source, rule) -> frozenset:
        out, rows, texts, at = set(), [], [], None
        for n, rid, typ, title, body in c.execute(
                "SELECT n, rid, type, title, body FROM docs WHERE source=? ORDER BY rid, n", (source,)):
            if rid != at:
                out.update(rows if rows and rule(*texts) else ())
                rows, texts, at = [], [rid, typ, title, "", ""], rid
            rows.append(n)
            texts[3] += " " + (body or "")       # a long text is cut between words where it can be,
            texts[4] += body or ""               # and inside a word where it cannot
        out.update(rows if rows and rule(*texts) else ())
        return frozenset(out)

    def search(self, query, limit, sources, readable, *, exact=None, hide=None) -> dict:
        """-> {"results", "close_match"}; `exact` keeps only what contains that phrase, `hide(source)` gives
        the rule for what must be left out"""
        dated = self.dated.intersection(sources) if not exact else set()
        way = None if not dated else "last" if LATEST.search(query) else "next" if NEXT.search(query) else "when" if WHEN.search(query) else None
        dated, have = dated if way else set(), {}
        words = [w for w in terms(ORDER.sub(" ", query) if way == "next" else query)
                 if way != "last" or w not in ("latest", "newest", "recently")]                                  # these say the order
        every = way == "next" and ANYTHING.issuperset(words)            # "what is coming up": the date is all that was asked
        start = {}
        q, tag, note = self._query_vector(query)
        rows, m = self._memories(tag)
        found, best, total, hold = [], [], len(rows), {w: {i for i, r in enumerate(rows) if stem(w).search(r["hay"])} for w in words}
        if self.index.exists():
            with self.index.reader() as c:
                ix = self.index.loaded(c, tag)
                total += ix["rows"]
                have = {w: {r[0] for r in c.execute("SELECT rowid FROM words WHERE words MATCH ?", (phrase(w),))}
                        for w in words if phrase(w)}
                weight = self._weights(words, have, hold, total, q is None)
                start = self._from(c, dated, way)
                found, best = self._records(c, ix, q, have, weight, sources, exact, self._gone(c, sources, hide), start, way, every)
        else:
            weight = self._weights(words, {}, hold, total, q is None)
        saved = self._saved(rows, m, q, hold, weight, words, readable, exact, hide("memory") if hide else None)
        found = sorted(found + saved, key=lambda r: -r["score"])
        top = sorted(best + saved, key=lambda r: -r["score"])[:5]          # whether anything matches does not depend on the order asked for
        ahead = self._by_day(found, start, way, weight, every)
        if way == "next" and not ahead:
            note = "; ".join(filter(None, [note, "nothing dated today or later matches this well"]))
        out = found[:limit] if every and ahead else self._mix(found, limit)
        absent = [w for w in words if not any(self._holds(r, w) for r in out)]
        share = self._share(query, words, {w for w in words if have.get(w) or hold[w]}, weight, top)
        # near only by the names in the question: not one of them speaks of what was asked
        close = any(r["close"] for r in top) and not (share is not None and share < 0.3) or (every and ahead)
        for r in out:
            r["text"] = r.pop("_head", "") + window(r["text"], words, self.k["text_chars"], r.get("title"))
            r.pop("_words", None)
            r.pop("_low", None)
        return {"results": [{k: v for k, v in r.items() if v not in (None, "")} for r in out], "close_match": close,
                **({"words_not_in_these": absent} if absent else {}), **({"note": note} if note else {})}

    def _weights(self, words, have, hold, total, alone=False) -> dict:
        """how much each word of the question says: rare words more, words in every tenth row nothing. Where words are
        `alone`, without meaning, and all of them are that common, they still count: in a small calendar with a
        class every week, "pottery class" would find nothing"""
        n = {w: len(have.get(w, ())) + len(hold[w]) for w in words}
        some = [w for w in words if n[w] <= max(20, self.k["common"] * total)]
        if alone and not any(n[w] for w in some):
            some = [w for w in words if n[w]] or some
        return {w: math.log(1 + total / (1 + n[w])) for w in some}

    def _cosine(self, x) -> float:
        """a cosine of the model in use, on the scale that the other numbers were tuned on"""
        return float(x) * self.k["scale"] + self.k["shift"]

    def _score(self, cos, cov, day, close=None):
        """(score, close). cos is None where meaning is not known: then words alone decide"""
        k = self.k
        if cos is None:
            return 0.5 + k["words"] * cov + self._age(day), cov >= k["close_words_only"]
        return (cos + k["words"] * cov + self._age(day),
                cos >= (k["close_meaning"] if close is None else close) or (cov >= k["close_words"] and cos >= k["close_floor"]))

    def _age(self, day):
        try:
            years = (date.today().toordinal() - date.fromisoformat(day).toordinal()) / 365.25
            return self.k["recent"] * math.exp(-max(0.0, years) / 2)
        except (TypeError, ValueError):
            return self.k["recent"] / 2

    @staticmethod
    def _from(c, dated, way) -> dict:
        """{source: the day its order starts at}. Today is the last day and also the next one. But what came in today is no
        coming event: in a source that gets something nearly every day and holds little or nothing ahead, such as mail,
        the next day is tomorrow."""
        today = date.today()
        out = dict.fromkeys(dated, today.isoformat())
        for s in dated if way != "last" else ():
            later, now = c.execute("SELECT total(day>?), total(day=?) FROM docs WHERE source=? AND day>=?", (*[out[s]] * 2, s, out[s])).fetchone()
            if later < now and c.execute("SELECT count(DISTINCT day) FROM docs WHERE source=? AND day>=? AND day<?",
                                         (s, (today - timedelta(days=7)).isoformat(), today.isoformat())).fetchone()[0] >= 3:
                out[s] = (today + timedelta(days=1)).isoformat()
        return out

    def _by_day(self, rows, dated, way, weight, every=False, of=lambda r: r) -> bool:
        """Sort `rows`, best first, so that the date decides among the good matches of the dated sources.

        "last" puts the newest of each source first, and what lies ahead comes after. "next" puts what lies ahead
        soonest first, all sources together, and the past after it, if something ahead is about what was asked:
        it has the rarest words of the best match, or, when nothing has, is close by itself. "when" does the same within
        each source. With `every`, what lies ahead comes first whatever it is about. What `demote` ranks lower, such
        as newsletters, comes after what matches as well. Rows of other sources keep their place. `dated` comes from `_from`. -> whether any row was put in order"""
        rank = {}
        for group in [set(dated)] if way == "next" else [{s} for s in dated]:
            mine = [of(x) for x in rows if of(x)["source"] in group and of(x)["when"]]
            asked = [r for r in mine if (r["when"] <= dated[r["source"]] if way == "last" else r["when"] >= dated[r["source"]])]
            if asked and way != "last" and not every:
                top = max(mine, key=lambda r: r["score"])
                rare = max((weight[w] for w in top["_words"] if w in weight), default=0)
                about = {w for w in top["_words"] if weight.get(w, 0) >= 0.8 * rare > 0}
                asked = [r for r in asked if r["score"] >= top["score"] - RELATED]
                asked = [r for r in asked if about & r["_words"]] or [r for r in asked if r["close"]]
            if not asked:
                continue
            # A word that none of them holds says nothing about which is better: "text" in "when did I last text Pat".
            # Without this, it takes so much from the name that a chat with someone else counts as equally good.
            told, total = set().union(*(r["_words"] for r in mine)), sum(weight.values()) or 1.0
            more = self.k["words"] * (1 / (sum(x for w, x in weight.items() if w in told) or total) - 1 / total)
            fit = {id(r): r["score"] + more * sum(weight.get(w, 0) for w in r["_words"]) for r in asked}
            best = max(fit.values())
            good = [r for r in asked if every or fit[id(r)] >= best - NEARLY]
            good.sort(key=lambda r: r["when"], reverse=way == "last")           # on one day, the better match stays first
            if any(r["_low"] for r in good) and not all(r["_low"] for r in good):
                held = set().union(*(r["_words"] for r in good if not r["_low"]))
                # unless only its title has a word of the question, as in "the last newsletter"
                good.sort(key=lambda r: r["_low"] and not any(stem(w).search(r["title"] or "") for w in r["_words"] - held))
            scores = sorted((r["score"] for r in good), reverse=True)
            rank.update((id(r), 10 - i / 1e4 if every else x - i / 1e7) for i, (r, x) in enumerate(zip(good, scores)))
            if every:
                for r in good:
                    r["close"] = True
            for r in mine:
                if (r["when"] > dated[r["source"]]) if way == "last" else (r["when"] < dated[r["source"]]):
                    rank[id(r)] = min(r["score"], scores[-1] - 1e-4)
        rows.sort(key=lambda x: -rank.get(id(of(x)), of(x)["score"]))
        return bool(rank)

    def _records(self, c, ix, q, have, weight, sources, exact, gone=frozenset(), dated=MappingProxyType({}), way=None, every=False) -> tuple:
        """(the rows to show, the five that match best): with an order by date the two can differ"""
        k, m = self.k, ix["m"]
        allowed = {ix["code"][s] for s in sources if s in ix["code"]}
        if not allowed:
            return [], []
        sims = m @ q if m is not None and q is not None and m.shape[1] == len(q) else None

        def cos(n):
            i = ix["at"].get(n) if sims is not None else None
            return None if i is None else self._cosine(sims[i])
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
            side, order = ("day<>'' AND day<=?", "DESC") if way == "last" else ("day>=?", "ASC")
            for s in dated:                              # the newest, or the next, are looked at too, however many match as well
                first = (n for (n,) in c.execute("SELECT n FROM docs WHERE source=? AND %s ORDER BY day %s, n DESC" % (side, order),
                                                 (s, dated[s])) if n not in gone and n in ix["src"])
                cand.update(islice(first, k["per_source"]))
                holds = [n for n in share if ix["src"][n] == ix["code"].get(s)]
                if len(holds) > k["word_rows"]:          # such as a class every week for years: the best of them on that side
                    days = {}
                    if way != "last":                    # little lies ahead: quicker than the day of each row
                        days = {n: d for n, d in c.execute("SELECT n, day FROM docs WHERE source=? AND " + side, (s, dated[s])) if n in share}
                    for i in range(0, len(holds) if way == "last" else 0, 500):
                        part = holds[i:i + 500]
                        days.update(c.execute("SELECT n, day FROM docs WHERE n IN (%s) AND %s" % (",".join("?" * len(part)), side),
                                              (*part, dated[s])))
                    near = sorted(days, key=lambda n: days[n], reverse=way == "last")
                    cand.update(sorted(near, key=lambda n: -share[n])[:k["per_source"]])
        out, ids, lower = [], sorted(cand), {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            for n, source, rid, passage, typ, day, title, body, grp, link, ref in c.execute(
                    "SELECT n, source, rid, passage, type, day, title, body, grp, link, ref FROM docs WHERE n IN (%s)"
                    % ",".join("?" * len(part)), part):
                cov = sum(weight[w] for w in weight if n in have.get(w, ())) / total
                if sims is None and not cov and not exact and not (every and source in dated):
                    continue
                s, close = self._score(cos(n), cov if rare and n in have.get(rare, ()) else 0.0, day)
                s += k["words"] * cov * (0 if rare and n in have.get(rare, ()) else 1)
                low = title.lower()
                s += k["title"] * sum(weight[w] for w in weight if w in low) / total
                if source in self.demote and (source, rid) not in lower:
                    lower[source, rid] = self._lower(c, source, rid, passage, title, body)
                s -= k["demote"] if lower.get((source, rid)) else 0
                out.append((s, rid, grp, {
                    "source": source, "type": typ, "title": title, "when": day, "text": body, "score": round(s, 3),
                    "close": close, "id": rid, "link": link, "source_ref": ref,
                    "passage": None if passage is None else passage + 1, "_low": lower.get((source, rid), False), "_words": {w for w in have if n in have[w]}}))
        out.sort(key=lambda x: (-x[0], x[1]))
        best = self._one_each(out)[:5]
        self._by_day(out, dated, way, weight, every, lambda x: x[3])
        res = self._one_each(out)[:120]
        for r in res:
            if (r["passage"] or 1) > 1:
                r["_head"] = self._head(c, r)
        return res, best

    def _lower(self, c, source, rid, passage, title, body) -> bool:
        """whether `demote` means this record. What it looks for, such as a mail's sender, stands at the top of the record,
        so the first passage decides for all of them"""
        if passage:
            row = c.execute("SELECT body FROM docs WHERE source=? AND rid=? AND passage=0", (source, rid)).fetchone()
            body = row[0] if row else body
        return bool(self.demote[source].search("%s\n%s" % (title, (body or "")[:600])))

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
            cos = self._cosine(sims[i]) if sims is not None and sims[i] else None
            if not exact and ((cos is None and not cov) or (cos is not None and cos < 0.5 and cov < 0.4)):
                continue
            has_rare = bool(rare) and i in hold[rare]
            s, close = self._score(cos, cov if has_rare else 0.0, r["day"], k["close_memory"])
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


