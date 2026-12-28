"""
Chronicle — Git mirror & recovery (§26).

A flusher streams pending `git_queue` rows to per-day JSONL files, commits, marks
them flushed, and (optionally) pushes. Because the git_queue row commits inside
the write transaction (I7), only events newer than the last flush
(≤ max_lag_minutes) can ever be lost. Recovery: belief-store loss → rebuild();
SQLite-file loss → replay events/*.jsonl then rebuild().
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Optional

try:
    from . import hostsecret as _hostsecret
    from .paths import GIT_REL, expand_data_path, resolve_home
except Exception:  # standalone tooling / pytest from the repo root
    import hostsecret as _hostsecret
    from paths import GIT_REL, expand_data_path, resolve_home

logger = logging.getLogger("chronicle.gitmirror")

#: Batches one `flush()` drains when neither the caller nor the config says.
DEFAULT_MAX_FLUSH_BATCHES = 10

#: The mirror is off unless `git.enabled: true`. It writes a copy of every
#: event outside the SQLite store, so it is opt-in (5.12.3; it was on by default).
DEFAULT_ENABLED = False

#: Prefix of a mirror line encrypted with AES-256-GCM (5.12.3 and later):
#: `ENC2:` + base64(12-byte nonce + ciphertext + 16-byte tag).
ENC_PREFIX = "ENC2:"
#: Prefix of a line from 5.12.2 and earlier, whose "encryption" was a
#: repeating-key XOR. Read so old mirrors replay; never written.
LEGACY_XOR_PREFIX = "ENC:"
_NONCE_BYTES = 12
_AAD = b"chronicle-git-mirror-v2"
_KDF_SALT = b"chronicle-git-mirror-aes-256-gcm"


class MirrorEncryptionUnavailable(RuntimeError):
    """A mirror key is set but AES-GCM cannot be used, so nothing is written."""


def _aesgcm_class():
    """`cryptography`'s AESGCM, or None when the package is not installed.

    Hermes pins `cryptography`, so inside Hermes this is always available;
    Chronicle itself still declares no dependencies.
    """
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except Exception:  # noqa: BLE001 -- missing or broken install: treated the same
        return None
    return AESGCM


def derive_key(secret: str) -> bytes:
    """A 256-bit AES key from the configured secret, with scrypt.

    The salt is fixed, so the same secret always gives the same key and any
    copy of the mirror can be read back with the secret alone. Use a long
    random secret; scrypt only slows down guessing a short one.
    """
    return hashlib.scrypt(secret.encode("utf-8"), salt=_KDF_SALT,
                          n=2 ** 14, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)


def _legacy_xor_decrypt(text: str, secret: str) -> str:
    """Read a line written by 5.12.2 or earlier (repeating-key XOR, `ENC:`)."""
    key_bytes = hashlib.blake2b(secret.encode("utf-8"), digest_size=32).digest()
    raw = base64.b64decode(text[len(LEGACY_XOR_PREFIX):].encode("utf-8"))
    return bytes(b ^ key_bytes[i % len(key_bytes)] for i, b in enumerate(raw)).decode("utf-8")


#: The identity of every mirror commit. It lives in the mirror's own config.
MIRROR_NAME = "Chronicle"
MIRROR_EMAIL = "chronicle@local"

#: Inherited variables that would make git act on a repository other than the
#: one `-C` names, or commit as someone other than the mirror. A host started
#: from a git hook, or with GIT_DIR exported, would otherwise send every mirror
#: command to that repository, and the top-level check below would pass.
_SCRUBBED_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
                 "GIT_PREFIX", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
                 "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                 "GIT_COMMITTER_EMAIL")


def _git_env(repo: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED_ENV}
    real = os.path.realpath(repo)
    parent = os.path.dirname(real)
    if parent and parent != real:
        # git never looks above the mirror directory for a repository: a
        # mirror without one of its own fails instead of finding, and
        # committing into, whatever repository encloses it.
        env["GIT_CEILING_DIRECTORIES"] = parent
    # The paths handed to `add` and `commit` are file names, never patterns.
    env["GIT_LITERAL_PATHSPECS"] = "1"
    return env


def _invoke(repo: str, args, capture: bool):
    try:
        proc = subprocess.run(["git", "-C", repo, *args], check=True,
                              stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env=_git_env(repo))
    except (subprocess.CalledProcessError, OSError):
        return None
    return proc.stdout if capture else b""


def _run_git(repo: str, *args) -> bool:
    return _invoke(repo, args, False) is not None


def _git_stdout(repo: str, *args) -> Optional[str]:
    out = _invoke(repo, args, True)
    return None if out is None else out.decode("utf-8", "surrogateescape").strip()


def _same_dir(a: str, b: str) -> bool:
    if os.path.realpath(a) == os.path.realpath(b):
        return True
    try:
        return os.path.samefile(a, b)      # case-insensitive filesystems
    except OSError:
        return False


def init_git_repo(repo: str, git=None) -> bool:
    """Create `repo` and make it a git repository of its own unless it has a `.git`.

    The one place a mirror repository is created: `GitMirror.init_repo` (on
    every flush that has rows) and the profile-path migration both call it.
    `git(*args)` runs one git command in `repo` and says whether it worked;
    the default runs git. Returns whether `repo` now has a `.git`.

    The identity goes into the repository's own config, so mirror commits
    never carry the identity of whoever runs the host. A failed `init` stops
    here: `git config` in a directory that is not a repository writes to the
    config of the repository that encloses it, if any.
    """
    run = git or (lambda *a: _run_git(repo, *a))
    Path(repo).mkdir(parents=True, exist_ok=True)
    if (Path(repo) / ".git").exists():
        return True
    return bool(run("init") and run("config", "user.email", MIRROR_EMAIL)
                and run("config", "user.name", MIRROR_NAME))


class GitMirror:
    def __init__(self, store, cfg, repo=None):
        """`repo` is the mirror directory; ChronicleCore passes the profile's own.

        Without it the path is worked out the same way (the configured
        `git_repo` under the resolved Hermes home). Before 5.12 `~` was
        expanded against the user's home, so every profile shared one mirror.
        """
        self.store = store
        self.cfg = cfg
        self.repo = repo or expand_data_path(cfg.get("git_repo"), resolve_home(None), GIT_REL)
        self.remote = cfg.get("git_remote")
        self.enabled = bool(cfg.get("git.enabled", DEFAULT_ENABLED))
        self.max_rows = cfg.get("git.max_commit_rows", 1000)
        self.max_batches = cfg.get("git.max_flush_batches", DEFAULT_MAX_FLUSH_BATCHES)
        self.encryption_key = _hostsecret.get("CHRONICLE_GIT_ENCRYPTION_KEY") or cfg.get("git.encryption_key")
        self._cipher = None              # built on first use: the key derivation costs ~50 ms
        self._cipher_unavailable_warned = False
        self.require_key = bool(cfg.get("git.require_key", False))
        self._key_missing_warned = False
        self._legacy_read_warned = False

    def _get_cipher(self):
        """The AES-256-GCM cipher for this mirror's key, or None without a key.

        Raises `MirrorEncryptionUnavailable` when a key is set but the
        `cryptography` package cannot be imported. Hermes pins it, so this only
        happens outside Hermes.
        """
        if not self.encryption_key:
            return None
        if self._cipher is None:
            aesgcm = _aesgcm_class()
            if aesgcm is None:
                raise MirrorEncryptionUnavailable(
                    "a git mirror encryption key is set but the `cryptography` package "
                    "is not installed")
            self._cipher = aesgcm(derive_key(self.encryption_key))
        return self._cipher

    def _encrypt_payload(self, text: str) -> str:
        """One mirror line, encrypted with AES-256-GCM when a key is set.

        Without a key the line is written as plain JSON. With a key and no
        `cryptography` package this raises instead of writing plain text.
        """
        cipher = self._get_cipher()
        if cipher is None:
            return text
        nonce = os.urandom(_NONCE_BYTES)
        sealed = cipher.encrypt(nonce, text.encode("utf-8"), _AAD)
        return ENC_PREFIX + base64.b64encode(nonce + sealed).decode("ascii")

    def _decrypt_payload(self, text: str) -> str:
        """Read one mirror line: plain JSON, AES-256-GCM, or the old XOR format.

        Lines from 5.12.2 and earlier start with `ENC:` and were only
        XOR-obfuscated. They are still read so an old mirror replays, and are
        never written. A line that cannot be decrypted raises `ValueError`.
        """
        if text.startswith(ENC_PREFIX):
            if not self.encryption_key:
                raise ValueError("git mirror line is encrypted but no encryption key is set "
                                 "(CHRONICLE_GIT_ENCRYPTION_KEY or git.encryption_key)")
            raw = base64.b64decode(text[len(ENC_PREFIX):].encode("ascii"))
            try:
                plain = self._get_cipher().decrypt(raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], _AAD)
            except MirrorEncryptionUnavailable:
                raise
            except Exception as e:  # cryptography's InvalidTag: wrong key or altered line
                raise ValueError("git mirror line could not be decrypted: wrong key or "
                                 "altered file") from e
            return plain.decode("utf-8")
        if text.startswith(LEGACY_XOR_PREFIX):
            if not self.encryption_key:
                raise ValueError("git mirror line was written by Chronicle 5.12.2 or earlier "
                                 "with a key, and no encryption key is set")
            if not self._legacy_read_warned:
                self._legacy_read_warned = True
                logger.warning("chronicle: the git mirror %s holds lines from Chronicle 5.12.2 or "
                               "earlier, whose 'encryption' was only XOR obfuscation. They are "
                               "read, and new lines use AES-256-GCM, but treat the old lines (and "
                               "any remote they were pushed to) as readable by anyone who has them.",
                               self.repo)
            return _legacy_xor_decrypt(text, self.encryption_key)
        return text

    def _git(self, *args) -> bool:
        return _run_git(self.repo, *args)

    def _git_out(self, *args) -> Optional[str]:
        return _git_stdout(self.repo, *args)

    def init_repo(self) -> bool:
        """Make the mirror directory a repository of its own; True if it is one."""
        if not self.enabled:
            return False
        return init_git_repo(self.repo, git=self._git)

    def _repo_ready(self) -> bool:
        """Whether this flush may run git: the mirror is a repository whose top
        level is the mirror directory itself. Logs one WARNING when it is not.

        Nothing used to create the repository, so git walked up from a mirror
        inside another work tree (a home kept in a dotfiles repository) and
        `add -A` committed that whole tree, with its owner's identity.
        """
        try:
            if not self.init_repo():
                logger.warning("chronicle: could not make the git mirror %s a git repository; "
                               "its events are written there but not committed.", self.repo)
                return False
            top = self._git_out("rev-parse", "--show-toplevel")
        except Exception as e:  # noqa: BLE001 -- the mirror must never fail a flush
            logger.warning("chronicle: could not set up the git mirror %s (%s); its events "
                           "are written there but not committed.", self.repo, e)
            return False
        if not top:
            logger.warning("chronicle: git cannot read the repository of the git mirror %s; "
                           "its events are written there but not committed.", self.repo)
            return False
        if not _same_dir(top, self.repo):
            logger.warning("chronicle: the git mirror %s is not a repository of its own: git "
                           "resolves it to %s. Its events are written there but not "
                           "committed.", self.repo, top)
            return False
        return True

    def _write_batch(self, rows):
        """Append `rows` to their day's JSONL files; return (gids, paths written).

        The paths are relative to the mirror and are the only ones a commit
        stages.
        """
        by_day = {}
        for r in rows:
            day = (r.get("recorded_at") or "")[:10] or "unknown"
            by_day.setdefault(day, []).append(r)
        gids = []
        written = []
        for day, evs in by_day.items():
            d = Path(self.repo) / "events" / day
            d.mkdir(parents=True, exist_ok=True)
            stamp = (evs[0].get("recorded_at") or "0").replace(":", "").replace(".", "")[:15]
            name = f"{stamp}-{evs[0]['event_id'][3:11]}.jsonl"
            with open(d / name, "a", encoding="utf-8") as fh:
                for e in evs:
                    line_raw = json.dumps({k: e[k] for k in (
                        "event_id", "seq", "type", "payload", "parents", "actor", "owner",
                        "trust_level", "session_id", "occurred_at", "recorded_at")},
                        ensure_ascii=False)
                    fh.write(self._encrypt_payload(line_raw) + "\n")
                    gids.append(e["gid"])
            rel = "events/%s/%s" % (day, name)
            if rel not in written:
                written.append(rel)
        return gids, written

    def flush(self, max_batches=None) -> int:
        """Drain pending git_queue rows → events/YYYY-MM-DD/HHMMSS.jsonl → commit (§26).

        At most `max_batches` commits of `max_commit_rows` each per call
        (default `git.max_flush_batches`); the rest waits for the next call. A
        profile that gets its own mirror queues its whole store at once, and
        draining that in one call would hold the host's shutdown for minutes.

        The JSONL is always written. git runs only when the mirror is a
        repository of its own (created here when it has no `.git`); otherwise,
        or when any git command fails, the flush logs one WARNING, runs no
        more git, and marks its rows "uncommitted".

        A commit stages exactly the files this flush wrote. Files already in
        the mirror directory, such as those of older releases that never
        created the repository, stay untracked.
        """
        if not self.enabled:
            return 0
        if self.require_key and not self.encryption_key:
            # The operator said every mirror line must be encrypted, and no key
            # reached this process (unset, or read with no profile secret scope
            # active). Writing would put plain text where they asked for none.
            if not self._key_missing_warned:
                self._key_missing_warned = True
                logger.warning("chronicle: git mirror %s not written: git.require_key is true "
                               "and no encryption key is set for this profile "
                               "(CHRONICLE_GIT_ENCRYPTION_KEY or git.encryption_key). Its "
                               "events stay queued.", self.repo)
            return 0
        try:
            self._get_cipher()
        except MirrorEncryptionUnavailable as e:
            # A key means the operator asked for encrypted lines. Writing plain
            # text instead would break that silently, so nothing is written
            # and the events stay queued for a flush that can encrypt them.
            if not self._cipher_unavailable_warned:
                self._cipher_unavailable_warned = True
                logger.warning("chronicle: git mirror %s not written: %s. Its events stay "
                               "queued. Install `cryptography`, or remove the key to write "
                               "plain-text lines, or set git.enabled: false.", self.repo, e)
            return 0
        limit = self.max_batches if max_batches is None else max_batches
        try:
            limit = max(1, int(limit))
        except (TypeError, ValueError):
            limit = DEFAULT_MAX_FLUSH_BATCHES
        flushed = 0
        batches = 0
        usable = None          # checked once, at the first batch that has rows
        committed = False
        while batches < limit:
            batches += 1
            rows = self.store.get_unflushed_git_events(limit=self.max_rows)
            if not rows:
                break
            gids, written = self._write_batch(rows)
            if usable is None:
                usable = self._repo_ready()
            commit = "uncommitted"
            if usable:
                message = f"chronicle: {len(gids)} events"
                # Never `add -A` or `.`: those would stage files this flush did
                # not write. The paths on `commit` also leave out anything else
                # that happens to be staged in the mirror.
                if (self._git("add", "--", *written)
                        and self._git("commit", "-q", "-m", message, "--", *written)):
                    commit = "committed"
                    committed = True
                else:
                    usable = False
                    logger.warning("chronicle: git could not commit to the git mirror %s; "
                                   "its events are written there but not committed.", self.repo)
            self.store.mark_git_flushed(gids, commit)
            flushed += len(gids)
            if len(rows) < self.max_rows:
                break
        # One push carries every commit of this flush. A failed push loses
        # nothing: the commits stay local and a later push carries them.
        if committed and self.remote and not self._git("push", "origin", "HEAD"):
            logger.warning("chronicle: could not push the git mirror %s; its commits are kept "
                           "locally.", self.repo)
        return flushed

    def replay_from_disk(self, append_event):
        """Recovery: replay events/*.jsonl into a fresh store (then rebuild)."""
        root = Path(self.repo) / "events"
        if not root.exists():
            return 0
        n = 0
        for day in sorted(root.iterdir()):
            for fp in sorted(day.glob("*.jsonl")):
                for line in open(fp, "r", encoding="utf-8"):
                    line = line.strip()
                    if not line:
                        continue
                    line = self._decrypt_payload(line)
                    ev = json.loads(line)
                    ev.setdefault("prev_head", None)
                    ev.setdefault("sig", None)
                    ev.setdefault("branch_id", ev.get("session_id"))
                    append_event(ev)
                    n += 1
        return n
