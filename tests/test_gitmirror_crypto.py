"""
Chronicle 5.12.3: the git mirror is opt-in, and a mirror key means AES-256-GCM.

What this pins:

  * the mirror is off unless `git.enabled: true` (it was on by default and
    wrote a plain-text copy of every event);
  * with a key, every line it writes is `ENC2:` AES-256-GCM, with a fresh
    nonce per line, and a wrong key or an altered line is an error, not
    garbage;
  * lines from 5.12.2 and earlier (`ENC:`, repeating-key XOR) still replay;
  * a key with no `cryptography` package writes nothing at all, rather than
    plain text the operator asked not to have;
  * a profile that already has a mirror and never set `git.enabled` is told,
    once, why the mirror stopped.
"""

import base64
import hashlib
import importlib.util
import json
import logging
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from engine import gitmirror as gm
from engine.config import Config
from engine.core import ChronicleCore
from engine.gitmirror import GitMirror
from engine.store import MemoryStore

HAVE_CRYPTO = importlib.util.find_spec("cryptography") is not None

HASHING = {"embeddings": {"model": "hashing"}}


class _Cfg(dict):
    def get(self, key, default=None):
        return dict.get(self, key, default)


def _old_xor_line(text, secret):
    """A line exactly as 5.12.2's `_encrypt_payload` wrote it."""
    key = hashlib.blake2b(secret.encode("utf-8"), digest_size=32).digest()
    raw = text.encode("utf-8")
    return "ENC:" + base64.b64encode(bytes(b ^ key[i % 32] for i, b in enumerate(raw))).decode()


def _queue(store, n, day="2026-12-01"):
    conn = store._conn()
    for i in range(1, n + 1):
        eid = "ev_%08d%056d" % (i, 0)
        stamp = "%sT10:00:%02d.000Z" % (day, i)
        conn.execute(
            "INSERT INTO events(event_id,seq,type,payload,parents,actor,owner,trust_level,"
            "session_id,occurred_at,recorded_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (eid, i, "observed", '{"text": "secret %d"}' % i, "[]", "user", "default", 2,
             "s1", stamp, stamp))
        conn.execute("INSERT INTO git_queue(event_id, created_at) VALUES(?, ?)", (eid, stamp))
    conn.execute("UPDATE meta SET value=? WHERE key='event_seq'", (str(n),))
    conn.commit()


class _TmpCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="chron_mirror_crypto_")
        self.addCleanup(shutil.rmtree, self.root, True)
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CHRONICLE_GIT_ENCRYPTION_KEY", None)

    def store(self):
        store = MemoryStore(os.path.join(self.root, "chronicle.db"))
        self.addCleanup(store.close)
        return store

    def lines(self, repo):
        out = []
        for fp in sorted((Path(repo) / "events").rglob("*.jsonl")):
            out += [ln for ln in fp.read_text(encoding="utf-8").splitlines() if ln]
        return out


class TestMirrorIsOptIn(_TmpCase):
    def test_config_default_is_off(self):
        self.assertIs(Config({}).get("git.enabled"), False)

    def test_mirror_without_the_key_is_off(self):
        mirror = GitMirror(None, _Cfg(), repo=os.path.join(self.root, "m"))
        self.assertFalse(mirror.enabled)
        self.assertEqual(mirror.flush(), 0)
        self.assertFalse(os.path.exists(os.path.join(self.root, "m")))

    def test_core_queues_nothing_by_default(self):
        home = os.path.join(self.root, "home")
        core = ChronicleCore(home, dict(HASHING))
        self.addCleanup(core.close)
        self.assertFalse(core.gitmirror.enabled)
        self.assertFalse(core.store.queue_git)


