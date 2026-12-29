"""The memory server (chronicle_server/, docs/server.md): limits per client, search, refresh, both transports.

No test opens a socket: the HTTP handler is driven over in-memory files, stdio through pipes.
All data is made up."""

import io
import json
import logging
import os
import random
import re
import shlex
import sqlite3
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import fixtures_connector as demo
from _tmp_support import temp_home

from chronicle_server import cli, clients, recall
from chronicle_server.http_transport import handler_for, host_name
from chronicle_server.memory import Memory
from chronicle_server.protocol import LEGACY, MODERN, VERSION_KEY, Protocol
from chronicle_server.recall import Recall, terms
from chronicle_server.settings import Settings, SettingsError
from chronicle_server.sync import vectors
from chronicle_server.tables import TableConnector, day
from engine.conformance import check

try:
    import numpy
except ImportError:
    numpy = None

ROOT = Path(__file__).parent.parent
LETTERS = [
    (1, "Pottery fair", "Stalls open at nine, bring the blue bowls", "2026-02-01", "work", None),
    (2, "Re: Pottery fair", "The kiln is booked for Thursday", "2026-02-03", "work", None),
    (3, "Boiler service", "Fakeville Heating comes on 12 March", "2026-01-10", "home", None),
    (4, "Diary", "Kept private", "2026-01-11", "Private things", None),
]


class Meaning:
    """A made-up embedding model: words map to a few themes, so 'crockery' is close to 'bowls'."""
    THEMES = (("pottery", "bowls", "crockery", "kiln", "ceramics"), ("boiler", "heating", "radiator", "warm"),
              ("tea", "drink", "oolong"), ("bees", "honey", "hive"))
    model, down = "fake-meaning", False

    def model_tag(self):
        return self.model

    def embed(self, text):
        if self.down:
            raise ConnectionError("the model is off")
        words = re.findall(r"\w+", text.lower())
        v = [float(sum(w in t for w in words)) for t in self.THEMES] + [0.3]
        n = sum(x * x for x in v) ** 0.5
        return [x / n for x in v]

    embed_query = embed_document = embed

    def embed_batch(self, texts, chunk=16):
        return [self.embed(t) for t in texts]


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(temp_home())
        self.letters = self.home / "letters.db"
        c = sqlite3.connect(self.letters)
        c.execute("CREATE TABLE letters(id INTEGER PRIMARY KEY, subject TEXT, note TEXT, sent TEXT, box TEXT, link TEXT)")
        c.executemany("INSERT INTO letters VALUES(?,?,?,?,?,?)", LETTERS)
        c.commit()
        c.close()
        (self.home / "people.json").write_text(json.dumps(demo.ROWS), encoding="utf-8")
        self.config = {"engine": {"embeddings": {"model": "hashing"}}, "sources": [
            {"name": "letters", "path": "letters.db", "table": "letters", "id_column": "id", "title_column": "subject",
             "columns": ["note", "box"], "date_column": "sent", "link_column": "link", "one_per_title": True,
             "exclude": [{"column": "box", "contains": "private"}]},
            {"name": "people", "connector": str(ROOT / "tests" / "fixtures_connector.py"), "cards": True,
             "options": {"data": str(self.home / "people.json")}, "propose": True}]}
        self.write(self.config)
        clients.save(self.home / "clients.json", {
            "desk": {"id": "desk", "access": "write", "reads": ["*"], "sources": ["*"], "token_sha256": clients.digest("desk-token")},
            "phone": {"id": "phone", "access": "write", "reads": [], "sources": ["letters"], "token_sha256": clients.digest("phone-token")},
            "guest": {"id": "guest", "access": "read", "reads": ["phone"], "sources": []}})

    def write(self, config):
        (self.home / "config.json").write_text(json.dumps(config), encoding="utf-8")

    def memory(self, refresh=True, meaning=False):
        m = Memory(Settings.load(self.home))
        self.addCleanup(m.close)
        if meaning:
            m.core.embedder = m.core.reducer.embedder = m.recall.embedder = Meaning()
        if refresh:
            self.assertEqual(m.refresh()["problems"], [])
        return m

    @staticmethod
    def run_as(m, who, tool, **args):
        m.clients.refresh()
        return m.run(m.clients.by_id[who], tool, args)

    def set_client(self, who, **change):
        known = clients.read(self.home / "clients.json")
        known[who].update(change)
        clients.save(self.home / "clients.json", known)


class TestPassages(Base):
    def test_a_source_can_keep_more_of_a_long_record(self):
        c = sqlite3.connect(self.letters)
        c.execute("INSERT INTO letters VALUES(90,'Long letter',?,'2026-01-05','in',NULL)", ("Clay and glaze talk goes on. " * 1700 + "The last word is zanzibar.",))
        c.commit()
        c.close()

        def look():
            m = self.memory()
            with m.index.reader() as r:
                rows = r.execute("SELECT rid, count(*) FROM docs WHERE source='letters' GROUP BY rid").fetchall()
            return dict(rows), "zanzibar" in json.dumps(self.run_as(m, "desk", "memory_search", query="zanzibar")["memories"])
        rows, found = look()
        self.assertEqual((rows["90"], found), (48, False))
        self.config["sources"][0]["passages"] = 200
        self.write(self.config)
        rows, found = look()
        self.assertGreater(rows["90"], 48)
        self.assertTrue(found)
        for wrong in (0, 1001, "9", True, 2.5):
            self.config["sources"][0]["passages"] = wrong
            self.write(self.config)
            with self.assertRaises(SettingsError):
                Settings.load(self.home)

    def long_letter(self, last):
        c = sqlite3.connect(self.letters)
        c.execute("INSERT OR REPLACE INTO letters VALUES(91,'Glaze notes',?,'2026-01-06','work',NULL)",
                  ("\n\n".join("Batch %d: clay and glaze talk goes on. " % i * 20 for i in range(12)) + "\n\n" + last,))
        c.commit()
        c.close()

    @unittest.skipIf(numpy is None, "needs numpy")
    def test_only_the_passages_that_changed_are_embedded_again(self):
        self.long_letter("The last word is zanzibar.")
        m = self.memory(meaning=True)
        with m.index.reader() as r:
            count = r.execute("SELECT count(*) FROM docs WHERE rid='91'").fetchone()[0]
        self.assertGreater(count, 10)
        done, was = [], m.core.embedder.embed
        m.core.embedder.embed = lambda text: (done.append(text), was(text))[1]
        self.long_letter("The last word is timbuktu.")
        self.assertEqual(m.refresh()["problems"], [])
        self.assertEqual([("zanzibar" in t, "timbuktu" in t) for t in done if "Batch" in t or "last word" in t], [(False, True)])
        with m.index.reader() as r:
            self.assertEqual(r.execute("SELECT count(*), count(vec) FROM docs WHERE rid='91'").fetchone()[:2], (count, count))

    def test_a_later_passage_says_which_record_it_is_from(self):
        self.config["sources"][0]["columns"] = ["box", "note"]
        self.write(self.config)
        self.long_letter("The last word is zanzibar.")
        text = self.run_as(self.memory(), "desk", "memory_search", query="zanzibar")["memories"][0]["text"]
        self.assertTrue(text.startswith("box: work\n"), text[:80])
        self.assertIn("zanzibar", text)
        self.set_client("phone", hide={"letters": ["Batch 0"]})             # a word in the first passage keeps the whole record out
        self.assertNotIn("Glaze", json.dumps(self.run_as(self.memory(), "phone", "memory_search", query="zanzibar")))

    def test_the_first_lines_of_a_record(self):
        m = self.memory()
        c = m.index.writer()
        try:
            for body, head in (("From: Pat Testley\nDate: Tuesday", "From: Pat Testley\nDate: Tuesday\n"),
                               ("A story of a kiln.\n\nIt was hot.", "A story of a kiln.\n"), ("word " * 100, "word " * 39 + "word\n")):
                c.execute("DELETE FROM docs WHERE rid='zz'")
                c.execute("INSERT INTO docs(source,rid,passage,type,day,title,body,grp) VALUES('letters','zz',0,'letter','','T',?,'g')", (body,))
                self.assertEqual(m.recall._head(c, {"source": "letters", "id": "zz", "title": "T", "text": "later"}), head)
        finally:
            c.rollback()
            c.close()


