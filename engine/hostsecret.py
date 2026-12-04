"""
Chronicle — read a credential the way the host scopes it.

A gateway that serves several profiles from one process cannot put each
profile's `.env` into `os.environ`: profile A's keys would be read during
profile B's turns. Hermes keeps each profile's secrets in a context-local
scope and exposes them through the public `agent.secret_scope.get_secret`.
Every credential or credential-adjacent setting Chronicle reads by name
(`CHRONICLE_EMBED_API_KEY`, `${VAR}` references in config.yaml, the git
mirror's encryption key, ...) goes through `get()` here, never through
`os.environ` directly.

Three cases:

  * Hermes is importable: `get_secret` decides. With a profile scope
    installed it returns that profile's value; outside multiplexing it falls
    back to the process environment, which is the single profile's own.
  * Hermes is importable, multiplexing is on, and no scope is active:
    `get_secret` raises `UnscopedSecretError`. Chronicle treats that as
    "not set" and returns `default`, so it fails closed instead of reading
    whichever profile launched the process.
  * Hermes is not importable (a standalone checkout, the test suite, the
    dashboard run on its own): there is one process and one environment, so
    `os.environ` is the only store there is.
"""

from __future__ import annotations

import logging
import os
from typing import Optional

logger = logging.getLogger("chronicle.hostsecret")

_warned_unscoped: set = set()


def _host_get_secret():
    try:
        from agent.secret_scope import get_secret  # type: ignore
    except Exception:
        return None
    return get_secret


def get(name: str, default: Optional[str] = None) -> Optional[str]:
    """The value of credential `name` for the active profile, or `default`."""
    host = _host_get_secret()
    if host is None:
        return os.environ.get(name, default)
    try:
        return host(name, default)
    except Exception as e:  # noqa: BLE001 -- UnscopedSecretError, or any host failure
        if name not in _warned_unscoped:
            _warned_unscoped.add(name)
            logger.warning("Chronicle: %s was read with no profile secret scope active (%s); "
                           "treating it as unset", name, type(e).__name__)
        return default


def get_str(name: str) -> str:
    """`get()` stripped, with "" for unset."""
    return (get(name) or "").strip()
