"""Numbers the owner lists are hidden with or without a label. Every number here is made up."""
import io
import json
import logging
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from chronicle_server import cli, known
from chronicle_server.settings import SettingsError
from engine import mask as m
from engine.connectors import clean_record

KEY = b"k" * 32
ACCOUNT, SOCIAL, LICENCE = "904417263358", "517-48-2093", "K4417263"


def listed(*numbers, kind="private number"):
    m.use_known(KEY, {m.fingerprint(n, KEY): kind for n in numbers})


class TestKnownNumbers(unittest.TestCase):
    def tearDown(self):
        m.use_known()

    def test_nothing_changes_without_a_list(self):
        for t in ("Note 904417263358 here", "517 48 2093 x"):
            self.assertEqual(m.mask(t), t)
        self.assertEqual(m.version(), m.VERSION)

    def test_hidden_without_a_label_however_it_is_written(self):
        listed(ACCOUNT, SOCIAL, LICENCE)
        for t in ("904417263358", "x 9044 1726 3358 y", "9044-1726-3358", "9044.1726.3358", "904417\n263358", "9044\n1726\n3358", "0090441-72633-58", "page000904417263358",
                  "row 1 12 904417263358 40.00", "517482093", "517 48 2093", "517\u201348\u20132093", "5 1 7 4 8 2 0 9 3", "k4417263 seen",
                  "K-441-7263", "SSN517482093done", "Member number: 904417263358", "(904417263358)", "0000904417263358"):
            out = m.mask(t)
            self.assertIn("«hidden: ", out, t)
            self.assertNotRegex(m.bare_number(out), "904417263358|517482093|4417263", t)

    def test_joined_to_other_digits(self):
        listed(ACCOUNT, SOCIAL)
        for glued in ("51748209300017", "00012517482093", "12517482093456", "517-48-209300017", "12517 48 2093", "90441726335812", "1904417263358", "3904417263358 7",
                      "9044-1726-33581", "9\n9044.1726\n3358", "12 517482093"):
            for t in (glued, "999 %s 123456" % glued, "Form 1040 page 2\n%s\nyour tax" % glued):
                out = m.mask(t)
                self.assertNotRegex(m.bare_number(out), "904417263358|517482093", t)
                self.assertEqual(out.count("«hidden: private number»"), 1, t)
        self.assertEqual(m.mask("a 51748209300017 b 517 48 2093, 88"), "a «hidden: private number» b «hidden: private number», 88")

    def test_ways_to_write_one(self):
        ways = {"soft hyphens": "517\u00ad48\u00ad2093", "both": "517-\u00ad48-\u00ad2093", "en dash": "517\u201348\u20132093", "em dash": "51748\u20142093", "minus": "517\u221248\u22122093",
                "small and wide dash": "517\ufe6348\uff0d2093", "zero width": "517\u200b482\u200d093", "joiner": "517\u206048\ufeff2093", "direction": "\u200e517-48-2093\u200f",
                "full width": "\uff15\uff11\uff17\uff14\uff18\uff12\uff10\uff19\uff13", "other digits": "\u0665\u0661\u0667\u0664\u0668\u0662\u0660\u0669\u0663",
                "wide spaces": "517\u00a048\u20072093", "single": "5 1 7 4 8 2 0 9 3", "dots": "517.48.2093", "line break": "517-48-\n2093", "boxes": "5 | 1 | 7 | 4 | 8 | 2 | 0 | 9 | 3"}
        listed(SOCIAL)
        for name, w in ways.items():
            self.assertEqual(m.mask("Zo\u00eb \u2013 n\u00ado. %s, a\u00a0b \u201cc\u201d" % w), "Zo\u00eb \u2013 n\u00ado. %s«hidden: private number»%s, a\u00a0b \u201cc\u201d"
                             % (("\u200e", "\u200f") if name == "direction" else ("", "")), name)
            self.assertEqual(m.known_kinds("x " + w), {"private number"}, name)
        self.assertEqual(m.known_kinds("517-48-2094"), set())

    def test_a_number_typed_with_other_digits_is_the_same_number(self):
        for typed in ("\uff15\uff11\uff17\uff14\uff18\uff12\uff10\uff19\uff13", "".join(chr(0x660 + int(c)) for c in "517482093")):
            listed(typed)
            for t in (typed, "517-48-2093"):
                self.assertEqual(m.mask(t), "«hidden: private number»")

    def test_each_hidden_thing_is_counted_once(self):
        for t in ("PIN: 4829", "PIN: \uff14\uff18\uff12\uff19"):
            hits = {}
            m.mask(t, hits)
            self.assertEqual(hits, {"PIN or door code": 1}, t)

    def test_the_list_can_go_away_while_a_text_is_read(self):
        listed(ACCOUNT)
        find = m._known_spans

        def gone(text, known):
            m.use_known()
            return find(text, known)
        with mock.patch.object(m, "_known_spans", gone):
            self.assertEqual(m.mask("a 904417263358"), "a «hidden: private number»")

    def test_a_short_one_only_by_itself(self):
        listed("4417-2633", LICENCE)
        for t in ("4417-2633", "44172633", "00044172633", "no44172633x"):
            self.assertIn("«hidden", m.mask(t), t)
        for t in ("441726331", "1 Z 9 144172633", "9400 1441 7263 3123"):            # by chance in a tracking number
            self.assertEqual(m.mask(t), t)

    def test_a_piece_says_what_the_whole_says(self):
        listed(ACCOUNT, SOCIAL)
        lines = ["word %d of a form" % n for n in range(40)]
        for n, v in ((3, "id 51748209300017 end"), (11, "acct 9044 1726 3358"), (25, "0009044-1726-3358x"), (33, "517.48.2093")):
            lines[n] = v
        text = "\n".join(lines)
        whole = m.mask(text)
        self.assertEqual([m.mask(x) for x in lines], whole.split("\n"))
        for k in (3, 7, 12):
            pieces = ["\n".join(lines[i:i + k]) for i in range(0, 40, k)]
            self.assertEqual("\n".join(map(m.mask, pieces)), whole)

    def test_inside_a_long_line_of_digits(self):
        listed(ACCOUNT)
        self.assertEqual(m.mask("slip 0000000090441726335800000012 end"), "slip «hidden: private number» end")
        self.assertIn("0000000090441726335700000012", m.mask("slip 0000000090441726335700000012 end"))

    def test_other_numbers_stay(self):
        listed(ACCOUNT, SOCIAL, LICENCE)
        for t in ("904417263359", "1904417263359", "904417263 and 358", "517 48 2094", "9044 ...... 1726 3358 lines", "J4417263", "K441\n7263", "2024-05-17", "+1 517 482 1930", "14417263", "K44172631",
                  "517 people\n48 trips\n2093 days"):
            self.assertEqual(m.mask(t), t)

    def test_the_text_around_it_is_kept(self):
        listed(ACCOUNT)
        self.assertEqual(m.mask("a 904417263358, b 9044 1726 3358; c"), "a «hidden: private number», b «hidden: private number»; c")

    def test_in_a_record_and_its_link(self):
        listed(ACCOUNT, kind="bank account or routing number")
        r = clean_record({"id": "1", "type": "note", "title": "Scan 904417263358", "text": "9044 17263358", "link": "https://example.org/904417263358"}, "s")
        self.assertNotIn("link", r)
        self.assertEqual((r["title"], r["text"]), ("Scan «hidden: bank account or routing number»", "«hidden: bank account or routing number»"))

    def test_the_version_follows_the_list(self):
        listed(ACCOUNT)
        one = m.version()
        listed(ACCOUNT, SOCIAL)
        self.assertEqual(len({one, m.version(), m.VERSION}), 3)

    def test_a_long_text_stays_quick(self):
        listed(ACCOUNT, SOCIAL, LICENCE)
        for t in ("1 2 3 4 5 6 7 8 9 " * 12000, "ab 12-34 " * 22000, "7" * 200000, "word " * 40000):
            start = time.process_time()                   # not the clock on the wall: other tests may be running
            m.mask(t)
            self.assertLess(time.process_time() - start, 12)