class TestFound(Base):
    """what is close to a question by its names alone does not answer it"""
    TOP = [{"title": "Pat Testley", "text": "Pat Testley keeps bees and plays the cello"},
           {"about": "Pat Testley", "text": "Pat Testley moved to Fakeville"}]

    def share(self, query, known=None):
        words = terms(query)
        return Recall._share(Recall, query, words, set(words) if known is None else known, dict.fromkeys(words, 1.0), self.TOP)

    def test_a_name_alone_is_not_an_answer(self):
        self.assertEqual(self.share("which tailor measured the wedding suit for Pat Testley"), 0.0)
        self.assertEqual(self.share("does Pat Testley play the cello or keep bees in town"), 0.8)

    def test_a_word_counts_in_another_form(self):
        top = {"text": "Pat Testley will approve, check, sign and deliver."}
        self.assertTrue(all(Recall._holds(top, w) for w in ("approved", "checked", "signed", "delivered", "testley")))
        self.assertFalse(Recall._holds(top, "painted"))
        self.assertTrue(Recall._holds({"text": "The mice ran.", "_words": {"mouse"}}, "mouse"))     # what the index matched

    def test_too_little_to_judge_by(self):
        self.assertIsNone(self.share("which tailor measured Pat Testley"))
        self.assertIsNone(self.share("wo wohnt die Imkerin heute eigentlich genau", known=set()))    # words the memory never uses
        self.assertIsNone(self.share("Pat Testley"))
        self.assertIsNone(self.share("which tailor measured the wedding suit yesterday"))            # nobody named: close by meaning counts

    def test_the_missing_words_are_those_of_the_results_given(self):
        r = Recall._mix([{"source": "letters", "text": "alpha beta gamma"}] * 6 + [{"source": "people", "text": "delta"}], 5)
        self.assertTrue(any(Recall._holds(x, "delta") for x in r))
        r = self.run_as(self.memory(), "desk", "memory_search", query="boiler Zebulon")
        self.assertEqual(r["words_not_in_these"], ["zebulon"])                                       # a name is a word, too

    def test_what_the_client_is_told(self):
        m = self.memory()
        r = self.run_as(m, "desk", "memory_answer", query="Fakeville Heating boiler")
        self.assertTrue(r["found"])
        self.assertIn("not a checked answer", r["check"])
        r = self.run_as(m, "desk", "memory_search", query="boiler plumber")
        self.assertEqual(r["words_not_in_these"], ["plumber"])

    @unittest.skipIf(numpy is None, "needs numpy")
    def test_other_words_for_the_same_thing_still_find_it(self):
        r = self.run_as(self.memory(meaning=True), "desk", "memory_answer", query="ceramics crockery oven firing slot reserved")
        self.assertTrue(r["found"])


class TestLimits(Base):
    def test_a_client_sees_only_what_is_listed_for_it(self):
        m = self.memory()
        self.run_as(m, "desk", "memory_remember", content="Desk says the cello is in the attic")
        self.run_as(m, "phone", "memory_remember", content="Phone says the cello was tuned")

        def cello(who):
            return sorted(r["saved_by"] for r in self.run_as(m, who, "memory_search", query="cello")["memories"])
        self.assertEqual(cello("desk"), ["desk", "phone"])
        self.assertEqual(cello("phone"), ["phone"])
        self.assertEqual(cello("guest"), ["phone"])
        self.assertEqual({r["source"] for r in self.run_as(m, "desk", "memory_search", query="Pat bees kiln")["memories"]},
                         {"people", "letters"})
        self.assertEqual({r["source"] for r in self.run_as(m, "phone", "memory_search", query="Pat bees kiln")["memories"]},
                         {"letters"})
        self.assertEqual(self.run_as(m, "guest", "memory_search", query="Pat bees kiln")["memories"], [])
        self.assertNotIn("attic", json.dumps(self.run_as(m, "phone", "memory_about", name="cello")))

    def test_the_list_of_everything_saved(self):
        m = self.memory()
        for i in range(4):
            self.run_as(m, "desk", "memory_remember", content="Desk note number %d" % i)
        kept = self.run_as(m, "phone", "memory_remember", content="oolong", subject="user", attribute="favorite_tea")["belief_id"]
        said = lambda who, **a: [x["text"] for x in self.run_as(m, who, "memory_list", **a)["memories"]]  # noqa: E731
        self.assertEqual(len(said("desk")), 5)                   # desk reads everyone's
        self.assertEqual(said("phone"), ["oolong"])              # phone its own
        self.assertEqual(said("guest"), ["oolong"])              # a read client lists too
        self.assertEqual(self.run_as(m, "phone", "memory_list")["memories"][0]["attribute"], "favorite_tea")
        self.assertEqual(said("desk", limit=2) + said("desk", skip=2, limit=2) + said("desk", skip=4), said("desk"))
        self.assertEqual(self.run_as(m, "desk", "memory_list", limit=1)["total"], 5)
        self.set_client("desk", hide={"memory": ["number 2"]})
        self.assertEqual((len(said("desk")), self.run_as(m, "desk", "memory_list")["total"]), (4, 4))
        self.run_as(m, "phone", "memory_forget", belief_id=kept)
        self.assertEqual(said("phone", skip=0), [])
        self.run_as(m, "phone", "memory_remember", content="x" * 880 + " 482193 is your verification code for the bank")
        self.assertNotIn("482193", json.dumps(self.run_as(m, "phone", "memory_list")))         # hidden before the text is cut

    def test_what_is_saved_with_a_tool_is_never_taken_for_machine_output(self):
        m = self.memory()
        for text in ("[Important] the garage opens at nine", '{"garage": "blue door"}'):
            self.run_as(m, "phone", "memory_remember", content=text)
        self.assertEqual(self.run_as(m, "phone", "memory_list")["total"], 2)
        self.assertEqual(len(self.run_as(m, "phone", "memory_search", query="garage")["memories"]), 2)
        note = self.run_as(m, "phone", "memory_remember", content="the shed opens at nine")["belief_id"]
        self.run_as(m, "phone", "memory_correct", belief_id=note, new_value="[Important] the shed opens at ten")
        self.assertEqual(self.run_as(m, "phone", "memory_list")["total"], 3)
        self.assertIn("at ten", json.dumps(self.run_as(m, "phone", "memory_search", query="shed")))

    def test_the_newest_comes_first_within_a_day(self):
        m = self.memory()
        for text in ("pears", "plums", "apples", "figs"):
            self.run_as(m, "phone", "memory_remember", content="We are out of " + text)
            time.sleep(0.02)
        self.assertEqual([x["text"].split()[-1] for x in self.run_as(m, "phone", "memory_list", limit=3)["memories"]], ["figs", "apples", "plums"])

    def test_a_read_client_cannot_write_by_any_route(self):
        m = self.memory()
        names = [t["name"] for t in m.tools_for(m.clients.by_id["guest"])]
        self.assertEqual(names, ["memory_search", "memory_answer", "memory_about", "memory_list", "memory_status"])
        self.assertIn("may not use", self.run_as(m, "guest", "memory_remember", content="x")["error"])
        with self.assertRaises(sqlite3.OperationalError):     # nor on the thread its calls run on
            m.ro_pool.submit(lambda: m.core.store._conn().execute("DELETE FROM events")).result()

    def test_changing_memories(self):
        m = self.memory()
        mine = self.run_as(m, "phone", "memory_remember", content="The spare key is under the pot")["belief_id"]
        theirs = self.run_as(m, "desk", "memory_remember", content="The bins go out on Monday")["belief_id"]
        self.assertEqual(self.run_as(m, "phone", "memory_forget", belief_id=theirs), {"error": "no such memory"})
        self.assertIn("itself", self.run_as(m, "desk", "memory_forget", belief_id=mine)["error"])
        self.set_client("desk", can_change="any")
        self.run_as(m, "desk", "memory_correct", belief_id=mine, new_value="The spare key is in the shed")
        texts = [r["text"] for r in self.run_as(m, "phone", "memory_search", query="spare key")["memories"]]
        self.assertEqual(texts, ["The spare key is in the shed"])

    def test_two_facts_and_an_empty_event(self):
        m = self.memory()
        r = self.run_as(m, "desk", "memory_remember", content="oolong", subject="user", attribute="Favorite tea")
        self.assertEqual(r["status"], "stored")
        found = self.run_as(m, "desk", "memory_search", query="favorite tea")["memories"][0]
        self.assertEqual((found["text"], found["attribute"]), ("oolong", "favorite_tea"))
        self.assertIn("not saved", self.run_as(m, "desk", "memory_remember", content="New Message", subject="user",
                                               attribute="attended_event")["error"])

    def test_changes_to_the_client_list_count_at_once(self):
        m = self.memory()
        self.assertIsNotNone(m.clients.by_token("Bearer phone-token"))
        self.set_client("phone", enabled=False)
        m.clients.refresh()
        self.assertIsNone(m.clients.by_token("Bearer phone-token"))
        self.set_client("phone", enabled=True, sources=["people"])
        m.clients.refresh()
        self.assertEqual({r["source"] for r in self.run_as(m, "phone", "memory_search", query="bees kiln")["memories"]}, {"people"})
        (self.home / "clients.json").write_text("{broken")
        m.clients.refresh()
        self.assertIsNone(m.clients.by_token("Bearer desk-token"))
        self.assertTrue(m.clients.problem)

    def test_tools_list_narrows(self):
        self.set_client("desk", tools=["memory_search"])
        m = self.memory()
        self.assertEqual([t["name"] for t in m.tools_for(m.clients.by_id["desk"])], ["memory_search"])
        self.assertIn("may not use", self.run_as(m, "desk", "memory_status")["error"])

    def test_arguments_are_checked(self):
        m = self.memory()
        for args, words in (({}, "missing argument: query"), ({"query": 3}, "must be text"), ({"query": "x", "limit": 0}, "positive"),
                            ({"query": "x", "limit": True}, "positive"), ({"query": "x", "colour": "red"}, "unknown argument"),
                            ({"query": "x" * 9000}, "too long"), ({"query": "x", "source": "secrets"}, "no such source")):
            self.assertIn(words, self.run_as(m, "desk", "memory_search", **args)["error"])
        self.assertEqual(self.run_as(m, "desk", "launch")["error"], "unknown tool: launch")

    def test_secrets_are_hidden_everywhere_and_calls_are_logged(self):
        m = self.memory()
        self.run_as(m, "phone", "memory_remember", content="The gate code is 5512 for deliveries")
        for tool, args in (("memory_search", {"query": "Pat Testley potter door code"}), ("memory_about", {"name": "Pat Testley"}),
                           ("connector_read", {"connector": "people", "query": "potter"}), ("memory_search", {"query": "gate deliveries"})):
            out = json.dumps(self.run_as(m, "desk", tool, **args), ensure_ascii=False)
            self.assertNotRegex(out, "4821|5512")
            self.assertIn("«hidden", out)
        log = self.home / "logs" / "calls.jsonl"
        lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(x["client"], x["tool"]) for x in lines[:2]], [("phone", "memory_remember"), ("desk", "memory_search")])
        self.assertNotRegex(log.read_text(encoding="utf-8"), "4821|5512")
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        with sqlite3.connect(self.home / "index" / "index.db") as c:
            self.assertNotIn("4821", "".join(r[0] for r in c.execute("SELECT body FROM docs")))
        c.close()


