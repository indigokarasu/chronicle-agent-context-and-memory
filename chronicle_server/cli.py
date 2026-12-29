"""The command line of the memory server. `python3 -m chronicle_server --help` lists it."""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
from pathlib import Path

from . import ROOT, __version__
from . import clients as cl
from .settings import DEFAULTS, Settings, SettingsError, default_home, write_private

PLACEHOLDER = "YOUR_TOKEN"


def say(*a):
    print(*a, file=sys.stderr)


def names(v) -> list:
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


def entry() -> list:
    """how another program starts this one, from any folder"""
    return [sys.executable or "python3", str(ROOT / "chronicle_server")]


# -- setting up

def c_init(a):
    f = a.home / "config.json"
    data = {k: DEFAULTS[k] for k in ("title", "listen", "engine", "sources", "refresh_minutes")}
    if a.embeddings:
        data = {**data, "engine": {"embeddings": {"model": "auto", "base_url": a.embeddings}}}
    with cl.changing(a.home):
        if f.exists():
            raise SettingsError("%s exists already" % f)
        write_private(f, json.dumps(data, indent=1) + "\n")
        cl.save(a.home / "clients.json", {})
    print("Created %s. Next: add a client with `client add NAME --write`." % f)


def set_up(home: Path, name: str) -> None:
    """For an agent that starts the server itself: make what is missing, and leave what is there as it is.

    A new folder begins with the quietest settings: search goes by words, so nothing is sent
    anywhere, and the call log leaves the arguments out. A new client may save, and reads its
    own memories only: whoever owns the folder decides what else it sees."""
    f, who = home / "config.json", home / "clients.json"
    if f.exists() and name in cl.read(who):
        return
    with cl.changing(home):                     # several agents can start for the first time at the same moment
        if not f.exists():
            data = {k: DEFAULTS[k] for k in ("title", "listen", "sources", "refresh_minutes")}
            data.update(engine={"embeddings": {"model": "hashing"}}, log={"arguments": False})
            write_private(f, json.dumps(data, indent=1) + "\n")
        known = cl.read(who)
        if name not in known:
            known[name] = {"id": name, "access": "write", "reads": [], "sources": [], "can_change": "own", "enabled": True}
            cl.save(who, known)


def c_client(a):
    f = a.home / "clients.json"
    if a.what == "list":
        for c in cl.read(f).values():
            print("%-20s %-5s %-4s reads memories of: %s; sources: %s" % (
                c["id"], c["access"], "on" if c["enabled"] else "OFF", ", ".join([c["id"], *c["reads"]]),
                ", ".join(c["sources"]) or "none"))
        return
    token = None
    with cl.changing(a.home):
        known = cl.read(f)
        if a.what == "add":
            if a.name in known:
                raise SettingsError("%s exists already" % a.name)
            token = cl.new_token()
            known[a.name] = {"id": a.name, "token_sha256": cl.digest(token), "access": "write" if a.write else "read",
                             "reads": names(a.reads), "sources": names(a.sources), "can_change": a.can_change, "enabled": True}
        elif a.name not in known:
            raise SettingsError("no client is named %s" % a.name)
        elif a.what in ("on", "off"):
            known[a.name]["enabled"] = a.what == "on"
        elif a.what == "rotate":
            token = cl.new_token()
            known[a.name]["token_sha256"] = cl.digest(token)
        elif a.what == "remove":
            del known[a.name]
        cl.save(f, known)
    say("%s: done. It counts from the next request." % a.name)
    if token:
        say("Its token, shown this once and stored nowhere (over stdio it needs none):")
        print(token)


def c_use(a):
    """Without a path, say which memories are on this computer."""
    from . import existing as ex
    if not a.path:
        found = ex.places()
        for f in found:
            try:
                seen = ex.look(f)
                print("%s\n    %s, last change %s" % (f, ex.count(seen["memories"]), str(seen["newest"] or "unknown")[:10]))
            except SettingsError as e:
                print("%s\n    %s" % (f, e))
        if not found:
            print("No Chronicle memory in the usual places. Give the path of its chronicle.db.")
        return
    name = a.client
    if not name:
        known = list(cl.read(a.home / "clients.json"))
        if len(known) != 1:
            raise SettingsError("say which agent is to use it: --client NAME")
        name = known[0]
    print("\n".join(ex.use(a.home, ex.find(a.path), name, a.copy)))


