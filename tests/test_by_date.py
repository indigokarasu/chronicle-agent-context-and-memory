"""The last and the next of something, and what a connector may say about itself: `suggest` and `coverage`.

One made-up calendar is read twice, through a connector and as a table, and both have to give the same order."""

import json
import sqlite3
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import fixtures_connector as demo
from _tmp_support import temp_home
from test_memory_server import Meaning, numpy

from chronicle_server import clients, recall
from chronicle_server.memory import Memory
from chronicle_server.protocol import INSTRUCTIONS, WHEN_ASKED
from chronicle_server.settings import USUAL, Settings, SettingsError
from engine.conformance import advice, check
from engine.connectors import Hosted

EVENTS = '''
import sqlite3
class Events:
    def __init__(self, o): self.o = o
    def rows(self, more="", args=()):
        c = sqlite3.connect(self.o["db"])
        got = c.execute("SELECT id, title, note, day FROM events " + more, args).fetchall()
        c.close()
        return [{"id": str(i), "type": "event", "title": t, "text": "note: %s" % n, "when": d} for i, t, n, d in got]
    def describe(self):
        return {"interface": 1, "name": "events", "version": "1", "title": "Events", "about": "Made-up events.", "record_types": ["event"],
                "supports": ["describe", "health", "get", "search", "changes"], **({"suggest": self.o["suggest"]} if "suggest" in self.o else {})}
    def health(self):
        return {"ok": True, "records": len(self.rows()), "as_of": "2026-01-01", **({"coverage": self.o["coverage"]} if "coverage" in self.o else {})}
    def get(self, id): return (self.rows("WHERE id=?", (id,)) or [None])[0]
    def search(self, query, limit=20, type=None): return []
    def changes(self, since=None, limit=100):
        got = self.rows("ORDER BY id")
        return {"records": got[int(since or 0):int(since or 0) + limit], "full": True, "more": len(got) > int(since or 0) + limit, "next": str(int(since or 0) + limit)}
def connector(options): return Events(options)
'''


def day(n) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


class Base(unittest.TestCase):
    ROWS = [("Kiln repair", "Exampleton Works", n) for n in (-400, -90, -30, 45, 200)] + [
        ("Boiler service", "Fakeville Heating", -300), ("Boiler service", "Fakeville Heating", 60),
        ("Honey tasting", "Pat Testley", -12), ("Visit from Kim Mockford", "Harbor Cafe", 2), ("Visit from Kim Mockford", "Harbor Cafe", -5),
        ("Library board", "Room 4", 1), ("Library board", "Room 4", -1)]

    def setUp(self):
        self.home = Path(temp_home())
        self.db = self.home / "events.db"
        self.store(self.ROWS)
        self.file = self.home / "events_connector.py"
        self.file.write_text(EVENTS, encoding="utf-8")
        self.connector = {"name": "events", "connector": str(self.file), "options": {"db": str(self.db), "suggest": {"by_date": True}}}
        self.table = {"name": "events", "path": str(self.db), "table": "events", "id_column": "id", "title_column": "title",
                      "columns": ["note"], "date_column": "day"}

    def store(self, rows):
        c = sqlite3.connect(self.db)
        c.execute("DROP TABLE IF EXISTS events")
        c.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, title TEXT, note TEXT, day TEXT)")
        c.executemany("INSERT INTO events(title, note, day) VALUES(?,?,?)", [(t, n, day(d)) for t, n, d in rows])
        c.commit()
        c.close()

    def memory(self, *sources, meaning=False, **config):
        (self.home / "config.json").write_text(json.dumps({"engine": {"embeddings": {"model": "hashing"}}, "sources": list(sources), **config}))
        clients.save(self.home / "clients.json", {"desk": {"id": "desk", "access": "write", "reads": ["*"], "sources": ["*"]}})
        m = Memory(Settings.load(self.home))
        self.addCleanup(m.close)
        if meaning:
            m.core.embedder = m.core.reducer.embedder = m.recall.embedder = Meaning()
        self.report = m.refresh()
        self.assertEqual(self.report["problems"], [])
        return m

    @staticmethod
    def ask(m, query, **more):
        return m.run(m.clients.by_id["desk"], "memory_search", {"query": query, **more})

    def days(self, m, query, **more):
        return [x["when"] for x in self.ask(m, query, **more)["memories"]]


