"""
Chronicle 5.12.4: two fixes that had only lived on one deployment.

  * Skill journals that were rotated and gzipped (`.gz`, `.gzip`) were read as
    UTF-8 text, failed, and were skipped. They are now read through gzip. A
    file with bytes that are not UTF-8 is read with U+FFFD in their place
    instead of being skipped, and a truncated gzip is skipped, not fatal.
  * The start-up busy timeout (5 s) can be raised with
    `store.init_busy_timeout_ms` for a large store shared with other
    processes. The default and the steady-state timeout are unchanged.
"""

import gzip
import logging
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from engine import curation
from engine.config import Config
from engine.store import BUSY_TIMEOUT_MS, INIT_BUSY_TIMEOUT_MS, MemoryStore


class _Capture:
    def __init__(self):
        self.calls = []

    def append(self, kind, payload, **kw):
        self.calls.append((kind, payload, kw))


class TestGzippedJournals(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="chron_journals_")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.dir = os.path.join(self.root, "journals")
        os.makedirs(self.dir)

    def ingest(self):
        worker = curation.CurationWorker.__new__(curation.CurationWorker)
        worker.core = types.SimpleNamespace(hermes_home=self.root, capture=_Capture())
        worker.cfg = Config({"sources": {"ocas_journals": {"paths": [self.dir]}}})
        worker.store = None
        worker._task_journal_ingest({})
        return {os.path.basename(p["source_ref"]): p["excerpt"]
                for _k, p, _kw in worker.core.capture.calls}

    def test_plain_and_gzipped_journals_are_both_read(self):
        Path(self.dir, "today.jsonl").write_text("plain entry\n", encoding="utf-8")
        with gzip.open(os.path.join(self.dir, "old.jsonl.gz"), "wt", encoding="utf-8") as fh:
            fh.write("rotated entry\n")
        with gzip.open(os.path.join(self.dir, "older.gzip"), "wt", encoding="utf-8") as fh:
            fh.write("older entry\n")
        got = self.ingest()
        self.assertEqual(got, {"today.jsonl": "plain entry\n",
                               "old.jsonl.gz": "rotated entry\n",
                               "older.gzip": "older entry\n"})

    def test_bytes_that_are_not_utf8_do_not_skip_the_file(self):
        Path(self.dir, "mixed.txt").write_bytes(b"caf\xe9 entry\n")
        self.assertEqual(self.ingest(), {"mixed.txt": "caf� entry\n"})

    def test_a_truncated_gzip_is_skipped_and_the_rest_still_read(self):
        whole = gzip.compress(b"x" * 10000)
        Path(self.dir, "broken.gz").write_bytes(whole[: len(whole) // 2])
        Path(self.dir, "fine.txt").write_text("fine\n", encoding="utf-8")
        self.assertEqual(self.ingest(), {"fine.txt": "fine\n"})


    def test_corrupt_deflate_data_is_skipped_and_the_rest_still_read(self):
        whole = bytearray(gzip.compress(os.urandom(20000)))
        for i in range(20, 60):
            whole[i] ^= 0xFF
        Path(self.dir, "corrupt.gz").write_bytes(bytes(whole))
        Path(self.dir, "fine.txt").write_text("fine\n", encoding="utf-8")
        self.assertEqual(self.ingest(), {"fine.txt": "fine\n"})

    def test_only_the_head_is_kept(self):
        with gzip.open(os.path.join(self.dir, "big.gz"), "wt", encoding="utf-8") as fh:
            fh.write("a" * 3000 + "b" * 200000)
        got = self.ingest()["big.gz"]
        self.assertEqual(len(got), 4000)
        self.assertEqual(got, "a" * 3000 + "b" * 1000)


class TestInitBusyTimeout(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="chron_init_timeout_")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.store = MemoryStore(os.path.join(self.root, "chronicle.db"))
        self.addCleanup(self.store.close)

    def during_init(self):
        with self.store.init_busy_timeout() as conn:
            inside = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        after = self.store._conn().execute("PRAGMA busy_timeout").fetchone()[0]
        return inside, after

    def test_default_is_five_seconds_and_steady_state_is_restored(self):
        self.store.cfg = Config({})
        self.assertEqual(self.during_init(), (INIT_BUSY_TIMEOUT_MS, BUSY_TIMEOUT_MS))
        self.assertEqual(INIT_BUSY_TIMEOUT_MS, 5000)

    def test_without_a_config_the_default_applies(self):
        self.store.cfg = None
        self.assertEqual(self.during_init()[0], 5000)

    def test_whole_numbers_written_other_ways_are_accepted(self):
        for ok in (30000.0, "30000", " 30000 "):
            self.store.cfg = Config({"store": {"init_busy_timeout_ms": ok}})
            self.assertEqual(self.store.init_busy_timeout_ms(), 30000, ok)

    def test_the_setting_raises_the_start_up_wait_only(self):
        self.store.cfg = Config({"store": {"init_busy_timeout_ms": 30000}})
        self.assertEqual(self.during_init(), (30000, BUSY_TIMEOUT_MS))

    def test_a_bad_value_falls_back_with_one_warning(self):
        for bad in (0, -1, "soon", None, True, 1.5, float("inf"), float("nan")):
            self.store._bad_init_timeout_warned = False
            self.store.cfg = Config({"store": {"init_busy_timeout_ms": bad}})
            with self.assertLogs("chronicle.store", logging.WARNING) as logs:
                self.assertEqual(self.store.init_busy_timeout_ms(), 5000)
                self.assertEqual(self.store.init_busy_timeout_ms(), 5000)
            self.assertEqual(len(logs.records), 1, bad)


if __name__ == "__main__":
    unittest.main()
