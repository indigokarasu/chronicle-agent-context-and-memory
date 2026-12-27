"""MCP over HTTP: POST /mcp with a bearer token. GET /health answers without one and says only that it runs.

Plain HTTP by design: it listens on this machine, and anything that lets other machines in
(a TLS proxy, a tailnet, a tunnel) goes in front of it. Listening on another address needs
`listen.allowed_hosts`, the names clients will use, so that a page in a browser cannot
reach it under a name of its own.
"""
from __future__ import annotations

import ipaddress
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .protocol import error
from .settings import SettingsError

MAX_BODY = 1_000_000
LOCAL = {"127.0.0.1", "localhost", "::1"}
log = logging.getLogger("chronicle.server")


def is_loopback(host) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def host_name(value) -> str:
    """the name in a Host header, without its port"""
    v = (value or "").strip().lower()
    if v.startswith("["):
        return v[1:].split("]", 1)[0]
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "chronicle"
    sys_version = ""
    timeout = 120
    protocol = None                 # set by make_server
    allowed_hosts: frozenset = frozenset(LOCAL)
    allowed_origins: frozenset = frozenset()

    def log_message(self, *a):
        pass

    def _send(self, code, obj=None, extra=()):
        body = b"" if obj is None else json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8", "replace")
        self.send_response(code)
        if body:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _expected(self) -> bool:
        origin = self.headers.get("Origin")
        return host_name(self.headers.get("Host")) in self.allowed_hosts and (not origin or origin in self.allowed_origins)

    def do_GET(self):
        if self.path == "/health" and self._expected():
            return self._send(200, {"ok": True})
        self._send(405 if self.path == "/mcp" else 404, {"error": "POST /mcp"}, [("Allow", "POST")])

    do_DELETE = do_GET

    def do_POST(self):
        n = self.headers.get("Content-Length") or ""
        if not n.isdigit() or int(n) > MAX_BODY:
            self.close_connection = True
            return self._send(413 if n.isdigit() else 411, error(-32600, "a body of at most 1 MB is required"))
        raw = self.rfile.read(int(n))
        if self.path != "/mcp":
            return self._send(404, {"error": "POST /mcp"})
        if not self._expected():
            return self._send(403, error(-32600, "this host or origin is not allowed"))
        clients = self.protocol.memory.clients
        clients.refresh()
        client = clients.by_token(self.headers.get("Authorization"))
        if client is None:
            try:
                msg = json.loads(raw)
            except ValueError:
                msg = None
            # a JSON-RPC answer, so that a client that waits for one is told at once
            return self._send(401, {**error(-32001, "a valid bearer token is required, and this client must be switched on"),
                                    "id": msg.get("id") if isinstance(msg, dict) else None},
                              [("WWW-Authenticate", 'Bearer realm="chronicle"')])
        try:
            msg = json.loads(raw)
        except ValueError:
            return self._send(400, error(-32700, "not JSON"))
        self._send(*self.protocol.handle(client, msg, self.headers))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def handler_for(protocol, listen: dict):
    if not is_loopback(listen["host"]) and not listen["allowed_hosts"]:
        raise SettingsError("listen.host is %s: name the hosts clients will use in listen.allowed_hosts" % listen["host"])
    return type("BoundHandler", (Handler,), {
        "protocol": protocol, "allowed_hosts": frozenset(LOCAL | {h.lower() for h in listen["allowed_hosts"]}),
        "allowed_origins": frozenset(listen["allowed_origins"])})


def make_server(protocol, listen: dict) -> Server:
    return Server((listen["host"], int(listen["port"])), handler_for(protocol, listen))