class TestTheQuestion(unittest.TestCase):
    def test_which_questions_ask_for_the_last(self):
        for q in ("last dentist visit", "Last email from Pat", "last chat with Kim", "last birthday party", "my last holiday"):
            self.assertTrue(recall.LATEST.search(q), q)
        for q in ("last week", "last Friday", "last night", "last name of Pat", "Last year with Pat", "last", "last two months", "at last a holiday"):
            self.assertFalse(recall.LATEST.search(q), q)

    def test_which_questions_ask_for_the_next(self):
        for q in ("When is my next dentist appointment?", "what's my next class", "What is coming up", "what's coming up this week", "upcoming trips",
                  "next dentist appointment", "Next dentist appointment", "What's next?", "What\u2019s next on my calendar", "When do I fly next?",
                  "When is Pat's next birthday", "our next holiday", "What are my next three meetings", "the next time I see Pat",
                  "When is the next pottery class", "When was my next appointment again", "my next day off", "NEXT FLIGHT", "soonest free table"):
            self.assertTrue(recall.NEXT.search(q), q)
        for q in ("the shop next door", "What happens in the next two months", "my next door neighbour", "What did I order from Next",
                  "Next order number", "returns at Next", "When is Next open", "next week", "What do I have next Friday", "the next few days",
                  "what are the next steps for the kitchen", "What did Pat say next", "the next thing Pat said was no", "who did I sit next to",
                  "coming up with a name", "next to the bank", "what is due in the next 30 days", "next year's budget", "next January"):
            self.assertFalse(recall.NEXT.search(q), q)

    def test_when_is(self):
        for q in ("When is my dentist appointment", "when's the fair", "When do we leave"):
            self.assertTrue(recall.WHEN.search(q), q)
        for q in ("When did I buy tea", "When was the fair", "whenever is fine"):
            self.assertFalse(recall.WHEN.search(q), q)


