"""Codes and passwords as messages, mails, notes and voicemail transcripts write them, and text that only looks alike.

Everything here is made up."""
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from chronicle_server import sync
from chronicle_server.index import Index
from engine import connectors
from engine.mask import mask

HIDDEN = [  # (text, what must not come out)
    ("your verification code is 4 8 2 9 1 3 again 4 8 2 9 1 3", "4 8 2"),
    ("your code is 4. 8. 2. 9. 1. 3.", "4. 8"),
    ("your code is four eight two nine one three", "eight two"),
    ("the gate code is 48 21", "48 21"),
    ("Enter this code to sign in:\n\n482913\n\nIt expires soon.", "482913"),
    ("Your one-time code\n\n4 8 2 9 1 3\n", "4 8 2"),
    ("OTP 482913 for your purchase", "482913"),
    ("Use 482913 to verify your account", "482913"),
    ("Enter 482 913 in the app to sign in", "482 913"),
    ("Your verification code is ABC-4X9Z", "4X9Z"),
    ("Your verification code: ABC-4X9Z", "4X9Z"),
    ("Your verification code\nABC-4X9Z", "4X9Z"),
    ("Pat: What's the code?\nme: 4821", "4821"),
    ("me: pw is Kettle77!", "Kettle77"),
    ("Wifi: FakevilleGuest / Kettle77!", "Kettle77"),
    ("Safe 48-21-07", "48-21"),
    ("social security number 000 45 6789", "45 6789"),
    ("Tu código de verificación es 482913", "482913"),
    ("Seu código de verificação é 482913", "482913"),
    ("Ihr Bestätigungscode lautet 482913", "482913"),
    ("Votre code est 482913", "482913"),
    ("您的验证码是482913", "482913"),
]
SHOWN = [
    "See you at 1830 Main Street", "Order 48291376 has shipped", "The code review is on 12 March 2026", "Flight 4821 leaves at 9",
    "Postal Code: 10120", "What's the zip code?\nme: 10120", "The promo code 4821 gives 10 percent", "The dress code is 20 21 style",
    "QR code on page 4 5 6 7", "Barcode is 48291376", "Unicode is 1991 old", "Error code 4 0 4 4", "The day pass is $4821", "pass is 40 dollars",
    "Is the code ready?\nme: yes, by 1830", "one two three four, she counted", "Safe travels 12-3-26", "Pick 2 3 4 5 bowls",
    "New Wi-Fi 7 router <https://example.com/a/1b2c3d4e5f>", "Wi-Fi: 2 bars / 4821ms", "She was born in 1984", "Fakeville Code Ann. § 12-34-56",
    "The code review is at 12 30 today", "The code review is on 12-03-2026", "The code expires on 12-03-2026",
    "Postal code is one zero one two zero", "Error code four zero four four", "Your verification code: tomorrow",
]


class TestSpokenCodes(unittest.TestCase):
    def test_hidden(self):
        for text, secret in HIDDEN:
            with self.subTest(text):
                self.assertNotIn(secret, mask(text))
                self.assertIn("«hidden: ", mask(text))

    def test_left_alone(self):
        for text in SHOWN:
            with self.subTest(text):
                self.assertEqual(mask(text), text)

    def test_a_long_text_stays_quick(self):
        for piece in ("code ", "code 4 ", "wifi: a ", "one two ", "password? ", "code\n", "4 8 2 9 ", "«hidden: ",
                      "verification code ", "verification code \n"):
            t = time.time()
            mask((piece * 40000)[:200000])
            self.assertLess(time.time() - t, 20, piece)


class ChangesOnly:
    """A source that lists only what changed since the last time."""
    def __init__(self):
        self.rows, self.asked = [("a", "blue bowls"), ("b", "clay")], []

    def describe(self):
        return {"interface": 1, "name": "x", "version": "1", "about": "x", "record_types": ["note"],
                "supports": ["describe", "health", "get", "search", "changes"]}

    def health(self):
        return {"ok": True, "as_of": "2026-01-01"}

    def get(self, id):
        return None

    def search(self, query, limit, type):
        return []

    def changes(self, since, limit):
        self.asked.append(since)
        rows = [r for r in self.rows if not since or r[0] > since]
        return {"records": [{"id": i, "type": "note", "title": i, "text": t} for i, t in rows], "deleted": [], "more": False,
                "next": rows[-1][0] if rows else since}


class TestNewRulesReachOldText(unittest.TestCase):
    def test_a_source_that_lists_changes_starts_over_when_the_rules_change(self):
        with tempfile.TemporaryDirectory() as d:
            index, source = Index(Path(d)), ChangesOnly()
            c, hosted, spec = index.writer(), connectors.Hosted("x", source), {"one_per_title": False, "min_keep": 0.9, "stale_days": 0}
            for _ in range(2):
                sync.one_source(c, index, hosted, spec)
            before = dict(c.execute("SELECT rid, hash FROM docs"))
            was = sync.mask_version
            try:
                sync.mask_version = connectors.mask_version = lambda: "other rules"
                sync.one_source(c, index, hosted, spec)
                sync.one_source(c, index, hosted, spec)
                after = dict(c.execute("SELECT rid, hash FROM docs"))
            finally:
                sync.mask_version = connectors.mask_version = was
                c.close()
            self.assertEqual(source.asked, [None, "b", None, "b"])
            self.assertEqual(set(before), {"a", "b"})
            self.assertEqual({k for k in after if after[k] != before[k]}, {"a", "b"})


if __name__ == "__main__":
    unittest.main()
