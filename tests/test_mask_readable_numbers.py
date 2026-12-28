"""Numbers a person looks up stay readable; what opens something stays hidden. Every example is made up."""
import json
import random
import re
import time
import unittest

from engine.connectors import clean_record
from engine.mask import mask, mask_all
from engine.passages import split_passages

READABLE = [
    "Member ID: 000123456789",
    "Member Number 123456789 Account Number: 12345678901234",
    "United MileagePlus number: AB123456",
    "Mileage Plan # 123456789",
    "Bonvoy points are added to your account, #123-456-789.",
    "Subscriber ID XYZ901234567 Group number 12345678",
    "Policy number: 1234-56-78901",
    "Patient Name Sex M DOB 01/02/1970 Account Number: 12345678",
    "Lab report Specimen ID 123 Acct #: 12345678",
    "Your AWS account 123456789012",
    "Claim number: 1234567890-001 for your homeowners insurance",
    "Order number 112-1234567-1234567",
    "Booking confirmation code: 482913 for your hotel stay, check-in Friday",
    "Reservation code: 482913 at the restaurant",
    "Contractors License #1234567",
    "Life insurance license #0X12345",
    "Customer number 4123456789012349",
    "Library card no: 29999012345678",
    "State Building Code 2022 applies",
    "NAICS code: 111110",
    "Condominium unit 108 Account Number: 123456789012345",
    "Internet service. Account number 1234 56 789 0123456",
    "Dept No 101 * Billing",
    "Rewards number 6011 0009 9013 9424",
    "Tracking number 1Z999AA12345676784",
    "Home insurance policy, account number 1234567890",
    "Electric utility bill, account number 1234567890",
    "General contractor, home improvement. License # 1234567",
    "Account number?\n+12025550101: let me look\n+12025550102: thanks",
]
HIDDEN = [
    "Chase bank account number 000000123456789",
    "Account number 12345678 Routing number 110000000",
    "Brokerage account #1234-5678",
    "IBAN DE89 3704 0044 0532 0130 00",
    "Passport number: 123456789",
    "Passport : US 123456789",
    "SSN 123-45-6789",
    "Member ID / SSN: 123-45-6789",
    "EIN 12-3456789",
    "Tax ID: 12-3456789",
    "Driver License Number: D1234567",
    "License number: D1234567",
    "License #D1234567\nPat Example",
    "Insurance card and driver's license number: D1234567",
    "Visa 4111 1111 1111 1111 exp 09/28",
    "Credit card number 4111111111111111",
    "My rewards Visa card number 4111 1111 1111 1111",
    "Card member account number 3714 496353 98431",
    "Card Members: 4111 1111 1111 1111",
    "CVV: 123",
    "Your verification code is 482913",
    "482913 is your Acme code",
    "Email account confirmation code: 482913",
    "Use confirmation code 482913 to sign in to your booking",
    "Garage code is 4821",
    "Door code to get inside the building #482.",
    "Dial 4821# at the gate",
    "password: hunter22",
    "Wifi password: abc12345",
    "One Time Password\n\n482913\n\nThis code will expire in 5 minutes",
    "Gift card code: ABCD-123456-7890",
    "Account number: 123456789",
    "Example Bank, member FDIC. Account number: 1234 5678 9012",
    "Wire to beneficiary account 123456789012",
    "Risk Free CD Account Number: 12345-67890. Order more checks online",
    "Rental car insurance form. Name, license number: D1234567",
    "Home inspection visit. Bring a license, license number D1234567",
    "Hotel check-in, agent on duty. License number: 123456789",
    "PIN: 4821",
    "Meeting passcode: 482913",
    "Credit union member. Checking account 123456789012",
    "Member password: hunter22x",
    "Customer PIN: 4821",
    "API key: " + "sk-ant-" + "abcdefghijklmnop1234567890",
]


def record(title, text):
    return json.dumps(clean_record({"id": "1", "type": "mail", "title": title, "text": text}, "mail", ("mail",)), ensure_ascii=False)


class TestReadableNumbers(unittest.TestCase):
    def test_a_number_someone_looks_up_stays(self):
        for s in READABLE:
            with self.subTest(s):
                self.assertEqual(mask(s), s)

    def test_what_opens_something_is_hidden(self):
        for s in HIDDEN:
            with self.subTest(s):
                self.assertIn("«hidden: ", mask(s))

    def test_the_title_says_whose_account_it_is(self):
        text = "Account number: 123456789"
        self.assertIn("«hidden", mask(text))
        self.assertEqual(mask(text, about="Your water utility statement"), text)
        self.assertIn("«hidden", mask(text, about="Your savings statement"))
        self.assertIn(text, record("Your water utility statement", text))
        self.assertEqual(mask_all({"title": "Your water utility statement", "text": text})["text"], text)

    def test_masking_twice_changes_nothing_more(self):
        for s in READABLE + HIDDEN:
            with self.subTest(s):
                self.assertEqual(mask(mask(s)), mask(s))