class TestTheOrder(Base):
    ASKED = (("When was my last kiln repair?", [-30, -90, -400]), ("latest kiln repair", [-30, -90, -400]), ("When is my next kiln repair?", [45, 200]),
             ("upcoming kiln repair", [45, 200]), ("When is the boiler service?", [60]), ("When was the last boiler service?", [-300]),
             ("when do I see Kim Mockford next", [2]), ("When did I last see Kim Mockford", [-5]))

    def look(self, **how):
        found = []
        for source in (self.connector, self.table):
            m = self.memory(source, **how)
            for q, want in self.ASKED:
                got = self.ask(m, q)["memories"]
                self.assertEqual([x["when"] for x in got][:len(want)], [day(n) for n in want], (source.get("table"), q))
            found.append([self.days(m, q) for q, _want in self.ASKED])
        self.assertEqual(*found)

    def test_what_ranks_lower_is_not_the_last_or_the_next_one(self):
        lower = {**self.table, "demote": "newsletter|^bulk: yes$"}
        for meaning in (False, True) if numpy else (False,):
            for q, sign in (("When was my last kiln repair?", -1), ("When is my next kiln repair?", 1)):
                self.store([("Kiln repair", "Exampleton Works", 30 * sign), ("Kiln repair newsletter", "Exampleton Works", 2 * sign)])
                self.assertEqual(self.days(self.memory(self.table, meaning=meaning), q), [day(2 * sign), day(30 * sign)])
                self.assertEqual(self.days(self.memory(lower, meaning=meaning), q), [day(30 * sign), day(2 * sign)])
                self.store([("Kiln repair newsletter", "Exampleton Works", n * sign) for n in (9, 2)])          # nothing else: the date decides
                self.assertEqual(self.days(self.memory(lower, meaning=meaning), q), [day(2 * sign), day(9 * sign)])

    def test_the_last_newsletter_when_that_is_asked_for(self):
        self.store([("Boiler newsletter", "Fakeville Heating", -40 - n) for n in range(18)] + [
            ("Kiln newsletter", "Exampleton Works", -9), ("Kiln repair", "Exampleton Works", -30)])
        m = self.memory({**self.table, "demote": "newsletter"})
        self.assertEqual(self.days(m, "the last kiln newsletter")[:2], [day(-9), day(-30)])
        self.assertEqual(self.days(m, "the last one about the kiln")[:2], [day(-30), day(-9)])

    def test_a_later_passage_ranks_lower_with_its_record(self):
        # what the pattern looks for stands at the top; the question is answered far below it
        long = "bulk: yes\n\n" + "Glaze colours and opening hours of the shop. " * 60 + "\n\nKiln repair by Kim Mockford, this week only."
        self.store([("Kiln repair", "by Kim Mockford", -30), ("Offers", long, -2)])
        for meaning in (False, True) if numpy else (False,):
            m = self.memory({**self.table, "demote": r"(?m)^(note: )?bulk: yes$"}, meaning=meaning)
            self.assertEqual(self.days(m, "When was the last kiln repair by Kim Mockford?"), [day(-30), day(-2)])
            for by_date in (True, False):                                       # and in a question that asks for no order
                score = {}
                for demote in (None, r"(?m)^(note: )?bulk: yes$"):
                    m = self.memory({**self.table, "by_date": by_date, "demote": demote}, meaning=meaning)
                    score[demote] = {x["title"]: x["score"] for x in self.ask(m, "kiln repair by Kim Mockford")["memories"]}
                plain, lower = score.values()
                self.assertEqual(lower["Kiln repair"], plain["Kiln repair"])
                self.assertAlmostEqual(plain["Offers"] - lower["Offers"], 0.04, 3)

    def test_a_word_found_nowhere_does_not_hide_the_name(self):
        self.store([("Casey Placeholt", "the bees are out again", -44), ("Uma Placeholt", "thanks for lunch", -3)] + [
            ("Person%d Testley" % n, "thanks for lunch", -100 - n) for n in range(40)])
        m = self.memory(self.table)
        for q in ("When did I last text Casey Placeholt?", "When did I last message Casey Placeholt?", "last text from Casey Placeholt"):
            self.assertEqual(self.days(m, q)[0], day(-44), q)

    def test_a_connector_and_a_table_give_the_same(self):
        self.look()

    @unittest.skipUnless(numpy, "numpy is not installed: search goes by words only")
    def test_with_meaning_too(self):
        self.look(meaning=True)

    def test_what_lies_ahead_is_not_the_last(self):
        self.store([("Pottery class", "with Kim", 60), ("Pottery", "class with Kim at the studio, bring clay", -20)])
        self.assertEqual(self.days(self.memory(self.connector), "When was my last pottery class?"), [day(-20), day(60)])

    def test_what_is_coming_up(self):
        for meaning in (False, True) if numpy else (False,):
            m = self.memory(self.connector, meaning=meaning)
            for q in ("What is coming up?", "what do I have coming up this week", "What's next?"):
                r = self.ask(m, q, limit=4)
                self.assertEqual([x["when"] for x in r["memories"]], [day(1), day(2), day(45), day(60)], q)
                self.assertTrue(r["close_match"] and all(x["close"] for x in r["memories"]))

    def test_nothing_ahead_is_said(self):
        m = self.memory(self.connector)
        r = self.ask(m, "When is my next honey tasting?")
        self.assertEqual(r["memories"][0]["when"], day(-12))
        self.assertIn("nothing dated today or later matches", r["note"])
        self.assertNotIn("today or later", self.ask(m, "When is my next kiln repair?")["note"])

    def test_today_is_both(self):
        self.store([("Fair", "Town Hall", n) for n in (-3, 0, 3)])
        m = self.memory(self.connector)
        self.assertEqual((self.days(m, "When was the latest fair"), self.days(m, "my next fair")), ([day(0), day(-3), day(3)], [day(0), day(3), day(-3)]))

    def test_more_today_than_later(self):
        self.store([("Fair", "Town Hall", 0), ("Fair", "Market Square", 0), ("Fair", "Harbor", 3)])
        m = self.memory(self.connector)
        self.assertEqual(self.days(m, "my next fair")[0], day(0))
        self.store([("Fair", "Town Hall", 0)])
        r = self.ask(self.memory(self.connector), "What is coming up?")
        self.assertEqual([x["when"] for x in r["memories"]], [day(0)])

    def test_what_came_in_today_is_no_coming_event(self):
        mail = {**self.table, "name": "mail", "table": "mail"}
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE mail(id INTEGER PRIMARY KEY, title TEXT, note TEXT, day TEXT)")
        c.executemany("INSERT INTO mail(title, note, day) VALUES(?,?,?)", [("Kiln repair", "Exampleton Works", day(-1 - n % 5)) for n in range(9)]
                      + [("Kiln repair", "Exampleton Works", day(0))] * 3 + [("Wrong clock", "spam", "2999-01-01")])
        c.commit()
        c.close()
        m = self.memory(self.connector, mail)
        for q, n in (("When is my next kiln repair?", 45), ("What is coming up?", 1)):
            r = self.ask(m, q)["memories"][0]
            self.assertEqual((r["source"], r["when"]), ("events", day(n)), q)

    def test_a_class_every_week_for_years(self):
        self.store([("Pottery class", "with Kim", 7 * n + 3) for n in range(-400, 9)] + [("Yoga %d" % i, "x", n) for i, n in enumerate([-1, 1] * 30)]
                   + [("Errand %d" % i, "y", -30 - i) for i in range(4000)])
        m = self.memory(self.connector)
        self.assertEqual(self.days(m, "When was my last pottery class?")[:2], [day(-4), day(-11)])
        self.assertEqual(self.days(m, "When is my next pottery class?")[:2], [day(3), day(10)])

    def test_one_result_per_title_shows_the_right_day(self):
        m = self.memory({**self.connector, "one_per_title": True})
        for q, n in (("When is my next kiln repair?", 45), ("When was my last kiln repair?", -30)):
            self.assertEqual(self.days(m, q)[0], day(n))

    def test_a_connector_that_says_nothing_is_ranked_by_match(self):
        del self.connector["options"]["suggest"]
        m = self.memory(self.connector)
        self.assertEqual(m.recall.dated, set())
        self.assertEqual({k: m.settings.sources[0][k] for k in USUAL}, USUAL)
        self.assertNotIn("today or later", json.dumps(self.ask(m, "When is my next honey tasting?")))

    def test_the_next_across_sources(self):
        other = {**self.table, "name": "bookings", "table": "bookings"}
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE bookings(id INTEGER PRIMARY KEY, title TEXT, note TEXT, day TEXT)")
        c.execute("INSERT INTO bookings VALUES(1, 'Kiln repair', 'Exampleton Works', ?)", (day(20),))
        c.commit()
        c.close()
        self.assertEqual(self.days(self.memory(self.connector, other), "my next kiln repair")[:3], [day(20), day(45), day(200)])


