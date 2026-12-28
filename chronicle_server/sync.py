"""Bring the search index in line with the connected sources (`refresh`).

A source that fails, or that suddenly lists far fewer records than before, is left as it
was and reported; the others still go through.
"""
from __future__ import annotations

import logging
import sqlite3
import time

from engine.connectors import ConnectorError, now
from engine.embeddings import EmbeddingsUnavailable, embedder_model_tag, pack
from engine.mask import version as mask_version
from engine.passages import split_passages

from .index import Index, embed_text, np, recipe
from .settings import PIECES

log = logging.getLogger("chronicle.server")
PAGE = 500


PROBE = "The quick brown fox jumps over the lazy dog, twice on Sundays."


class Shrank(Exception):
    pass


def check_model(c, embedder, tag) -> bool:
    """False when the model behind this name is not the one that made the stored vectors.

    A server can load another model under the old name, and vectors of two models do not
    compare. One fixed sentence tells: its vector is kept, and when a new one points
    elsewhere every vector of that name is dropped, to be made again."""
    x = np.asarray(embedder.embed_batch([PROBE], chunk=1)[0], dtype=np.float32)
    x = x / (float(np.linalg.norm(x)) or 1.0)
    old = c.execute("SELECT v FROM state WHERE k=?", ("probe:" + tag,)).fetchone()
    was = np.frombuffer(bytes.fromhex(old[0]), dtype=np.float32) if old else None
    same = was is None or (len(was) == len(x) and float(was @ x) >= 0.98)
    if not same:
        c.execute("UPDATE docs SET vec=NULL, model=NULL WHERE model=?", (tag,))
        Index.touch(c)                      # a running server still holds the old vectors
    if was is None or not same:
        c.execute("INSERT OR REPLACE INTO state VALUES(?,?)", ("probe:" + tag, pack(x.tolist()).hex()))
    c.commit()
    return same


def freshness(c, hosted, spec):
    """Keep the date of the newest thing a source holds. A sentence when that is too long ago:
    a feed that stopped still lists its old records without an error."""
    as_of = hosted.health().get("as_of")
    if as_of:
        c.execute("INSERT OR REPLACE INTO state VALUES(?,?)", ("as_of:" + hosted.name, as_of))
        c.commit()
        if spec["stale_days"] and as_of[:10] < time.strftime("%Y-%m-%d", time.gmtime(time.time() - spec["stale_days"] * 86400)):
            return "%s has nothing newer than %s" % (hosted.name, as_of[:10])
    return None


def meaning_tag(embedder):
    """The model whose vectors compare meaning, or None: the hashing fallback compares spelling."""
    e = getattr(embedder, "live", None) or embedder
    if np is None or type(e).__name__ in ("HashingEmbedder", "DegradedEmbedder"):
        return None
    return embedder_model_tag(e) or None


def one_source(c, index, hosted, spec, accept_shrink=False) -> dict:
    """Changed records in, vanished ones out. Commits once, at the end."""
    name, t = hosted.name, time.time()
    # a row's hash is how its record was cut and grouped, then the record's own fingerprint
    cut = "%s/%d:" % (recipe(spec.get("passages", PIECES)), spec["one_per_title"])
    have = dict(c.execute("SELECT DISTINCT rid, hash FROM docs WHERE source=?", (name,)))
    known = {rid: h[len(cut):] for rid, h in have.items() if h.startswith(cut)}
    key, made, by = "cursor:" + name, "made_by:" + name, cut + mask_version()
    state = dict(c.execute("SELECT k, v FROM state WHERE k IN (?,?)", (key, made)))
    # a source that lists only what changed starts over when its rows were cut or masked by other rules
    since = state.get(key) if have and state.get(made) == by else None
    start, n, seen, full, partial = since, {"new": 0, "changed": 0, "gone": 0}, set(), False, False
    try:
        while True:
            r = hosted.changes(since, PAGE, known)
            full, partial = full or r["full"], partial or r["partial"]
            seen.update(r["same"])
            for rec in r["records"]:
                seen.add(rec["id"])
                index.put(c, rec, spec["one_per_title"], split_passages, cut + r["fingerprints"][rec["id"]],
                          spec.get("passages", PIECES))
                n["changed" if rec["id"] in have else "new"] += 1
            gone = set(r["deleted"]) & set(have)
            if not r["more"]:
                break
            for rid in gone:
                c.execute("DELETE FROM docs WHERE source=? AND rid=?", (name, rid))
            n["gone"] += len(gone)
            since = r["next"]
        if full and not partial:
            gone |= set(have) - seen
            if len(have) >= 20 and len(seen) < spec["min_keep"] * len(have) and not accept_shrink:
                raise Shrank("it lists %d records and had %d; nothing was changed (--accept-shrink if that is right)"
                             % (len(seen), len(have)))
        for rid in gone:
            c.execute("DELETE FROM docs WHERE source=? AND rid=?", (name, rid))
        n["gone"] += len(gone)
        for k, v in ((key, start if partial else None if full else r["next"]), (made, state.get(made) if partial else by),
                     ("refreshed:" + name, now())):
            if v:
                c.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (k, v))
            else:
                c.execute("DELETE FROM state WHERE k=?", (k,))
        if any(n.values()):
            index.touch(c)
        c.commit()
    except BaseException:
        c.rollback()
        raise
    n["records"] = c.execute("SELECT count(DISTINCT rid) FROM docs WHERE source=?", (name,)).fetchone()[0]
    n["seconds"] = round(time.time() - t, 1)
    if partial:
        n["note"] = "read in part: records it did not list were kept"
    return n