@unittest.skipUnless(HAVE_CRYPTO, "cryptography is not installed")
class TestAesGcmLines(_TmpCase):
    def mirror(self, secret="a long random secret", **cfg):
        cfg.setdefault("git.enabled", True)
        cfg.setdefault("git.encryption_key", secret)
        return GitMirror(None, _Cfg(cfg), repo=os.path.join(self.root, "m"))

    def test_round_trip_with_a_fresh_nonce_per_line(self):
        m = self.mirror()
        line = '{"event_id": "ev_1", "payload": "sensitive"}'
        a, b = m._encrypt_payload(line), m._encrypt_payload(line)
        self.assertTrue(a.startswith("ENC2:"))
        self.assertNotEqual(a, b)
        self.assertNotIn("sensitive", a)
        self.assertEqual(m._decrypt_payload(a), line)
        self.assertEqual(m._decrypt_payload(b), line)

    def test_wrong_key_is_an_error(self):
        enc = self.mirror("right")._encrypt_payload('{"a": 1}')
        with self.assertRaises(ValueError):
            self.mirror("wrong")._decrypt_payload(enc)

    def test_an_altered_line_is_an_error(self):
        m = self.mirror()
        enc = m._encrypt_payload('{"a": 1}')
        raw = bytearray(base64.b64decode(enc[5:]))
        raw[-1] ^= 1
        with self.assertRaises(ValueError):
            m._decrypt_payload("ENC2:" + base64.b64encode(bytes(raw)).decode())

    def test_an_encrypted_line_without_a_key_is_an_error(self):
        enc = self.mirror()._encrypt_payload('{"a": 1}')
        bare = GitMirror(None, _Cfg({"git.enabled": True}), repo=os.path.join(self.root, "m"))
        with self.assertRaises(ValueError):
            bare._decrypt_payload(enc)

    def test_the_host_secret_wins_over_the_config_key(self):
        os.environ["CHRONICLE_GIT_ENCRYPTION_KEY"] = "from-host"
        enc = self.mirror("from-config")._encrypt_payload('{"a": 1}')
        os.environ.pop("CHRONICLE_GIT_ENCRYPTION_KEY")
        self.assertEqual(self.mirror("from-host")._decrypt_payload(enc), '{"a": 1}')

    def test_old_xor_lines_still_replay(self):
        line = '{"event_id": "ev_old", "payload": "from 5.12.2"}'
        m = self.mirror("old-key")
        with self.assertLogs("chronicle.gitmirror", logging.WARNING) as logs:
            self.assertEqual(m._decrypt_payload(_old_xor_line(line, "old-key")), line)
            m._decrypt_payload(_old_xor_line(line, "old-key"))
        self.assertEqual(len(logs.records), 1)
        self.assertIn("XOR", logs.output[0])

    def test_flush_writes_only_encrypted_lines_and_they_replay(self):
        store = self.store()
        _queue(store, 4)
        m = GitMirror(store, _Cfg({"git.enabled": True, "git.encryption_key": "k" * 40}),
                      repo=os.path.join(self.root, "m"))
        self.assertEqual(m.flush(), 4)
        lines = self.lines(m.repo)
        self.assertEqual(len(lines), 4)
        self.assertTrue(all(ln.startswith("ENC2:") for ln in lines))
        self.assertFalse(any("secret" in ln for ln in lines))
        replayed = []
        self.assertEqual(m.replay_from_disk(replayed.append), 4)
        self.assertEqual([json.loads(e["payload"])["text"] for e in replayed],
                         ["secret 1", "secret 2", "secret 3", "secret 4"])


class TestKeyWithoutCryptographyWritesNothing(_TmpCase):
    def test_nothing_is_written_and_events_stay_queued(self):
        store = self.store()
        _queue(store, 3)
        m = GitMirror(store, _Cfg({"git.enabled": True, "git.encryption_key": "k"}),
                      repo=os.path.join(self.root, "m"))
        with mock.patch.object(gm, "_aesgcm_class", return_value=None), \
                self.assertLogs("chronicle.gitmirror", logging.WARNING) as logs:
            self.assertEqual(m.flush(), 0)
            self.assertEqual(m.flush(), 0)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("cryptography", logs.output[0])
        self.assertFalse(os.path.exists(os.path.join(self.root, "m", "events")))
        self.assertEqual(len(store.get_unflushed_git_events(limit=10)), 3)

    def test_without_a_key_lines_are_plain_json(self):
        store = self.store()
        _queue(store, 2)
        m = GitMirror(store, _Cfg({"git.enabled": True}), repo=os.path.join(self.root, "m"))
        with mock.patch.object(gm, "_aesgcm_class", return_value=None):
            self.assertEqual(m.flush(), 2)
        self.assertTrue(all(json.loads(ln)["event_id"] for ln in self.lines(m.repo)))