class TestSmall(Base):
    def test_words_that_are_everywhere_still_find(self):
        self.store([("Pottery class", "", 7 * n) for n in range(-150, 5)] + [("Walk %d" % i, "", -i) for i in range(400)])
        r = self.ask(self.memory(self.connector), "pottery class")
        self.assertEqual({x["title"] for x in r["memories"]}, {"Pottery class"})
        self.assertTrue(r["close_match"])


class TestSuggest(Base):
    def spec(self, suggest, **config):
        self.connector["options"]["suggest"] = suggest
        return self.memory({**self.connector, **config}).settings.sources[0]

    def test_the_config_wins(self):
        every = {"by_date": True, "cards": True, "one_per_title": True, "demote": "newsletter", "passages": 7, "min_keep": 0.5, "stale_days": 90000}
        s = self.spec(every)
        self.assertEqual({k: s[k] for k in every}, every)
        mine = {"by_date": False, "cards": False, "one_per_title": False, "demote": None, "passages": 48, "min_keep": 0.9, "stale_days": 0}
        s = self.spec(every, **mine)
        self.assertEqual({k: s[k] for k in mine}, mine)

    def test_what_is_wrong_is_dropped_and_logged(self):
        bad = {"by_date": "yes", "cards": 1, "demote": "(", "passages": 0, "min_keep": 2, "stale_days": -1, "colour": "red", "one_per_title": True}
        with self.assertLogs("chronicle.connectors", "WARNING") as log:
            s = self.spec(bad)
        self.assertEqual({k: s[k] for k in USUAL}, {**USUAL, "one_per_title": True})
        for word in ("by_date is true or false", "demote is a valid pattern", "unknown key: colour"):
            self.assertIn(word, "\n".join(log.output))
        with self.assertLogs("chronicle.connectors", "WARNING"):
            self.assertEqual({k: v for k, v in self.spec(["by_date"]).items() if k in USUAL}, USUAL)

    def test_an_agent_is_not_told(self):
        m = self.memory(self.connector)
        told = m.run(m.clients.by_id["desk"], "connector_read", {"connector": "events", "method": "describe"})
        self.assertEqual((told["name"], "suggest" in told), ("events", False))

    def test_a_table(self):
        self.assertTrue(Settings(self.home, {"sources": [self.table]}).sources[0]["by_date"])
        self.assertFalse(Settings(self.home, {"sources": [{**self.table, "by_date": False}]}).sources[0]["by_date"])
        for wrong in ({**self.table, "by_date": True, "date_column": None}, {**self.table, "by_date": "yes"}, {**self.table, "enabled": "no"}):
            with self.assertRaises(SettingsError):
                Settings(self.home, {"sources": [wrong]})

    @unittest.skipUnless(numpy, "numpy is not installed: there are no vectors to keep")
    def test_a_new_suggestion_makes_no_new_vectors(self):
        del self.connector["options"]["suggest"]
        self.memory(self.connector, meaning=True).close()
        self.assertEqual(self.report["vectors"]["embedded"], len(self.ROWS))
        for suggest in ({"by_date": True}, {"by_date": True, "one_per_title": True, "passages": 90}):
            self.connector["options"]["suggest"] = suggest
            self.memory(self.connector, meaning=True).close()
            self.assertEqual(self.report["vectors"], {"embedded": 0, "waiting": 0})


