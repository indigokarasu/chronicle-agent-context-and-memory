"""Chronicle as a memory server for any agent, with or without Hermes.

The engine in `engine/` runs in this process and is offered as a small set of MCP
tools, over HTTP for several agents at once or over stdio for one. Each agent is a
client with its own name, its own token and its own read and write limits. See
docs/server.md.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if sys.path[:1] != [str(ROOT)]:               # `engine` is this package's neighbour in the checkout
    sys.path.insert(0, str(ROOT))

import engine  # noqa: E402

if Path(engine.__file__).resolve().parent.parent != ROOT:     # never a mix of two copies, say while trying a new one
    raise ImportError("this server is in %s, but Chronicle's engine was already loaded from %s"
                      % (ROOT, Path(engine.__file__).resolve().parent))


def _version() -> str:
    """plugin.yaml is the one place the version lives (see the repo's __init__.py)."""
    try:
        for line in (ROOT / "plugin.yaml").read_text(encoding="utf-8").splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'")
    except OSError:
        pass
    return "unknown"


__version__ = _version()
