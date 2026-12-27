#!/usr/bin/env python3
"""The memory server over a real socket, start to finish, on made-up data. Not collected by pytest.

    python3 tests/exercise/exercise_memory_server.py

Starts `serve` on a free port in a temporary folder, talks to it as three clients at once,
turns one off while it runs, and stops it with SIGTERM."""
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLI = [sys.executable, str(ROOT / "chronicle_server")]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "server"
        env = {**os.environ, "CHRONICLE_SERVER_HOME": str(home), "CHRONICLE_EMBED_MODEL": "hashing"}

        def cli(*a):
            return subprocess.run([*CLI, *a], env=env, check=True, capture_output=True, text=True).stdout.strip()
        cli("init")
        tokens = {n: cli("client", "add", n, "--reads", "*", *(["--write"] if n != "reader" else [])) for n in ("a", "b", "reader")}
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        srv = subprocess.Popen([*CLI, "serve", "--port", str(port)], env=env, stderr=subprocess.PIPE, text=True)

        def call(who, tool, **args):
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
            r = urllib.request.Request("http://127.0.0.1:%d/mcp" % port, data=json.dumps(body).encode(), headers={
                "Authorization": "Bearer " + tokens[who], "Content-Type": "application/json"})
            return json.load(urllib.request.urlopen(r, timeout=60))["result"]["structuredContent"]
        try:
            for _ in range(100):
                try:
                    assert json.load(urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=2)) == {"ok": True}
                    break
                except OSError:
                    time.sleep(0.2)
            with ThreadPoolExecutor(12) as pool:
                saved = list(pool.map(lambda i: call("ab"[i % 2], "memory_remember", content="Shelf %d holds jar number %d" % (i, i * 7)), range(40)))
                assert all(r["status"] == "stored" for r in saved), saved
                assert len({r["belief_id"] for r in saved}) == 40
                found = list(pool.map(lambda i: call("reader", "memory_search", query="jar number %d" % (i * 7)), range(40)))
                assert all(f["memories"] for f in found)
            assert "error" in call("reader", "memory_remember", content="x")
            cli("client", "off", "b")
            try:
                call("b", "memory_status")
                raise AssertionError("a client that is off got in")
            except urllib.error.HTTPError as e:
                assert e.code == 401
            assert call("a", "memory_status")["access"] == "write"
        finally:
            srv.send_signal(signal.SIGTERM)
            err = srv.communicate(timeout=60)[1]
        assert srv.returncode == 0, err
        assert "Traceback" not in err, err
    print("ok")


if __name__ == "__main__":
    main()