class TestCoverage(Base):
    def health(self, coverage):
        import importlib.util
        spec = importlib.util.spec_from_file_location("events_connector", self.file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return Hosted("events", module.connector({"db": str(self.db), "coverage": coverage})).health()

    def test_what_is_passed_on(self):
        good = {"from": "2015-05-20", "cut": 210, "without_text": 146, "unnamed": 0, "left_out": 3}
        self.assertEqual(self.health(good)["coverage"], good)
        self.assertEqual(self.health({"from": "2015-05-20T10:00:00Z"})["coverage"], {"from": "2015-05-20"})
        with self.assertLogs("chronicle.connectors", "WARNING"):
            self.assertEqual(self.health({"from": "May", "cut": -1, "unnamed": True, "without_text": 1.5, "to": "2026-01-01", "left_out": 2})["coverage"], {"left_out": 2})
        with self.assertLogs("chronicle.connectors", "WARNING"):
            self.assertNotIn("coverage", self.health("all of it"))


class TestAdvice(Base):
    def test_the_demo(self):
        data = str(self.home / "demo.json")
        Path(data).write_text(json.dumps(demo.ROWS), encoding="utf-8")
        self.assertEqual(check(demo.Demo, {"data": data}), [])
        said = "\n".join(advice(demo.Demo, {"data": data}))
        for words in ("an option it does not know is accepted", "no suggest", "no coverage", "leave anything out"):
            self.assertIn(words, said)

    def test_days_and_wrong_keys(self):
        with self.assertLogs("chronicle.connectors", "WARNING"):
            m = self.memory({**self.connector, "options": {"db": str(self.db), "suggest": {"by_dat": True}, "coverage": {"cut": "many"}}})
            impl = m.hub.items["events"].impl
            impl.health()
            said = "\n".join(advice(lambda o: type(impl)({**impl.o, **o})))
        for words in ("unknown key: by_dat", "cut is a whole number", "12 of the first 12 records"):
            self.assertIn(words, said)

    def test_a_broken_one_gets_none(self):
        self.assertEqual(advice(lambda o: 1 / 0), [])


class TestWhenToLook(unittest.TestCase):
    def test_every_agent_is_told(self):
        for text in (INSTRUCTIONS, WHEN_ASKED):
            self.assertIn("Search it by yourself, before you answer", text)
        self.assertIn("only when they ask", WHEN_ASKED)


if __name__ == "__main__":
    unittest.main()
