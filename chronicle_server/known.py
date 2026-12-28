"""Numbers of your own that are always hidden, also where nothing in the text says what they are.

`hide add` puts one on the list. The number itself is not kept: hidden.json holds its length and a
keyed hash, and hidden.key holds the key (`hidden_key` in config.json can put it in another folder). Whoever has the list without the key learns nothing from it.
Whoever has both can try every number of that length, and for nine digits that takes minutes, so the
two files stay on this computer and hidden.key stays out of every backup that is not encrypted.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

from engine import mask

from .settings import SettingsError, write_private

KINDS = ("bank account or routing number", "card number", "government ID number", "private number")
_loaded = {}                        # home -> (what the two files looked like, key, numbers)
_lock = threading.Lock()            # an older list read by one request must not replace a newer one


def files(home, key=None):
    return Path(home) / "hidden.json", Path(key or Path(home) / "hidden.key")


def _look(f):
    try:
        st = f.stat()
        return st.st_mtime_ns, st.st_size, st.st_ino
    except FileNotFoundError:
        return None


def read(home, key=None):
    """(key, {fingerprint: kind}); (None, {}) without a list. A list that cannot be used is an error, never an empty one."""
    lst, key = files(home, key)
    if not lst.exists():
        return None, {}
    try:
        numbers = json.loads(lst.read_text(encoding="utf-8"))["numbers"]
        if not isinstance(numbers, dict) or not all(re.fullmatch(r"\d{1,2}:[0-9a-f]{64}", k) and v in KINDS for k, v in numbers.items()):
            raise ValueError("an entry is not valid")
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise SettingsError("%s, the list of numbers to hide, cannot be read (%s)" % (lst, type(e).__name__))
    if not numbers:
        return None, {}
    try:
        k = key.read_bytes()
    except OSError:
        k = b""
    if len(k) < 32:
        raise SettingsError("%s is missing or damaged, and without it the numbers in %s cannot be recognized. Put it back, or "
                            "delete %s and add the numbers again" % (key, lst.name, lst.name))
    return k, numbers


def use(home, key=None) -> None:
    """Hide what this folder lists. Reads the files again only after one of them changed."""
    home = str(Path(home).resolve())
    with _lock:
        now = str(key), *map(_look, files(home, key))
        if _loaded.get(home, (None,))[0] != now:
            _loaded[home] = (now, *read(home, key))
        mask.use_known(*_loaded[home][1:])


def check(number) -> str:
    n = mask.bare_number(number)
    if not re.fullmatch(r"[A-Z]{0,4}\d+[0-9A-Z]*", n) or sum(c.isdigit() for c in n) < mask.SHORTEST - 1 or not mask.SHORTEST <= len(n) <= 34:
        raise SettingsError("a number to hide has %d to 34 characters, nearly all of them digits: a shorter one would be hidden in "
                            "too many places by chance" % mask.SHORTEST)
    return n


def change(home, add=(), remove=(), kind=KINDS[-1], key=None) -> int:
    """Add or remove numbers; how many numbers changed. Call it inside clients.changing()."""
    if kind not in KINDS:
        raise SettingsError("kind is one of: %s" % ", ".join(KINDS))
    lst, keyfile = files(home, key)
    add, remove = [check(n) for n in add], [check(n) for n in remove]
    key, numbers = read(home, keyfile)
    if key is None:
        if not add:
            return 0
        key = keyfile.read_bytes() if keyfile.exists() else b""
        if len(key) < 32:
            key = os.urandom(32)
            keyfile.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(str(keyfile), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(key)
    new = {**numbers, **{mask.fingerprint(n, key): kind for n in add}}
    for n in remove:
        new.pop(mask.fingerprint(n, key), None)
    write_private(lst, json.dumps({"numbers": new}, indent=1) + "\n")
    return len({n for n, _kind in set(new.items()) ^ set(numbers.items())})
