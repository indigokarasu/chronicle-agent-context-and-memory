# Security

Two settings decide whether memory content may leave this host, apart from the clients you let into the memory server. Chronicle does not
encrypt its store; the optional git mirror can encrypt the copy it writes. To report a
vulnerability, see [SECURITY.md](../SECURITY.md).

## Where memory is allowed to go

Chronicle is local-first, and that is now a **control, not a claim**. Two endpoints in
the engine can carry memory content off the machine: the embeddings server
(`embeddings.base_url`, or `$CHRONICLE_EMBED_BASE_URL`) and the optional LLM extractor
(`extraction.llm.base_url`, which POSTs the raw excerpt in its prompt). Before either
one is used, Chronicle resolves its host and **refuses anything that is not on this
host or its private network**:

| Allowed | Refused |
|---------|---------|
| `127.0.0.0/8`, `::1`, `0.0.0.0`/`::` | any public IP literal |
| the literal name `localhost` (and `*.localhost`) — no DNS needed | a public hostname, e.g. a hosted inference API |
| RFC1918 `10/8`, `172.16/12`, `192.168/16`; ULA `fc00::/7`; CGNAT `100.64/10` | a hosted API on a public host, over `http://` or `https://` |
| link-local `169.254.0.0/16`, `fe80::/10` | a hostname that will not resolve (**fail closed**) |
| a `unix:` / `http+unix:` socket URL | a hostname with **any** public answer in its DNS result |

`0.0.0.0` and `::` in the table above are **destinations, not bind
addresses**: they classify where memory content may be *sent*, and connecting
to either targets this host. The Hermes plugin opens **no listening socket**:
nothing in the engine accepts inbound connections, and the dashboard dev harness
(`dashboard/web/harness/server.py`) binds `127.0.0.1` explicitly. The
[memory server](#the-memory-server) does listen, and only when you start it. This
table governs egress of memory-bearing requests, not network exposure.

The scheme does not decide anything: `https://` to an address on your private network is
allowed, and `http://` to a public address is refused. Only where the host resolves counts.

A hostname is resolved **once**, when the client is constructed, and the verdict is
cached — the embed path itself never does DNS.

Refusal is not a crash. Embeddings fall to **degraded mode** (no vectors written, every
embed queued for retry, FTS retrieval unaffected) and the LLM extractor falls back to
the offline heuristic. One `WARNING` per process explains what was refused and why.
Nothing is sent.

To deliberately send memory excerpts to a remote endpoint, set
`embeddings.allow_remote: true` (and/or `extraction.llm.allow_remote: true`). Both
default to `false`. With them true, Chronicle logs one warning stating plainly that
memory content is leaving the host, and the local-first guarantee no longer applies to
that deployment.

## The memory server

`python3 -m chronicle_server serve` listens for agents ([guide](server.md)). The Hermes plugin
never starts it. An agent on your computer can start it over stdio, as the Claude plugin does; then it
serves that one agent and listens on nothing.

- **Where it listens.** `127.0.0.1` unless you change `listen.host`. Another address is refused
  until `listen.allowed_hosts` names the hosts clients use. A request for any other host, or from
  a web page whose origin is not in `listen.allowed_origins`, is refused, so a page in your browser
  cannot reach it. It speaks plain HTTP: put HTTPS in front of it before anything else can reach it.
- **Who gets in.** Each client has its own token. The server keeps only its SHA-256 hash.
  `client off NAME` takes effect on the next request, and a damaged `clients.json` lets nobody in.
  Whoever holds a token is that client, so treat it like a password. Over stdio there is no token:
  the agent starts the server itself, as you.
- **What a client may do.** Only what `clients.json` lists. A read client's calls run on database
  connections opened read-only. An error message never contains a path or a query.
- **What is hidden.** Private keys, API keys, passwords, PINs, one-time codes, card, bank and US
  government ID numbers, and the secret part of sign-in links are replaced with `«hidden: ...»` in
  every answer, in the call log, and in the search index. This is a set of patterns
  (`engine/mask.py`), not a guarantee: a secret that nothing marks as one can pass.
- **What it writes.** Its own folder, readable by you alone. `logs/calls.jsonl` holds each call and
  its arguments; `log.arguments: false` leaves the arguments out, and `serve --no-log` writes none.
- **What `serve --setup` gives an agent.** A client that can save and that reads its own memories only.
  It never changes a client that is there already, so one that you turned off stays off.

A [connector](connectors.md) is code that runs inside Chronicle, under Hermes or in the server. Only
files your config names are loaded. It cannot change an outside service unless the config names the
action, and it cannot write memory: the facts it proposes wait for review.

## Credentials come from the active profile

Chronicle reads a credential by name in a few places: `CHRONICLE_EMBED_API_KEY`,
`CHRONICLE_EMBED_MODEL`, `CHRONICLE_EMBED_BASE_URL`, `CHRONICLE_GIT_ENCRYPTION_KEY`, and
any `${VAR}` or `${env:VAR}` reference in the `memory:` section of `config.yaml`. Since
5.12.2 every one of them is read through Hermes' `get_secret`, so a gateway that serves
several profiles gives each profile its own values. When Hermes serves several profiles
and no profile scope is active, Chronicle treats the value as unset rather than reading
the process environment. When Hermes serves one profile, Hermes falls back to the process
environment, which is that profile's. Run outside Hermes (tests, the dashboard on its
own), the process environment is used. A `${VAR}` reference that resolves to nothing is
left as written, so a missing key shows up as a failed request, not as another
profile's key.

