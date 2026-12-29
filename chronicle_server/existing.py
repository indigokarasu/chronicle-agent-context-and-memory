"""Open a memory that is already there, instead of starting with an empty one (`chronicle_server use`).

Someone who used Chronicle before, in Hermes or with an older server, has a chronicle.db with
their memories and, often, a vector for each. Three things could go wrong when a new install
opens such a file, and this module is about them:

  the file   a newer engine changes its layout the first time it opens it, so it is copied first
  vectors    vectors of two models cannot be compared. The settings name the model that made the
             ones in the file, so that upkeep does not replace them with another model's
  access     what a memory says is readable only for the agents that clients.json lets read it

Nothing here writes to the old file. The engine does, later, when the server opens it.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path

from engine import embeddings as emb
from engine.store import SCHEMA_VERSION

from . import clients as cl
from .settings import DEFAULTS, NAME, RESERVED, Settings, SettingsError, write_private

NEEDS = {"events", "facts", "notes", "meta"}
SAVED = ("facts", "notes", "episodes")


def count(n: int, one="memory", many="memories") -> str:
    return "%d %s" % (n, one if n == 1 else many)


def places() -> list:
    """Where Chronicle keeps its file: the server's folder, and each Hermes profile."""
    hermes = Path(os.environ.get("HERMES_HOME") or "~/.hermes").expanduser()
    store = "commons/db/chronicle/chronicle.db"
    found = [Path(os.environ.get("CHRONICLE_SERVER_HOME") or "~/.chronicle").expanduser() / "chronicle.db", hermes / store]
    found += sorted(hermes.glob("profiles/*/" + store)) if hermes.is_dir() else []
    out = []
    for f in found:
        if f.is_file() and f.resolve() not in out:
            out.append(f.resolve())
    return out


def find(path) -> Path:
    p = Path(str(path)).expanduser()
    if p.is_dir():
        p = p / "chronicle.db"
    if not p.is_file():
        raise SettingsError("%s does not exist" % p)
    return p.resolve()


def in_hermes(db: Path) -> bool:
    """is this the file a Hermes profile works with?"""
    return db.parts[-4:] == ("commons", "db", "chronicle", "chronicle.db")


def _open(db: Path):
    c = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=20)
    c.execute("PRAGMA query_only=1")
    return c


