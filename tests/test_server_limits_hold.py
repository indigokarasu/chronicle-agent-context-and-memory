"""The limits of the memory server and of connectors, in the cases a first version got wrong (5.13.1).

All data is made up."""

import json
import logging
import os
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import fixtures_connector as demo
from _tmp_support import temp_home
from test_memory_server import Base, Meaning, numpy

from chronicle_server import cli
from chronicle_server.settings import Settings
from chronicle_server.tables import TableConnector
from engine.conformance import check
from engine.connectors import hub_for
from engine.core import ChronicleCore
from engine.mask import mask, mask_all


class TestAccess(Base):
    def test_a_right_taken_away_is_gone_when_the_transport_read_the_list_first(self):
        m = self.memory()
        self.run_as(m, "phone", "memory_remember", content="The spare key is under the pot")
        self.assertTrue(self.run_as(m, "guest", "memory_search", query="spare key")["memories"])
        self.set_client("guest", reads=[])
        m.clients.refresh()                         # what both transports do before they let a client in
        self.assertEqual(self.run_as(m, "guest", "memory_search", query="spare key")["memories"], [])

    def test_an_index_built_anew_is_not_taken_for_the_old_one(self):
        m = self.memory()
        self.run_as(m, "phone", "memory_search", query="kiln")
        for f in m.index.folder.glob("index.db*"):
            f.unlink()
        m.settings.sources.reverse()                # the same row numbers now belong to the other source
        m.refresh()
        got = self.run_as(m, "phone", "memory_search", query="bees kiln library")["memories"]
        self.assertEqual({r["source"] for r in got}, {"letters"})

    def test_a_hidden_word_cut_in_two_still_hides_the_record(self):
        with sqlite3.connect(self.letters) as c:
            c.execute("INSERT INTO letters VALUES(9,'Marker','%s','2026-02-04','work',NULL)" % ("x" * 898 + "payroll" + "y" * 20))
        c.close()
        m = self.memory()
        self.assertTrue(self.run_as(m, "desk", "memory_search", query="Marker")["memories"])
        self.set_client("desk", hide={"letters": ["payroll"]})
        self.assertEqual([r for r in self.run_as(m, "desk", "memory_search", query="Marker")["memories"]
                          if r.get("title") == "Marker"], [])

    def test_a_connector_for_named_agents_is_closed_to_the_one_that_started_the_session(self):
        home = Path(temp_home())
        (home / "people.json").write_text(json.dumps(demo.ROWS), encoding="utf-8")
        core = ChronicleCore(str(home), {"embeddings": {"model": "hashing"}, "federation": {"connectors": [
            {"name": "demo", "path": demo.__file__, "options": {"data": str(home / "people.json")},
             "read_acl": json.dumps({"mode": "owner_only", "allow": ["desk"]})}]}})
        self.addCleanup(core.close)
        core.bind_capabilities()
        core.set_active_principal("guest")
        for who, sees in (("guest", False), ("desk", True)):
            r = json.loads(core.tools.dispatch(who, "connector_read", {"connector": "demo", "query": "library"}))
            self.assertEqual("records" in r, sees)


class TestSaving(Base):
    def test_the_same_words_about_two_people_are_two_memories(self):
        m = self.memory()
        one, two = (self.run_as(m, "desk", "memory_remember", content="oolong", subject=who, attribute="favorite_tea")["belief_id"]
                    for who in ("Pat", "Robin"))
        self.assertNotEqual(one, two)
        self.assertEqual(m.core.store.find_belief(two)[1]["entity_id"], "Robin")
        a, b = (self.run_as(m, "desk", "memory_remember", content="Likes the early train", subject=who)["belief_id"]
                for who in ("Pat", "Robin"))
        self.assertEqual([m.core.store.find_belief(x)[1]["subject"] for x in (a, b)], ["Pat", "Robin"])

    def test_a_fact_kept_as_a_draft_is_not_called_unsaved(self):
        m = self.memory()
        first = self.run_as(m, "desk", "memory_remember", content="oolong", subject="user", attribute="favorite_tea")["belief_id"]
        with m.core.store.transaction() as c:
            c.execute("UPDATE facts SET confidence=1.0 WHERE belief_id=?", (first,))
        r = self.run_as(m, "desk", "memory_remember", content="mint", subject="user", attribute="favorite_tea")
        self.assertEqual((r.get("error"), r["status"]), (None, "conflict_recorded"))
        self.assertEqual(m.core.store.find_belief(r["belief_id"])[1]["value"], "mint")

    def test_two_stores_in_one_folder_have_their_own_proposals(self):
        class Core:
            def __init__(self, path):
                self.store = mock.Mock(db_path=path)
        a, b, again = (hub_for(Core(p)).queue.path for p in ("/data/a.db", "/data/b.db", "/data/a.db"))
        self.assertNotEqual(a, b)
        self.assertEqual(a, again)


