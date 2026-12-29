"""Connect a store through its connector file, look at it first, or turn it off (`chronicle_server source`).

`look` writes nothing and opens no memory. `add` loads the connector once before it changes a
file, so a source that cannot work is not added. `switch` leaves the settings, and the rules in
clients.json that hide a part of the source, where they are.
"""
from __future__ import annotations

import heapq
import json
from collections import Counter
from pathlib import Path

from engine.connectors import ConnectorError, Hosted, load
from engine.mask import use_companies, use_readable

from . import clients as cl
from . import known
from .settings import Settings, SettingsError, write_private

WORDS = (("cut", "cut"), ("without_text", "without text"), ("unnamed", "unnamed"), ("left_out", "left out"))


def in_words(health: dict) -> str:
    """a source's health on one line: "132 records, from 2015-05-20, 210 cut, 146 without text\""""
    if not health["ok"]:
        return "NOT READABLE"
    c = health.get("coverage") or {}
    return ", ".join(["%s records" % health.get("records", "?"), *(["from " + c["from"]] if "from" in c else []),
                      *("%d %s" % (c[k], say) for k, say in WORDS if k in c)])


def treatment(suggest: dict) -> str:
    return ", ".join("%s %s" % (k, json.dumps(v)) for k, v in sorted(suggest.items())) or "nothing"


def _options(text) -> dict:
    try:
        o = json.loads(text or "{}")
    except ValueError as e:
        raise SettingsError("--options is not valid JSON: %s" % e)
    if not isinstance(o, dict):
        raise SettingsError('--options is a JSON object, such as {"db": "/path/to/letters.db"}')
    return o


def _open(name, path, options) -> Hosted:
    try:
        return Hosted(name, load(path, options))
    except ConnectorError as e:
        raise SettingsError(str(e))
    except Exception as e:                                  # its own words: "unknown option: skip_box"
        raise SettingsError("%s could not be loaded: %s: %s" % (Path(path).name, type(e).__name__, e))


def _config(home: Path) -> dict:
    Settings.load(home)                                     # says what is wrong, or that `init` comes first
    return json.loads((home / "config.json").read_text(encoding="utf-8"))


def add(home: Path, name: str, connector: str, options: str, who: list) -> list:
    """Add a connector to config.json, and to the clients that may read it. Returns the lines to print."""
    file = Path(connector).expanduser().resolve()
    entry = {"name": name, "connector": str(file), **({"options": _options(options)} if options else {})}
    data = _config(home)
    Settings(home, {**data, "sources": [entry]})            # a wrong name stops here, before the file is run
    h = _open(name, file, entry.get("options"))
    health = h.health()
    if not health["ok"]:
        raise SettingsError("%s was not added, because it cannot be read: %s" % (name, health.get("detail") or "it does not say why"))
    with cl.changing(home):
        data, f = _config(home), home / "clients.json"      # read again: someone else may have changed them
        if any(s["name"] == name for s in data.get("sources", [])):
            raise SettingsError("a source is named %s already" % name)
        clients = cl.read(f)
        for c in who:
            if c not in clients:
                raise SettingsError("no client is named %s" % c)
        if not who and not any("*" in c["sources"] for c in clients.values()):
            if len(clients) > 1:
                raise SettingsError("say which agents may read it: --client NAME,NAME (there are %s)" % ", ".join(sorted(clients)))
            who = list(clients)
        data["sources"] = [*data.get("sources", []), entry]
        Settings(home, data)
        for c in who:
            if "*" not in clients[c]["sources"] and name not in clients[c]["sources"]:
                clients[c]["sources"] = [*clients[c]["sources"], name]
        before = (home / "config.json").read_text(encoding="utf-8")
        write_private(home / "config.json", json.dumps(data, indent=1) + "\n")
        try:
            cl.save(f, clients)
        except BaseException:                               # both files or neither, so that it can be tried again
            write_private(home / "config.json", before)
            raise
    may = sorted(c["id"] for c in clients.values() if "*" in c["sources"] or name in c["sources"])
    return ["Added %s: %s." % (name, in_words(health)),
            "It may be read by: %s." % ", ".join(may) if may else "No client is there yet to read it: `client add NAME --sources %s`." % name,
            *(["It suggests: %s. What config.json says for this source comes first." % treatment(h.suggest)] if h.suggest else []),
            "Next: `refresh` reads it in. If a server is running, start it again."]