class TestHide(Base):
    """A client may read a source, but not the records that hold a word of its hide rule."""
    ASK = [("memory_search", {"query": "boiler heating Fakeville March"}), ("memory_search", {"query": "boiler", "source": "letters"}),
           ("memory_answer", {"query": "when does Fakeville Heating service the boiler"}), ("memory_about", {"name": "Boiler service"}),
           ("memory_about", {"name": "Fakeville Heating"}), ("connector_read", {"connector": "letters", "query": "boiler"}),
           ("connector_read", {"connector": "letters", "method": "get", "id": "3"}),
           ("connector_read", {"connector": "letters", "method": "changes"})]

    def said(self, m, who, tool, args):
        return json.dumps(self.run_as(m, who, tool, **args)).lower()

    def test_a_hidden_record_is_in_no_answer(self):
        for meaning in (False, True) if numpy else (False,):
            m = self.memory(meaning=meaning)
            for tool, args in self.ASK:
                self.set_client("phone", hide=None)
                self.assertIn("fakeville heating", self.said(m, "phone", tool, args), (tool, args))
                self.set_client("phone", hide={"letters": ["FAKEVILLE   heating"]})       # case and spaces do not matter
                self.assertNotIn("12 march", self.said(m, "phone", tool, args), (tool, args))
            self.assertIn("kiln", self.said(m, "phone", "memory_search", {"query": "kiln"}))      # the rest stays
            self.assertEqual(len(self.run_as(m, "phone", "connector_read", connector="letters", method="changes")["records"]), 2)
            self.assertIn("12 march", self.said(m, "desk", "memory_search", {"query": "boiler"}))      # nobody else's rule

    def test_long_words_and_ids_hide_the_same_records_as_reading_everything_would(self):
        """The rule takes a shortcut for long words. It must find neither more nor less than the plain way of looking."""
        def slowly(words, texts):
            return any(clients.plain(w) in clients.plain(t) for w in words for t in texts)
        r = random.Random(5)
        ids = ["".join(r.choice("abcXYZ0123456789-_") for _ in range(r.choice((11, 12, 13, 20, 33)))) for _ in range(40)]
        bits = ids + ["salary", "pay", "two words", "Kiln\u00a0Room 4", "\u0130stanbul-Road-1234", "STRASSE-stra\u00dfe-99", "a" * 12, "x" * 11, "(", "0123456789012345"]
        seen = {True: 0, False: 0}
        for _ in range(6000):
            words = r.sample(bits, r.randint(1, 6))
            texts = ["".join(r.choice((r.choice(bits), r.choice(ids)[r.randint(0, 5):], " ", "\n", "\t ", "/", "https://example.com/d/", "tea", "\u2003")) for _ in range(r.randint(0, 9)))
                     for _ in range(5)] + r.choice(([], [None]))
            rule = clients.hidden({"hide": {"drive": words[:3], "*": words[3:] or words}}, "drive")
            got = rule(*texts)
            self.assertEqual(got, slowly(words, texts), (words, texts))
            seen[got] += 1
        self.assertGreater(min(seen.values()), 500)

    def test_a_hidden_id_hides_the_record_and_what_names_it(self):
        one, two = "1AbCdEfGh-2345_kLmNoP", "1ZyXwVuTs-9876_kLmNoP"
        with sqlite3.connect(self.letters) as c:
            c.execute("CREATE TABLE files(id TEXT, name TEXT, note TEXT)")
            c.executemany("INSERT INTO files VALUES(?,?,?)", [(one, "Cello lesson plan", "first the bow"), (two, "Cello hire", "till June"),
                                                              ("3", "Cello links", "see https://example.com/d/%s/edit" % one)])
        c.close()
        self.config["sources"].append({"name": "files", "path": "letters.db", "table": "files", "id_column": "id", "title_column": "name", "columns": ["note"]})
        self.write(self.config)
        m = self.memory()
        self.set_client("phone", sources=["letters", "files"], hide={"files": [one]})
        self.assertEqual([x["title"] for x in self.run_as(m, "phone", "memory_search", query="cello")["memories"]], ["Cello hire"])

    def test_every_passage_of_a_long_record_goes(self):
        with sqlite3.connect(self.letters) as c:
            c.execute("INSERT INTO letters VALUES(9, 'Attic list', ?, '2026-02-05', 'home', NULL)",
                      ("The cello stands by the window. " + "Boxes and more boxes. " * 200 + "Signed, the zebra keeper.",))
        c.close()
        m = self.memory()
        self.assertIn("cello", self.said(m, "phone", "memory_search", {"query": "cello window"}))
        self.set_client("phone", hide={"letters": ["zebra"]})
        self.assertEqual(self.run_as(m, "phone", "memory_search", query="cello window")["memories"], [])

    def test_the_left_out_rows_are_found_once_and_again_after_a_change(self):
        m = self.memory()
        self.set_client("phone", hide={"letters": ["zebra"]})
        find, ask = m.recall._find_gone, lambda who="phone": self.said(m, who, "memory_search", {"query": "kiln zebra"})
        with mock.patch.object(m.recall, "_find_gone", side_effect=find) as found:
            for _ in range(3):
                self.assertIn("thursday", ask())
            self.assertEqual(found.call_count, 1)
            ask("desk")                                                 # a client without a rule needs none
            self.assertEqual(found.call_count, 1)
            with sqlite3.connect(self.letters) as c:                    # the record gets the word after the first search
                c.execute("UPDATE letters SET note='The kiln is booked for Thursday, says the zebra' WHERE id=2")
            c.close()
            m.refresh()
            self.assertNotIn("thursday", ask())
            self.assertIn("thursday", ask("desk"))
            self.assertEqual(found.call_count, 2)
            self.set_client("phone", hide={"letters": ["bowls"]})       # another rule counts from the next request
            self.assertIn("thursday", ask())
            self.assertNotIn("blue bowls", self.said(m, "phone", "memory_search", {"query": "bowls"}))
            self.set_client("phone", hide={"letters": ["zebra"]})
            self.assertNotIn("thursday", ask())

    def test_a_bookmark_does_not_name_a_hidden_record(self):
        m = self.memory()

        def page(who="phone", **a):
            return self.run_as(m, who, "connector_read", connector="letters", method="changes", limit=1, **a)
        self.set_client("phone", hide={"letters": ["pottery"]})
        open_, seen, since = page("desk"), [], {}
        self.assertEqual(open_["next"], "1")                            # a client without a rule gets the connector's own
        first = page()
        self.assertEqual((first["records"], first["next"]), ([], page()["next"]))
        self.assertRegex(first["next"], r"\A[a-z]{20}\Z")
        for _ in range(9):
            r = page(**since)
            seen += [x["id"] for x in r["records"]]
            if not r["more"]:
                break
            since = {"since": r["next"]}
        self.assertEqual(seen, ["3"])
        self.assertIn("start again", page(since="1")["error"])          # nor can it try ids as a bookmark

    def test_a_bookmark_outlives_the_rule_it_was_made_under(self):
        m = self.memory()

        def page(**a):
            return self.run_as(m, "phone", "connector_read", connector="letters", method="changes", limit=1, **a)
        self.set_client("phone", hide={"letters": ["pottery"]})
        word = page()["next"]
        self.set_client("phone", hide={})
        self.assertRegex(word, r"\A[a-z]{20}\Z")
        self.assertEqual(page(since=word), page(since="1"))

    def test_a_persons_card_and_the_facts_a_source_proposes(self):
        m = self.memory()
        self.assertIn("pat", self.said(m, "desk", "memory_about", {"name": "Pat"}))
        self.run_as(m, "desk", "connector_review", collect="people")
        waiting = self.run_as(m, "desk", "connector_review")["proposals"]
        self.assertTrue(waiting)
        self.set_client("desk", hide={"people": ["pat"]})
        self.assertEqual(self.run_as(m, "desk", "memory_about", name="Pat")["results"], [])
        self.assertEqual(self.run_as(m, "desk", "connector_review")["proposals"], [])
        for args in ({"collect": "people"}, {"proposal_id": waiting[0]["proposal_id"], "decision": "accept"}):
            self.assertIn("error", self.run_as(m, "desk", "connector_review", **args))

    def test_saved_memories(self):
        m = self.memory()
        for tool_args in ({"content": "The surprise party is in the barn"},
                          {"content": "a surprise trip", "subject": "Barnaby", "attribute": "birthday_plan"}):
            kept = self.run_as(m, "desk", "memory_remember", **tool_args)["belief_id"]
            for rule in ({"memory": ["surprise"]}, {"*": ["surprise"]}):
                self.set_client("desk", hide=None)
                for tool, args in (("memory_search", {"query": "surprise barn Barnaby"}), ("memory_about", {"name": "Barnaby"})):
                    if tool == "memory_search" or "subject" in tool_args:
                        self.assertIn("surprise", self.said(m, "desk", tool, args))
                self.set_client("desk", hide=rule)
                for tool, args in (("memory_search", {"query": "surprise barn Barnaby"}), ("memory_about", {"name": "Barnaby"}),
                                   ("memory_answer", {"query": "surprise barn"})):
                    self.assertNotIn(kept, self.said(m, "desk", tool, args))
                self.assertEqual(self.run_as(m, "desk", "memory_forget", belief_id=kept), {"error": "no such memory"})
            self.set_client("desk", hide=None)

    def test_a_rule_with_a_mistake_opens_nothing(self):
        m = self.memory()
        self.set_client("phone", hide={"leters": ["boiler"]})
        for tool, args in self.ASK:
            self.assertIn("leters", self.run_as(m, "phone", tool, **args)["error"])
        for wrong in ([], {"letters": "boiler"}, {"letters": []}, {"letters": [" "]}, {"letters": [3]}):
            with self.assertRaises(SettingsError):
                self.set_client("phone", hide=wrong)


