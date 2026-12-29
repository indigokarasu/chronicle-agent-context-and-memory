"""`python3 -m chronicle_server source`: look at a store, connect it, turn it off. All data is made up."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import fixtures_connector as demo
from _tmp_support import temp_home

from chronicle_server import clients, sources
from chronicle_server.memory import Memory
from chronicle_server.settings import Settings, SettingsError
from engine.connectors import Hosted

ROOT = Path(__file__).parent.parent
CONNECTOR = "fixtures_connector.py"


class TestSource(unittest.TestCase):
    def setUp(self):
        self.home = Path(temp_home()) / "server"
        self.env = {**os.environ, "CHRONICLE_EMBED_MODEL": "hashing", "CHRONICLE_SERVER_HOME": str(self.home)}
        self.data = self.home.parent / "people.json"
        self.data.write_text(json.dumps(demo.ROWS), encoding="utf-8")
        self.options = json.dumps({"data": str(self.data)})

    def cli(self, *args, code=0):
        r = subprocess.run([sys.executable, str(ROOT / "chronicle_server"), *args], capture_output=True, text=True, env=self.env,
                           cwd=str(ROOT / "tests"))                    # so that a relative path is one from where the person stands
        self.assertEqual(r.returncode, code, r.stderr + r.stdout)
        return r.stdout if code == 0 else r.stderr

    def files(self):
        return {f: (self.home / f).read_text() for f in ("config.json", "clients.json")}

    def add(self, *more, code=0, name="people", options=None):
        return self.cli("source", "add", name, "--connector", CONNECTOR, "--options", options or self.options, *more, code=code)

    def test_look_connect_and_turn_off(self):
        said = self.cli("source", "try", "people", "--connector", CONNECTOR, "--options", self.options)
        for words in ("5 records, newest 2026-02-03", "3 person, 2 trip; 2026-01-01 to 2026-02-03", "2026-02-03  trip  Trip to Exampleton", "Nothing was written"):
            self.assertIn(words, said)
        self.assertEqual(said.count("\n2026-"), 3)
        self.assertFalse(self.home.exists())                    # not even the folder

        self.cli("init")
        self.cli("client", "add", "desk", "--write")
        said = self.add()
        self.assertIn("may be read by: desk", said)
        self.assertEqual(json.loads(self.files()["config.json"])["sources"],
                         [{"name": "people", "connector": str(ROOT / "tests" / CONNECTOR), "options": {"data": str(self.data)}}])
        self.assertEqual([(self.home / f).stat().st_mode & 0o777 for f in self.files()], [0o600] * 2)
        self.cli("refresh")
        found = ("call", "memory_search", '{"query": "who keeps bees"}', "--client", "desk")
        self.assertIn("Robin Samplewood", self.cli(*found))

        known = clients.read(self.home / "clients.json")
        known["desk"]["hide"] = {"people": ["library"]}
        clients.save(self.home / "clients.json", known)
        self.assertIn("is off", self.cli("source", "off", "people"))
        self.assertNotIn("Robin Samplewood", self.cli(*found))              # and the hide rule for it is still in order
        self.assertIn("people, OFF", self.cli("check"))
        self.cli("refresh")
        self.cli("source", "on", "people")
        self.assertNotIn("Robin Samplewood", self.cli(*found))              # its records had left the index
        self.cli("refresh")
        self.assertIn("Robin Samplewood", self.cli(*found))
        self.assertNotIn("Fakeville library", self.cli("call", "memory_search", '{"query": "Kim Mockford library"}', "--client", "desk"))
        self.assertIn("5 records", self.cli("source", "try", "people"))

    def test_secrets_stay_hidden_in_what_it_shows(self):
        self.data.write_text(json.dumps(demo.ROWS[:1]), encoding="utf-8")
        said = self.cli("source", "try", "people", "--connector", CONNECTOR, "--options", self.options)
        self.assertIn("Potter in Exampleton", said)
        self.assertNotIn("4821", said)

    def test_the_newest_of_one_day_and_what_the_owner_lets_show(self):
        rows = [{"id": "t%d" % n, "type": "trip", "title": "Trip %d" % n, "text": "Passport number: 123456789", "at": "2026-02-03T%02d:00:00" % (9 + n)} for n in range(4)]
        self.data.write_text(json.dumps(rows), encoding="utf-8")
        look = ("source", "try", "people", "--connector", CONNECTOR, "--options", self.options)
        said = self.cli(*look)
        self.assertEqual([w in said for w in ("Trip 0", "Trip 1", "Trip 2", "Trip 3", "123456789")], [False, True, True, True, False])
        self.assertIn("4 trip; 2026-02-03 to 2026-02-03", said)
        self.cli("init")
        config = json.loads(self.files()["config.json"])
        (self.home / "config.json").write_text(json.dumps({**config, "readable": ["passport"]}), encoding="utf-8")
        self.assertIn("123456789", self.cli(*look))

    def test_a_failure_does_not_show_what_the_connector_says(self):
        class Leaky(demo.Demo):
            def changes(self, since=None, limit=100):
                raise RuntimeError("no entry with key-4821")
        with mock.patch.object(sources, "_open", return_value=Hosted("people", Leaky({"data": str(self.data)}))), \
                self.assertRaises(SettingsError) as e:
            sources.look(self.home, "people", CONNECTOR, self.options)
        self.assertEqual(str(e.exception), "people could not list its records (RuntimeError)")

    def test_both_files_or_neither(self):
        self.cli("init")
        self.cli("client", "add", "desk")
        before = self.files()
        with mock.patch.object(clients, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            sources.add(self.home, "people", str(ROOT / "tests" / CONNECTOR), self.options, ["desk"])
        self.assertEqual(self.files(), before)
        self.assertIn("Added people", self.add("--client", "desk"))

    def test_a_mistake_changes_nothing(self):
        self.assertIn("run `init` first", self.add(code=2))
        self.cli("init")
        for name in ("desk", "phone"):
            self.cli("client", "add", name)
        before = self.files()
        for more, words in (((), "say which agents may read it"), (("--client", "tablet"), "no client is named tablet")):
            self.assertIn(words, self.add(*more, code=2))
        self.assertIn("not valid JSON", self.add("--client", "desk", options="{nope", code=2))
        self.assertIn("a JSON object", self.add("--client", "desk", options="[1]", code=2))
        self.assertIn("could not be loaded: KeyError", self.add("--client", "desk", options='{"dat": 1}', code=2))
        self.assertIn("was not added, because it cannot be read", self.add("--client", "desk", options='{"data": "/nowhere"}', code=2))
        self.assertIn("cannot be used as a name", self.add("--client", "desk", name="memory", code=2))
        self.assertIn("no such connector file", self.cli("source", "add", "x", "--connector", "nope.py", code=2))
        self.assertIn("needs --connector", self.cli("source", "add", "x", code=2))
        self.assertIn("no source is named", self.cli("source", "off", "x", code=2))
        self.assertIn("give --connector", self.cli("source", "try", "x", code=2))
        self.assertEqual(self.files(), before)
        self.add("--client", "desk")
        self.assertIn("named people already", self.add("--client", "desk", code=2))
        known = clients.read(self.home / "clients.json")
        self.assertEqual((known["desk"]["sources"], known["phone"]["sources"]), (["people"], []))

    def test_an_agent_that_reads_everything_needs_no_naming(self):
        self.cli("init")
        self.cli("client", "add", "desk", "--sources", "*")
        self.cli("client", "add", "phone")
        self.assertIn("may be read by: desk.", self.add())
        self.assertEqual(clients.read(self.home / "clients.json")["desk"]["sources"], ["*"])

    def test_a_server_from_before_leaves_the_new_source_alone(self):
        """A session that is still open refreshes by itself. It must not undo what was added or turned off since it started."""
        self.cli("init")
        self.cli("client", "add", "desk")
        self.add()
        self.cli("refresh")
        old = Memory(Settings.load(self.home))
        self.addCleanup(old.close)

        def found(name):
            r = json.loads(self.cli("call", "memory_search", json.dumps({"query": "potter", "source": name}), "--client", "desk"))
            return len(r["memories"])
        self.add(name="more")
        self.cli("refresh")
        self.assertGreater(found("more"), 0)
        self.assertEqual(old.refresh()["problems"], [])
        self.assertGreater(found("more"), 0)
        self.cli("source", "off", "people")
        self.cli("refresh")
        self.assertNotIn("people", old.refresh()["sources"])
        with old.index.reader() as c:
            self.assertEqual([r[0] for r in c.execute("SELECT DISTINCT source FROM docs")], ["more"])

    def test_a_server_from_before_leaves_what_was_set_up_another_way_alone(self):
        self.cli("init")
        self.cli("client", "add", "desk")
        self.add()
        self.cli("refresh")
        old, f = Memory(Settings.load(self.home)), self.home / "config.json"
        self.addCleanup(old.close)
        self.assertEqual(old.refresh()["problems"], [])

        def rows():
            with old.index.reader() as c:
                return c.execute("SELECT rid, hash, model FROM docs ORDER BY n").fetchall()
        config = json.loads(f.read_text())
        config["sources"][0]["passages"] = 3
        config["engine"] = {"embeddings": {"model": "hashing", "dimensions": 64}}
        f.write_text(json.dumps(config))
        self.cli("refresh")
        now, r = rows(), old.refresh()
        self.assertEqual(rows(), now)
        self.assertEqual(len(r["problems"]), 2)
        self.assertNotIn("vectors", r)
        self.assertTrue(all("Restart it" in p for p in r["problems"]))
        f.write_text("{")                                   # half written: nothing is taken out because of that
        r = old.refresh()
        self.assertEqual((r["problems"], len(rows())), ([], len(now)))

    def test_a_line_on_how_complete_it_is(self):
        self.assertEqual(sources.in_words({"ok": True, "records": 132, "coverage": {"without_text": 146, "from": "2015-05-20", "cut": 210}}),
                         "132 records, from 2015-05-20, 210 cut, 146 without text")
        self.assertEqual(sources.in_words({"ok": True, "records": 5}), "5 records")
        self.assertEqual(sources.in_words({"ok": False}), "NOT READABLE")


if __name__ == "__main__":
    unittest.main()