def c_hide(a):
    """The number is asked for, never taken from the command line: that would leave it in the shell's history."""
    from collections import Counter

    from . import known as kn
    key = Settings.load(a.home).hidden_key
    if a.what == "list":
        numbers = kn.read(a.home, key)[1]
        for kind, n in sorted(Counter(numbers.values()).items()):
            print("%3d  %s" % (n, kind))
        if not numbers:
            print("No numbers are listed.")
        return
    if sys.stdin.isatty():
        from getpass import getpass
        given = [getpass("The number (it does not show as you type): ")]
    else:
        given = [x for x in sys.stdin.read().splitlines() if x.strip()]
    with cl.changing(a.home):
        n = kn.change(a.home, key=key, **{a.what: given}, **({"kind": a.kind} if a.kind else {}))
    print("%d %s. It counts from the next request, and the next refresh takes it out of the search index."
          % (n, "added" if a.what == "add" else "removed") if n else "Nothing changed: %s." % (
              "it was on the list already" if a.what == "add" else "it was not on the list"))


def c_source(a):
    from . import sources as src
    if a.what in ("on", "off"):
        lines = src.switch(a.home, a.name, a.what == "on")
    elif a.what == "try":
        lines = src.look(a.home, a.name, a.connector, a.options)
    elif not a.connector:
        raise SettingsError("source add needs --connector FILE. A table of a SQLite database goes into config.json: docs/server.md")
    else:
        lines = src.add(a.home, a.name, a.connector, a.options, names(a.client))
    print("\n".join(lines))


# -- running

def open_memory(a):
    from .memory import Memory
    return Memory(Settings.load(a.home))


def c_serve(a):
    from .protocol import Protocol
    if a.setup:
        if not a.stdio or not a.client:
            raise SettingsError("--setup goes with --stdio --client NAME")
        set_up(a.home, a.client)
        with cl.changing(a.home):               # the first one to open the memory also makes its file
            mem = open_memory(a)
    else:
        mem = open_memory(a)
    if a.no_log:
        mem.settings.data["log"].update(calls=False, writes=False)
    mem.save_when_asked = a.save_when_asked
    try:
        if a.stdio:
            from .stdio_transport import serve
            if not a.client:
                raise SettingsError("--stdio needs --client NAME")
            for s in (sys.stdin, sys.stdout):
                s.reconfigure(encoding="utf-8", errors="replace")
            mem.start_upkeep()
            serve(Protocol(mem), a.client)
            return
        from .http_transport import make_server
        listen = {**mem.settings.data["listen"], **({"port": a.port} if a.port is not None else {})}
        srv = make_server(Protocol(mem), listen)
        signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=srv.shutdown, daemon=True).start())
        mem.start_upkeep()
        logging.getLogger("chronicle.server").info("serving http://%s:%d/mcp", *srv.server_address[:2])
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        srv.server_close()
    finally:
        mem.close()


def c_refresh(a):
    mem = open_memory(a)
    try:
        rep = mem.refresh(a.source, a.accept_shrink)
    finally:
        mem.close()
    print(json.dumps(rep, indent=1))
    return 1 if rep["problems"] else 0


def c_call(a):
    mem = open_memory(a)
    try:
        client = mem.clients.by_name(a.client)
        if client is None:
            raise SettingsError("no client named %s is turned on" % a.client)
        try:
            args = json.loads(a.arguments)
        except ValueError as e:
            raise SettingsError("the arguments are not valid JSON: %s" % e)
        out = mem.run(client, a.tool, args)
    finally:
        mem.close()
    print(json.dumps(out, indent=1, ensure_ascii=False, default=str))
    return 1 if out.get("error") else 0