class TestOwnFiles(unittest.TestCase):
    """A copy of the server runs its own code, also when another copy is installed beside it."""

    def test_another_copy_on_the_path_is_not_used(self):
        other = Path(temp_home())
        (other / "engine").mkdir()
        (other / "engine" / "__init__.py").write_text("WRONG = True\n", encoding="utf-8")
        for first, ok in (("", True), ("import engine; ", False)):
            code = ("import sys; sys.path[:0] = [%r, %r]; %simport chronicle_server, engine.mask; "
                    "print(engine.mask.__file__)") % (str(other), str(ROOT), first)
            r = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, cwd=str(other), timeout=60)
            if ok:
                self.assertEqual(r.stdout.strip(), str(ROOT / "engine" / "mask.py"), r.stderr)
            else:
                self.assertIn("already loaded from", r.stderr)


class TestSearch(Base):
    def test_words_alone(self):
        m = self.memory()
        r = self.run_as(m, "desk", "memory_search", query="when does Fakeville Heating come")
        self.assertEqual((r["memories"][0]["title"], r["memories"][0]["when"], r["close_match"]), ("Boiler service", "2026-01-10", True))
        self.assertIn("words only", r["note"])
        r = self.run_as(m, "desk", "memory_search", query="passport renewal")
        self.assertEqual((r["memories"], r["close_match"]), ([], False))
        self.assertFalse(self.run_as(m, "desk", "memory_answer", query="passport renewal")["found"])
        self.assertTrue(self.run_as(m, "desk", "memory_answer", query="Fakeville Heating boiler")["found"])

    def test_one_result_per_title_when_asked_for(self):
        titles = [r["title"] for r in self.run_as(self.memory(), "desk", "memory_search", query="pottery fair", source="letters")["memories"]]
        self.assertEqual(len(titles), 1)

    def test_an_excluded_row_is_nowhere(self):
        m = self.memory()
        self.assertNotIn("Kept private", json.dumps(self.run_as(m, "desk", "memory_search", query="diary kept private")))
        self.assertIsNone(self.run_as(m, "desk", "connector_read", connector="letters", method="get", id="4")["record"])

    def test_about_puts_a_persons_own_record_first(self):
        m = self.memory()
        self.run_as(m, "desk", "memory_remember", content="Pat Testley plays the cello on Sundays")
        r = self.run_as(m, "desk", "memory_about", name="Pat Testley")["results"]
        self.assertEqual((r[0]["source"], r[0]["card"], r[0]["id"]), ("people", True, "p1"))
        self.assertIn("cello", json.dumps(r[1:]))
        self.assertEqual(self.run_as(m, "desk", "memory_about", name="???")["results"], [])

    def test_it_does_not_claim_to_search_by_meaning_without_numpy(self):
        m = self.memory(refresh=False)
        self.assertEqual(m.meaning(), "offline_hashing")
        with mock.patch.object(type(m.core), "embedding_status", return_value={"mode": "local_model", "model": "made-up"}):
            with mock.patch("chronicle_server.memory.np", object()):
                self.assertEqual(m.meaning(), "ok")
            with mock.patch("chronicle_server.memory.np", None):
                self.assertIn("numpy is missing", m.meaning())

    @unittest.skipUnless(numpy, "numpy is not installed: search goes by words only")
    def test_the_scale_of_another_model(self):
        """Another model's cosines, brought back to the usual scale, give the usual results."""
        class Other(Meaning):                                   # each cosine x of the first model is 0.5 + x / 2 here
            def embed(self, text):
                return [*(x * 0.5 ** 0.5 for x in super().embed(text)), 0.5 ** 0.5]
            embed_query = embed_document = embed

        def look(model, **numbers):
            self.write({**self.config, "recall": numbers})
            m = self.memory(refresh=False)
            m.core.embedder = m.core.reducer.embedder = m.recall.embedder = model()
            m.refresh()
            self.run_as(m, "desk", "memory_save", text="Ceramics go on the top shelf")
            return [[(x["text"], x["score"], x["close"]) for x in self.run_as(m, "desk", "memory_search", query=q)["memories"]]
                    for q in ("crockery", "when is the radiator done", "zebra")]
        usual = look(Meaning)
        self.assertEqual(look(Meaning, scale=1.0, shift=0.0), usual)
        self.assertNotEqual(look(Other), usual)
        self.assertEqual(look(Other, scale=2.0, shift=-1.0), usual)
        self.assertEqual(look(Meaning, close_memory=0.74), usual)
        self.assertTrue(any(c for r in usual for _t, _s, c in r))

    @unittest.skipUnless(numpy, "numpy is not installed: search goes by words only")
    def test_a_title_goes_where_the_model_wants_it(self):
        read = []

        class Kept(Meaning):
            def embed_batch(self, texts, chunk=16):
                read.extend(texts)
                return super().embed_batch(texts, chunk)
        for words, one in ((None, "Boiler service\n"), ("nomic", "Boiler service\n"), ("embeddinggemma", "title: Boiler service | text: ")):
            m, read[:] = self.memory(refresh=False), []
            m.core.embedder = Kept()
            m.core.embedder.model, m.core.embedder.task_words = "fake-%s" % words, words
            m.refresh()
            self.assertTrue(any(t.startswith(one) for t in read), (words, read))

    def test_before_the_first_refresh_and_without_sources(self):
        self.write({**self.config, "sources": []})
        m = self.memory(refresh=False)
        self.run_as(m, "desk", "memory_remember", content="Robin Samplewood keeps bees")
        r = self.run_as(m, "desk", "memory_search", query="who keeps bees")
        self.assertEqual((len(r["memories"]), r["close_match"]), (1, True))
        self.assertEqual(m.refresh()["problems"], [])

    @unittest.skipUnless(numpy, "numpy is not installed: search goes by words only")
    def test_meaning(self):
        m = self.memory(meaning=True)
        r = self.run_as(m, "desk", "memory_search", query="crockery", source="letters")
        self.assertEqual((r["memories"][0]["title"], r["close_match"]), ("Re: Pottery fair", True))
        self.assertNotIn("note", r)
        self.run_as(m, "desk", "memory_remember", content="Oolong in the mornings")
        r = self.run_as(m, "desk", "memory_search", query="which drink")
        self.assertEqual((r["memories"][0]["text"], r["close_match"]), ("Oolong in the mornings", True))

    @unittest.skipUnless(numpy, "numpy is not installed: search goes by words only")
    def test_with_the_model_down_words_still_find_and_still_count_as_close(self):
        m = self.memory(meaning=True)
        m.recall.embedder.down = True
        r = self.run_as(m, "desk", "memory_answer", query="Fakeville Heating boiler")
        self.assertTrue(r["found"])
        self.assertIn("unavailable", self.run_as(m, "desk", "memory_search", query="boiler")["note"])

    @unittest.skipUnless(numpy, "numpy is not installed: search goes by words only")
    def test_another_model_makes_new_vectors_and_an_interrupted_run_goes_on(self):
        m = self.memory(meaning=True)
        e = m.core.embedder
        e.model = "fake-meaning-2"
        c = m.index.writer()
        self.addCleanup(c.close)
        e.down = True
        self.assertEqual(vectors(c, m.index, e)["embedded"], 0)
        e.down = False
        self.assertEqual(vectors(c, m.index, e), {"embedded": 8, "waiting": 0})
        self.assertEqual(self.run_as(m, "desk", "memory_search", query="crockery", source="letters")["memories"][0]["title"], "Re: Pottery fair")

    @unittest.skipUnless(numpy, "numpy is not installed: search goes by words only")
    def test_another_model_under_the_old_name_is_noticed(self):
        m = self.memory(meaning=True)
        e = m.core.embedder
        c = m.index.writer()
        self.addCleanup(c.close)
        self.assertEqual(vectors(c, m.index, e)["embedded"], 0)
        e.embed = lambda text: [0.0, 1.0, 0.0, 0.0, 0.0]
        with self.assertLogs("chronicle.server", "WARNING"):
            self.assertEqual(vectors(c, m.index, e), {"embedded": 8, "waiting": 0})
        self.assertEqual(vectors(c, m.index, e)["embedded"], 0)