class TestPieces(unittest.TestCase):
    def test_a_label_in_one_piece_counts_for_all(self):
        a, b, c = m.mask_parts(["Example Bank statement. Account number:", "904417263358 opened in May", "paid from 9044 1726 3358 on Monday"], "Statement")
        self.assertIn("«hidden: ", b)
        self.assertIn("«hidden: ", c)
        self.assertNotIn("3358", a + b + c)

    def test_a_number_that_the_cut_went_through(self):
        text = "This line stands before it. " * 12 + "Paid with 9044 1726 3358 in May. " + "And these words follow after it. " * 12
        whole, at = text.replace("9044 1726 3358", "«hidden: private number»"), text.index("9044")
        self.addCleanup(m.use_known)
        for named in (True, False):
            listed(ACCOUNT) if named else m.use_known()
            here = text if named else text.replace("Paid with", "Account number:")
            for cut in range(here.index("9044") + 1, here.index("9044") + 14):
                for before, after in ((0, 0), (150, 0), (0, 150), (60, 60)):        # pieces that repeat some text, or not
                    out = m.mask_parts([here[:cut + after], here[cut - before:]])
                    self.assertNotRegex(" ".join(out), r"9044|1726|3358|\b44\b|726|335|\d", (cut, before, after))
                    self.assertTrue(out[0].startswith("This line") and out[1].endswith("after it. "))
        listed(SOCIAL)
        odd = "Zo\u00eb \u2013 517\u00ad48\u20112093 \u2013 end"
        for cut in range(7, 17):
            self.assertEqual("".join(m.mask_parts([odd[:cut], odd[cut:]])).replace("«hidden: private number»" * 2, "#"), "Zo\u00eb \u2013 # \u2013 end", cut)
        listed(ACCOUNT)
        self.assertEqual(m.mask_parts([text[:at + 6], text[at + 6:]]), [whole[:at + 24], "«hidden: private number»" + whole[at + 24:]])

    def test_a_secret_in_three_pieces_or_one_that_no_list_names(self):
        self.addCleanup(m.use_known)
        for named, pieces in ((True, ["9044", "1726", "3358"]), (True, ["9044172", "417263358"]), (True, ["see 9044 1726", "26 3358 end"]),
                              (False, ["Account number: 9044", "1726", "3358"]), (False, ["PIN: 48", "29"]),
                              (False, ["Your verification code is 48", "2913. It expires soon."])):
            listed(ACCOUNT) if named else m.use_known()
            out = m.mask_parts(pieces)
            self.assertNotRegex(" ".join(out), r"\d", pieces)
            self.assertTrue(all("«hidden: " in p for p in out), out)
        m.use_known()
        for pieces in (["Room 12", "2 beds"], ["PIN: 4829. Room 1", "17 beds"], ["Order 12", "34 of May"]):
            self.assertEqual("".join(m.mask_parts(pieces)), "".join(map(m.mask, pieces)))

    def test_a_record_cut_short_ends_before_the_number(self):
        self.addCleanup(m.use_known)
        listed(ACCOUNT)
        text = "x " * 100000
        for size in (3, 7, 12):
            with mock.patch.dict("engine.connectors._RECORD_TEXT", {"text": 40 + size}):
                r = clean_record({"id": "1", "type": "note", "text": text[:40] + "9044 1726 3358 rest"}, "s")
                self.assertNotRegex(r["text"], r"\d")

    def test_pieces_without_a_secret_stay(self):
        self.assertEqual(m.mask_parts(["Bus 12 at 9", None, "Tea"]), ["Bus 12 at 9", "", "Tea"])