def vectors(c, index, embedder, budget=None, model_changed=None) -> dict:
    """Give every row without a vector of the current model one, newest work saved as it goes."""
    tag, t, done = meaning_tag(embedder), time.time(), 0
    if not tag:
        return {"embedded": 0, "waiting": c.execute("SELECT count(*) FROM docs").fetchone()[0],
                "why": "no embedding model: search goes by words"}
    todo = "vec IS NULL OR model IS NOT ?"
    why = None
    try:
        if not check_model(c, embedder, tag):
            log.warning("the embedding model %s changed: every record gets a new vector", tag)
            if model_changed:
                model_changed(tag)
    except (EmbeddingsUnavailable, OSError, ValueError, IndexError):
        budget = 1e-9                                  # it does not answer: the count below still says what waits
        why = "the embedding model does not answer"
    while not (budget and time.time() - t > budget):
        rows = c.execute("SELECT n, title, body FROM docs WHERE %s LIMIT 64" % todo, (tag,)).fetchall()
        if not rows:
            break
        try:
            got = embedder.embed_batch([embed_text(x[1], x[2]) for x in rows], chunk=16)
        except (EmbeddingsUnavailable, OSError, ValueError) as e:
            why = "the embedding model stopped answering (%s)" % type(e).__name__
            break
        if len(got) != len(rows) or not all(got):
            why = "the embedding model returned too few vectors"
            break
        for (rid, _t, _b), v in zip(rows, got):
            x = np.asarray(v, dtype=np.float32)
            x = x / (float(np.linalg.norm(x)) or 1.0)
            c.execute("UPDATE docs SET vec=?, model=? WHERE n=?", (pack(x.tolist()), tag, rid))
        done += len(rows)
        c.commit()
    if done:
        index.touch(c)
        c.commit()
    left = c.execute("SELECT count(*) FROM docs WHERE %s" % todo, (tag,)).fetchone()[0]
    return {"embedded": done, "waiting": left, **({"why": why} if why else {})}


def refresh(settings, index, hub, embedder, *, only=None, accept_shrink=False, model_changed=None) -> dict:
    """Every source, then the vectors, then newly proposed facts. One refresh at a time."""
    index.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    guard = sqlite3.connect(index.folder / "refresh.lock", timeout=0.1, isolation_level=None)
    try:
        guard.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError:
        guard.close()
        return {"problems": ["another refresh is running"]}
    c, rep = index.writer(), {"sources": {}, "problems": []}
    try:
        for spec in settings.sources:
            name = spec["name"]
            if only and name != only:
                continue
            hosted = hub.items.get(name)
            try:
                if hosted is None:
                    raise ConnectorError("it could not be loaded")
                if "changes" in hosted.info["supports"]:
                    rep["sources"][name] = one_source(c, index, hosted, spec, accept_shrink)
                else:
                    rep["sources"][name] = {"records": 0, "note": "searched directly: it cannot list its records"}
                old = freshness(c, hosted, spec)
                if old:
                    rep["problems"].append(old)
                if hosted.may_propose:
                    rep["sources"][name]["proposed"] = hub.collect(lambda _n: True, name)["queued"]
            except (ConnectorError, Shrank, sqlite3.Error) as e:
                rep["problems"].append("%s was left as it was: %s" % (name, e))
        if not only:
            known = {s["name"] for s in settings.sources}
            for (name,) in c.execute("SELECT DISTINCT source FROM docs").fetchall():
                if name not in known:               # taken out of the settings: out of the index too
                    c.execute("DELETE FROM docs WHERE source=?", (name,))
                    c.executemany("DELETE FROM state WHERE k=?", [(k + name,) for k in ("cursor:", "made_by:", "refreshed:", "as_of:")])
                    index.touch(c)
                    rep["sources"][name] = {"removed": True}
            c.commit()
        rep["vectors"] = vectors(c, index, embedder, model_changed=model_changed)
        c.execute("INSERT OR REPLACE INTO state VALUES('refreshed', ?)", (now(),))
        c.commit()
    finally:
        c.close()
        guard.close()
    return rep