class TestTheLatest(Base):
    """A question about the latest of something, asked of a table with dates."""
    def setUp(self):
        super().setUp()
        c = sqlite3.connect(self.letters)
        c.execute("CREATE TABLE buys(id INTEGER PRIMARY KEY, shop TEXT, item TEXT, day TEXT)")
        c.executemany("INSERT INTO buys VALUES(?,?,?,?)", [
            (i, "Fakeville Shop %d" % i, "honey" if i % 6 else "tea", "20%02d-0%d-11" % (10 + i % 15, 1 + i % 9)) for i in range(1, 91)])
        c.executemany("INSERT INTO buys VALUES(?,?,?,?)", [(200, "Fakeville Market", "oolong tea", "2026-05-02"), (201, "Corner Store", "a radiator", "2026-06-09"),
                                                           (203, "Fakeville Market", "tea, ordered for later", "2999-01-01"),
                                                           (202, "Fakeville Market", "green tea", "2026-04-30")])
        c.commit()
        c.close()
        self.config["sources"].append({"name": "buys", "path": "letters.db", "table": "buys", "id_column": "id", "title_column": "shop",
                                       "columns": ["item"], "date_column": "day"})
        self.write(self.config)

    def test_which_questions_ask_for_it(self):
        for q in ("What did I buy most recently?", "latest tea order", "my last order", "When did I last buy tea", "What was the last thing I bought",
                  "Pat\u2019s newest letter", "when was the last time I had tea"):
            self.assertTrue(recall.LATEST.search(q), q)
        for q in ("What is my last name", "his last name", "What did I buy last week", "tea in the last three months", "the last 5 years", "Did it rain last night",
                  "What did I do last Friday", "the last resort", "how long does tea last", "at last", "which tea do I like", "what was her last name", "Did Pat move last year",
                  "What was ordered in the last two months?", "What did we buy the last few days", "what have I read in the last 30 days"):
            self.assertFalse(recall.LATEST.search(q), q)

    @unittest.skipUnless(numpy, "numpy is not installed: search goes by words only")
    def test_the_newest_good_match_comes_first(self):
        m = self.memory(meaning=True)
        r = self.run_as(m, "desk", "memory_search", query="Which tea did I buy most recently?", source="buys", limit=8)["memories"]
        days = [x["when"] for x in r]
        self.assertEqual(days[:2], ["2026-05-02", "2026-04-30"])                            # not the radiator, though it is newer
        past = [d for d in days if d < "2999"]
        self.assertEqual(past, sorted(past, reverse=True))
        self.assertTrue(all(x["when"] for x in r))
        r = self.run_as(m, "desk", "memory_search", query="What did I buy most recently?", source="buys", limit=3)["memories"]
        self.assertEqual(r[0]["when"], "2026-06-09")

    def test_by_words_alone(self):
        m = self.memory()
        r = self.run_as(m, "desk", "memory_search", query="latest tea", source="buys")["memories"]
        self.assertEqual([x["when"] for x in r][:2], ["2026-05-02", "2026-04-30"])

    def more(self, rows):
        with sqlite3.connect(self.letters) as c:
            c.executemany("INSERT INTO buys VALUES(?,?,?,?)", rows)
        c.close()

    def test_hidden_records_do_not_use_up_the_newest(self):
        self.more([(0, "Fakeville Market", "mint tea", "2026-06-20")] + [(1000 + i, "Corner Store", "secret list", "2026-07-0%d" % (1 + i % 9)) for i in range(45)])
        self.config["recall"] = {"word_rows": 5, "per_source": 10}
        self.write(self.config)
        m = self.memory()
        self.set_client("desk", hide={"buys": ["secret"]})
        r = self.run_as(m, "desk", "memory_search", query="latest tea", source="buys")["memories"]
        self.assertEqual(r[0]["when"], "2026-06-20")

    def test_the_order_does_not_decide_whether_anything_matches(self):
        two = ("green tea", "tea order", "order of green")
        self.more([(1000 + i, "Stall %d" % i, "honey", "2020-01-02") for i in range(1200)] + [(3000, "Stall", "green tea order", "2025-01-01")]
                  + [(4000 + i, "Booth %d" % i, two[i % 3], "2026-05-1%d" % (i % 9)) for i in range(150)])
        m = self.memory()
        dated = m.recall.dated
        for m.recall.dated in (set(), dated):
            self.assertTrue(self.run_as(m, "desk", "memory_answer", query="What was my last green tea order")["found"])

    def test_a_direct_search_goes_by_the_day_it_shows(self):
        with sqlite3.connect(self.letters) as c:
            c.execute("CREATE TABLE stamps(id INTEGER PRIMARY KEY, item TEXT, at INTEGER)")
            c.executemany("INSERT INTO stamps VALUES(?,?,?)", [(1, "tea", 1735689600000), (2, "tea", 1767225600), (3, "tea", 1700000000)])
        c.close()
        self.config["sources"].append({"name": "stamps", "path": "letters.db", "table": "stamps", "id_column": "id", "columns": ["item"], "date_column": "at"})
        self.write(self.config)
        m = self.memory()
        r = self.run_as(m, "desk", "connector_read", connector="stamps", query="tea", limit=2)["records"]
        self.assertEqual([x["when"] for x in r], ["2026-01-01", "2025-01-01"])

    @unittest.skipUnless(numpy, "numpy is not installed: search goes by words only")
    def test_any_other_question_is_ranked_as_before(self):
        m = self.memory(meaning=True)
        asked = ("tea at Fakeville Shop 7", "crockery", "warm honey", "What is my last name")
        with_dates = [self.run_as(m, "desk", "memory_search", query=q) for q in asked]
        m.recall.dated = set()
        self.assertEqual(with_dates, [self.run_as(m, "desk", "memory_search", query=q) for q in asked])


