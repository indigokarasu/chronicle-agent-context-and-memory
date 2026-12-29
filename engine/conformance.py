"""
Chronicle — the test every connector has to pass (engine/connectors.py, interface 1).

    from engine.conformance import advice, check
    problems = check(make, options)        # [] when the connector conforms
    hints = advice(make, options)          # what would make it better; a connector conforms without it

`make` is the connector's own `connector` function. Run it on made-up data: it reads
everything the connector has. `scripts/check_connector.py` runs the same check from a
shell, against any connector file, in any repository.

What it asks: the description is complete and true; every record is valid and can be read
back by its id; search finds a record by its own words and keeps to the limit; paging
ends, repeats nothing, and a finished list of changes stays finished; proposed facts name
a record that exists; actions are declared; and reading changes no file.

What `advice` looks at is optional, or cannot be told for certain from outside: a misspelt option,
`suggest`, `coverage`, a way to leave things out, and dates that a search can find.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

from .connectors import METHODS, ConnectorError, Hosted, clean_fact, clean_record, split_coverage, split_suggest

SMALL_PAGES = 20                    # two records at a time, where mistakes in paging show; then as many as the server asks for
MAX_PAGES = 5000
LEAVES_OUT = re.compile(r"""["'](?:skip|exclude|leave|leave_out|without|only|ignore|hide|drop|omit)(?:_\w+)?["']""")


def _files(options) -> list:
    """Every existing file or folder an option names: what reading must leave alone."""
    out = []

    def walk(o):
        if isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
        elif isinstance(o, (str, Path)) and o and len(str(o)) < 1000:
            p = Path(str(o)).expanduser()
            try:
                if p.is_dir():
                    out.extend(q for q in p.rglob("*") if q.is_file())
                elif p.is_file():
                    out.append(p)
            except OSError:
                pass
    walk(options)
    return out


def _fingerprint(files) -> dict:
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files if p.is_file()}


def check(make, options=None, name="connector_under_test", query=None) -> list:
    """Every way the connector breaks the interface, as sentences. Empty when it conforms.

    `query` is for a connector without `changes`: words that find a few of its records, to check those."""
    options, bad = dict(options or {}), []
    files = _files(options)
    folders = {p.parent for p in files}
    before, listing = _fingerprint(files), {str(d): sorted(os.listdir(d)) for d in folders}
    try:
        impl = make(dict(options))
        h = Hosted(name, impl, propose=True)
    except Exception as e:
        return ["it cannot be loaded: %s: %s" % (type(e).__name__, e)]
    types, supports = h.info["record_types"], h.info["supports"]
    if not h.info["version"]:
        bad.append("describe() gives no version")
    if not h.info["about"]:
        bad.append("describe() gives no about: one sentence on what the store holds")
    for m in METHODS:
        if m not in supports and callable(getattr(impl, m, None)):
            bad.append("it has a method %s that supports does not list" % m)
    health = h.health()
    if health["ok"] and not health.get("as_of"):
        bad.append("health() gives no as_of: the date of the newest thing it holds, so a feed that stopped can be seen")
    if not health["ok"]:
        return bad + ["health() is not ok on this data: %s" % health.get("detail", "no detail")]

    def valid(raw, where) -> list:
        good = []
        if not isinstance(raw, list):
            bad.append("%s did not return a list" % where)
            return good
        for r in raw:
            try:
                json.dumps(r)
                clean_record(r, name, types)
                extra = sorted(set(r) - {"id", "type", "title", "text", "when", "updated", "link", "source_ref", "group"})
                if extra:
                    bad.append("%s: record %s has unknown fields %s" % (where, r["id"], ", ".join(extra)))
                if not r.get("title") and not r.get("text"):
                    bad.append("%s: record %s has neither title nor text" % (where, r["id"]))
                good.append(r)
            except (TypeError, ValueError) as e:
                bad.append("%s: %s" % (where, e))
        return good

    def walk(method, key):
        """Every item of a paged method, and the point it ended at. A long list ends, however long it is. One that
        names nothing new for several pages does not. An empty page is no sign of that: a store can hold a hundred things
        in a row that suggest no fact."""
        items, since, pages, full, seen, stale = [], None, 0, False, set(), 0
        while True:
            limit = 2 if pages < SMALL_PAGES else 500
            r = getattr(impl, method)(since, limit)
            if not isinstance(r, dict) or not isinstance(r.get(key), list):
                bad.append("%s() did not return an object with %s" % (method, key))
                return items, None, full
            if len(r[key]) > limit:
                bad.append("%s() returned %d items for a limit of %d" % (method, len(r[key]), limit))
            before = len(seen)
            seen.update(str(x.get("id")) if key == "records" and isinstance(x, dict) else json.dumps(x, sort_keys=True, default=str) for x in r[key])
            stale = stale + 1 if r[key] and len(seen) == before else 0
            items, full, pages = items + r[key], bool(r.get("full")), pages + 1
            nxt = r.get("next")
            if nxt is not None and not isinstance(nxt, str):
                bad.append("%s(): next must be text" % method)
                return items, None, full
            if not r.get("more"):
                return items, nxt, full
            if not nxt or nxt == since or stale >= 5 or pages > MAX_PAGES:
                bad.append("%s() never ends: more is true but next does not move on" % method)
                return items, None, full
            since = nxt

    try:
        records = []
        if "changes" in supports:
            records, end, full = walk("changes", "records")
            records = valid(records, "changes()")
            ids = [r["id"] for r in records]
            if len(ids) != len(set(ids)):
                bad.append("changes() returned one record twice")
            if not records:
                bad.append("changes() returned nothing: run this on data with a few records")
            if not full:
                if not end:
                    bad.append("changes() is not a full list, so its last page needs next")
                elif impl.changes(end, 50).get("records"):
                    bad.append("changes() returned records again after nothing changed")
        elif query:
            records = valid(impl.search(query, 50, None), "search()")
            if not records:
                bad.append("search(%r) found nothing: give words that some of the records hold" % query)
        else:
            bad.append("it has no changes(), so its records were not checked: give a query that finds some (--query)")
        probe = next((r for r in records if re.search(r"\w{4,}", r.get("title") or "")), None)
        if probe:
            word = max(re.findall(r"\w+", probe["title"]), key=len)
            hits = valid(impl.search(word, 50, None), "search()")
            if probe["id"] not in {r["id"] for r in hits}:
                bad.append("search(%r) did not find the record with that title" % word)
            if len(impl.search(word, 1, None)) > 1:
                bad.append("search() returned more than the limit")
            for r in impl.search(word, 50, probe["type"]):
                if r["type"] != probe["type"]:
                    bad.append("search() with a type returned a record of another type")
                    break
        for r in records[:10]:
            got = impl.get(r["id"])
            if not isinstance(got, dict) or got.get("id") != r["id"] or got.get("type") != r["type"]:
                bad.append("get(%r) did not return the record as it was listed" % r["id"])
                break
        if impl.get("no-such-record-0000") is not None:
            bad.append("get() of an unknown id must return None")
        odd = impl.search("zzqx \" ' % _ * ) (", 5, None)
        if not isinstance(odd, list):
            bad.append("search() must return a list whatever the query holds")
        if "propose" in supports:
            facts, _end, _full = walk("propose", "facts")
            for f in facts:
                try:
                    clean_fact(f, name)
                except ValueError as e:
                    bad.append("propose(): %s" % e)
                    continue
                if impl.get(f["record_id"]) is None:
                    bad.append("propose(): a fact names a record that does not exist: %s" % f["record_id"])
        if "act" in supports and not h.info.get("actions"):
            bad.append("it supports act but describes no actions")
    except ConnectorError as e:
        bad.append(str(e))
    except Exception as e:
        bad.append("it failed: %s: %s" % (type(e).__name__, e))
    try:
        make({**options, "no_such_option": True}).describe()      # `advice` asks this too, and it must not write either
    except Exception:
        pass
    if _fingerprint(files) != before:
        bad.append("reading changed one of its files")
    for d, names in listing.items():
        new = set(os.listdir(d)) - set(names) - {n + s for n in names for s in ("-wal", "-shm")}
        if new:
            bad.append("reading created files beside the data: %s" % ", ".join(sorted(new)))
    return list(dict.fromkeys(bad))


