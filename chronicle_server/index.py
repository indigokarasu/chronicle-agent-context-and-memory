"""The search index over the connected sources: index/index.db, one row per record or passage.

Everything in it comes from the sources, so it can be deleted and built again with
`refresh`. Text goes in with its secrets already hidden (engine/connectors.py). Words are
searchable as soon as a record is in; its vector follows when the embedding model answers.
`refresh` brings it up to date in place: unchanged records keep their vectors.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

try:
    import numpy as np
except ImportError:                 # optional: without it, search goes by words only
    np = None

from .settings import PIECES

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS docs(n INTEGER PRIMARY KEY, source TEXT, rid TEXT, passage INTEGER, type TEXT, day TEXT,
  title TEXT, body TEXT, grp TEXT, link TEXT, ref TEXT, hash TEXT, model TEXT, vec BLOB);
CREATE INDEX IF NOT EXISTS docs_rid ON docs(source, rid);
CREATE INDEX IF NOT EXISTS docs_day ON docs(source, day);
CREATE INDEX IF NOT EXISTS docs_todo ON docs(n) WHERE vec IS NULL;
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(title, body, content='docs', content_rowid='n',
  tokenize='porter unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS docs_in AFTER INSERT ON docs BEGIN
  INSERT INTO words(rowid, title, body) VALUES(new.n, new.title, new.body); END;
CREATE TRIGGER IF NOT EXISTS docs_out AFTER DELETE ON docs BEGIN
  INSERT INTO words(words, rowid, title, body) VALUES('delete', old.n, old.title, old.body); END;
CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);
"""
PIECE = 900                         # characters in one passage; settings.py says how many are kept of one record


def recipe(pieces: int = PIECES) -> str:
    """How rows are cut. A record whose rows were cut another way is read again."""
    return "1/%d/%d" % (PIECE, pieces)


def norm(s) -> str:
    """a title without reply marks, case and punctuation, to see that two are the same"""
    return " ".join(re.sub(r"[\W_]+", " ", re.sub(r"^((re|fwd?)\s*:\s*)+", "", str(s or "").lower())).split())


class Index:
    def __init__(self, folder: Path):
        self.folder, self.path = Path(folder), Path(folder) / "index.db"
        self.lock, self.cached = threading.Lock(), None

    # -- reading

    def exists(self) -> bool:
        return self.path.is_file()

    @contextmanager
    def reader(self):
        """A read-only connection that sees one moment of the index from start to end."""
        c = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        try:
            c.execute("PRAGMA query_only=1")
            c.execute("BEGIN")
            yield c
        finally:
            c.close()

    @staticmethod
    def state(c) -> dict:
        return dict(c.execute("SELECT k, v FROM state"))

    @staticmethod
    def stamp(c) -> tuple:
        """The same for as long as the rows are the same."""
        s = dict(c.execute("SELECT k, v FROM state WHERE k IN ('generation', 'made')"))
        return s.get("made"), s.get("generation", "0")           # an index built anew counts from 1 again

    def loaded(self, c, tag=None) -> dict:
        """What ranking needs of every row: its number, source, and vector of the current model."""
        key = (*self.stamp(c), tag)
        with self.lock:
            if self.cached and self.cached["key"] == key:
                return self.cached
            names = [r[0] for r in c.execute("SELECT DISTINCT source FROM docs ORDER BY source")]
            code = {s: i for i, s in enumerate(names)}
            rows = c.execute("SELECT n, source FROM docs ORDER BY n").fetchall()
            out = {"key": key, "code": code, "rows": len(rows), "m": None,
                   "src": {n: code[s] for n, s in rows}}
            if np is not None and tag and rows:
                have = c.execute("SELECT length(vec) l, count(*) k FROM docs WHERE model=? AND vec IS NOT NULL "
                                 "GROUP BY l ORDER BY k DESC LIMIT 1", (tag,)).fetchone()
                if have:
                    width, count = have
                    m, ids = np.zeros((count, width // 4), dtype=np.float32), np.zeros(count, dtype=np.int64)
                    for i, (n, v) in enumerate(c.execute("SELECT n, vec FROM docs WHERE model=? AND length(vec)=? "
                                                         "ORDER BY n", (tag, width))):
                        ids[i], m[i] = n, np.frombuffer(v, dtype=np.float32)
                    out.update(m=m, ids=ids, at={int(n): i for i, n in enumerate(ids)},
                               codes=np.array([out["src"][int(n)] for n in ids], dtype=np.int32))
            self.cached = out
            return out

    # -- writing (refresh only)

    def writer(self) -> sqlite3.Connection:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        c = sqlite3.connect(self.path, timeout=60)
        c.executescript(SCHEMA)
        c.execute("INSERT OR IGNORE INTO state VALUES('made', ?)", (uuid.uuid4().hex,))
        c.commit()
        c.execute("PRAGMA synchronous=NORMAL")
        return c

    @staticmethod
    def touch(c) -> None:
        """Say that the rows changed, so running servers load them again."""
        c.execute("INSERT INTO state VALUES('generation', '1') ON CONFLICT(k) DO UPDATE SET v = CAST(v AS INTEGER) + 1")

    @staticmethod
    def put(c, record: dict, one_per_title: bool, split, fingerprint: str, pieces: int = PIECES) -> None:
        """Replace one record's rows. `split` cuts a long text into passages (engine/passages.py)."""
        source, rid = record["source"], record["id"]
        kept = {(t, b): (m, v) for t, b, m, v in c.execute(
            "SELECT title, body, model, vec FROM docs WHERE source=? AND rid=? AND vec IS NOT NULL", (source, rid))}
        c.execute("DELETE FROM docs WHERE source=? AND rid=?", (source, rid))
        title, text = record.get("title") or "", record.get("text") or ""
        pieces = split(text, PIECE, pieces) or [""]
        own = "g|" + record["group"] if record.get("group") else "r|" + rid
        grp = "%s|%s" % (source, "t|" + norm(title) if one_per_title and norm(title) else own)
        d = str(record.get("when") or record.get("updated") or "")[:10]
        c.executemany(
            "INSERT INTO docs(source,rid,passage,type,day,title,body,grp,link,ref,hash,model,vec) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(source, rid, i if len(pieces) > 1 else None, record["type"], d, title, p, grp, record.get("link"),
              record.get("source_ref"), fingerprint, *kept.get((title, p), (None, None)))      # the same words keep their vector
             for i, p in enumerate(pieces)])


def embed_text(title, body, model=None) -> str:
    """What the embedding model reads of a row. `model` is given when its own words are in use (embeddings.task_prefixes):
    EmbeddingGemma has a place for the title."""
    if str(model or "").startswith("embeddinggemma"):
        return ("title: %s | text: %s" % (str(title or "").strip() or "none", body or ""))[:PIECE + 460]
    return ("%s\n%s" % (title, body) if title else body or "").strip()[:PIECE + 400] or "(empty)"
