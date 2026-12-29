"""Connectors: the one interface to other stores (engine/connectors.py) and its conformance test.

All data is made up."""

import json
import os
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import fixtures_connector as demo
from _tmp_support import temp_home

from engine.conformance import check
from engine.connectors import ConnectorError, ConnectorHub, Hosted, clean_fact, clean_record, load
from engine.core import ChronicleCore

HERE = Path(__file__).parent
ANYONE = lambda name: True  # noqa: E731


def data_file(folder, rows=None):
    p = Path(folder) / "demo.json"
    p.write_text(json.dumps(rows or demo.ROWS), encoding="utf-8")
    return str(p)


class Base(unittest.TestCase):
    def setUp(self):
        self.home = temp_home()
        self.data = data_file(self.home)


class TestHub(Base):
    def hub(self, **limits):
        self.facts = []
        h = ConnectorHub(os.path.join(self.home, "queue.db"), lambda who, fact: self.facts.append((who, fact)))
        h.add("demo", load(HERE / "fixtures_connector.py", {"data": self.data}), **limits)
        return h

    def test_each_read_method(self):
        h = self.hub()
        self.assertEqual(h.read(ANYONE, "demo", "describe")["record_types"], ["person", "trip"])
        self.assertTrue(h.read(ANYONE, "demo", "health")["ok"])
        self.assertEqual(h.read(ANYONE, "demo", "get", id="p2")["record"]["title"], "Robin Samplewood")
        self.assertIsNone(h.read(ANYONE, "demo", "get", id="nobody")["record"])
        self.assertEqual([r["id"] for r in h.read(ANYONE, "demo", "search", query="bees")["records"]], ["p2"])
        first = h.read(ANYONE, "demo", "changes", limit=4)
        self.assertTrue(first["more"])
        last = h.read(ANYONE, "demo", "changes", since=first["next"])
        self.assertEqual([r["id"] for r in last["records"]], ["t2"])
        self.assertEqual(h.read(ANYONE, "demo", "changes", since=last["next"])["records"], [])

    def test_every_record_names_its_source_and_hides_secrets(self):
        for method, kw in (("get", {"id": "p1"}), ("search", {"query": "potter"}), ("changes", {})):
            out = self.hub().read(ANYONE, "demo", method, **kw)
            for r in [out["record"]] if method == "get" else out["records"]:
                self.assertEqual(r["source"], "demo")
            self.assertNotIn("4821", json.dumps(out))
            self.assertIn("«hidden: PIN or door code»", json.dumps(out, ensure_ascii=False))

    def test_a_record_that_is_still_the_same_is_only_named(self):
        h = Hosted("people", demo.connector({"data": self.data}))
        first = h.changes(None, 100, {})
        self.assertEqual((len(first["records"]), first["same"]), (5, []))
        rows = [{**r, "text": "Moved to Exampleton"} if r["id"] == "p3" else r for r in demo.ROWS]
        Path(self.data).write_text(json.dumps(rows), encoding="utf-8")
        again = h.changes(None, 100, first["fingerprints"])
        self.assertEqual(([r["id"] for r in again["records"]], sorted(again["same"])), (["p3"], ["p1", "p2", "t1", "t2"]))
        self.assertNotIn("same", h.changes(None, 100))

    def test_a_connector_the_caller_may_not_read_does_not_exist(self):
        h = self.hub(propose=True, actions=["rename"])
        none = lambda name: False  # noqa: E731
        self.assertEqual(h.list(none), [])
        for call in (lambda: h.read(none, "demo", "search", query="x"), lambda: h.collect(none, "demo"),
                     lambda: h.act(none, "demo", "rename", {})):
            with self.assertRaisesRegex(ConnectorError, "no such connector"):
                call()
        h.collect(ANYONE, "demo")
        self.assertEqual(h.proposals(none), [])
        with self.assertRaises(ConnectorError):
            h.review(none, "me", h.proposals(ANYONE)[0]["proposal_id"], "accept")

    def test_changing_the_outside_is_off_until_the_config_names_the_action(self):
        with self.assertRaisesRegex(ConnectorError, "turned off"):
            self.hub().act(ANYONE, "demo", "rename", {"id": "p1", "to": "x"})
        with self.assertRaisesRegex(ConnectorError, "no action"):
            self.hub(actions=["erase"]).act(ANYONE, "demo", "erase")
        self.assertEqual(self.hub(actions=["rename"]).act(ANYONE, "demo", "rename", {"id": "p1", "to": "Pat T."}),
                         {"renamed": "p1"})

    def test_a_method_the_connector_does_not_offer_is_refused(self):
        class Small(demo.Demo):
            def describe(self):
                d = super().describe()
                return {**d, "supports": ["describe", "health", "get", "search"], "actions": []}
        h = ConnectorHub(os.path.join(self.home, "q.db"))
        h.add("small", Small({"data": self.data}), propose=True)
        with self.assertRaisesRegex(ConnectorError, "does not offer changes"):
            h.read(ANYONE, "small", "changes")
        with self.assertRaisesRegex(ConnectorError, "does not offer propose"):
            h.collect(ANYONE, "small")
        with self.assertRaisesRegex(ConnectorError, "read offers"):
            h.read(ANYONE, "small", "act")

    def test_a_wrong_description_is_refused(self):
        for change in ({"interface": 2}, {"supports": ["describe"]}, {"record_types": []},
                       {"supports": ["describe", "health", "get", "search", "fly"]}):
            class Bad(demo.Demo):
                def describe(self, change=change):
                    return {**super().describe(), **change}
            with self.assertRaises(ConnectorError, msg=str(change)):
                ConnectorHub(os.path.join(self.home, "q.db")).add("bad", Bad({"data": self.data}))

    def test_a_failure_says_which_method_and_leaks_nothing(self):
        h = self.hub()
        os.unlink(self.data)
        self.assertEqual(h.read(ANYONE, "demo", "health"), {"ok": False, "detail": "demo: health failed (FileNotFoundError)"})
        with self.assertRaises(ConnectorError) as e:
            h.read(ANYONE, "demo", "search", query="potter")
        self.assertNotIn(self.home, str(e.exception))

    def test_records_and_facts_that_cannot_be_used(self):
        good = {"id": "a", "type": "person", "title": "x"}
        for bad in ({**good, "id": ""}, {**good, "id": 7}, {**good, "type": "robot"}, {**good, "when": "last week"},
                    {**good, "text": ["x"]}, "a"):
            with self.assertRaises(ValueError, msg=str(bad)):
                clean_record(bad, "demo", ["person"])
        out = clean_record({**good, "extra": 1, "link": "javascript:alert(1)"}, "demo", ["person"])
        self.assertEqual(out, {**good, "source": "demo"})
        link = "https://example.com/reset?token=" + "ab12" * 8
        self.assertNotIn("link", clean_record({**good, "link": link}, "demo", ["person"]))
        fact = {"subject": "Dr. Pat Testley", "attribute": "Works At", "value": "Fakeville Clinic", "record_id": "p1"}
        self.assertEqual({k: clean_fact(fact, "demo")[k] for k in ("subject", "attribute", "confidence")},
                         {"subject": "Dr Pat Testley", "attribute": "works_at", "confidence": 0.5})
        for bad in ({"value": ""}, {"record_id": None}, {"confidence": 2}, {"confidence": True}, {"valid_from": "soon"},
                    {"attribute": "purchased", "value": "Your Order Has Shipped"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                clean_fact({**fact, **bad}, "demo")


class TestProposals(TestHub):
    def test_proposing_is_off_by_default(self):
        with self.assertRaisesRegex(ConnectorError, "turned off"):
            self.hub().collect(ANYONE, "demo")

    def test_a_proposal_waits_until_it_is_decided_and_never_comes_back(self):
        h = self.hub(propose=True)
        self.assertEqual(h.collect(ANYONE, "demo", limit=2), {"queued": 2, "more": False})
        self.assertEqual(self.facts, [])
        one, two = h.proposals(ANYONE)
        self.assertEqual((one["source"], one["record_id"], one["quote"]), ("demo", "t1", "Train, two nights"))
        self.assertEqual(h.review(ANYONE, "desk", one["proposal_id"], "accept"), {"status": "accepted"})
        self.assertEqual(h.review(ANYONE, "desk", two["proposal_id"], "reject"), {"status": "rejected"})
        self.assertEqual([(w, f["value"]) for w, f in self.facts], [("desk", "Trip to Fakeville on 2026-02-01")])
        with self.assertRaisesRegex(ConnectorError, "no such proposal"):
            h.review(ANYONE, "desk", two["proposal_id"], "accept")
        with sqlite3.connect(h.queue.path) as c:         # start over: what was decided stays decided
            c.execute("DELETE FROM cursors")
        c.close()
        self.assertEqual(h.collect(ANYONE, "demo")["queued"], 0)
        self.assertEqual(h.proposals(ANYONE), [])
        self.assertEqual(os.stat(h.queue.path).st_mode & 0o777, 0o600)

    def test_a_failed_write_leaves_the_proposal_waiting(self):
        h = self.hub(propose=True)
        h.collect(ANYONE, "demo")
        h.write_fact = lambda who, fact: 1 / 0
        pid = h.proposals(ANYONE)[0]["proposal_id"]
        with self.assertRaises(ZeroDivisionError):
            h.review(ANYONE, "desk", pid, "accept")
        self.assertIn(pid, [p["proposal_id"] for p in h.proposals(ANYONE)])


class TestInChronicle(Base):
    def core(self, entry=None, **more):
        fed = {"connectors": [{"name": "demo", "path": str(HERE / "fixtures_connector.py"),
                               "options": {"data": self.data}, **(entry or {})}]} if entry is not None else {}
        core = ChronicleCore(self.home, {"embeddings": {"model": "hashing"}, "federation": fed, **more})
        self.addCleanup(core.close)
        core.bind_capabilities()
        return core

    def call(self, core, name, principal="default", **args):
        return json.loads(core.tools.dispatch(principal, name, args))

    def test_without_a_connector_the_tools_are_unchanged(self):
        names = [s["name"] for s in self.core().tools.schemas()]
        self.assertFalse([n for n in names if "connector" in n])

    def test_tools_appear_only_for_what_is_turned_on(self):
        def tools(**entry):
            core = self.core(entry)
            out = [s["name"] for s in core.tools.schemas() if "connector" in s["name"]]
            core.close()
            return out
        self.assertEqual(tools(), ["chronicle_connector_read"])
        self.assertEqual(tools(propose=True, actions=["rename"]),
                         ["chronicle_connector_read", "chronicle_connector_review", "chronicle_connector_act"])

    def test_reading_through_the_tool(self):
        core = self.core({})
        self.assertEqual(self.call(core, "connector_read")["connectors"][0]["health"]["records"], 5)
        self.assertEqual(self.call(core, "connector_read", connector="demo", query="library")["records"][0]["id"], "p3")
        self.assertIn("demo", [c["capability"] for c in core.federation.list_capabilities()])
        self.assertEqual(core.federation.resolve("demo", "demo:p3")["title"], "Kim Mockford")

    def test_read_acl_holds(self):
        core = self.core({"read_acl": json.dumps({"mode": "owner_only", "allow": ["desk"]})})
        self.assertIn("records", self.call(core, "connector_read", "desk", connector="demo", query="library"))
        self.assertIn("no such connector", self.call(core, "connector_read", "guest", connector="demo", query="x")["error"])
        self.assertEqual(self.call(core, "connector_read", "guest"), {"connectors": []})

    def test_a_proposed_fact_is_not_memory_until_accepted(self):
        core = self.core({"propose": True})
        self.assertEqual(self.call(core, "connector_review", collect="demo")["queued"], 2)
        self.assertEqual(core.store.query_beliefs("facts", "1=1", (), 10), [])
        self.assertNotIn("Fakeville", json.dumps(self.call(core, "search", query="trip to Fakeville")))
        waiting = self.call(core, "connector_review")["proposals"]
        self.call(core, "connector_review", proposal_id=waiting[0]["proposal_id"], decision="accept")
        rows = core.store.query_beliefs("facts", "status='active'", (), 10)
        self.assertEqual([(r["value"], r["predicate_canonical"], r["valid_from"]) for r in rows],
                         [("Trip to Fakeville on 2026-02-01", "traveling_to", "2026-02-01")])
        prov = json.loads(rows[0]["provenance"])
        self.assertEqual((prov["source_type"], prov["source"]), ("connector", "demo:t1"))
        self.assertLessEqual(rows[0]["confidence"], 0.75)
        self.assertIn("Fakeville", json.dumps(self.call(core, "search", query="trip to Fakeville")))

    def test_one_broken_connector_does_not_stop_the_others(self):
        core = ChronicleCore(self.home, {"embeddings": {"model": "hashing"}, "federation": {"connectors": [
            {"name": "gone", "path": "/nonexistent/c.py"}, "nonsense", {"name": "Bad Name", "path": str(HERE / "fixtures_connector.py")},
            {"name": "demo", "path": str(HERE / "fixtures_connector.py"), "options": {"data": self.data}}]}})
        self.addCleanup(core.close)
        with self.assertLogs("chronicle.connectors", "WARNING"):
            core.bind_capabilities()
        self.assertEqual(list(core.connectors.items), ["demo"])


class TestConformance(Base):
    def check(self, cls=demo.Demo):
        return check(cls, {"data": self.data})

    def test_the_demo_connector_conforms(self):
        self.assertEqual(self.check(), [])

    def test_it_notices(self):
        class Forgetful(demo.Demo):
            def get(self, id):
                return None

        class Endless(demo.Demo):
            def changes(self, since=None, limit=100):
                return {**super().changes(None, limit), "more": True}

        class Restless(demo.Demo):
            def changes(self, since=None, limit=100):
                r = super().changes(since, limit)
                return r if r["records"] else super().changes(None, limit)

        class Greedy(demo.Demo):
            def search(self, query, limit=20, type=None):
                return super().search("a e i", 99)

        class Vague(demo.Demo):
            def propose(self, since=None, limit=100):
                return {"facts": [{"subject": "user", "attribute": "likes", "value": "tea", "record_id": "p9"}]}

        class Writer(demo.Demo):
            def health(self):
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(" ")
                return super().health()

        class Chatty(demo.Demo):
            def _record(self, r):
                return {**demo.Demo._record(r), "mood": "good"}

        class Timeless(demo.Demo):
            def health(self):
                return {"ok": True, "records": 5}

        for cls, words in ((Timeless, "gives no as_of"), (Forgetful, "did not return the record"), (Endless, "never ends"),
                           (Restless, "again after nothing changed"), (Greedy, "more than the limit"),
                           (Vague, "does not exist"), (Writer, "changed one of its files"), (Chatty, "unknown fields mood")):
            with self.subTest(cls.__name__):
                self.assertTrue(any(words in p for p in self.check(cls)), self.check(cls))

    def test_a_wrong_option_must_not_write_either(self):
        def make(o):
            if "no_such_option" in o:
                Path(self.data).write_text("[]")
                raise ValueError("unknown option")
            return demo.connector(o)
        self.assertTrue(any("changed one of its files" in p for p in check(make, {"data": self.data})))

    def test_no_advice_on_a_description_that_is_no_object(self):
        from engine.conformance import advice
        for method in ("describe", "health"):
            wrong = type("Wrong", (demo.Demo,), {method: lambda self: []})
            self.assertEqual(advice(wrong, {"data": self.data}), [])

    def test_a_suggestion_that_no_parser_can_read(self):
        from engine.connectors import split_suggest
        for k, v in (("demote", "x{999999999999999999}"), ("demote", "(" * 5000 + ")" * 5000), ("stale_days", float("inf")), ("stale_days", float("nan"))):
            self.assertEqual((split_suggest({k: v})[0], len(split_suggest({k: v})[1])), ({}, 1), k)

    def test_a_long_list_is_not_an_endless_one(self):
        class Long(demo.Demo):
            def _rows(self):
                return [{"id": "n%05d" % i, "type": "trip", "title": "Trip %d" % i, "text": "Fakeville", "at": "2026-01-01"} for i in range(6000)]

            def propose(self, since=None, limit=100):
                return {"facts": []}

        class Circle(Long):
            def changes(self, since=None, limit=100):
                n = int(since or 0) + 1
                return {**super().changes(None, limit), "next": str(n), "more": True}

        class Sparse(Long):
            def propose(self, since=None, limit=100):              # one fact at the end, after many pages without any
                n = int(since or 0) + 1
                return {"facts": [{"subject": "Robin", "attribute": "city", "value": "Fakeville", "record_id": "n00001"}] if n == 60 else [],
                        "more": n < 60, **({"next": str(n)} if n < 60 else {})}

        class Nothing(Long):
            def propose(self, since=None, limit=100):
                return {"facts": [], "more": True, "next": str(int(since or 0) + 1)}
        self.assertEqual(self.check(Long), [])
        self.assertEqual(self.check(Sparse), [])
        self.assertTrue(any("never ends" in p for p in self.check(Circle)))
        self.assertTrue(any("never ends" in p for p in self.check(Nothing)))

    def test_the_script(self):
        import subprocess
        cmd = [sys.executable, str(HERE.parent / "scripts" / "check_connector.py"), str(HERE / "fixtures_connector.py"),
               "--options", json.dumps({"data": self.data})]
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "fixtures_connector.py: conforms to interface 1"), r.stderr)
        Path(self.data).write_text("[]")
        self.assertEqual(subprocess.run(cmd, capture_output=True, text=True).returncode, 1)


if __name__ == "__main__":
    unittest.main()