def c_check(a):
    """Opens everything the server would open, and says what is wrong."""
    from . import known as kn
    from .sources import in_words
    mem, bad = open_memory(a), []
    try:
        try:
            n = len(kn.read(a.home, mem.settings.hidden_key)[1])
            if n:
                print("hidden      %d of your own numbers, wherever they stand" % n)
        except SettingsError as e:
            bad.append(str(e))
        if mem.clients.problem:
            bad.append(mem.clients.problem)
        if not mem.clients.by_id:
            bad.append("no client yet: `client add NAME`")
        e, ok = mem.core.embedding_status(), mem.meaning()
        print("store       %s" % mem.settings.db)
        print("meaning     %s" % ("on (%s)" % e.get("model") if ok == "ok" else "off, " + (ok if e.get("mode") == "local_model" else "search goes by words")))
        for c in mem.clients.by_id.values():
            print("client      %s, %s%s" % (c["id"], c["access"], "" if c["enabled"] else ", OFF"))
            for s in c["sources"]:
                if s != "*" and s not in mem.hub.items and s not in mem.settings.off:
                    bad.append("client %s may read %s, which is not a source" % (c["id"], s))
            for s in mem._misnamed(c):
                bad.append("client %s: its hide rule names %s, which is not a source. It gets nothing until that is fixed"
                           % (c["id"], s))
        for s in mem.settings.sources:
            h = mem.hub.items.get(s["name"])
            state = h.health() if h else {"ok": False, "detail": "it could not be loaded"}
            print("source      %s, %s" % (s["name"], in_words(state)))
            if not state["ok"]:
                bad.append("%s: %s" % (s["name"], state.get("detail") or "not readable"))
        for name in mem.settings.off:
            print("source      %s, OFF" % name)
    finally:
        mem.close()
    for b in bad:
        print("problem     %s" % b)
    return 1 if bad else 0


def c_score(a):
    """How often search finds a known answer: run it before and after changing a number under `recall`.

    The file holds one JSON object per line: {"query": "...", "expect": "text or pattern"}, or
    {"query": "...", "unknown": true} for something the memory does not hold."""
    import re
    try:
        cases = [json.loads(x) for x in Path(a.questions).read_text(encoding="utf-8").splitlines() if x.strip()]
        for q in cases:
            if not q.get("query") or not (q.get("expect") or q.get("unknown")):
                raise ValueError("each line needs a query and either expect or unknown")
    except (OSError, ValueError) as e:
        raise SettingsError("%s: %s" % (a.questions, e))
    mem = open_memory(a)
    try:
        client = mem.clients.by_name(a.client)
        if client is None:
            raise SettingsError("no client named %s is turned on" % a.client)
        hits = wrong = 0
        for q in cases:
            r = mem.run(client, "memory_search", {"query": q["query"], "limit": 5})
            if q.get("unknown"):
                ok = not r["close_match"]
                wrong += not ok
            else:
                ok = any(re.search(q["expect"], json.dumps(m, ensure_ascii=False), re.I) for m in r["memories"])
                hits += ok
            if not ok:
                print("missed: %s" % q["query"])
    finally:
        mem.close()
    known = sum(1 for q in cases if not q.get("unknown"))
    print("found %d of %d in the first five; %d of %d unknowns wrongly called close" % (hits, known, wrong, len(cases) - known))


# -- text for other programs

# Agents with a command of their own for this: how it begins for a server that the agent starts, and the whole of it for HTTP.
ADD = {
    "claude": ("claude mcp add --transport stdio --scope user chronicle --",
               'claude mcp add --transport http --scope user chronicle %(url)s --header "Authorization: Bearer %(token)s"'),
    "gemini": ("gemini mcp add --scope user chronicle",
               'gemini mcp add --scope user --transport http chronicle %(url)s --header "Authorization: Bearer %(token)s"'),
    "grok": ("grok mcp add chronicle --",
             'grok mcp add --transport http chronicle %(url)s --header "Authorization: Bearer %(token)s"'),
}


