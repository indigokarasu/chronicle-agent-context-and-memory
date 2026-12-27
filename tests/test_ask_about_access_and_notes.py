"""Two engine rules: ask_about returns connected-source records only to those who may read
the source, and two different notes about one subject are two notes. Data is made up."""

import json
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from _tmp_support import temp_home

from engine.core import ChronicleCore


class TestAskAboutAccess(unittest.TestCase):
    def setUp(self):
        self.home = temp_home()
        for name in ("open", "closed"):
            c = sqlite3.connect(Path(self.home) / (name + ".db"))
            c.execute("CREATE TABLE mail(id INTEGER PRIMARY KEY, subject TEXT)")
            c.execute("INSERT INTO mail VALUES(1, ?)", ("%s letter about pottery" % name,))
            c.commit()
            c.close()
        only_desk = json.dumps({"mode": "owner_only", "allow": ["desk"]})
        self.core = ChronicleCore(self.home, {
            "embeddings": {"model": "hashing"}, "db_path": str(Path(self.home) / "c.db"),
            "mentions": {"entity_sources": [{"id_prefix": "closed:"}]},
            "federation": {"local_dbs": [
                {"name": "open", "path": str(Path(self.home) / "open.db"), "table": "mail", "id_column": "id",
                 "name_column": "subject", "content_columns": ["subject"]},
                {"name": "closed", "path": str(Path(self.home) / "closed.db"), "table": "mail", "id_column": "id",
                 "name_column": "subject", "content_columns": ["subject"], "read_acl": only_desk}]}})
        self.addCleanup(self.core.close)
        self.core.bind_capabilities()
        self.core.curation._task_federate_sweep({})
        self.core.capture.append("asserted", {"kind": "entity", "key": {"name": "Pat Testley", "type": "person"},
                                              "body": "Pat Testley", "source_event": "x"}, owner="default", actor="agent")
        self.pat = self.core.store._conn().execute("SELECT belief_id FROM entities WHERE name='Pat Testley'").fetchone()[0]
        c = self.core.store._conn()
        cols = [r[1] for r in c.execute("PRAGMA table_info(entity_mentions)")]
        for name in ("open", "closed"):
            row = {"entity_id": self.pat, "provider": name, "external_ref": "%s:1" % name, "role": "from", "method": "email"}
            use = [k for k in cols if k in row]
            c.execute("INSERT INTO entity_mentions(%s) VALUES(%s)" % (",".join(use), ",".join("?" * len(use))),
                      [row[k] for k in use])
        c.commit()

    def ask(self, principal, name="Pat Testley"):
        return json.dumps(json.loads(self.core.tools.dispatch(principal, "ask_about", {"entity": name})))

    def test_a_record_of_a_closed_source_reaches_only_those_it_names(self):
        self.assertIn("closed letter", self.ask("desk"))
        guest = self.ask("guest")
        self.assertIn("open letter", guest)
        self.assertNotIn("closed", guest)               # neither the record nor how many there are

    def test_a_record_found_by_its_own_name(self):
        self.assertIn("closed letter about pottery", self.ask("desk", "closed letter about pottery"))
        self.assertNotIn("closed:1", self.ask("guest", "closed letter about pottery"))


class TestNotes(unittest.TestCase):
    def setUp(self):
        self.core = ChronicleCore(temp_home(), {"embeddings": {"model": "hashing"}})
        self.addCleanup(self.core.close)

    def remember(self, **a):
        return json.loads(self.core.tools.dispatch("default", "remember", a))

    def bodies(self, table="notes", col="body"):
        return sorted(r[col] for r in self.core.store.query_beliefs(table, "status='active'", (), 50))

    def test_two_notes_about_one_subject_both_stay(self):
        self.remember(kind="note", entity="Pat Testley", content="Pat keeps bees")
        self.remember(kind="note", entity="Pat Testley", content="Pat plays the cello")
        self.assertEqual(self.bodies(), ["Pat keeps bees", "Pat plays the cello"])

    def test_the_same_note_twice_is_one(self):
        for _ in range(3):
            self.remember(kind="note", content="The boiler was serviced in May")
        self.assertEqual(self.bodies(), ["The boiler was serviced in May"])

    def test_a_named_procedure_is_still_updated_in_place(self):
        self.remember(kind="procedure", entity="water the plants", content="Every Monday")
        self.remember(kind="procedure", entity="water the plants", content="Every Tuesday")
        self.assertEqual(self.bodies("procedures"), ["Every Tuesday"])


if __name__ == "__main__":
    unittest.main()
