"""MCP over stdin and stdout, one JSON message per line, for one client on this machine.

The agent starts this process itself, so there is no token: whoever can start it can read
the files anyway. The client's limits still apply.
"""
from __future__ import annotations

import json
import sys

from .protocol import error


def serve(protocol, client_id: str, stdin=None, stdout=None) -> None:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        if not line.strip():
            continue
        clients = protocol.memory.clients
        clients.refresh()
        client = clients.by_name(client_id)
        try:
            msg = json.loads(line)
        except ValueError:
            answer = error(-32700, "not JSON")
        else:
            if client is None:
                rid = msg.get("id") if isinstance(msg, dict) else None
                answer = error(-32600, "the client %s is turned off or does not exist" % client_id, rid) if rid is not None else None
            else:
                answer = protocol.handle(client, msg)[1]
        if answer is not None:
            stdout.write(json.dumps(answer, ensure_ascii=False, default=str) + "\n")
            stdout.flush()