def c_connect(a):
    s = Settings.load(a.home)
    if a.name not in cl.read(a.home / "clients.json"):
        raise SettingsError("no client is named %s" % a.name)
    token = a.token or PLACEHOLDER
    url = a.url or "http://%s:%d/mcp" % (s.data["listen"]["host"], s.data["listen"]["port"])
    cmd = [*entry(), "--home", str(s.home), "serve", "--stdio", "--client", a.name]
    if a.format in ADD:
        import shlex
        stdio, http = ADD[a.format]
        print(stdio + " " + " ".join(map(shlex.quote, cmd)) if a.stdio else http % {"url": url, "token": token})
    elif a.format == "codex":                               # its command takes a token only through the environment
        q = lambda x: json.dumps(x, ensure_ascii=False)     # noqa: E731  (a JSON string is a TOML string too)
        print("[mcp_servers.chronicle]")
        print("command = %s\nargs = [%s]" % (q(cmd[0]), ", ".join(map(q, cmd[1:]))) if a.stdio else
              "url = %s\nhttp_headers = { Authorization = %s }" % (q(url), q("Bearer " + token)))
    elif a.format == "hermes":
        q = json.dumps
        print("mcp_servers:\n  chronicle:")
        if a.stdio:
            print("    command: %s\n    args: [%s]" % (q(cmd[0]), ", ".join(map(q, cmd[1:]))))
        else:
            print("    url: %s\n    headers:\n      Authorization: %s" % (q(url), q("Bearer " + token)))
    else:
        one = {"command": cmd[0], "args": cmd[1:]} if a.stdio else {
            "type": "http", "url": url, "headers": {"Authorization": "Bearer " + token}}
        print(json.dumps({"mcpServers": {"chronicle": one}}, indent=2))
    if not a.stdio and not a.token:
        say("Put the client's token in place of %s." % PLACEHOLDER)