def switch(home: Path, name: str, on: bool) -> list:
    with cl.changing(home):
        data = _config(home)
        s = next((s for s in data.get("sources", []) if s["name"] == name), None)
        if s is None:
            raise SettingsError("no source is named %s" % name)
        s.pop("enabled", None)
        if not on:
            s["enabled"] = False
        Settings(home, data)
        write_private(home / "config.json", json.dumps(data, indent=1) + "\n")
    if on:
        return ["%s is on. Next: `refresh` reads it in. If a server is running, start it again." % name]
    return ["%s is off. The next `refresh` takes its records out of the search index. If a server is running, start it again." % name,
            "The store itself is untouched, and its settings stay: `source on %s` brings it back." % name]


def look(home: Path, name: str, connector=None, options=None) -> list:
    """What a source holds, before or after it is added: its health, counts, and the newest three records."""
    if connector:
        settings = Settings.load(home) if (home / "config.json").exists() else Settings(home, {})
        h = _open(name, Path(connector).expanduser().resolve(), _options(options))
    else:
        settings = Settings.load(home)
        s = next((s for s in settings.data["sources"] if s["name"] == name), None)
        if s is None:
            raise SettingsError("no source is named %s. To look at one that is not added yet, give --connector FILE" % name)
        if "connector" in s:
            h = _open(name, settings.path(s["connector"]), s.get("options"))
        else:
            from .tables import TableConnector
            h = Hosted(name, TableConnector(settings._source(s, 0)))
    use_companies(**settings.data["companies"])             # the records below are shown as an agent would see them
    use_readable(settings.data["readable"])
    known.use(settings.home, settings.hidden_key)
    health = h.health()
    out = ["%-12s%s%s" % (name, h.info["title"], ", version " + h.info["version"] if h.info["version"] else ""),
           *(["%-12s%s" % ("", h.info["about"])] if h.info["about"] else []),
           "%-12s%s%s" % ("health", in_words(health), ", newest " + health["as_of"] if health.get("as_of") else "")]
    if not health["ok"]:
        raise SettingsError("%s cannot be read: %s" % (name, health.get("detail") or "it does not say why"))
    out.append("%-12s%s" % ("suggests", treatment(h.suggest)))
    if "changes" not in h.info["supports"]:
        return [*out, "%-12s%s" % ("records", "it cannot list them, so only `connector_read` finds them")]
    kinds, days, newest, since, partial = Counter(), Counter(), [], None, False
    try:
        while True:
            r = h.impl.changes(since, 500)
            rows = [(str(x.get("when") or x.get("updated") or ""), x) for x in r["records"] if isinstance(x, dict)]
            for at, x in rows:
                kinds[str(x.get("type"))] += 1
                days[at[:10]] += 1
            newest = heapq.nlargest(3, newest + rows, key=lambda x: x[0])
            partial = partial or bool(r.get("partial"))
            if not r.get("more"):
                break
            if not r.get("next") or r["next"] == since:
                raise ConnectorError("changes() says there is more but does not say where")
            since = r["next"]
    except ConnectorError as e:
        raise SettingsError("%s could not list its records: %s" % (name, e))
    except Exception as e:                                  # not its words: they can hold a record or an option
        raise SettingsError("%s could not list its records (%s)" % (name, type(e).__name__))
    dated = sorted(d for d in days if d)
    out.append("%-12s%s%s%s%s" % (
        "records", ", ".join("%d %s" % (n, k) for k, n in kinds.most_common()) or "none",
        "; %s to %s" % (dated[0], dated[-1]) if dated else "", "; %d without a day" % days[""] if days[""] else "",
        "; read in part" if partial else ""))
    for r in h._records([x for _at, x in newest], "changes"):
        text = " ".join((r.get("text") or "").split())
        out += ["", "%s  %s  %s" % (str(r.get("when") or r.get("updated") or "no day")[:10], r["type"], r.get("title") or ""),
                "    " + (text[:300] + (" ..." if len(text) > 300 else "") or "(no text)")]
    return [*out, "", "Nothing was written or added to the index."]