def look(db: Path) -> dict:
    """What is in the file, read without changing it."""
    c = _open(db)
    try:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not NEEDS <= tables:
            raise SettingsError("%s is not a Chronicle memory" % db)
        row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        try:
            schema = int(row[0])
        except (TypeError, ValueError):
            raise SettingsError("%s does not say which version of Chronicle made it" % db)
        owners = {}
        for t in SAVED:
            if t in tables:
                for owner, n in c.execute("SELECT owner, count(*) FROM %s WHERE status='active' GROUP BY owner" % t):
                    owners[owner or "default"] = owners.get(owner or "default", 0) + n
        vectors = {}
        for t in emb.VECTOR_TABLES:
            if t in tables and "model" in {r[1] for r in c.execute("PRAGMA table_info(%s)" % t)}:
                for tag, size, n in c.execute("SELECT model, length(embedding), count(*) FROM %s "
                                              "WHERE embedding IS NOT NULL GROUP BY 1, 2" % t):
                    if emb.is_usable_model_tag(tag) and size:
                        model, marked = emb.split_model_tag(tag)
                        vectors[(model, marked, size // 4)] = vectors.get((model, marked, size // 4), 0) + n
        newest = c.execute("SELECT max(recorded_at) FROM events").fetchone()[0]
    except sqlite3.DatabaseError as e:
        raise SettingsError("%s cannot be read as a Chronicle memory: %s" % (db, e))
    finally:
        c.close()
    return {"db": db, "schema": schema, "owners": owners, "memories": sum(owners.values()), "vectors": vectors, "newest": newest}


def copy(db: Path, to: Path) -> None:
    """A complete copy, also while another program is writing to the file; kept only when it is sound."""
    to.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    size = sum(f.stat().st_size for f in (db, db.with_name(db.name + "-wal")) if f.exists())
    free = shutil.disk_usage(to.parent).free
    if free < size * 1.1 + 50_000_000:
        raise SettingsError("the copy needs %d MB and the disk has %d MB free" % (size // 10**6 + 50, free // 10**6))
    os.close(os.open(str(to), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    ok = False
    src, dst = _open(db), sqlite3.connect(str(to))
    try:
        src.backup(dst)
        ok = dst.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        dst.execute("PRAGMA journal_mode=DELETE")           # one file, with nothing beside it
    except sqlite3.DatabaseError as e:
        raise SettingsError("%s could not be copied: %s" % (db, e))
    finally:
        src.close()
        dst.close()
        if not ok:
            to.unlink(missing_ok=True)
    if not ok:
        raise SettingsError("%s is damaged, so nothing was changed" % db)


def unused(home: Path) -> str:
    """the time, for file names, with a number behind it when that second is taken"""
    now, n = time.strftime("%Y%m%d-%H%M%S"), 1
    stamp = now
    while (home / ("chronicle-%s.db" % stamp)).exists() or any((home / "backups").glob("*-%s.*" % stamp)):
        n += 1
        stamp = "%s-%d" % (now, n)
    return stamp


def embeddings_for(vectors: dict, base_url=None, probe=None) -> tuple:
    """(settings, what to tell the person) that keep the vectors in the file in use."""
    if not vectors:
        return None, "It has no embeddings. Your settings for search by meaning stay as they are."
    (model, marked, size), n = max(vectors.items(), key=lambda kv: kv[1])
    others = sum(vectors.values()) - n
    note = " %s made by another model, and will be made again with this one over time." % count(others, "more was", "more were") if others else ""
    if model in emb._HASHING_NAMES:
        return {"model": "hashing", "dimensions": size}, "Its embeddings (%d) are Chronicle's own, made from the words. They stay.%s" % (n, note)
    own = next((w for w in emb.TASK_WORDS if w != "nomic" and w in model), True)        # a model with words of its own
    out = {"model": model, "dimensions": size, "task_prefixes": marked and own}
    probe, other = probe or emb.default_probe(), False
    for url in emb._permitted_urls(base_url):
        try:
            served = probe.list_models(url, "")
        except Exception:                                    # nothing listens there
            continue
        other = other or bool(served) and url.rstrip("/") == str(base_url or "").rstrip("/")
        for name in served:
            if emb.canonical_model_id(name) != model:
                continue
            try:
                e = probe.make(url, name, size, task_prefixes=out["task_prefixes"])
                fits = probe.healthcheck(e) and e.dimensions == size
            except Exception:
                continue
            if fits:
                return {**out, "model": name, "base_url": url}, "Its embeddings (%d) stay in use, with %s at %s.%s" % (n, name, url, note)
    if base_url and not other:                              # switched off now, perhaps; a different model there is no use
        out["base_url"] = base_url
    return out, ("Its embeddings (%d) stay in the file. They were made with %s, which does not answer on this computer now, so "
                 "search goes by words until it does. Nothing replaces them in the meantime.%s" % (n, model, note))


def use(home: Path, db: Path, client: str, own_copy=False, probe=None) -> list:
    """Point the server's folder at `db`. Returns the lines that say what was done."""
    if not NAME.match(client) or client in RESERVED:
        raise SettingsError("%r cannot be used as a client name" % client)
    seen = look(db)
    if seen["schema"] > SCHEMA_VERSION:
        raise SettingsError("%s was made by a newer version of Chronicle. Update this one first" % db)
    shared = in_hermes(db) and not own_copy
    if shared and seen["schema"] < SCHEMA_VERSION:
        raise SettingsError("Hermes uses this memory with an older version of Chronicle, which may not be able to read it any "
                            "more once this version has opened it. Update Chronicle in Hermes first, or add --copy to work "
                            "with a copy of your own")
    f = home / "config.json"
    with cl.changing(home):
        data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {
            **{k: DEFAULTS[k] for k in ("title", "listen", "sources", "refresh_minutes")},
            "engine": {"embeddings": {"model": "hashing"}}, "log": {"arguments": False}}
        now = Settings(home, data)                          # an unreadable settings file stops here
        known = cl.read(home / "clients.json")
        c = known.setdefault(client, {"id": client, "access": "write", "sources": [], "enabled": True})
        if c.get("enabled") is False:
            raise SettingsError("%s is switched off in clients.json" % client)
        c["reads"] = ["*"]
        can = "%s can now find all of them." % client
        if c.get("access") == "write":
            c["can_change"], can = "any", "%s can now find, correct and forget all of them." % client
        can += " Restart it, or start a new session."
        if now.db.exists() and now.db.resolve() == db and not own_copy:
            cl.save(home / "clients.json", known)
            return ["This folder works with %s already. It holds %s." % (db, count(seen["memories"])), can]
        stamp = unused(home)
        target = home / ("chronicle-%s.db" % stamp) if own_copy else db
        saved = target if own_copy else home / "backups" / ("chronicle-%s.db" % stamp)
        lines = ["Opened %s. It holds %s." % (db, count(seen["memories"])),
                 "This folder works with a copy of its own, %s. The original stays as it is." % target if own_copy else
                 "A copy from before this change is in %s." % saved]
        held = look(now.db)["memories"] if now.db.exists() and now.db.resolve() != db else 0
        if held:
            lines.append("What this folder held until now, %s, is still in %s. The two are not merged." % (count(held), now.db))
        engine = data.setdefault("engine", {})
        old = engine.get("embeddings") or {}
        new, said = embeddings_for(seen["vectors"], old.get("base_url"), probe)
        lines.append(said)
        if new:
            keep = {k: v for k, v in old.items() if k not in ("model", "dimensions", "base_url", "task_prefixes")}
            engine["embeddings"] = {**keep, **new}
        data["db"] = str(target)
        if shared:
            data["maintenance"] = False
            lines.append("Hermes goes on using the same file and looking after it.")
        elif now.data["maintenance"] is False and in_hermes(now.db):
            data["maintenance"] = True                      # it was off because Hermes did it
        Settings(home, data)                                # the new settings must be valid before anything is written
        copy(db, saved)
        if f.exists():
            write_private(home / "backups" / ("config-%s.json" % stamp), f.read_text(encoding="utf-8"))
        cl.save(home / "clients.json", known)
        write_private(f, json.dumps(data, indent=1) + "\n")
    return [*lines, can]
