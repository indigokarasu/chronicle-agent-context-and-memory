"""Who may connect, and what each of them may read and change.

clients.json holds one entry per agent. The file is the only place access is declared:

  id            the client's name; what it saves is owned by this name
  token_sha256  hash of its bearer token (the token itself is shown once and stored nowhere)
  access        "read" or "write"; a read client's database connection cannot write either
  reads         whose saved memories it may read: owner names, or ["*"] for every owner
  sources       which connected sources it may read: source names, or ["*"]
  can_change    "own" (only what it saved) or "any" (any memory it may read)
  hide          optional: records it may not see in a source it may read, as {source: [words]}.
                A record is left out when its type, title or text holds one of the words. The
                source "memory" is the saved memories, and "*" is everything
  tools         optional: only these tools, out of those its access allows
  enabled       false turns the client off

What is not listed is not readable. A change to the file counts from the next request.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from .settings import NAME, RESERVED, SettingsError, _unknown, write_private

LONG = 12
FIELDS = {"id", "token_sha256", "access", "reads", "sources", "can_change", "hide", "tools", "enabled"}


def digest(token: str) -> str:
    return hashlib.sha256(token.strip().encode("utf-8", "replace")).hexdigest()


def plain(s) -> str:
    return " ".join(str(s or "").lower().split())


def hidden(client, source):
    """What tells whether this client may not see a record of `source`, from its texts. None without such a rule."""
    rules = client.get("hide") or {}
    words = sorted({plain(w) for k in (source, "*") for w in rules.get(k, ())})
    if not words:
        return None
    # A list can hold hundreds of long words, such as the ids of single records. One without a space can only stand inside
    # a word of the text that is at least as long, and few are: looking at those alone finds the same records, much faster.
    long = [w for w in words if len(w) >= LONG and " " not in w]
    rest = [w for w in words if len(w) < LONG or " " in w]

    def rule(*texts):
        for t in texts:
            parts = str(t or "").lower().split()
            if rest:
                t = " ".join(parts)
                if any(w in t for w in rest):
                    return True
            if long:
                t = " ".join(p for p in parts if len(p) >= LONG)
                if t and any(w in t for w in long):
                    return True
        return False
    rule.words = tuple(words)               # two rules with the same words leave out the same records
    return rule


def _check(c) -> dict:
    _unknown(c, FIELDS, "clients.json entry")
    if not NAME.match(str(c.get("id") or "")) or c["id"] in RESERVED:
        raise SettingsError("%r cannot be used as a client name" % c.get("id"))
    out = {"access": "read", "reads": [], "sources": [], "can_change": "own", "hide": None, "tools": None, "enabled": True,
           "token_sha256": None, **c}
    if out["access"] not in ("read", "write") or out["can_change"] not in ("own", "any"):
        raise SettingsError("client %s: access is read or write, can_change is own or any" % c["id"])
    for k in ("reads", "sources"):
        if not isinstance(out[k], list) or not all(isinstance(x, str) for x in out[k]):
            raise SettingsError("client %s: %s must be a list of names" % (c["id"], k))
    if out["hide"] is not None and not (isinstance(out["hide"], dict) and all(
            isinstance(ws, list) and ws and all(isinstance(w, str) and plain(w) for w in ws) for ws in out["hide"].values())):
        raise SettingsError('client %s: hide must look like {"source": ["word", "word"]}' % c["id"])
    if out["tools"] is not None and not isinstance(out["tools"], list):
        raise SettingsError("client %s: tools must be a list" % c["id"])
    if not isinstance(out["enabled"], bool):
        raise SettingsError("client %s: enabled is true or false" % c["id"])
    return out


def read(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        entries = raw["clients"]
    except FileNotFoundError:
        return {}
    except (ValueError, KeyError, TypeError) as e:
        raise SettingsError("%s is not a valid client list: %s" % (path, e))
    out = {}
    for c in entries:
        c = _check(c)
        if c["id"] in out:
            raise SettingsError("client %s is listed twice" % c["id"])
        out[c["id"]] = c
    return out


def save(path: Path, clients: dict) -> None:
    for c in clients.values():
        _check(c)
    keep = [{k: v for k, v in c.items() if v is not None} for c in clients.values()]
    write_private(path, json.dumps({"clients": keep}, indent=1) + "\n")


@contextmanager
def changing(home: Path):
    """One process at a time may read, change and save the files that say who may connect.

    The lock belongs to the operating system, through SQLite: it ends with the process that holds
    it, however that process ends, so nobody has to guess whether an old one still counts."""
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    f = home / "clients.lock"
    os.close(os.open(f, os.O_CREAT | os.O_RDWR, 0o600))
    c = sqlite3.connect(str(f), timeout=20, isolation_level=None)
    try:
        try:
            c.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as e:
            raise SettingsError("%s: another program is changing the clients (%s)" % (home, e))
        yield
    finally:
        c.close()


def new_token() -> str:
    return secrets.token_urlsafe(32)


class Clients:
    """The live list. A file that cannot be read or is not valid lets nobody in."""

    def __init__(self, path: Path):
        self.path, self.lock = Path(path), threading.Lock()
        self.by_id, self.stamp, self.problem = {}, None, None
        self.version = 0            # goes up with every change, whoever noticed it first
        self.refresh()

    def _stamp(self):
        try:
            s = self.path.stat()
            return (s.st_mtime_ns, s.st_size, s.st_ino)
        except OSError:
            return None

    def refresh(self) -> bool:
        """Re-read the file if it changed. True when the list may be different now."""
        with self.lock:
            stamp = self._stamp()
            if stamp == self.stamp and stamp is not None:
                return False
            was = self.by_id
            try:
                self.by_id, self.problem = read(self.path), None
            except (SettingsError, OSError) as e:
                self.by_id, self.problem = {}, str(e)
            self.stamp = stamp
            self.version += self.by_id != was
            return self.by_id != was

    def by_token(self, header):
        """The enabled client whose token this Authorization header carries, or None."""
        if not header or not header.lower().startswith("bearer "):
            return None
        got, found = digest(header[7:]), None
        for c in self.by_id.values():              # every client is compared, in constant time
            if c["token_sha256"] and hmac.compare_digest(c["token_sha256"], got):
                found = c
        return found if found and found["enabled"] else None

    def by_name(self, cid):
        c = self.by_id.get(cid)
        return c if c and c["enabled"] else None