def advice(make, options=None) -> list:
    """What would make the connector better, as sentences. None of it is needed to conform."""
    options, out = dict(options or {}), []
    try:
        impl = make(dict(options))
        told, health = impl.describe(), impl.health()
    except Exception:
        return []                                            # `check` says what is wrong
    if not isinstance(told, dict) or not isinstance(health, dict):
        return []
    try:
        make({**options, "no_such_option": True}).describe()
        out.append("an option it does not know is accepted: with a misspelt name, what should stay out goes in. Raise a ValueError")
    except ValueError:
        pass
    except Exception as e:
        out.append("an option it does not know ends in %s: raise a ValueError that names the option" % type(e).__name__)
    if not told.get("suggest"):
        out.append("describe() has no suggest: how its records are best searched, such as {\"by_date\": True}")
    out += split_suggest(told.get("suggest"))[1]
    if not health.get("coverage"):
        out.append("health() has no coverage: from which day on it has records, and how many are cut or have no text")
    out += split_coverage(health.get("coverage"))[1]
    code = ""                                                # an option can be read in a class that several connectors share
    for f in sorted({f.__code__.co_filename for c in type(impl).__mro__ for f in vars(c).values() if hasattr(f, "__code__")}):
        try:
            code += Path(f).read_text(encoding="utf-8")
        except (OSError, ValueError):
            pass
    if code and not LEAVES_OUT.search(code):
        out.append("no option seems to leave anything out: someone may want to keep a folder, a person or a label from their agents")
    out += _days_in_words(impl) if "changes" in told.get("supports", ()) else []
    return list(dict.fromkeys(out))


def _days_in_words(impl) -> list:
    """Search reads the title and the text only, so a day that stands in `when` alone cannot be asked for."""
    try:
        rows = [r for r in impl.changes(None, 50)["records"] if isinstance(r, dict) and r.get("when")][:50]
        bare = 0
        for r in rows:
            day, said = str(r["when"])[:10], "%s %s" % (r.get("title") or "", r.get("text") or "")
            bare += day not in said or date.fromisoformat(day).strftime("%A") not in said
    except Exception:
        return []
    if not bare:
        return []
    return ["%d of the first %d records with a `when` do not have that day in their text with its weekday, such as \"Tuesday "
            "2027-01-05\": a question about the day does not find them" % (bare, len(rows))]
