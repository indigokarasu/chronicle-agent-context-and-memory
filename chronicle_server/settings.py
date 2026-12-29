"""The server's own folder and its settings file.

Everything a server owns is in one folder (`--home`, else $CHRONICLE_SERVER_HOME, else
~/.chronicle): config.json, clients.json, the store, the search index and the logs. No
other path is assumed. A relative path in config.json is relative to that folder. A key
this module does not know is an error, so a misspelt limit is never silently ignored.
"""
from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path

from engine.connectors import TREATMENT
from engine.mask import KINDS

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
RESERVED = {"default", "system", "memory", "_sources"}
PIECES = 48                          # passages kept of one record, unless its source says otherwise

DEFAULTS = {
    "title": "Shared memory",
    "db": "chronicle.db",
    "listen": {"host": "127.0.0.1", "port": 8790, "allowed_hosts": [], "allowed_origins": []},
    # Handed to the engine as its `memory:` section (docs/configuration.md).
    "engine": {"embeddings": {"model": "auto"}},
    "sources": [],
    "recall": {},
    "refresh_minutes": 60,          # how often a running server reads the sources again; 0 never
    "hidden_key": "hidden.key",     # the key to the list of numbers to hide; it can be in another folder
    # Local companies, so that an account number is shown or hidden rightly: "customer" for a water company or a homeowners'
    # association (its numbers stay readable), "bank" for a bank that Chronicle doesn't know.
    "companies": {"customer": [], "bank": []},
    "readable": [],                 # kinds of numbers that stay readable although they are private: "passport"
    "maintenance": True,            # off when Hermes runs on the same store and does its upkeep
    "log": {"calls": True, "arguments": True, "writes": False},
}

# The ranking's numbers. They were tuned on one person's 54 questions about their own
# records, with nomic-embed-text vectors, so take them as a start: write questions of your
# own and let `score` show whether a change helps. The cosines of another model run higher or
# lower: `scale` and `shift` put them on nomic's scale (cosine * scale + shift), so that the other
# numbers still mean the same. `close_memory` is the line from which a saved memory counts as close
# by meaning alone, when it should not be close_meaning.
RECALL = {
    "words": 0.20, "title": 0.06, "recent": 0.10, "demote": 0.04,
    "close_meaning": 0.74, "close_words": 0.55, "close_floor": 0.55, "close_words_only": 0.75,
    "scale": 1.0, "shift": 0.0, "close_memory": None,
    "per_source": 40, "word_rows": 150, "common": 0.12, "text_chars": 900,
    # saved text that is machine output rather than something a person or an agent stated
    "skip": r"^\s*(\[(?:system|important|continuing)\b|\{\s*\"|<untrusted)",
}

# What a source does when neither config.json nor its connector says anything. A table with a date column goes by date.
USUAL = {"by_date": False, "cards": False, "demote": None, "min_keep": 0.9, "one_per_title": False, "passages": PIECES, "stale_days": 0}
SHARED = {"name", "enabled", *USUAL}
CONNECTOR = SHARED | {"connector", "options", "propose", "actions"}
TABLE = SHARED | {"path", "table", "type", "id_column", "title_column", "columns", "date_column",
                  "created_column", "link_column", "text", "exclude"}


class SettingsError(ValueError):
    pass


def default_home() -> Path:
    return Path(os.environ.get("CHRONICLE_SERVER_HOME") or "~/.chronicle").expanduser()


def _unknown(d, known, where):
    if not isinstance(d, dict):
        raise SettingsError("%s must be an object" % where)
    extra = sorted(set(d) - set(known))
    if extra:
        raise SettingsError("%s: unknown key %s (known: %s)" % (where, ", ".join(extra), ", ".join(sorted(known))))