class TestRefresh(Base):
    def edit(self, sql, *args):
        with sqlite3.connect(self.letters) as c:
            c.execute(sql, args)
        c.close()

    def test_only_what_changed_is_read_in_again(self):
        m = self.memory()
        self.assertEqual({k: v for k, v in m.refresh()["sources"]["letters"].items() if k != "seconds"},
                         {"new": 0, "changed": 0, "gone": 0, "records": 3})
        self.edit("UPDATE letters SET note='The kiln is booked for Friday' WHERE id=2")
        self.edit("DELETE FROM letters WHERE id=3")
        self.edit("INSERT INTO letters VALUES(9, 'Honey order', 'Six jars', '2026-03-01', 'home', NULL)")
        r = m.refresh()["sources"]["letters"]
        self.assertEqual((r["new"], r["changed"], r["gone"]), (1, 1, 1))
        self.assertIn("Friday", json.dumps(self.run_as(m, "desk", "memory_search", query="kiln booked")))
        self.assertNotIn("Boiler service", json.dumps(self.run_as(m, "desk", "memory_search", query="boiler service")))

    def test_a_source_that_fails_or_empties_is_left_as_it_was(self):
        with sqlite3.connect(self.letters) as c:
            c.executemany("INSERT INTO letters VALUES(?,?,?,?,?,?)", [(100 + i, "Letter %d" % i, "x", "2026-01-01", "home", None) for i in range(30)])
        c.close()
        m = self.memory()
        self.edit("DELETE FROM letters WHERE id>=100")
        rep = m.refresh()
        self.assertIn("letters was left as it was", rep["problems"][0])
        self.assertIn("people", rep["sources"])
        self.assertTrue(self.run_as(m, "desk", "memory_search", query="Letter 17")["memories"])
        self.assertEqual(m.refresh(accept_shrink=True)["sources"]["letters"]["gone"], 30)
        os.rename(self.letters, str(self.letters) + ".away")
        self.assertIn("letters was left as it was", m.refresh()["problems"][0])
        self.assertTrue(self.run_as(m, "desk", "memory_search", query="Fakeville Heating")["memories"])

    def test_a_source_read_in_part_loses_nothing(self):
        m = self.memory()
        rows, people = demo.ROWS, m.hub.items["people"]
        real = people.impl.changes

        def broken(since=None, limit=100):
            r = real(None, limit)
            return {**r, "records": r["records"][:2], "full": True, "partial": True, "next": None, "more": False}
        people.impl.changes = broken
        n = m.refresh()["sources"]["people"]
        self.assertEqual((n["gone"], n["records"], n["note"]), (0, len(rows), "read in part: records it did not list were kept"))
        people.impl.changes = lambda since=None, limit=100: {**broken(since, limit), "partial": False}
        self.assertEqual(m.refresh()["sources"]["people"]["gone"], len(rows) - 2)

    def test_a_source_that_went_quiet_is_named(self):
        m = self.memory()
        self.assertEqual(self.run_as(m, "desk", "memory_status")["newest"], {"letters": "2026-02-03", "people": "2026-02-03"})
        self.assertEqual(self.run_as(m, "phone", "memory_status")["newest"], {"letters": "2026-02-03"})
        self.config["sources"][0]["stale_days"] = 1
        self.write(self.config)
        rep = Memory(Settings.load(self.home))
        self.addCleanup(rep.close)
        self.edit("DELETE FROM letters WHERE id<3")
        self.assertEqual(rep.refresh()["problems"], ["letters has nothing newer than 2026-01-10"])

    def test_records_of_one_group_count_once(self):
        rows = [{**r, "group": "bees"} for r in demo.ROWS[:3]]
        m = self.memory(refresh=False)
        impl = m.hub.items["people"].impl
        impl._record = lambda r: {**demo.Demo._record(r), **({"group": r["group"]} if "group" in r else {})}
        impl._rows = lambda: rows
        m.refresh()
        got = self.run_as(m, "desk", "memory_search", query="Pat Robin Kim bees library potter", source="people")["memories"]
        self.assertEqual(len(got), 1)

    def test_one_at_a_time(self):
        m = self.memory()
        with sqlite3.connect(self.home / "index" / "refresh.lock", isolation_level=None) as c:
            c.execute("BEGIN EXCLUSIVE")
            self.assertEqual(m.refresh(), {"problems": ["another refresh is running"]})
        c.close()

    def test_a_source_taken_out_of_the_settings_leaves_the_index(self):
        self.memory().close()
        self.write({**self.config, "sources": self.config["sources"][:1]})
        m = self.memory()
        self.assertEqual(self.run_as(m, "desk", "memory_search", query="library bees")["memories"], [])

    def test_proposed_facts_wait_for_review(self):
        m = self.memory()
        waiting = self.run_as(m, "desk", "connector_review")["proposals"]
        self.assertEqual([p["value"] for p in waiting], ["Trip to Fakeville on 2026-02-01", "Trip to Exampleton on 2026-02-03"])
        self.assertEqual(self.run_as(m, "phone", "connector_review")["error"], "this client may not use connector_review")
        self.assertNotIn("belief_id", json.dumps(self.run_as(m, "desk", "memory_search", query="trip to Fakeville")))
        self.assertEqual(self.run_as(m, "desk", "connector_review", proposal_id=waiting[0]["proposal_id"], decision="accept")["status"], "accepted")
        found = self.run_as(m, "desk", "memory_search", query="trip to Fakeville", source="memory")["memories"]
        self.assertEqual([(r["text"], r["saved_by"]) for r in found], [("Trip to Fakeville on 2026-02-01", "desk")])

    def test_due(self):
        m = self.memory(refresh=False)
        self.assertTrue(m._due())
        m.refresh()
        self.assertFalse(m._due())
        m.settings.data["refresh_minutes"] = 0.00001
        self.assertTrue(m._due() or not __import__("time").sleep(1.1) and m._due())
        m.settings.data["refresh_minutes"] = 0
        self.assertFalse(m._due())


class TestTables(Base):
    def test_a_table_passes_the_connector_test(self):
        spec = Settings.load(self.home).sources[0]
        self.assertEqual(check(lambda o: TableConnector(spec), {"db": str(self.letters)}), [])

    def test_full_text_from_another_database(self):
        c = sqlite3.connect(self.home / "bodies.db")
        c.execute("CREATE TABLE bodies(letter INTEGER, body TEXT)")
        c.execute("INSERT INTO bodies VALUES(3, ?)", ("Dear customer. " * 200 + "The annual visit costs forty florins. " + "Yours. " * 200,))
        c.commit()
        c.close()
        self.config["sources"][0]["text"] = {"path": "bodies.db", "table": "bodies", "key_column": "letter", "join_column": "id", "text_column": "body"}
        self.write(self.config)
        r = self.run_as(self.memory(), "desk", "memory_search", query="annual visit florins")["memories"][0]
        self.assertEqual(r["title"], "Boiler service")
        self.assertGreater(r["passage"], 1)
        self.assertIn("forty florins", r["text"])

    def test_dates(self):
        self.assertEqual([day(x) for x in (1767225600, 1767225600000, "2026-01-01T10:00:00Z", '["2025-01-01", "2026-02-02"]', None, "soon", 7)],
                         ["2026-01-01", "2026-01-01", "2026-01-01", "2026-02-02", "", "", ""])

    def test_a_day_on_which_everything_was_touched_says_nothing(self):
        c = sqlite3.connect(self.home / "files.db")
        c.execute("CREATE TABLE files(id TEXT, name TEXT, changed TEXT, made TEXT)")
        c.executemany("INSERT INTO files VALUES(?,?,?,?)", [("f%d" % i, "file %d" % i, "2026-05-05", "2020-01-01") for i in range(120)]
                      + [("g", "fresh file", "2026-06-06", "2020-01-01")])
        c.commit()
        c.close()
        s = Settings(self.home, {"sources": [{"name": "files", "path": "files.db", "table": "files", "id_column": "id", "title_column": "name",
                                              "columns": ["name"], "date_column": "changed", "created_column": "made"}]})
        t = TableConnector(s.sources[0])
        self.assertEqual((t.get("f5")["when"], t.get("g")["when"]), ("2020-01-01", "2026-06-06"))


class TestSettings(Base):
    def test_mistakes_are_named(self):
        table = self.config["sources"][0]
        for bad, words in (({"colour": 1}, "unknown key colour"), ({"engine": {"principals": {}}}, "clients.json"),
                           ({"engine": {"db_path": "x"}}, "use db"), ({"recall": {"wrods": 1}}, "wrods"),
                           ({"recall": {"skip": "("}}, "valid pattern"),
                           ({"recall": {"scale": "1.2"}}, "scale is a number"), ({"recall": {"scale": 0}}, "more than 0"), ({"recall": {"shift": None}}, "shift is a number"), ({"refresh_minutes": -1}, "refresh_minutes"),
                           ({"sources": [{**table, "tabel": 1}]}, "tabel"), ({"sources": [{"name": "x"}]}, "needs path"),
                           ({"sources": [table, table]}, "same name"), ({"sources": [{**table, "name": "memory"}]}, "cannot be used"),
                           ({"sources": [{**table, "text": {"path": "x"}}]}, "text needs"), ({"listen": {"prot": 1}}, "prot"),
                           ({"companies": {"banks": []}}, "banks"), ({"companies": {"bank": "Example Savers"}}, "companies.bank"),
                           ({"companies": {"customer": ["Example Water", "a."]}}, "companies.customer")):
            with self.assertRaisesRegex(SettingsError, words, msg=str(bad)):
                Settings(self.home, bad)

    def test_a_kind_to_show_reaches_the_masking(self):
        from engine import mask
        self.addCleanup(mask.use_readable)
        self.assertEqual(Settings(self.home, self.config).data["readable"], [])
        for wrong in ("passport", ["ssn"], [1]):
            with self.assertRaisesRegex(SettingsError, "readable"):
                Settings(self.home, {**self.config, "readable": wrong})
        self.write({**self.config, "readable": ["passport"]})
        self.memory()
        self.assertEqual(mask.mask("Passport number: 123456789"), "Passport number: 123456789")
        self.assertIn("«hidden", mask.mask("SSN 123-45-6789"))

    def test_local_companies_reach_the_masking(self):
        from engine import mask
        self.addCleanup(mask.use_companies)
        self.write({**self.config, "companies": {"customer": ["Fakeville Works"]}})
        self.assertIn("«hidden", mask.mask("Fakeville Works, account 1234-56789-012"))
        m = self.memory()
        self.run_as(m, "desk", "memory_list")
        self.assertNotIn("«hidden", mask.mask("Fakeville Works, account 1234-56789-012"))

    def test_hermes_side_jobs_are_off(self):
        e = Settings(self.home, {}).engine_config()
        self.assertEqual([e["git"]["enabled"], e["reaper"]["enabled"], e["sources"]["ocas_journals"]["enabled"]], [False] * 3)


