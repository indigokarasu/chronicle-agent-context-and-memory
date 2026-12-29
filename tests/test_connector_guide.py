"""The examples in docs/connectors.md work as they are printed there."""
import re
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from _tmp_support import temp_home  # noqa: E402

from engine.conformance import advice, check  # noqa: E402

LETTERS = [
    (1, "Pottery fair", "Stalls open at nine", "2026-02-01", "2026-02-01T09:00:00Z", "inbox", "fair"),
    (2, "Re: Pottery fair", "Bring the blue bowls", "2026-02-03", "2026-02-03T09:00:00Z", "inbox", "fair"),
    (3, "Boiler service", "Fakeville Heating comes on 12 March", "2026-01-10", "2026-02-04T09:00:00Z", None, None),
    (4, "Diary", "Nobody may read this", "2026-01-11", "2026-02-05T09:00:00Z", "Private", None),
]


class TestTheGuide(unittest.TestCase):
    def setUp(self):
        blocks = re.findall(r"```python\n(.*?)```", (ROOT / "docs" / "connectors.md").read_text(encoding="utf-8"), re.S)
        self.names = {}
        for b in blocks:
            if b.startswith('"""Letters') or b.startswith("class ChangedLetters"):
                exec(compile(b, "docs/connectors.md", "exec"), self.names)
        self.db = str(Path(temp_home()) / "letters.db")
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE letters(id INTEGER PRIMARY KEY, subject, note, sent, changed, box, thread)")
        c.execute("CREATE TABLE deleted_letters(id INTEGER PRIMARY KEY)")
        c.executemany("INSERT INTO letters VALUES(?,?,?,?,?,?,?)", LETTERS)
        c.execute("INSERT INTO deleted_letters VALUES(9)")
        c.commit()
        c.close()

    def test_the_complete_connector(self):
        make = self.names["connector"]
        self.assertEqual(check(make, {"db": self.db}), [])
        self.assertEqual(advice(make, {"db": self.db}), [])
        self.assertEqual(check(make, {"db": self.db, "skip_boxes": ["private"]}), [])
        c = make({"db": self.db, "skip_boxes": ["private"]})
        self.assertEqual([r["id"] for r in c.changes()["records"]], ["1", "2", "3"])
        self.assertEqual((c.get("4"), c.search("nobody")), (None, []))
        with self.assertRaises(ValueError):
            make({"db": self.db, "skip_box": ["private"]})

    def test_the_one_that_lists_what_changed(self):
        make = self.names["ChangedLetters"]
        self.assertEqual(check(make, {"db": self.db}), [])
        c = make({"db": self.db})
        first = c.changes(None, 100)
        self.assertEqual((len(first["records"]), first["deleted"], first["more"]), (4, ["9"], False))
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE letters SET note='Moved to Sunday', changed='2026-02-06T09:00:00Z' WHERE id=1")
        self.assertEqual([r["id"] for r in c.changes(first["next"], 100)["records"]], ["1"])


if __name__ == "__main__":
    unittest.main()
