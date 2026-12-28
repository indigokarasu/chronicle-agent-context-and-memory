"""A table of any SQLite database, as a connector (docs/connectors.md).

For a store that has no connector of its own: the settings file names the table and its
columns, and this gives it the same methods. The database is opened read-only.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

BULK = 100          # this many rows changed on one day: a sync or a relabel, not news about each row


def quote(name) -> str:
    return '"%s"' % str(name).replace('"', '""')


def day(v) -> str:
    """YYYY-MM-DD out of a date as stores keep it: ISO text, or seconds or milliseconds since 1970."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        n = v / 1000 if v > 1e11 else v
        return datetime.fromtimestamp(n, timezone.utc).strftime("%Y-%m-%d") if 1e8 < n < 1e10 else ""
    found = re.findall(r"\d{4}-\d{2}-\d{2}", str(v or ""))
    return max(found) if found else ""


def readonly(path) -> sqlite3.Connection:
    if not os.path.isfile(path):
        raise FileNotFoundError("the database file is not there")
    c = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    c.execute("PRAGMA query_only=1")
    return c


class TableConnector:
    def __init__(self, spec: dict):
        self.s, self._bulk_days = spec, (None, set())
        t = spec["text"]
        self.cols = list(dict.fromkeys(filter(None, [
            spec["id_column"], spec["title_column"], *spec["columns"], spec["date_column"], spec["created_column"],
            spec["link_column"], t if isinstance(t, str) else (t or {}).get("join_column")])))
        self.where, self.params = "%s IS NOT NULL" % quote(spec["id_column"]), []
        for x in spec["exclude"]:
            self.where += " AND instr(lower(coalesce(%s, '')), lower(?)) = 0" % quote(x["column"])
            self.params.append(x["contains"])

    def describe(self):
        return {"interface": 1, "name": self.s["name"], "version": "1", "title": self.s["name"],
                "about": "Rows of the table %s in a SQLite database." % self.s["table"],
                "record_types": [self.s["type"]], "supports": ["describe", "health", "get", "search", "changes"]}

    def health(self):
        c = readonly(self.s["path"])
        try:
            n = c.execute("SELECT count(*) FROM %s WHERE %s" % (quote(self.s["table"]), self.where), self.params).fetchone()[0]
            d = self.s["date_column"]
            newest = day(c.execute("SELECT max(%s) FROM %s WHERE %s" % (
                quote(d), quote(self.s["table"]), self.where), self.params).fetchone()[0]) if d else ""
            return {"ok": True, "records": n, **({"as_of": newest} if newest else {})}
        finally:
            c.close()

    def _select(self, c, more="", params=(), tail=""):
        sql = "SELECT %s FROM %s WHERE %s %s %s" % (
            ", ".join(map(quote, self.cols)), quote(self.s["table"]), self.where, more, tail)
        return [dict(zip(self.cols, r)) for r in c.execute(sql, (*self.params, *params))]

    def _bulk(self, c):
        d = self.s["date_column"]
        if not d or not self.s["created_column"]:
            return set()
        stamp = []
        for p in (self.s["path"], str(self.s["path"]) + "-wal"):      # new rows wait in the -wal file first
            try:
                st = os.stat(p)
                stamp.append((st.st_mtime_ns, st.st_size))
            except OSError:
                stamp.append(None)
        if self._bulk_days[0] == stamp:
            return self._bulk_days[1]
        n = {}
        for (v,) in c.execute("SELECT %s FROM %s WHERE %s" % (quote(d), quote(self.s["table"]), self.where), self.params):
            n[day(v)] = n.get(day(v), 0) + 1
        self._bulk_days = (stamp, {k for k, x in n.items() if x >= BULK})
        return self._bulk_days[1]

    @staticmethod
    def _when(changed, created, bulk) -> str:
        when, made = day(changed), day(created)
        return made if made and (not when or (when in bulk and made < when)) else when

    def _records(self, rows, bulk):
        s, t, texts = self.s, self.s["text"], {}
        if isinstance(t, dict) and rows:
            o = readonly(t["path"])
            try:
                keys = list({r[t["join_column"]] for r in rows if r[t["join_column"]] is not None})
                for i in range(0, len(keys), 500):
                    part = keys[i:i + 500]
                    texts.update(o.execute("SELECT %s, %s FROM %s WHERE %s IN (%s)" % (
                        quote(t["key_column"]), quote(t["text_column"]), quote(t["table"]), quote(t["key_column"]),
                        ",".join("?" * len(part))), part))
            finally:
                o.close()
        out = []
        for r in rows:
            title = " ".join(str(r[s["title_column"]] or "").split()) if s["title_column"] else ""
            parts = []
            for k in s["columns"]:
                v = "" if r[k] is None else str(r[k]).strip()
                if v and v != title and v not in ("null", "None"):
                    parts.append("%s: %s" % (k.replace("_", " "), v))
            parts.sort(key=len)                              # short fields first, so they stay together
            full = r[t] if isinstance(t, str) else texts.get(r[t["join_column"]]) if t else None
            if full:
                parts.append(str(full).strip())
            when = self._when(r[s["date_column"]] if s["date_column"] else None, r[s["created_column"]] if s["created_column"] else None, bulk)
            rec = {"id": str(r[s["id_column"]]), "type": s["type"], "title": title or None,
                   "text": "\n".join(parts) or None, "when": when or None}
            if s["link_column"] and r[s["link_column"]]:
                rec["link"] = str(r[s["link_column"]])
            out.append(rec)
        return out

    def get(self, id):
        c = readonly(self.s["path"])
        try:
            key = "CAST(%s AS TEXT)" % quote(self.s["id_column"])
            rows = self._select(c, "AND %s = ?" % key, (id,), "LIMIT 1")
            return self._records(rows, self._bulk(c))[0] if rows else None
        finally:
            c.close()

    def search(self, query, limit=20, type=None):
        words = [w for w in re.findall(r"\w+", str(query).lower()) if len(w) > 1][:8]
        cols = list(dict.fromkeys(filter(None, [self.s["title_column"], *self.s["columns"],
                                                self.s["text"] if isinstance(self.s["text"], str) else None])))
        if not words or (type and type != self.s["type"]):
            return []
        hay = " || ' ' || ".join("coalesce(CAST(%s AS TEXT), '')" % quote(k) for k in cols)
        dates = [quote(self.s[x]) if self.s[x] else "NULL" for x in ("date_column", "created_column")]
        newest = ", newest(%s, %s) DESC, %s DESC" % (*dates, dates[0]) if self.s["date_column"] else ""        # the day it shows, then the time
        score = " + ".join(["(instr(lower(%s), ?) > 0)" % hay] * len(words))
        c = readonly(self.s["path"])
        try:
            bulk = self._bulk(c)
            c.create_function("newest", 2, lambda changed, created: self._when(changed, created, bulk))
            rows = self._select(c, "AND (%s) > 0" % score, (*words, *words),
                                "ORDER BY (%s) DESC%s LIMIT %d" % (score, newest, int(limit)))
            return self._records(rows, bulk)
        finally:
            c.close()

    def changes(self, since=None, limit=100):
        """Always the full list, in the order of the id: a plain table cannot say what changed."""
        key, c = quote(self.s["id_column"]), readonly(self.s["path"])
        try:
            rows = self._select(c, "AND %s > ?" % key if since else "", (json.loads(since),) if since else (),
                                "ORDER BY %s LIMIT %d" % (key, int(limit) + 1))
            more, rows = len(rows) > limit, rows[:limit]
            return {"records": self._records(rows, self._bulk(c)), "more": more, "full": True,
                    "next": json.dumps(rows[-1][self.s["id_column"]]) if more else None}
        finally:
            c.close()