class TestProtocol(Base):
    def setUp(self):
        super().setUp()
        self.m = self.memory()
        self.p = Protocol(self.m)
        self.desk = self.m.clients.by_id["desk"]

    def ask(self, method, params=None, headers=None):
        return self.p.handle(self.desk, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, headers)

    def test_the_older_versions(self):
        for v in LEGACY:
            r = self.ask("initialize", {"protocolVersion": v})[1]["result"]
            self.assertEqual((r["protocolVersion"], r["serverInfo"]["name"]), (v, "chronicle"))
        self.assertEqual(self.ask("initialize", {"protocolVersion": "1999-01-01"})[1]["result"]["protocolVersion"], LEGACY[0])
        self.assertEqual(self.ask("ping")[1]["result"], {})
        self.assertEqual(self.p.handle(self.desk, {"jsonrpc": "2.0", "method": "notifications/initialized"}), (202, None))
        self.assertEqual(self.ask("server/discover")[1]["error"]["code"], -32601)
        r = self.ask("tools/call", {"name": "memory_search", "arguments": {"query": "kiln"}})[1]["result"]
        self.assertFalse(r["isError"])
        self.assertEqual(json.loads(r["content"][0]["text"]), r["structuredContent"])

    def test_the_stateless_version(self):
        meta = {"_meta": {VERSION_KEY: MODERN}}
        head = {"MCP-Protocol-Version": MODERN, "Mcp-Method": "server/discover"}
        r = self.ask("server/discover", meta, head)[1]["result"]
        self.assertEqual((r["resultType"], r["cacheScope"], r["supportedVersions"][0]), ("complete", "private", MODERN))
        call = {"name": "memory_status", "arguments": {}, **meta}
        head = {"MCP-Protocol-Version": MODERN, "Mcp-Method": "tools/call", "Mcp-Name": "memory_status"}
        self.assertEqual(self.ask("tools/call", call, head)[0], 200)
        self.assertEqual(self.ask("tools/call", call, {**head, "Mcp-Name": "=?base64?bWVtb3J5X3N0YXR1cw==?="})[0], 200)
        for change in ({"Mcp-Name": "other"}, {"Mcp-Method": "tools/list"}, {"MCP-Protocol-Version": LEGACY[0]}):
            status, r = self.ask("tools/call", call, {**head, **change})
            self.assertEqual((status, r["error"]["code"]), (400, -32020), change)
        self.assertEqual(self.ask("tools/list", {"_meta": {VERSION_KEY: "2031-01-01"}})[1]["error"]["code"], -32022)
        self.assertEqual(self.ask("initialize", meta, None)[0], 404)

    def test_every_tool_has_a_title(self):
        for t in self.ask("tools/list")[1]["result"]["tools"]:
            self.assertTrue(t["title"] and t["title"] == t["annotations"]["title"])
            self.assertIs(type(t["annotations"]["readOnlyHint"]), bool)
            self.assertIs(type(t["annotations"]["destructiveHint"]), bool)

    def test_nonsense(self):
        for msg in ([], "x", {"id": 1}, {"jsonrpc": "2.0", "id": 1, "method": 4}):
            self.assertEqual(self.p.handle(self.desk, msg)[0], 400)
        self.assertEqual(self.ask("tools/list", [1])[0], 400)
        self.assertTrue(self.ask("tools/call", {"name": "memory_search", "arguments": [1]})[1]["result"]["isError"])

    def test_a_crash_leaks_nothing(self):
        with mock.patch.object(self.m, "run", side_effect=RuntimeError("/secret/path")), self.assertLogs("chronicle.server", "ERROR"):
            out = json.dumps(self.ask("tools/call", {"name": "memory_search", "arguments": {"query": "x"}}))
        self.assertIn("the tool failed (RuntimeError)", out)
        self.assertNotIn("secret", out)

    # -- HTTP, without a socket

    def http(self, method="POST", path="/mcp", body=None, listen=None, **headers):
        h = {"Host": "127.0.0.1:8790", "Authorization": "Bearer desk-token", **{k.replace("_", "-"): v for k, v in headers.items()}}
        raw = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        if method == "POST":
            h.setdefault("Content-Length", str(len(raw)))
        text = "%s %s HTTP/1.0\r\n%s\r\n" % (method, path, "".join("%s: %s\r\n" % kv for kv in h.items() if kv[1] is not None))
        out = io.BytesIO()

        class Conn:
            def makefile(self, mode, *a):
                return io.BytesIO(text.encode() + raw)

            def sendall(self, b):
                out.write(b)

            def settimeout(self, t):
                pass
        cls = handler_for(self.p, {"host": "127.0.0.1", "port": 0, "allowed_hosts": [], "allowed_origins": [], **(listen or {})})
        cls(Conn(), ("127.0.0.1", 1), None)
        head, _, rest = out.getvalue().partition(b"\r\n\r\n")
        return int(head.split()[1]), json.loads(rest) if rest else None

    def test_http(self):
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        self.assertEqual(self.http(body=ping), (200, {"jsonrpc": "2.0", "id": 1, "result": {}}))
        self.assertEqual(self.http(body={"jsonrpc": "2.0", "method": "notifications/initialized"}), (202, None))
        self.assertEqual(self.http("GET", "/health", Authorization=None), (200, {"ok": True}))
        for status, kw in ((401, {"Authorization": None}), (401, {"Authorization": "Bearer nope"}), (401, {"Authorization": "Basic x"}),
                           (403, {"Host": "evil.example"}), (403, {"Origin": "https://evil.example"}), (404, {"path": "/other"}),
                           (411, {"Content_Length": None}), (413, {"Content_Length": "99999999"}), (400, {"body": b"{nope"})):
            self.assertEqual(self.http(**{"body": ping, **kw})[0], status, kw)
        refused = self.http(body=ping, Authorization=None)[1]
        self.assertEqual((refused["id"], refused["error"]["code"]), (1, -32001))
        self.assertEqual(self.http("GET", "/health", Host="evil.example")[0], 404)
        self.assertEqual(self.http("GET", "/mcp")[0], 405)
        open_to = {"allowed_hosts": ["memory.example.com"], "allowed_origins": ["https://app.example.com"]}
        self.assertEqual(self.http(body=ping, listen=open_to, Host="memory.example.com", Origin="https://app.example.com")[0], 200)

    def test_listening_beyond_this_machine_needs_names(self):
        with self.assertRaisesRegex(SettingsError, "allowed_hosts"):
            handler_for(self.p, {"host": "0.0.0.0", "port": 1, "allowed_hosts": [], "allowed_origins": []})
        self.assertEqual([host_name(x) for x in ("[::1]:80", "::1", "a.example:1", "A.example", None)],
                         ["::1", "::1", "a.example", "a.example", ""])