class TestMask(unittest.TestCase):
    def test_a_long_word_takes_no_time(self):
        started = time.time()
        for text in ("a" * 100_000, "a_" * 50_000, "A1" * 50_000):
            mask(text)
        self.assertLess(time.time() - started, 20)
        self.assertIn("hidden", mask("SERVICE_API_KEY=abcdef0123456789abcd"))

    def test_a_short_code_and_a_secret_inside_an_id_field(self):
        self.assertEqual(mask("4821#"), "«hidden: PIN or door code»#")
        r = mask_all({"id": "p1", "ref": {"text": "password: example123"}, "next": ["password: example123"]})
        self.assertEqual(r["id"], "p1")
        self.assertNotIn("example123", json.dumps(r))


class TestSearch(Base):
    @unittest.skipUnless(numpy, "numpy is not installed: search goes by words only")
    def test_another_model_under_the_old_name_leaves_no_old_vector_in_use(self):
        m = self.memory(meaning=True)
        self.run_as(m, "desk", "memory_remember", content="Oolong is the favourite drink")
        self.run_as(m, "desk", "memory_search", query="crockery")
        gen = m.index.cached["key"]
        tag = Meaning.model
        count = "SELECT count(*) FROM memory_vectors WHERE model=?"
        self.assertEqual(m.core.store._conn().execute(count, (tag,)).fetchone()[0], 1)
        e = m.core.embedder
        e.embed = lambda text: [0.0, 1.0, 0.0, 0.0, 0.0]
        with self.assertLogs("chronicle.server", "WARNING"):
            m.refresh()
        self.assertEqual(m.core.store._conn().execute(count, (tag,)).fetchone()[0], 0)
        self.assertIsNone(m.recall._memories(tag)[1])
        with m.index.reader() as c:
            self.assertNotEqual(m.index.loaded(c, tag)["key"], gen)

    def test_new_rows_that_wait_in_the_wal_file_count(self):
        db = self.home / "wal.db"
        w = sqlite3.connect(db)
        self.addCleanup(w.close)
        w.execute("PRAGMA journal_mode=WAL")
        w.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT, changed TEXT, made TEXT)")
        w.executemany("INSERT INTO t VALUES(?,?,'2026-01-01','2025-06-01')", [(i, "n%d" % i) for i in range(120)])
        w.commit()
        w.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.write({**self.config, "sources": [{"name": "t", "path": "wal.db", "table": "t", "id_column": "id",
                                                "title_column": "name", "columns": ["name"], "date_column": "changed", "created_column": "made"}]})
        t = TableConnector(Settings.load(self.home).sources[0])
        self.assertEqual(t.get("5")["when"], "2025-06-01")
        w.execute("UPDATE t SET changed='2026-05-05'")
        w.commit()
        self.assertEqual(t.get("5")["when"], "2025-06-01")      # again a day on which everything was touched

    def test_port_zero_is_a_port(self):
        for name in ("chronicle", "engine", "chronicle.config", "chronicle.server"):      # main() sets these
            log = logging.getLogger(name)
            self.addCleanup(log.setLevel, log.level)
        with mock.patch("chronicle_server.http_transport.make_server", side_effect=RuntimeError) as made, \
                self.assertRaises(RuntimeError):
            cli.main(["--home", str(self.home), "serve", "--port", "0"])
        self.assertEqual(made.call_args[0][1]["port"], 0)


class TestConformance(unittest.TestCase):
    def test_a_connector_that_can_only_search_is_checked_too(self):
        class Search:
            rows = [{"id": "1", "type": "letter", "title": "Pottery fair"}]

            def describe(self):
                return {"interface": 1, "name": "s", "version": "1", "title": "S", "about": "Letters.",
                        "record_types": ["letter"], "supports": ["describe", "health", "get", "search"]}

            def health(self):
                return {"ok": True, "as_of": "2026-01-01"}

            def get(self, id):
                return next((r for r in self.rows if r["id"] == id), None)

            def search(self, query, limit=20, type=None):
                return [r for r in self.rows if query.lower().split()[0] in r["title"].lower()][:limit]
        self.assertEqual(check(lambda o: Search(), query="pottery"), [])
        self.assertIn("--query", check(lambda o: Search())[0])
        Search.get = lambda self, id: None
        self.assertIn("get('1')", check(lambda o: Search(), query="pottery")[0])

    def test_the_demo_lists_a_renamed_record_again(self):
        home = Path(temp_home())
        (home / "d.json").write_text(json.dumps(demo.ROWS), encoding="utf-8")
        d = demo.connector({"data": str(home / "d.json")})
        end = d.changes()["next"]
        d.act("rename", {"id": "p1", "to": "Pat Newname"})
        self.assertEqual([r["title"] for r in d.changes(end)["records"]], ["Pat Newname"])


if __name__ == "__main__":
    os.environ.setdefault("PYTHONHASHSEED", "0")
    unittest.main()
