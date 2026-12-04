"""
Chronicle — what a masked value points AT.

Masking leaves Hermes' sentinel with a pointer in it,
`«redacted:env:OPENROUTER_API_KEY»` or `«redacted:vault_ab12cd34ef56»`
(engine/credentials.py). This module reads those pointers back out of text
and says what kind of reference each one is. It does NOT look any of them up.

WHY IT LOOKS NOTHING UP (5.12.2). Earlier releases answered "does this
resolve?" by reading the profile `.env` and the one two levels above it, and
by passing handles to the host's private vault modules, returning a saved
login's label, username, site and OTP flag. The Hermes review of 5.12.1 asked
for both to stop, for good reasons:

  * Under a profile, the `.env` two levels up is the DEFAULT profile's
    secret store. Reading it told the model whether a key existed in another
    profile, and loaded every value in that file into memory on the way.
  * Saved-login details reach the model through core's own `browser_vault`
    tool, which registers them for redaction first. A plugin repeating them
    in a tool result bypasses that.

So this module now reads no `.env` file, imports no vault module, and reads
no environment variable. An `env:NAME` pointer reports the NAME and
`resolves: False, reason: "unavailable"` (Chronicle cannot tell, which is
not the same as "dangling"); a vault handle reports `unavailable` and names
`browser_vault` as the place to ask. Hermes has no names-only seam for the
profile's env store today; if it gains one, `resolve` is where it would go.
"""

from __future__ import annotations

import re

# The label inside Hermes' sentinel, as `credentials.SENTINEL` writes it.
_POINTER = re.compile(r"«redacted:([^»]+)»")
_ENV_REF = re.compile(r"^env:([A-Za-z_][A-Za-z0-9_]*)$")
# A vault HANDLE is not one shape -- `vault_…`, `bw:…`, `op:…` route across
# backends -- so this never pattern-matches one. Anything that is not `env:`
# and not a vendor ellipsis is classed as a candidate handle.
_VENDOR_ELLIPSIS = "…"

VAULT, ENV, PREFIX, UNKNOWN = "vault", "env", "prefix", "unknown"


def pointers_in(text: str) -> list:
    """Every pointer label in `text`, in order, without duplicates."""
    return list(dict.fromkeys(_POINTER.findall(text or "")))


def form_of(pointer: str) -> str:
    """Which kind of reference this is. `env:` and the vendor ellipsis are
    decided here; everything else is a candidate handle only the host can
    route."""
    p = (pointer or "").strip()
    if _ENV_REF.match(p):
        return ENV
    if p.endswith(_VENDOR_ELLIPSIS):
        return PREFIX          # `ghp_…`: a vendor label, deliberately not a reference
    return VAULT if p else UNKNOWN


def resolve(pointer: str) -> dict:
    """What kind of reference `pointer` is. It is never looked up: no `.env`
    file, no vault module and no environment variable is read (see the module
    docstring)."""
    p = (pointer or "").strip()
    form = form_of(p)
    out = {"pointer": p, "form": form, "resolves": False}

    if form == ENV:
        out["name"] = _ENV_REF.match(p).group(1)
        out["reason"] = "unavailable"          # cannot tell, not "dangling"
        out["detail"] = ("an environment variable name; Chronicle does not read the profile's "
                         "env store to check whether it is set")
        return out

    if form == PREFIX:
        out["reason"] = "a vendor prefix says what KIND of credential it was, not which one"
        return out

    if form != VAULT:
        out["reason"] = "not a reference Chronicle knows how to resolve"
        return out

    out["reason"] = "unavailable"
    out["detail"] = "a saved-login handle; ask the host's browser_vault tool about it"
    return out


def describe(pointer: str) -> str:
    """One line a reader can act on, or one saying why they cannot."""
    r = resolve(pointer)
    if r.get("detail"):
        return "%s -> %s" % (r["pointer"], r["detail"])
    return "%s -> does not resolve (%s)" % (r["pointer"], r.get("reason", "unknown"))


def audit(texts) -> dict:
    """Every pointer across `texts`, split by whether it resolves.

    The dangling list is the one that matters: a masked belief pointing at
    something that is not there is a value nobody can recover, and the release
    that wrote the pointer implied otherwise."""
    seen, resolved, dangling, undecidable = [], [], [], []
    for text in texts or ():
        for p in pointers_in(text):
            if p in seen:
                continue
            seen.append(p)
            r = resolve(p)
            if r["resolves"]:
                resolved.append(p)
            elif r.get("reason") == "unavailable":
                undecidable.append(p)
            else:
                dangling.append((p, r.get("reason", "")))
    return {"pointers": len(seen), "resolved": resolved,
            "dangling": dangling, "undecidable": undecidable}