class TestCommandLine(unittest.TestCase):
    def setUp(self):
        self.home = Path(temp_home()) / "server"
        self.env = {**os.environ, "CHRONICLE_EMBED_MODEL": "hashing", "CHRONICLE_SERVER_HOME": str(self.home)}

    def cli(self, *args, code=0, stdin=None):
        r = subprocess.run([sys.executable, str(ROOT / "chronicle_server"), *args], capture_output=True, text=True, env=self.env,
                           cwd=str(self.home.parent), input=stdin)
        self.assertEqual(r.returncode, code, r.stderr + r.stdout)
        return r.stdout

    def test_from_nothing_to_a_connected_agent(self):
        self.cli("init")
        self.cli("init", code=2)
        token = self.cli("client", "add", "desk", "--write", "--reads", "*").strip()
        self.assertGreater(len(token), 30)
        saved = (self.home / "clients.json").read_text()
        self.assertNotIn(token, saved)
        self.assertIn(clients.digest(token), saved)
        for f in ("clients.json", "config.json"):
            self.assertEqual((self.home / f).stat().st_mode & 0o777, 0o600)
        self.cli("call", "memory_remember", '{"content": "Pat Testley keeps bees"}', "--client", "desk")
        self.assertIn("keeps bees", self.cli("call", "memory_search", '{"query": "bees"}', "--client", "desk"))
        out = self.cli("serve", "--stdio", "--client", "desk", stdin="\n".join(json.dumps(x) for x in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": LEGACY[0]}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory_search", "arguments": {"query": "bees"}}})) + "\nnope\n")
        answers = [json.loads(x) for x in out.splitlines()]
        self.assertEqual([a.get("id") for a in answers], [1, 2, None])
        self.assertIn("keeps bees", json.dumps(answers[1]))
        self.assertIn("client      desk, write", self.cli("check"))
        q = self.home / "q.jsonl"
        q.write_text('{"query": "who keeps bees", "expect": "Testley"}\n{"query": "passport number", "unknown": true}\n')
        self.assertIn("found 1 of 1 in the first five; 0 of 1 unknowns", self.cli("score", str(q), "--client", "desk"))
        self.cli("client", "off", "desk")
        self.cli("call", "memory_search", '{"query": "bees"}', "--client", "desk", code=2)
        self.cli("client", "remove", "desk")
        self.cli("client", "off", "desk", code=2)

    ASK = "\n".join(json.dumps(x) for x in (
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": LEGACY[0]}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "memory_remember", "arguments": {"content": "Pat Testley keeps bees"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "memory_search", "arguments": {"query": "bees"}}}))

    def start(self, name, *more):
        out = self.cli("serve", "--stdio", "--client", name, "--setup", *more, stdin=self.ASK + "\n")
        return [json.loads(x) for x in out.splitlines()]

    def test_an_agent_that_starts_it_needs_no_setup(self):
        answers = self.start("desk")
        self.assertIn("keeps bees", json.dumps(answers[3]))
        made = clients.read(self.home / "clients.json")["desk"]
        self.assertEqual((made["access"], made["reads"], made["sources"], made["can_change"], made["token_sha256"]),
                         ("write", [], [], "own", None))
        s = Settings.load(self.home)
        self.assertEqual(s.data["engine"]["embeddings"], {"model": "hashing"})       # nothing is looked for or sent
        self.assertFalse(s.data["log"]["arguments"])
        self.assertNotIn("Testley", (self.home / "logs" / "calls.jsonl").read_text())
        for f in ("clients.json", "config.json", "chronicle.db"):
            self.assertEqual((self.home / f).stat().st_mode & 0o777, 0o600)
        # a second agent shares the folder, and does not see the first one's memories
        search = self.ASK.splitlines()[3] + "\n"
        self.assertNotIn("Testley", self.cli("serve", "--stdio", "--client", "phone", "--setup", stdin=search))
        self.assertIn("Testley", self.cli("serve", "--stdio", "--client", "desk", "--setup", stdin=search))

    def test_setup_leaves_what_is_there_alone(self):
        self.cli("init")
        self.cli("client", "add", "desk", "--write", "--reads", "*")
        before = {f: (self.home / f).read_text() for f in ("config.json", "clients.json")}
        self.start("desk")
        self.assertEqual({f: (self.home / f).read_text() for f in before}, before)
        self.cli("client", "off", "desk")
        self.assertTrue(all("error" in a for a in self.start("desk")))          # turned off stays off
        (self.home / "clients.json").write_text("{nope")
        self.cli("serve", "--stdio", "--client", "desk", "--setup", code=2, stdin="")
        self.assertEqual((self.home / "clients.json").read_text(), "{nope")
        self.cli("serve", "--setup", "--client", "desk", code=2)
        self.cli("serve", "--stdio", "--setup", "--client", "Not A Name", code=2, stdin="")

    def test_agents_that_start_for_the_first_time_together(self):
        cmd = [sys.executable, str(ROOT / "chronicle_server"), "serve", "--stdio", "--setup", "--client"]
        run = [subprocess.Popen(cmd + ["agent%d" % (i % 3)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=self.env) for i in range(6)]
        for i, p in enumerate(run):
            p.stdin.write(self.ASK.replace("Testley", "Testley%d" % i) + "\n")
            p.stdin.flush()
        for i, p in enumerate(run):
            out, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, err)
            self.assertIn("Testley%d keeps bees" % i, out.splitlines()[3], err)
        self.assertEqual(set(clients.read(self.home / "clients.json")), {"agent0", "agent1", "agent2"})
        self.assertEqual([f.name for f in self.home.iterdir() if f.name.endswith(".new")], [])

    def test_a_change_of_the_clients_waits_for_the_one_before_it(self):
        self.start("desk")
        cmd = [sys.executable, str(ROOT / "chronicle_server")]
        with clients.changing(self.home):                       # one program is slow, and has read the list already
            known = clients.read(self.home / "clients.json")
            others = [subprocess.Popen(cmd + more, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env)
                      for more in (["serve", "--stdio", "--setup", "--client", "phone"], ["client", "add", "laptop"])]
            time.sleep(1.5)
            self.assertEqual([p.poll() for p in others], [None, None])
            known["tablet"] = {**known["desk"], "id": "tablet"}
            clients.save(self.home / "clients.json", known)
        for p in others:
            self.assertEqual(p.wait(timeout=60), 0, p.communicate()[1])
            p.communicate()
        self.assertEqual(set(clients.read(self.home / "clients.json")), {"desk", "phone", "laptop", "tablet"})
        # one that is stopped halfway leaves nothing behind that others wait for
        hold = "import sys, time; sys.path.insert(0, %r); from pathlib import Path; from chronicle_server import clients\n" \
               "with clients.changing(Path(%r)):\n    print('in', flush=True); time.sleep(60)" % (str(ROOT), str(self.home))
        p = subprocess.Popen([sys.executable, "-c", hold], stdout=subprocess.PIPE, env=self.env)
        self.assertEqual(p.stdout.readline().strip(), b"in")
        p.kill()
        p.communicate()
        self.start("late")
        self.assertIn("late", clients.read(self.home / "clients.json"))

    def test_saving_only_when_asked_and_without_a_log(self):
        usual, careful = self.start("desk"), self.start("desk", "--save-when-asked", "--no-log")
        said = lambda a: (a[0]["result"]["instructions"], next(t for t in a[1]["result"]["tools"] if t["name"] == "memory_remember")["description"])  # noqa: E731
        self.assertNotIn("only when", " ".join(said(usual)))
        for text in said(careful):
            self.assertIn("only when", text)
        self.assertEqual(len((self.home / "logs" / "calls.jsonl").read_text().splitlines()), 2)      # both from the first start

    def keep_log_levels(self):
        for name in ("chronicle", "engine", "chronicle.config", "chronicle.server"):      # main() sets these for its own process
            log = logging.getLogger(name)
            self.addCleanup(log.setLevel, log.level)

    def test_what_it_prints_for_other_programs(self):
        self.keep_log_levels()
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            base = ["--home", str(self.home)]
            for args in (["init"], ["client", "add", "desk"], ["connect", "desk"], ["connect", "desk", "--stdio"],
                         ["connect", "desk", "--format", "claude", "--url", "https://memory.example.com/mcp"],
                         ["connect", "desk", "--format", "hermes"], ["service", "--format", "systemd"], ["service", "--format", "launchd"]):
                self.assertEqual(cli.main(base + args), 0, args)
        out = out.getvalue()
        self.assertIn('"url": "http://127.0.0.1:8790/mcp"', out)
        self.assertIn("claude mcp add --transport http --scope user chronicle https://memory.example.com/mcp", out)
        self.assertIn("Bearer YOUR_TOKEN", out)
        self.assertIn("ExecStart=", out)
        self.assertIn("<key>ProgramArguments</key>", out)

    def test_what_it_prints_for_each_agent(self):
        """The settings as the agents' own programs write or read them. Codex 0.180.0 and Gemini CLI 0.74.1 were tried."""
        self.keep_log_levels()
        def said(*args):
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["--home", str(self.home), *args]), 0, args)
            return out.getvalue()
        said("init")
        said("client", "add", "desk")
        serve = ["serve", "--stdio", "--client", "desk"]
        for agent, begin in (("claude", ["claude", "mcp", "add", "--transport", "stdio", "--scope", "user", "chronicle", "--"]),
                             ("gemini", ["gemini", "mcp", "add", "--scope", "user", "chronicle"]), ("grok", ["grok", "mcp", "add", "chronicle", "--"])):
            words = shlex.split(said("connect", "desk", "--stdio", "--format", agent))
            self.assertEqual((words[:len(begin)], words[-4:]), (begin, serve))
            words = shlex.split(said("connect", "desk", "--format", agent, "--url", "https://memory.example.com/mcp"))
            self.assertEqual(words[-3:], ["https://memory.example.com/mcp", "--header", "Authorization: Bearer YOUR_TOKEN"])
        try:
            import tomllib
        except ImportError:                                  # Python 3.10 and older
            return
        one = tomllib.loads(said("connect", "desk", "--stdio", "--format", "codex"))["mcp_servers"]["chronicle"]
        self.assertEqual((sorted(one), one["args"][-4:]), (["args", "command"], serve))
        one = tomllib.loads(said("connect", "desk", "--format", "codex"))["mcp_servers"]["chronicle"]
        self.assertEqual(one, {"url": "http://127.0.0.1:8790/mcp", "http_headers": {"Authorization": "Bearer YOUR_TOKEN"}})

    def test_it_runs_as_a_module_too(self):
        r = subprocess.run([sys.executable, "-m", "chronicle_server", "--version"], cwd=str(ROOT), capture_output=True, text=True)
        self.assertRegex(r.stdout, r"^Chronicle \d+\.\d+\.\d+")


if __name__ == "__main__":
    unittest.main()