class TestList(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.addCleanup(m.use_known)
        for name in ("chronicle", "engine", "chronicle.config", "chronicle.server"):        # the command line sets their levels
            self.addCleanup(logging.getLogger(name).setLevel, logging.getLogger(name).level)
        self.home = Path(d.name) / "home"

    def hide(self, *args, given=""):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(given)), redirect_stdout(out):
            code = cli.main(["--home", str(self.home), "hide", *args])
        return code, out.getvalue()

    def test_add_list_remove(self):
        cli.main(["--home", str(self.home), "init"])
        code, out = self.hide("add", "--kind", "government ID number", given=SOCIAL + "\n\n" + ACCOUNT + "\n")
        self.assertEqual(code, 0)
        self.assertIn("2 added", out)
        for f in known.files(self.home):
            self.assertEqual(os.stat(f).st_mode & 0o777, 0o600)
        text = known.files(self.home)[0].read_text()
        self.assertNotRegex(text, "517482093|517-48|904417263358")
        self.assertIn("2  government ID number", self.hide("list")[1])
        known.use(self.home)
        self.assertEqual(m.mask("517482093"), "«hidden: government ID number»")
        self.assertIn("1 removed", self.hide("remove", given="517 48 2093\n")[1])
        self.assertIn("Nothing changed", self.hide("remove", given="517 48 2093\n")[1])
        known.use(self.home)
        self.assertEqual(m.mask("517482093"), "517482093")
        self.assertIn("«hidden", m.mask(ACCOUNT))

    def test_another_kind_for_a_number_is_one_change(self):
        cli.main(["--home", str(self.home), "init"])
        self.hide("add", given=ACCOUNT)
        self.assertIn("1 added", self.hide("add", "--kind", "card number", given=ACCOUNT)[1])
        self.assertIn("Nothing changed", self.hide("add", "--kind", "card number", given=ACCOUNT)[1])

    def test_an_older_list_does_not_replace_a_newer_one(self):
        cli.main(["--home", str(self.home), "init"])
        self.hide("add", given=ACCOUNT)
        read, reading, go_on = known.read, threading.Event(), threading.Event()

        def slow(home, key=None):
            got = read(home, key)
            if threading.current_thread() is first:
                reading.set()
                go_on.wait(10)
            return got
        with mock.patch.object(known, "read", slow):
            first = threading.Thread(target=known.use, args=(self.home,))
            first.start()
            self.assertTrue(reading.wait(5))
            self.hide("add", given=LICENCE)
            second = threading.Thread(target=known.use, args=(self.home,))
            second.start()
            second.join(0.3)
            go_on.set()
            first.join(5)
            second.join(5)
        self.assertIn("«hidden", m.mask(LICENCE))

    def test_the_key_can_be_in_another_folder(self):
        cli.main(["--home", str(self.home), "init"])
        f, key = self.home / "config.json", self.home.parent / "keys" / "chronicle.key"
        f.write_text(json.dumps({**json.loads(f.read_text()), "hidden_key": str(key)}))
        self.assertIn("1 added", self.hide("add", given=ACCOUNT)[1])
        self.assertEqual((os.stat(key).st_mode & 0o777, (self.home / "hidden.key").exists()), (0o600, False))
        known.use(self.home, key)
        self.assertIn("«hidden", m.mask(ACCOUNT))
        self.assertIn("  1  private number", self.hide("list")[1])
        self.assertRaises(SettingsError, known.use, self.home)

    def test_what_cannot_be_a_number_to_hide(self):
        cli.main(["--home", str(self.home), "init"])
        for bad in ("12345", "hello world", "12-34", "A" * 8, "1" * 40):
            self.assertEqual(self.hide("add", given=bad)[0], 2, bad)
        self.assertEqual(self.hide("add", "--kind", "secret", given=ACCOUNT)[0], 2)
        self.assertFalse(known.files(self.home)[0].exists())

    def test_a_damaged_list_or_a_missing_key_is_an_error(self):
        from chronicle_server.clients import _check
        from chronicle_server.memory import Memory
        from chronicle_server.settings import Settings
        cli.main(["--home", str(self.home), "init"])
        self.hide("add", given=ACCOUNT)
        lst, key = known.files(self.home)
        mem = Memory(Settings.load(self.home))
        self.addCleanup(mem.close)
        client = _check({"id": "agent", "access": "read"})
        self.assertNotIn("error", mem.run(client, "memory_list", {}))
        saved = key.read_bytes()
        key.unlink()
        self.assertIn("error", mem.run(client, "memory_list", {}))
        self.assertRaises(SettingsError, mem.refresh)
        key.write_bytes(saved)
        self.assertNotIn("error", mem.run(client, "memory_list", {}))
        lst.write_text(json.dumps({"numbers": {"12:zz": "private number"}}))
        self.assertIn("error", mem.run(client, "memory_list", {}))


if __name__ == "__main__":
    unittest.main()
