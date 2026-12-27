"""A search is a read: it must work on a connection that cannot write (5.13.0).

Search logs each query (retrieval_log, search_misses) for calibration. On a read-only
connection that write failed and took the search down with it.
"""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.store import MemoryStore  # noqa: E402
from _tmp_support import temp_home  # noqa: E402


class TestLoggingOnAReadOnlyConnection(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(os.path.join(temp_home(), "chronicle.db"))
        self.addCleanup(self.store.close)

    def count(self):
        c = self.store._conn()
        return [c.execute("SELECT count(*) FROM " + t).fetchone()[0] for t in ("retrieval_log", "search_misses")]

    def test_the_log_is_skipped_and_nothing_fails(self):
        self.store.log_retrieval("bees", "general", 0.5)
        self.store._conn().execute("PRAGMA query_only=1")
        self.store.log_retrieval("bees", "general", 0.5)
        self.store.log_miss("bees", "general", 0.1)
        self.assertEqual(self.count(), [1, 0])
        self.store._conn().execute("PRAGMA query_only=0")
        self.store.log_miss("bees", "general", 0.1)
        self.assertEqual(self.count(), [1, 1])

    def test_any_other_failure_still_shows(self):
        self.store._conn().execute("DROP TABLE search_misses")
        with self.assertRaises(sqlite3.OperationalError):
            self.store.log_miss("bees", "general", 0.1)


if __name__ == "__main__":
    unittest.main()