class Settings:
    def __init__(self, home, data: dict):
        self.home = Path(home).expanduser().resolve()
        _unknown(data, DEFAULTS, "config.json")
        self.data = copy.deepcopy(DEFAULTS)
        for k, v in data.items():
            if k in ("listen", "log", "companies"):
                _unknown(v, DEFAULTS[k], k)
                self.data[k].update(v)
            else:
                self.data[k] = copy.deepcopy(v)
        m = self.data["refresh_minutes"]
        if isinstance(m, bool) or not isinstance(m, (int, float)) or m < 0:
            raise SettingsError("refresh_minutes is a number of minutes, or 0 for never")
        for k, v in self.data["companies"].items():
            if not isinstance(v, list) or not all(isinstance(x, str) and len(re.sub(r"\W", "", x)) >= 3 for x in v):
                raise SettingsError("companies.%s is a list of names of at least 3 letters" % k)
        shown = self.data["readable"]
        if not isinstance(shown, list) or not all(isinstance(x, str) and x in KINDS for x in shown):
            raise SettingsError("readable is a list of kinds of numbers to show (known: %s)" % ", ".join(KINDS))
        _unknown(self.data["recall"], RECALL, "recall")
        self.recall = {**RECALL, **self.data["recall"]}
        for k, v in self.recall.items():
            if k != "skip" and (isinstance(v, bool) or not isinstance(v, (int, float))) and not (k == "close_memory" and v is None):
                raise SettingsError("recall.%s is a number" % k)
        if self.recall["scale"] <= 0:
            raise SettingsError("recall.scale is more than 0")
        try:
            re.compile(self.recall["skip"])
        except re.error as e:
            raise SettingsError("recall.skip is not a valid pattern: %s" % e)
        if not isinstance(self.data["engine"], dict):
            raise SettingsError("engine must be an object")
        for k, use in (("principals", "clients.json"), ("federation", "sources"), ("mentions", "sources"), ("db_path", "db")):
            if k in self.data["engine"]:
                raise SettingsError("engine.%s is set by the server; use %s instead" % (k, use))
        every = [self._source(s, i) for i, s in enumerate(self.data["sources"])]
        self.sources = [s for s in every if s["enabled"]]
        self.off = [s["name"] for s in every if not s["enabled"]]       # `source off`: known by name, and not read
        names = [s["name"] for s in every]
        if len(set(names)) != len(names):
            raise SettingsError("two sources have the same name")

    @classmethod
    def load(cls, home) -> "Settings":
        home = Path(home).expanduser()
        f = home / "config.json"
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise SettingsError("%s does not exist; run `init` first" % f)
        except ValueError as e:
            raise SettingsError("%s is not valid JSON: %s" % (f, e))
        return cls(home, data)

    def path(self, p) -> Path:
        p = Path(str(p)).expanduser()
        return p if p.is_absolute() else self.home / p

    @property
    def db(self) -> Path:
        return self.path(self.data["db"])

    @property
    def hidden_key(self) -> Path:
        return self.path(self.data["hidden_key"])

    @property
    def index_dir(self) -> Path:
        return self.home / "index"

    def _source(self, s, i) -> dict:
        """One connected source: a connector file, or a table of a SQLite database."""
        where = "sources[%d]" % i
        if not isinstance(s, dict):
            raise SettingsError("%s must be an object" % where)
        if not NAME.match(str(s.get("name") or "")) or s["name"] in RESERVED:
            raise SettingsError("%s: %r cannot be used as a name" % (where, s.get("name")))
        for k in ("by_date", "passages", "stale_days"):
            if k in s and not TREATMENT[k][0](s[k]):
                raise SettingsError("%s: %s is %s" % (where, k, TREATMENT[k][1]))
        if not isinstance(s.get("enabled", True), bool):
            raise SettingsError("%s: enabled is true or false" % where)
        is_connector = "connector" in s
        _unknown(s, CONNECTOR if is_connector else TABLE, where)
        for k in ("connector",) if is_connector else ("path", "table", "id_column", "columns"):
            if not s.get(k):
                raise SettingsError("%s needs %s" % (where, k))
        out = {**USUAL, "enabled": True, **s}
        if is_connector:
            out = {"options": {}, "propose": False, "actions": [], **out}
            out["connector"] = str(self.path(s["connector"]))
            if not isinstance(out["options"], dict) or not isinstance(out["actions"], list):
                raise SettingsError("%s: options is an object and actions a list" % where)
        else:
            out = {"type": s["name"], "title_column": None, "date_column": None, "created_column": None,
                   "link_column": None, "text": None, "exclude": [], **out}
            if not isinstance(s["columns"], list) or not all(isinstance(c, str) and c for c in s["columns"]):
                raise SettingsError("%s: columns must be a list of column names" % where)
            out["path"] = str(self.path(s["path"]))
            out["by_date"] = s.get("by_date", bool(out["date_column"]))
            if out["by_date"] and not out["date_column"]:
                raise SettingsError("%s: by_date needs a date_column" % where)
            t = out["text"]
            if t and not isinstance(t, str):
                keys = ("path", "table", "key_column", "join_column", "text_column")
                _unknown(t, keys, where + ".text")
                missing = [k for k in keys if not t.get(k)]
                if missing:
                    raise SettingsError("%s.text needs %s" % (where, ", ".join(missing)))
                out["text"] = {**t, "path": str(self.path(t["path"]))}
            for x in out["exclude"]:
                _unknown(x, ("column", "contains"), where + ".exclude")
                if not x.get("column") or not x.get("contains"):
                    raise SettingsError("%s.exclude entries need column and contains" % where)
        if out["demote"]:
            try:
                re.compile(out["demote"])
            except re.error as e:
                raise SettingsError("%s.demote is not a valid pattern: %s" % (where, e))
        return out

    def suggested(self, name, suggest) -> None:
        """What a source's connector suggests, where config.json says nothing. The file always wins."""
        said = next(s for s in self.data["sources"] if s["name"] == name)
        next(s for s in self.sources if s["name"] == name).update({k: v for k, v in suggest.items() if k in USUAL and k not in said})

    def engine_config(self) -> dict:
        """The engine's config. The jobs that belong to a Hermes install are off unless the file turns them on."""
        mem = copy.deepcopy(self.data["engine"])
        mem.setdefault("git", {}).setdefault("enabled", False)
        mem.setdefault("reaper", {}).setdefault("enabled", False)
        mem.setdefault("sources", {}).setdefault("ocas_journals", {}).setdefault("enabled", False)
        mem.setdefault("extraction", {}).setdefault("promote_on_read", False)
        mem.setdefault("cache_map", {}).setdefault("enabled", False)
        mem["db_path"] = str(self.db)
        return mem


def write_private(path: Path, text: str) -> None:
    """Replace a file in one step, readable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name("%s.%d.new" % (path.name, os.getpid()))        # another process may be writing it too
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