class TestNamedOnce(unittest.TestCase):
    """a secret with a label in one place is hidden in the whole record"""

    def test_title_second_line_and_link(self):
        for title, text, secret in (
                ("482913: your Acme login code", "Hello", "482913"),
                ("New code 482913", "Your sign-in code: 482913\nIt expires in 10 minutes", "482913"),
                ("Wifi", "Network Acme password: barclay99x thanks. The passkey is barclay99x", "barclay99x"),
                ("Passport", "Passport number: 123456789. See https://x.test/?p=123456789", "123456789")):
            with self.subTest(title):
                self.assertNotIn(secret, record(title, text))

    def test_a_phone_number_and_a_member_number_stay(self):
        self.assertIn("5550100199", record("Call", "Meeting PIN: 5550100199\nToll free 5550100199"))
        self.assertIn("000123456789", record("Health plan", "Member ID: 000123456789. Card 000123456789"))


class TestTheWholeRecord(unittest.TestCase):
    """what the title or another field says about a number"""
    CASES = [("Bank statement", "Customer account number: 123456789", "123456789"),
             ("Your water utility statement", "Account number: 123456789\nBank: Example Federal", "123456789"),
             ("Visa statement", "Rewards card number: 4111111111111111", "4111111111111111"),
             ("Form", "Social Security Number (SSN) Box: 123-45-6789", "123-45-6789"),
             ("Form", "PO Box: 123-45-6789", "123-45-6789"),
             ("Customer account number: 123456789", "Checking account number: 123456789", "123456789"),
             ("Door 12345", "Door code: 12345", "12345"),
             ("Card 4111111111111111", "Pay with Visa 4111111111111111", "4111111111111111")]

    def test_a_secret_is_hidden_in_every_field(self):
        for title, text, secret in self.CASES:
            with self.subTest(text):
                self.assertNotIn(secret, record(title, text))
                self.assertNotIn(secret, json.dumps(mask_all({"title": title, "text": text})))
                self.assertNotIn(secret, json.dumps(mask_all({"results": [{"text": text, "title": title}]})))

    def test_a_payment_card_near_a_friendly_word(self):
        for text in ("cc# to order it for your cell. 4111111111111111 09/28 123", "The one for my cell. 4111111111111111 09/28",
                     "pay for the phone with 4111111111111111", "The customer paid with 4111111111111111 today",
                     "Your order was charged to 4111111111111111", "Pat is a member, use 4111 1111 1111 1111"):
            with self.subTest(text):
                self.assertNotIn("1111", mask(text))
        for text in ("Customer number 4111111111111111", "Your loyalty card number is 4111111111111111", "Meeting ID: 4111111111111111",
                     "Tel: +4111111111111111"):
            with self.subTest(text):
                self.assertEqual(mask(text), text)

    COPIES = [("Form", "SSN: 123-45-6789\nPage 2\n123456789 Testley"), ("123 45 6789", "SSN: 123-45-6789"),
              ("Bill 1234567890", "Bank account number: 1234-567-890"), ("12345678901", "Checking account number 123 4567 8901"),
              ("Copy 1234    5678", "Bank account number: 1234    5678"),
              ("Wire form", "Bank account number: 123456789012\nBeneficiary 1234-5678-9012"),
              ("Transfer 123456789012", "Bank account number: 1234 5678 9012"),
              ("", "Routing number: 110000000. Later: 11 0000 000"), ("Receipt", "Visa 4111 1111 1111 1111, ref 4111111111111111x"),
              ("", "Checking account number 12345678901\n\nA\n12345 678901"),
              # a card or an ID stays hidden where the same record calls it a member's or a customer's number
              ("Health plan", "SSN: 123-45-6789\nMember ID: 123456789"), ("Member ID 123456789", "Social Security number 123-45-6789"),
              ("Clinic", "Patient number: 123 45 6789. SSN 123-45-6789"), ("Trip", "Passport number: 987654321\nCustomer number: 987654321"),
              ("Loyalty card number 4111111111111111", "Paid by Visa 4111-1111-1111-1111"),
              ("Form", "SSN: 123456789\nBank account number: 123456789\nMember ID: 123456789")]

    def test_a_copy_written_another_way_is_hidden_too(self):
        for title, text in self.COPIES:
            for out in (record(title, text), json.dumps(mask_all({"title": title, "text": text}))):
                with self.subTest(text):
                    self.assertNotRegex(re.sub(r"\\n|[\s\-]", "", out), r"\d{8}")

    def test_a_copy_in_another_passage(self):
        """the label is in the first passage, the bare copy in a later one: the whole record is masked before it is cut"""
        text = "SSN: 123-45-6789\n\n" + "\n\n".join("Line %d of the form is empty." % n for n in range(400)) + "\n\n123456789 Testley"
        self.assertFalse([p for p in split_passages(json.loads(record("Form", text))["text"], 900, 1000) if "123456789" in p])

    def test_what_a_copy_does_not_reach(self):
        for text, stays in (("Checking account number 123456789. Member ID: 123456789", "Member ID: 123456789"),
                            ("Bank account number 123456789. Claim number: 123 456 789", "Claim number: 123 456 789"),
                            ("Passport number: 987654321. Known Traveler Number: 112233445", "Known Traveler Number: 112233445"),
                            ("Bank account number 12282026. Paid 12-28-2026", "Paid 12-28-2026"),
                            ("SSN: 123-45-6789. Phone 123-456-7890", "Phone 123-456-7890"),
                            ("SSN: 123-45-6789. Phone 1234567890", "Phone 1234567890"),
                            ("SSN: 123-45-6789. The last four are 6789, the fee is $6,789", "are 6789, the fee is $6,789"),
                            ("Bank account number 123456789. Total 1,234,567.89", "Total 1,234,567.89")):
            with self.subTest(text):
                self.assertIn(stays, json.loads(record("", text))["text"])

    def test_a_link_that_holds_the_number(self):
        r = clean_record({"id": "1", "type": "mail", "title": "", "text": "Bank account number: 123456789",
                          "link": "https://bank.example/a/123456789"}, "mail", ("mail",))
        self.assertNotIn("link", r)
        r = clean_record({"id": "1", "type": "mail", "title": "", "text": "Ref 123456789",
                          "link": "https://bank.example/account=123456789"}, "mail", ("mail",))
        self.assertNotIn("123456789", json.dumps(r))

    def test_every_text_field_of_a_record(self):
        r = clean_record({"id": "1", "type": "mail", "title": "Account details", "source_ref": "Customer account number: 123456789",
                          "group": "Checking account number: 123456789"}, "mail", ("mail",))
        self.assertNotIn("123456789", json.dumps(r))

    def test_records_do_not_touch_each_other(self):
        a, b = mask_all([{"text": "Checking account number: 123456789"}, {"text": "Member ID: 123456789"}])
        self.assertNotIn("123456789", a["text"])
        self.assertEqual(b["text"], "Member ID: 123456789")

    def test_what_stays_when_a_title_or_a_line_says_so(self):
        for title, text in (("Your water bill", "Customer account number: 123456789\nPay by bank transfer or credit card"),
                            ("Lab report", "{cD} {cp} TESTLEY, PAT MR#: 12345678 Acct: 12345678 Print Date"),
                            ("Club news", "Rewards card number: 4000123412341234"),
                            ("Door code: 2024", "Happy new year 2024"),
                            ("Letter", "Send your passport form to PO Box 1234567"),
                            ("Shop", "Customer number: 123456789. Your account number 123456789")):
            with self.subTest(text):
                self.assertNotIn("hidden", json.loads(record(title, text))["text"])

    def test_a_short_code_is_no_price_or_time(self):
        text = "Door code: 4821. It costs $4821 or 4821.50"
        self.assertEqual(mask(text), "Door code: «hidden: PIN or door code». It costs $4821 or 4821.50")


class TestSpeed(unittest.TestCase):
    def test_a_long_text_does_not_stall(self):
        r = random.Random(7)
        words = ("account number code verify sign in login password expires member bank card # * | = - \n \n\n pin door gate your the is : 482913 "
                 "12 3456 7890123 passport routing claim id access").split(" ")
        for text in (" ".join(r.choice(words) for _ in range(12000)), "verification " * 6000, "code\n" * 12000, "password \n" * 8000,
                     "1 " * 30000, "account number " * 5000, "-" * 60000, "\n" * 60000, "password " + " " * 60000):
            t = time.monotonic()
            mask(text)
            self.assertLess(time.monotonic() - t, 20, text[:40])


if __name__ == "__main__":
    unittest.main()
