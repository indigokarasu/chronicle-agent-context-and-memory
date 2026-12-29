"""Numbers a person looks up stay readable; what opens something stays hidden. Every example is made up."""
import json
import random
import re
import time
import unittest

from engine.connectors import clean_record
from engine.mask import _plain, mask, mask_all, use_companies, use_readable, version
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
    "Loan application number: 123456789",
    "Loan consultant NMLSR ID 123456",
    "Loan case number 1234567",
    "Mortgage payment due 05/01/2026, loan number to follow",
    "Join by phone: (GB) +44 20 7946 0123 or +1 202-555-0123",
    "Fees and assessment - Unit 4\nProperty: 12 Example Street, Unit 4\nAccount number: 123456789012345\n________",
    "Unit 4 owes its association dues. Account number: 1234-56789-012",
    "Account number?\nBank: checking or savings\n+12025550101: both",
    "Pat Example, 555 Example Ave. CA License #1234567",
    "Example Homes\nDRE license # 01234567",
    "License # 1234567, bonded and insured",
    "CSLB License No. 1234567",
    "Pat Example\nBroker Associate, Example Realty\n+1 202 555 0101\nwww.example.com\nLicense # 01234567",
    "Example Plumbing\n202 555 0101 | info@example.com\nLicense #: 1234567",
    "Pat Example, Example Insurance Services\n202 555 0101\nLicense #0X12345",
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
    "Pat Example, CA license # D1234567",
    "Name: Pat Example. License number: 123456789",
    "Example Realty rental application. Applicant: Pat Example, born 1970. License number: 01234567",
    "Meeting at the broker's office on Monday at nine, please come a few minutes early and bring this with you. Pat Example, license number 41234567",
    "Quote from Example Insurance Agency for Pat, 2019 Example Sedan, license number 1234567",
    "Example Realty, papers for the flat. Pat Example, please check these: license number 1234567",
    "DMV form. CA license number 1234567, height, class C",
    "482913: your security code",
    "482913: your security code for account 4821. Don't share it",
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
    "Loan number: 0123456789",
    "Loan Number\n0123456789",
    "Loan # 123-4567",
    "Loan no. : 123456789",
    "Mortgage loan number 0123 4567 89",
    "Mortgage account no: 1234567",
    "Your loan ID# 123456789",
    "Loan agreement number *123456",
    "Loan reference number 123456789",
    "Loan number and payment Pat Example 0123456789",
    "Statement period: May 1 - May 31\nInception of the Example unit, 2019\nAccount number\n123-45678\nAccount value: 10.00",
    "Pat Example, 12 Example Street, Unit 4. Account number: 123456789",
    "Example Bank, National Association, Unit 4. Account number: 123456789",
    "Posted date: May 1\nAccount number: 1234567\nPosted date: May 1\nCheck number: 1001",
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

    def test_unusual_dashes_and_signs_nobody_sees(self):
        rnd = random.Random(7)

        def dress(t):
            t = "".join(rnd.choice("\u2010\u2011\u2013\u2014\u2212\uff0d") if c == "-" else rnd.choice("\u00a0\u2007\u202f\u3000 ") if c == " " else
                        chr(ord(c) + 0xFEE0) if c.isdigit() and rnd.random() < .3 else c for c in t)
            return re.sub(r"(?<=\w)(?=\w)|(?<=\d)(?=\W)", lambda _m: rnd.choice(("", "", "\u00ad", "\u200b", "\u2060", "\ufeff")), t)
        for t in READABLE + HIDDEN:
            for _ in range(6):
                odd = dress(t)
                out, want = mask(odd), mask(t)
                self.assertEqual(_plain(out), want, ascii(odd))
                for piece in re.split(r"«hidden: [^»]*»", out):         # around a mark the text is as it was
                    self.assertIn(piece, odd)
                if want == t:
                    self.assertEqual(out, odd)
        r = clean_record({"id": "1", "type": "note", "title": "Scan 123\u00ad45\u00ad6789", "text": "Tax ID: 12\u20143456789\nSSN 123\u201145\u20116789 \u2013 caf\u00e9"}, "s")
        self.assertEqual((r["title"], r["text"]), ("Scan «hidden: government ID number»", "Tax ID: «hidden: government ID number»\nSSN «hidden: government ID number» \u2013 caf\u00e9"))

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
    def test_a_cheque_in_a_file_about_a_home(self):
        text = "Pay to the order of Example Condo\nPosted date: May 1\nAccount number: 1234567\nCheck number: 1001\n\n1234567 again"
        self.assertNotIn("1234567", mask(text, about="Example Condo papers"))
        self.assertNotIn("7654321", mask(text + "\nword" * 100 + "\nPost3d date: May 1\nAccount number: 7654321", about="Example Condo papers"))
        self.assertIn("1234567", mask("Your account number: 1234567", about="Example Condo papers"))

    def test_the_long_line_on_a_payment_slip(self):
        card, line = "4929 0000 0000 0006", "00031250492900000000000600999000000011112"
        text = "Your account number %s\nStatement\n%s\nP.O. Box 555" % (card, line)
        self.assertNotIn("492900", mask(text))
        self.assertNotIn("492900", mask("Account ending in 0006\nRemit payment for\n%s\nP.O. Box 555" % line))
        self.assertNotIn("904417263358", mask("Account number: 904417263358\nBank\n" + "word " * 200 + "\n0000000090441726335800000012\n"))
        self.assertNotRegex(mask("Payment coupon\n708 5551234567 1 %s 000000123456789012 4\nRemit payment to P.O. Box 555" % ("0123" * 8)), r"\d{6}")
        for t in ("USPS tracking number: 420941109400111899560000000000 for your payment", "Receipt\n0123456789012345678901234567890123\n05/01/26 10:00",
                  "id 0123456789012345678901234567890123456789"):
            self.assertEqual(mask(t), t)

    def test_a_tax_id_is_hidden_on_a_page_about_taxes(self):
        for title, t in ([("", t) for t in (
                "PAYER'S federal identification number: 12-3456789", "PAYER\u2019S TIN\n12-3456789", "PAYER\u2018S FEIN 12-3456789 0042", "Payer's Federal ID No: 123456789", "Payer's federal ID# 12 3456789",
                "PAYER\u2019S TIN RECIPIENT\u2019S TIN 1 Rents\n12-3456789 XXX-XX-4321 $ 900.00", "Employer identification number (EIN)\n12-3456789", "c Employer identification no.: 123456789",
                "b Employer\u2019s FED ID number a Employee\u2019s SSA number\n12-3456789 123-45-6789", "RECIPIENT'S - Federal Identification No.\n12-3456789", "Recipient's/Lender's TIN\n12-3456789",
                "federal_tax_id: 12-3456789", "IRS# 12-3456789", "FEIN 123456789", "Tax ld: 12-3456789 Total payments", "Our nonprofit, Fakeville Friends (12-3456789), thanks you",
                "Form 1099-INT\nFakeville Bank\n1 Example Street\n12-3456789", "Federal income tax withheld 1,200.00\n12-3456789", "SSN, ITIN, FEIN, or state file no.\n12-3456789", "EIN 12\u20133456789")]
                + [("2024 W-2 Fakeville.pdf", "Fakeville Inc 12-3456789 1,200.00")]):
            with self.subTest(t):
                self.assertNotRegex(mask(t, about=title), "3456789")
        for t in ("Part no. 12-3456789 is in stock", "Order 12-3456789 has shipped. Sales tax: 4.10", "Policy number 12-3456789 for your home", "Call 12-3456789 in Fakeville", "Phone: 12-3456789, tax return service",
                  "This mail is for the intended recipient. Ref 12-3456789", "Claim # 12-3456789, employer: Fakeville Inc", "File no. 12-3456789\nBuyer and borrower: Pat Testley", "Patient ID 12-3456789 form 1099"):
            with self.subTest(t):
                self.assertEqual(mask(t), t)

    def test_a_social_security_number_that_a_scan_misread(self):
        for t in ("SSN \u00a723-45-6789", "l23-45-6789", "Name and number\n12B-45-6789"):
            self.assertNotIn("6789", mask(t))
        for t in ("Due 12-31-2026 or S12-31-2026", "SKU ABC-12-3456", "BIG-SO-GOOD"):
            self.assertEqual(mask(t), t)

    def test_an_iban_with_a_wrong_digit(self):
        for t in ("IBAN:\n\nDE00123456780123456789\n\nBIC: FAKEDEXX", "IBAN DE00 1234 5678 0123 4567 89", "Iban no. GB00 FAKE 1234 5678 9012 34", "IBAN:\n\n  dE00 1234 5678 0123 4567 89\n\n BIC", "IBAN: dE00 123A 5678 0123 4567 89"):
            self.assertNotRegex(mask(t), "5678")
        for t in ("Our IBAN is on the invoice of 12 May", "IBAN: ab12 send this over when you can", "IBAN\nof 2024 1234 and more"):
            self.assertEqual(mask(t), t)

    def test_a_receipt_number_that_a_table_repeats_under_account_no(self):
        t = "Official receipt no: 123456789012\nPaid date: 05/01/2026\nAmount  Payment  Check  Account no\n123456789012"
        self.assertEqual(mask(t), t)
        self.assertEqual(mask("Receipt # 555123456\nAccount number: 555123456"), "Receipt # 555123456\nAccount number: 555123456")
        self.assertNotIn("904417263358", mask("Receipt no: 123456789012\nAccount no\n904417263358"))

    def test_a_loan_number_in_a_form(self):
        good, grouped, wrong = "100000001234567895", "1000000-0123456789-5", "100000001234567896"
        for t in ("Loan No.: 5551234567\n\u201cMIN\u201d : " + good + "\n\nNOTE: This loan is", "DEED OF TRUST\nMIN: " + grouped + "\nMERS Phone: 888-555-0100",
                  "Loan number\n5551234567\n\n" + good + "\n\nNote: Fixed rate loan amount", "MIN " + wrong + "\nPromissory note",
                  "6. File Number 7. Loan Number 8. Mortgage Insurance Case Number\n2. [X] FHA. Conv. FV-12345678-AB 5551234567\nC. Note: This form",
                  "Loan Number  Borrower  Property\nPat Testley, 1 Example Street 5551234567\n"):
            with self.subTest(t):
                self.assertNotRegex(mask(t), "5551234567|10000000|0123456789")
        for t in ("Order " + good + ", thank you", "Duration min: 12 max: 45", "Tracking " + wrong + " for your mortgage papers", "Loan Number  Phone\nsee above, 415-555-0100\n"):
            with self.subTest(t):
                self.assertEqual(mask(t), t)

    def test_the_account_at_the_property_tax_office(self):
        for title, t in (("", "Property tax bill, account number 123456789, tax rate 1.1%"),
                         ("Property tax of Fakeville, year 2024", "July 1, 2023 through June 30, 2024\n1 Example Street\naccount number\n123456789 tax rate 1.1%")):
            self.assertEqual(mask(t, about=title), t)
        for title, t in (("", "Mortgage statement, escrow for property taxes. Account number 123456789"), ("Property tax", "Paid from checking account number 123456789"),
                         ("", "June 1 through June 30, 2024 property fees. Account number 123456789")):
            self.assertNotIn("123456789", mask(t, about=title))

    def test_an_income_tax_notice_that_somebody_filed_as_property_tax(self):
        pad = "Interest is charged until the balance is paid. " * 30
        notice = "Notice of proposed assessment\nAccount No.: 1234567890\n" + pad + "\n%s\nReturn this part. 1234567890"
        for who in ("Franchise Tax Board", "State of Fakeland Department of Revenue", "Personal income tax notice"):
            for title in ("Example - Property tax assessment.pdf", "Property taxes 2025", "Tax assessor letter", ""):
                with self.subTest(who=who, title=title):
                    self.assertNotIn("1234567890", mask(notice % who, about=title))
        # near the agency's name, no other word makes it a customer's
        self.assertNotIn("1234567890", mask("Franchise Tax Board\nOrder to pay. Account number: 1234567890"))
        for title, t in (("Property tax", "Account number: 1234567890\n" + pad),
                         ("Property tax bill", "Tax Collector\nAccount number: 1234567890\nAsk the Franchise Tax Board about help for seniors"),
                         ("Water bill", "Account number: 1234567890\n" + pad + "This is not deductible from state income tax"),
                         ("", "Customer number: 1234567890\nWe do not give advice on federal income tax")):
            with self.subTest(title=title, t=t[:40]):
                self.assertIn("1234567890", mask(t, about=title))

    def test_numbers_without_a_label_of_their_own(self):
        """known by what stands beside them: the letters in front, a form's heading, a word in brackets"""
        for t, number in (
                ("DL: D1234567", "D1234567"), ("driver license\nDL D1 234567 exp 01/01/2030", "D1 234567"), ("DL no. 12345678", "12345678"),
                ("Driver's license or state ID number D1234567 issued by", "D1234567"),
                ("**Fakeland driver's license**\nSam Example\n01-01-1980\nD1234567 class: C", "D1234567"),
                ("Date of birth\n D 1 2 3 4 5 6 7\nSocial security number  Driver's license number", "D 1 2 3 4 5 6 7"),
                ("Social Security number 123-45-678", "123-45-678"), ("SSN: 12-34-5678", "12-34-5678"), ("Social Security no 12345678", "12345678"),
                ("signed by hand 12-34-5678\n social security num", "12-34-5678"),
                ("Withdrawal\nCHECKING ACCOUNT X-123456789\nAmount $50", "123456789"),
                ("Bank 12345678 (ACH) / 021000021 (Wire)   123-456789-1 (ACH) / 1234567 (Wire)   balance", "12345678"),
                ("Bank 12345678 (ACH) / 021000021 (Wire)   123-456789-1 (ACH) / 1234567 (Wire)   balance", "123-456789-1"),
                ("Bank 12345678 (ACH) / 021000021 (Wire)   123-456789-1 (ACH) / 1234567 (Wire)   balance", "1234567 "),
                ("Pay off my loan #12345", "12345"), ("Your loan number is *12345*", "12345"), ("LOAN NUMBER: 12345\nBorrower name", "12345"),
                ("Apex Clearing\nOne Example Plaza\nAccount 5AB12345 form 1099", "5AB12345"), ("Fidelity brokerage account Z12-345678", "Z12-345678"),
                ("Schwab One account 1234-5678", "1234-5678")):
            with self.subTest(t=t[:50]):
                self.assertNotIn(number, mask(t))

    def test_ordinary_numbers_beside_the_same_words(self):
        for t in ("P<UTOEXAMPLE<<SAM<<<<<<<<<<\n1234567897UTO8001014F3001019<<<<<<<<<<<<<<04", "Travel document\n123456789\nUtopia", "Steuer-ID 86 095 742 719",      # these have no rule
                  "Bring your passport.\nBooking number: 123456789", "Passport ready? Your order 123456789 has shipped", "Passport book fee paid\nTracking number\n123456789",
                  "Travel document checklist\nKnown Traveler Number: 123456789", "Passport number on file. Member ID 123456789", "Passport photos\nPhone\n123456789",
                  "Passport and visa information\nAccount with the water company 123456789", "123456789 01/02/2020 01/01/2030\nWater company",
                  "Visa application center, tel (84) 123456789", "Passport office: +84 123456789", "Policy number\n123456789\nPassport not needed", "Total 123456789 visitors last year",
                  "Bring your driver's license to the counter. Order number A1234567", "Driver's license needed at pickup, confirmation A1234567", "Driver's license in hand?\nAccount with the water company: A1234567", "Order #A1234567",
                  "DL 1234 to Fakeville", "SkyMiles DL 1234567890", "Parcel number 123-45-678", "APN: 123-45-678", "Lot 12-34-5678",
                  "ISBN 9781234567897 (paper)", "ISSN 1234-5678 (electronic)", "Paid 2026-01-02 (Wire)", "Bank desk 415-555-0134 (wire)", "Item 1234567 (wire) for the fence",
                  "Customer number 1234567 (ACH)", "Loan officer 12345", "Library loan number 12345", "Loan term 2020-2025", "Schwab account opened 2019-2024",
                  "Water company, customer account X-1234567", "Fidelity account form, OMB No. 1545-0715", "File A12345678.pdf", "SKU 1234567 8ABC 2099"):
            with self.subTest(t=t[:50]):
                self.assertEqual(mask(t), t)

    def test_a_number_to_dial_before_its_pin(self):
        for phone in ("+44 20 7946 0123", "+1 202-555-0123", "+1 (202) 555-0123", "+49 30 12345 6789"):
            for pin in (" PIN: 123 456 789#", " PIN: 4821#", ", PIN: 48213"):
                out = mask("Or join by phone: " + phone + pin)
                self.assertIn(phone, out)
                self.assertNotRegex(out.replace(phone, ""), "482|456|789")
        self.assertNotIn("4821", mask("Call +1 202 555 0123 4821 PIN"))

    def test_passport_numbers_the_owner_wants_to_see(self):
        self.addCleanup(use_readable)
        shown = ("Passport number: 123456789", "Passport No. X12345678", "Passport serial number 123456789", "Passport\nNumber\n987654321", "passport # is 123456789",
                 "US passport card number C12345678", "My passport: 912345678, expires 2031")
        other = ("SSN 123-45-6789", "Passport and Social Security number: 123456789", "Passport, SSN 123456789", "Passport. Driver's license number: A1234567",
                 "Passport or driver license 12345678", "Passport number 123456789. SSN: 123456789", "Passport fee, account number 123456789",
                 "Passport fee paid from checking account 123456789", "Passport fee. Card 4111 1111 1111 1111", "Passport, tax ID 12-3456789",
                 "Passport. Routing number 021000021", "Passport site password: hunter2x9")
        before = version()
        off = [mask(t) for t in shown + other]
        for t, m in zip(shown + other, off):
            self.assertIn("«hidden: ", m, t)
        use_readable(["passport"])
        self.assertNotEqual(version(), before)
        for t in shown:
            self.assertEqual(mask(t), t)
        for t, m in zip(other, off[len(shown):]):
            self.assertEqual(mask(t), m, t)
        # one record: the number with its label, and again in the title
        r = mask_all({"id": "1", "title": "Scan 123456789", "text": "Passport number: 123456789. SSN 987-65-4321"})
        self.assertEqual((r["title"], r["text"]), ("Scan 123456789", "Passport number: 123456789. SSN «hidden: government ID number»"))
        with self.assertRaises(ValueError):
            use_readable(["ssn"])
        use_readable()
        self.assertEqual((version(), [mask(t) for t in shown + other]), (before, off))

    def test_companies_the_owner_named(self):
        self.addCleanup(use_companies)
        water, bank, plain = "[Fakeville Works] account 1234-56789-012", "Example Savers, order 5. Account number: 123456789", version()
        self.assertIn("«hidden: ", mask(water))
        self.assertNotIn("«hidden: ", mask(bank))
        use_companies(customer=["Fakeville  Works"], bank=["Example Savers"])
        self.assertEqual(mask(water), water)
        self.assertEqual(mask("Account 1234-56789-012", about="Re: Fakeville\nWorks"), "Account 1234-56789-012")
        for t in ("Fakeville Works card number 29999012345678", "Fakeville Works 123456789012 account\nin the mail with your loan"):
            self.assertEqual(mask(t), t)
        self.assertIn("«hidden: card", mask("Fakeville Works charged Visa card number 29999012345678"))
        self.assertIn("«hidden: card", mask("Example Savers. Fakeville Works card number 29999012345678"))         # with both names near, it is a bank's
        self.assertIn("«hidden: bank", mask("Fakeville Works account number 123456789. Example Savers"))
        self.assertEqual(mask("Fakeville Works account number 123456789. Thank you"), "Fakeville Works account number 123456789. Thank you")
        self.assertIn("«hidden: bank", mask(bank))
        self.assertIn("«hidden: bank", mask("Fakeville Works. Bank account 1234-56789-012"))
        self.assertNotEqual(version(), plain)
        use_companies()
        self.assertEqual(version(), plain)

    def test_the_short_number_that_texted_a_code(self):
        for text, about in (("72975: Your verification code is 482913", "72975"), ("729751: Your Acme code: 482913. Don't share it.", ""),
                            ("72975: 482913 is your Acme security code", ""), ("72975: Your code is on its way\n72975: Your code is 4829", "72975")):
            out = mask(text, about=about)
            self.assertTrue(out.startswith("72975"), out)
            self.assertNotRegex(out, "482913|is 4829")
            self.assertEqual(out.count("72975"), text.count("72975"), out)
        for text in ("482913: your security code for account 4821", "482913: Acme login code for card 4821", "482913 : your security code is 4829"):
            self.assertNotIn("482913", mask(text))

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
