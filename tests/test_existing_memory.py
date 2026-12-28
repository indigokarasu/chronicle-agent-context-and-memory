"""`chronicle_server use`: a new install opens a memory that is already there (chronicle_server/existing.py).

What must hold: nothing saved is lost, there is a copy from before, the vectors stay those of the model that
made them, and the agent can read what others saved. No test opens a socket. All data is made up."""

import io
import json
import logging
import os
import sqlite3
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from _tmp_support import temp_home

from chronicle_server import cli, clients, existing
from chronicle_server.memory import Memory
from chronicle_server.settings import Settings, SettingsError
from engine import embeddings as emb
from engine.core import ChronicleCore
from engine.store import SCHEMA_VERSION

FACTS = ["The boiler is serviced every March", "The spare key is with the neighbour in flat 4", "Project Heron uses a blue logo"]
URL = "http://localhost:11434/v1"
NOMIC = "nomic-embed-text[prefixed]"


class TestExistingMemory(unittest.TestCase):
    def setUp(self):
        self.dir = Path(temp_home()).resolve()
        self.home = self.dir / "new"
        self.db = self.old(self.dir / "old" / "chronicle.db")

    def old(self, db, tag=NOMIC, width=768):
        """a memory that Hermes and another agent saved to, with vectors of a real model"""
        db.parent.mkdir(parents=True)
        core = ChronicleCore(str(db.parent), {"db_path": str(db), "embeddings": {"model": "hashing"}})
        for i, f in enumerate(FACTS):
            core.tools.dispatch("default" if i % 2 else "hermes", "remember", {"content": f})
        core.close()
        c = sqlite3.connect(db)
        if tag:
            for t in emb.VECTOR_TABLES:
                c.execute("UPDATE %s SET model=?, embedding=? WHERE embedding IS NOT NULL" % t, (tag, emb.pack([0.01] * width)))
        c.commit()
        self.assertEqual(c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
        c.close()
        return db

    def vectors(self, db):
        c = sqlite3.connect(db)
        try:
            return dict(c.execute("SELECT belief_id, model || length(embedding) FROM memory_vectors"))
        finally:
            c.close()

    def use(self, db=None, client="claude", own_copy=False, servers=None):
        return "\n".join(existing.use(self.home, db or self.db, client, own_copy, emb.StaticProbe(servers or {})))

    def config(self):
        return json.loads((self.home / "config.json").read_text(encoding="utf-8"))

    def memory(self, servers=None):
        m = Memory(Settings.load(self.home), embedder_probe=emb.StaticProbe(servers or {}))
        self.addCleanup(lambda: m.closed.is_set() or m.close())
        return m

    def texts(self, m, name="claude"):
        return sorted(x["text"] for x in m.run(m.clients.by_id[name], "memory_list", {})["memories"])

    def test_everything_is_there_and_a_copy_is_kept(self):
        before = self.db.read_bytes()
        said = self.use()
        self.assertEqual(self.db.read_bytes(), before)                  # `use` itself writes nothing to it
        (kept,) = (self.home / "backups").glob("chronicle-*.db")
        self.assertIn(str(kept), said)
        self.assertEqual((kept.stat().st_mode & 0o077, self.vectors(kept)), (0, self.vectors(self.db)))
        m = self.memory()
        self.assertEqual(self.texts(m), sorted(FACTS))
        found = m.run(m.clients.by_id["claude"], "memory_search", {"query": "boiler serviced"})["memories"]
        self.assertEqual(found[0]["text"], FACTS[0])
        r = m.run(m.clients.by_id["claude"], "memory_correct", {"belief_id": found[0]["belief_id"], "new_value": "The boiler is serviced every May"})
        self.assertNotIn("error", r)
        self.assertIn("The boiler is serviced every May", self.texts(m))

    def test_the_model_that_made_the_vectors_stays_in_use(self):
        said = self.use(servers={URL: {"models": ["some-chat-model", "nomic-embed-text:latest"], "dimensions": 768}})
        self.assertIn("nomic-embed-text:latest at " + URL, said)
        self.assertEqual(self.config()["engine"]["embeddings"],
                         {"model": "nomic-embed-text:latest", "dimensions": 768, "task_prefixes": True, "base_url": URL})

    def test_a_model_with_words_of_its_own_gets_them(self):
        seen = {("embeddinggemma", True, 768): 3}
        self.assertEqual(existing.embeddings_for(seen, probe=emb.StaticProbe({}))[0]["task_prefixes"], "embeddinggemma")
        self.assertIs(existing.embeddings_for({("embeddinggemma", False, 768): 3}, probe=emb.StaticProbe({}))[0]["task_prefixes"], False)
        self.assertIs(existing.embeddings_for({("nomic-embed-text", True, 768): 3}, probe=emb.StaticProbe({}))[0]["task_prefixes"], True)

    def test_no_other_model_takes_its_place(self):
        other = {URL: {"models": ["mxbai-embed-large"], "dimensions": 1024}}
        self.assertIn("search goes by words until it does", self.use(servers=other))
        self.assertEqual(self.config()["engine"]["embeddings"], {"model": "nomic-embed-text", "dimensions": 768, "task_prefixes": True})
        before = self.vectors(self.db)
        m = self.memory(other)
        m.core.health.run()
        m.core.tick()
        m.close()
        self.assertEqual(self.vectors(self.db), before)

    def test_a_model_of_the_same_name_and_another_size_is_not_used(self):
        self.use(servers={URL: {"models": ["nomic-embed-text"], "dimensions": 256}})
        self.assertNotIn("base_url", self.config()["engine"]["embeddings"])

    def test_the_address_in_the_settings(self):
        """is kept when nothing answers there now, and dropped when another model does"""
        cli.set_up(self.home, "claude")
        mine = "http://127.0.0.1:9999/v1"
        for servers, kept in (({}, mine), ({mine: {"models": ["mxbai-embed-large"]}}, None)):
            (self.home / "config.json").write_text(json.dumps(
                {**self.config(), "db": "chronicle.db", "engine": {"embeddings": {"model": "auto", "base_url": mine}}}), encoding="utf-8")
            self.use(servers=servers)
            self.assertEqual(self.config()["engine"]["embeddings"].get("base_url"), kept)

    def test_a_path_set_by_hand_does_not_lose_the_vectors_either(self):
        cli.set_up(self.home, "claude")
        (self.home / "config.json").write_text(json.dumps({**self.config(), "db": str(self.db)}), encoding="utf-8")
        before = self.vectors(self.db)
        with self.assertLogs("chronicle.server", "WARNING") as log:
            m = self.memory()
        self.assertIn("nomic-embed-text", log.output[0])
        m.core.health.run()
        for _ in range(3):
            m.core.tick()
        m.close()
        self.assertEqual(self.vectors(self.db), before)

    def test_word_vectors_and_none_at_all(self):
        db = self.old(self.dir / "words" / "chronicle.db", tag=None)
        self.use(db)
        self.assertEqual(self.config()["engine"]["embeddings"], {"model": "hashing", "dimensions": 768})
        c = sqlite3.connect(db)
        for t in emb.VECTOR_TABLES:
            c.execute("DELETE FROM " + t)
        c.commit()
        c.close()
        self.home = self.dir / "second"
        self.assertIn("no embeddings", self.use(db))
        self.assertEqual(self.config()["engine"]["embeddings"], {"model": "hashing"})

    def test_settings_and_agents_that_were_there_stay(self):
        cli.set_up(self.home, "codex")
        cli.set_up(self.home, "claude")
        (self.home / "config.json").write_text(json.dumps({**self.config(), "title": "Mine", "refresh_minutes": 5}), encoding="utf-8")
        m = self.memory()
        m.run(m.clients.by_id["codex"], "memory_remember", {"content": "Saved before the change"})
        m.close()
        said = self.use()
        self.assertIn("What this folder held until now, 1 memory, is still in %s" % (self.home / "chronicle.db"), said)            # what it held is not merged, and not gone
        self.assertTrue((self.home / "chronicle.db").exists())
        self.assertEqual((self.config()["title"], self.config()["refresh_minutes"]), ("Mine", 5))
        self.assertEqual(len(list((self.home / "backups").glob("config-*.json"))), 1)
        who = clients.read(self.home / "clients.json")
        self.assertEqual((who["claude"]["reads"], who["claude"]["can_change"], who["codex"]["reads"]), (["*"], "any", []))
        self.assertIn("already", self.use(client="codex"))              # another agent, the same memory
        self.assertEqual(clients.read(self.home / "clients.json")["codex"]["reads"], ["*"])
        self.assertEqual(len(list((self.home / "backups").iterdir())), 2)
        for change, says, after in (({"enabled": False}, None, None), ({"access": "read"}, "can now find all of them", "own")):
            who = clients.read(self.home / "clients.json")
            who["codex"] = {"id": "codex", "access": "write", "reads": [], "sources": [], "can_change": "own", "enabled": True, **change}
            clients.save(self.home / "clients.json", who)
            if not says:
                with self.assertRaisesRegex(SettingsError, "switched off"):
                    self.use(client="codex")
                continue
            self.assertIn(says, self.use(client="codex"))
            self.assertEqual(clients.read(self.home / "clients.json")["codex"]["can_change"], after)

    def test_a_copy_leaves_the_original_alone(self):
        before = self.db.read_bytes()
        self.use(own_copy=True)
        self.assertNotEqual(self.config()["db"], str(self.db))
        m = self.memory()
        m.run(m.clients.by_id["claude"], "memory_remember", {"content": "Only in the copy"})
        self.assertEqual(self.texts(m), sorted([*FACTS, "Only in the copy"]))
        m.close()
        self.assertEqual(self.db.read_bytes(), before)

    def test_a_memory_that_hermes_uses(self):
        db = self.old(self.dir / ".hermes" / "commons" / "db" / "chronicle" / "chronicle.db")
        self.use(db)
        self.assertIs(self.config()["maintenance"], False)              # Hermes looks after it
        self.use()                                                      # and away from Hermes again
        self.assertIs(self.config()["maintenance"], True)
        c = sqlite3.connect(db)
        c.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION - 1),))
        c.commit()
        c.close()
        self.home = self.dir / "second"
        with self.assertRaisesRegex(SettingsError, "Update Chronicle in Hermes first, or add --copy"):
            self.use(db)
        self.assertFalse((self.home / "config.json").exists())
        self.use(db, own_copy=True)
        self.assertNotIn("maintenance", self.config())

    def test_what_is_refused_changes_nothing(self):
        cli.set_up(self.home, "claude")
        before = self.config()
        text, other, newer, bad = (self.dir / n for n in ("text.db", "other.db", "newer.db", "bad.db"))
        text.write_text("not a database, only some text that is long enough")
        c = sqlite3.connect(other)
        c.execute("CREATE TABLE events(id)")
        c.commit()
        c.close()
        newer.write_bytes(self.db.read_bytes())
        c = sqlite3.connect(newer)
        c.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION + 1),))
        c.commit()
        c.close()
        whole = bytearray(self.db.read_bytes())
        whole[len(whole) // 2:len(whole) // 2 + 40000] = b"\xff" * 40000
        bad.write_bytes(whole)
        for f, why in ((text, "cannot be read|not a Chronicle"), (other, "not a Chronicle memory"), (newer, "newer version"), (bad, "damaged|cannot be read|could not be copied")):
            with self.assertRaisesRegex(SettingsError, why):
                self.use(f)
        with mock.patch.object(existing.shutil, "disk_usage", return_value=mock.Mock(free=1000)), \
                self.assertRaisesRegex(SettingsError, "disk"):
            self.use()
        self.assertEqual((self.config(), list((self.home / "backups").glob("*")) if (self.home / "backups").exists() else []), (before, []))

    def test_the_command(self):
        self.addCleanup(emb.set_default_probe, emb.default_probe())
        emb.set_default_probe(emb.NullProbe())
        for name in (None, "chronicle.config", "chronicle.server"):     # the command sets how much each of them logs
            log = logging.getLogger(name)
            self.addCleanup(log.setLevel, log.level)

        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err), \
                    mock.patch.dict(os.environ, {"HERMES_HOME": str(self.dir / ".hermes"), "CHRONICLE_SERVER_HOME": str(self.home)}):
                code = cli.main(["--home", str(self.home), *args])
            return code, out.getvalue() + err.getvalue()
        self.assertIn("No Chronicle memory in the usual places", run("use")[1])
        db = self.old(self.dir / ".hermes" / "profiles" / "work" / "commons" / "db" / "chronicle" / "chronicle.db")
        self.assertRegex(run("use")[1], r"%s\n +3 memories, last change 20\d\d-" % db)
        self.assertIn("--client NAME", run("use", str(self.db))[1])
        cli.set_up(self.home, "claude")
        code, out = run("use", str(self.db.parent))                     # the folder is enough, and so is the only agent
        self.assertEqual((code, self.config()["db"]), (0, str(self.db)), out)
        self.assertEqual(run("use", str(self.dir / "nothing"))[0], 2)


if __name__ == "__main__":
    unittest.main()