Chronicle reads no `.env` file and does not look inside the vault. The
`chronicle_resolve_pointer` tool says what kind of reference a masked value is (an
environment variable name or a saved-login handle) and checks neither. Saved logins are
looked up through Hermes' own `browser_vault` tool.

When the embeddings client or the LLM extractor sends an API key and the server answers
with a redirect to a different scheme, host or port, the key is not sent on.

## The store is not encrypted; the git mirror can be

Stated plainly because a previous release shipped `security.encrypt_at_rest:
true` as a **default** while nothing anywhere encrypted anything. The SQLite
database, its WAL and every vector blob are written in the clear. Both
`security.encrypt_at_rest` and `principals.encryption.
restricted_partition_keys` have been **removed**, and setting either one now
makes `Config()` raise rather than ignore it: silently ignoring a security key
leaves an operator believing in protection they do not have.

Use full-disk or filesystem-level encryption on the host. Read isolation
between principals is enforced by `access.can_read` — an ACL, not cryptography.

### The git mirror

The git mirror writes a second copy of every event, as per-day JSONL files, into a
local git repository at `git_repo` (by default `commons/db/chronicle/git` under the
profile's Hermes home), and pushes it only when `git_remote` is set.

- **It is off by default** (since 5.12.3). Turn it on with `enabled: true` in a `git:`
  block under `memory:` in `config.yaml`. Turned back on, it is given the events written
  while it was off. A profile that already had a mirror and never set the key gets one
  warning at start saying the mirror is no longer written.
- **Without a key, the copy is plain JSON**, just as readable as the store itself.
- **With a key** (`CHRONICLE_GIT_ENCRYPTION_KEY`, or `git.encryption_key`), each line is
  encrypted with AES-256-GCM, a fresh random nonce per line, using a key derived from
  the secret with scrypt. A wrong key or an altered line fails to decrypt; it is not
  read as garbage. Use a long random secret. This needs the `cryptography` package,
  which Hermes installs. If a key is set and `cryptography` cannot be imported, the
  mirror writes nothing and keeps its events queued, with one warning, rather than
  writing plain text.
- **`git.require_key: true`** makes a missing key work the same way: nothing is written
  until the key reaches the mirror. Use it when the mirror is pushed to a remote.
- **5.12.2 and earlier** "encrypted" with a repeating-key XOR, which is obfuscation,
  not encryption. Those `ENC:` lines are still read so an old mirror can be replayed,
  and are never written again. Treat them, and any remote they were pushed to, as
  readable by anyone who has a copy. Rewriting them would not help: they stay in the
  repository's history.
- git runs with the Hermes process environment, minus the variables that would point
  it at another repository or another identity (`GIT_DIR`, `GIT_WORK_TREE`,
  `GIT_CONFIG_PARAMETERS`, the author and committer variables and similar). It never
  looks for a repository above the mirror folder.
