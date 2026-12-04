"""
Chronicle — HTTP requests that carry an API key.

`urllib` follows redirects and copies the request's headers onto the new
request, `Authorization` included. An endpoint that answers with a redirect
to another host would therefore receive the Bearer key that was meant for
the first one. Every request Chronicle sends with a key (the LLM extractor,
the embeddings clients, model discovery) opens through `urlopen()` here,
which follows a redirect only within the same scheme, host and port and
drops `Authorization` from any redirect that leaves it.
"""

from __future__ import annotations

import urllib.parse
import urllib.request


def _origin(url: str) -> tuple:
    p = urllib.parse.urlsplit(url)
    scheme = (p.scheme or "").lower()
    port = p.port or {"http": 80, "https": 443}.get(scheme)
    return scheme, (p.hostname or "").lower(), port


class _AuthStrippingRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and _origin(newurl) != _origin(req.full_url):
            new.remove_header("Authorization")
        return new


_OPENER = urllib.request.build_opener(_AuthStrippingRedirect)


def urlopen(req: urllib.request.Request, timeout: float):
    """`urllib.request.urlopen`, except a redirect to another origin never
    carries the `Authorization` header."""
    return _OPENER.open(req, timeout=timeout)