class TestUpgradeNotice(_TmpCase):
    def _home_with_old_mirror(self):
        home = os.path.join(self.root, "home")
        core = ChronicleCore(home, dict(HASHING, **{"git": {"enabled": True}}))
        repo = core.gitmirror.repo
        os.makedirs(os.path.join(repo, ".git"), exist_ok=True)
        core.close()
        return home

    def test_an_existing_mirror_that_stops_is_logged(self):
        home = self._home_with_old_mirror()
        with self.assertLogs("chronicle.core", logging.WARNING) as logs:
            core = ChronicleCore(home, dict(HASHING))
        self.addCleanup(core.close)
        self.assertTrue(any("off by default since 5.12.3" in m for m in logs.output))

    def test_an_explicit_false_is_not_logged(self):
        home = self._home_with_old_mirror()
        with mock.patch.object(logging.getLogger("chronicle.core"), "warning") as warn:
            core = ChronicleCore(home, dict(HASHING, **{"git": {"enabled": False}}))
        self.addCleanup(core.close)
        self.assertFalse(any("5.12.3" in str(c) for c in warn.call_args_list))


class TestReEnableBackfills(_TmpCase):
    def test_events_written_while_off_reach_the_mirror(self):
        home = os.path.join(self.root, "home")
        on = dict(HASHING, git={"enabled": True})
        core = ChronicleCore(home, on)
        core.initialize("s1", principal_id="assistant")
        core.capture.observe("My name is Pat", "ok", session_id="s1")
        core.gitmirror.flush()
        mirrored = core.store.count_rows("git_queue")
        core.close()

        core = ChronicleCore(home, dict(HASHING, git={"enabled": False}))
        core.initialize("s1", principal_id="assistant")
        core.capture.observe("I live in Denver", "ok", session_id="s1")
        events_now = core.store.count_rows("events")
        self.assertEqual(core.store.count_rows("git_queue"), mirrored)
        core.close()

        core = ChronicleCore(home, on)
        self.addCleanup(core.close)
        self.assertEqual(core.store.count_rows("git_queue"), events_now)
        self.assertGreater(core.store.git_lag(), 0)
        core.gitmirror.flush()
        self.assertEqual(core.store.git_lag(), 0)
        replayed = []
        core.gitmirror.replay_from_disk(replayed.append)
        self.assertEqual(sorted(e["event_id"] for e in replayed),
                         sorted(r[0] for r in core.store._conn().execute(
                             "SELECT event_id FROM events").fetchall()))


class TestRequireKey(_TmpCase):
    def test_no_key_writes_nothing_and_keeps_events_queued(self):
        store = self.store()
        _queue(store, 3)
        m = GitMirror(store, _Cfg({"git.enabled": True, "git.require_key": True}),
                      repo=os.path.join(self.root, "m"))
        with self.assertLogs("chronicle.gitmirror", logging.WARNING) as logs:
            self.assertEqual(m.flush(), 0)
            self.assertEqual(m.flush(), 0)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("require_key", logs.output[0])
        self.assertFalse(os.path.exists(os.path.join(self.root, "m", "events")))
        self.assertEqual(len(store.get_unflushed_git_events(limit=10)), 3)

    @unittest.skipUnless(HAVE_CRYPTO, "cryptography is not installed")
    def test_with_a_key_it_writes_encrypted_lines(self):
        store = self.store()
        _queue(store, 2)
        m = GitMirror(store, _Cfg({"git.enabled": True, "git.require_key": True,
                                   "git.encryption_key": "k" * 40}),
                      repo=os.path.join(self.root, "m"))
        self.assertEqual(m.flush(), 2)
        self.assertTrue(all(ln.startswith("ENC2:") for ln in self.lines(m.repo)))


if __name__ == "__main__":
    unittest.main()