def c_service(a):
    cmd, home = [*entry(), "--home", str(a.home.resolve()), "serve"], a.home.resolve()
    if a.format == "systemd":
        q = lambda x: '"%s"' % x.replace("%", "%%").replace('"', '\\"') if " " in x or '"' in x else x.replace("%", "%%")  # noqa: E731
        print("[Unit]\nDescription=Chronicle memory server\nAfter=network.target\n\n[Service]\nExecStart=%s\n"
              "Restart=on-failure\nUMask=0077\nNoNewPrivileges=true\n\n[Install]\nWantedBy=default.target" % " ".join(map(q, cmd)))
        return
    import plistlib
    sys.stdout.write(plistlib.dumps({
        "Label": "chronicle.memory-server", "ProgramArguments": cmd, "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False}, "Umask": 0o077, "ProcessType": "Background",
        "StandardErrorPath": str(home / "logs" / "server.log"), "StandardOutPath": str(home / "logs" / "server.log"),
    }).decode())


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="chronicle_server", description="Chronicle as a memory server for any agent. "
                                 "Guide: docs/server.md")
    ap.add_argument("--home", type=Path, default=default_home(),
                    help="the server's folder (default $CHRONICLE_SERVER_HOME, else ~/.chronicle)")
    ap.add_argument("--version", action="version", version="Chronicle " + __version__)
    sub = ap.add_subparsers(dest="command", required=True)

    def add(name, fn, text):
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(fn=fn)
        return p
    p = add("init", c_init, "create the folder and its settings file")
    p.add_argument("--embeddings", metavar="URL", help="an OpenAI-compatible embedding server on this machine or network, such as http://127.0.0.1:11434/v1")
    p = add("client", c_client, "add an agent, turn one on or off, give it a new token, or remove it")
    p.add_argument("what", choices=["add", "list", "on", "off", "rotate", "remove"])
    p.add_argument("name", nargs="?", default="")
    p.add_argument("--write", action="store_true", help="it may save memories (default: read only)")
    p.add_argument("--reads", default="", help='whose memories it reads besides its own: names, or "*" for everyone\'s')
    p.add_argument("--sources", default="", help='connected sources it reads: names, or "*" for all')
    p.add_argument("--can-change", choices=["own", "any"], default="own", help="which memories it may correct or forget")
    p = add("use", c_use, "open a memory you already have, from Hermes or an older Chronicle; without a path, list the ones on this computer")
    p.add_argument("path", nargs="?", help="its chronicle.db, or the folder that holds it")
    p.add_argument("--client", help="the agent that may read and change it (not needed when there is only one)")
    p.add_argument("--copy", action="store_true", help="work with a copy, and leave the original to whoever uses it now")
    p = add("hide", c_hide, "always hide a number of your own, such as an account number, also where no label stands beside it")
    p.add_argument("what", choices=["add", "remove", "list"])
    p.add_argument("--kind", help="what to call it: bank account or routing number, card number, government ID number, or private number")
    p = add("source", c_source, "connect a store through its connector file: try it first, add it, turn it off or on again")
    p.add_argument("what", choices=["try", "add", "off", "on"])
    p.add_argument("name", help="what to call it: lower-case letters, digits, - and _")
    p.add_argument("--connector", metavar="FILE", help="the connector's .py file. It runs as part of the server, so only a file you trust")
    p.add_argument("--options", metavar="JSON", help="its options, such as '{\"db\": \"/path/to/letters.db\"}'")
    p.add_argument("--client", help="with add: the agents that may read it, as NAME,NAME (not needed when there is only one)")
    p = add("serve", c_serve, "run the server over HTTP, or over stdio for one client")
    p.add_argument("--stdio", action="store_true")
    p.add_argument("--client", help="with --stdio: which client this is")
    p.add_argument("--setup", action="store_true", help="with --stdio: first create the folder and this client if they are "
                   "missing. The client may save, and reads its own memories only")
    p.add_argument("--save-when-asked", action="store_true", help="tell the agent to save only what the person asks it to keep")
    p.add_argument("--no-log", action="store_true", help="write no call log, whatever config.json says")
    p.add_argument("--port", type=int, help="instead of listen.port")
    p = add("refresh", c_refresh, "bring the search index in line with the connected sources now")
    p.add_argument("--source", help="only this one")
    p.add_argument("--accept-shrink", action="store_true", help="accept that a source lists far fewer records than before")
    p = add("call", c_call, "call one tool as a client, without a server")
    p.add_argument("tool")
    p.add_argument("arguments", nargs="?", default="{}", help="a JSON object")
    p.add_argument("--client", required=True)
    add("check", c_check, "open the store and every source, and say what is wrong")
    p = add("score", c_score, "measure search on your own questions")
    p.add_argument("questions")
    p.add_argument("--client", required=True)
    p = add("connect", c_connect, "print what to give an agent so it can connect")
    p.add_argument("name")
    p.add_argument("--format", choices=["claude", "codex", "gemini", "grok", "hermes", "json"], default="json",
                   help="claude, gemini and grok (Grok Build, formerly Cursor): a command to run; codex: lines for ~/.codex/config.toml; "
                   "hermes: lines for its config.yaml; json: what most others take")
    p.add_argument("--stdio", action="store_true", help="the agent starts the server itself")
    p.add_argument("--url", help="the address the agent uses, when it is not this machine's")
    p.add_argument("--token", help="put it into the text (it stays in your shell history)")
    p = add("service", c_service, "print a service file that keeps the server running")
    p.add_argument("--format", choices=["systemd", "launchd"], default="launchd" if sys.platform == "darwin" else "systemd")
    return ap


def main(argv=None) -> int:
    a = parser().parse_args(argv)
    os.umask(0o077)
    a.home = a.home.expanduser()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for noisy in ("chronicle", "engine"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("chronicle.config").setLevel(logging.ERROR)      # its notes are about Hermes-side settings
    logging.getLogger("chronicle.server").setLevel(logging.INFO)
    try:
        return a.fn(a) or 0
    except SettingsError as e:
        say("error: %s" % e)
        return 2
