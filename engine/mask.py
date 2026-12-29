"""
Chronicle — hide secrets in text read out of other stores.

`credentials.py` redacts credentials before Chronicle writes them. This module is for the
other direction: text that a connector or the memory server is about to hand to an agent
and that Chronicle did not write, such as a message, a file or a contact note. It covers
more kinds, because those stores hold more kinds: private keys, API keys and tokens,
passwords, PINs and door codes, one-time codes, gift card codes, the secret part of
sign-in and reset links, card numbers, bank account and routing numbers, and US
government ID numbers. A hidden value reads `«hidden: <kind>»`.

Numbers that a person looks up and that open nothing stay as they are: member, patient,
customer, claim, loyalty, order and booking numbers.

It is a filter over text, not a guarantee: a secret nobody labelled as one can pass.
The owner can list their own numbers to close that gap: use_known() hides those wherever
they stand, label or not (chronicle_server/known.py keeps the list).

Stdlib only, no package-relative imports.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata

_KEYWORD = r"(?i:pass(?:word|code|phrase)|passwd|pwd)"
# words a code follows, and words before "code" that mean something that is not secret
_DIGIT = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
# "the code review is at 12 30" is about work, not about a secret
_WORK = r"(?! (?:review|freeze|base|change|merge|push|walk|sprint|jam|camp|class|club)\b)"
_CODE = r"(?:pass|\b)(?:code|pin)s?\b|\bpassword\b|\bcombination\b|\botp\b|\bcodes?\b"
_NOT = r"(?<!zip )(?<!zip)(?<!postal )(?<!area )(?<!country )(?<!promo )(?<!discount )(?<!error )(?<!status )(?<!dress )(?<!qr )(?<!bar )(?<!source )"
# a booking's own code, too
_NOT_TRIP = (r"(?<!zip )(?<!zip)(?<!postal )(?<!area )(?<!country )(?<!promo )(?<!discount )(?<!error )(?<!status )"
             r"(?<!reservation )(?<!booking )(?<!confirmation )(?<!referral )(?<!coupon )")
_LINE = r"[ \t\r*_=\-|>]*"               # what a mail puts around a number on a line of its own
_DAY = r"(?!(?:19|20)\d\d[ \-])"
_DIALLED = re.compile(r"(?<![\w#&;/=.\-])([*#]?\d{3,8})\s?[#*](?![\w*])")
_LOAN = (r"\b(?:loan|mortgage|heloc|home equity line)(?:['’]s)?(?:[ \t\-/_]{1,3}(?:loan|account|acct\.?|agreement|servicing|identification|reference|contract))*"
         r"[ \t\-/_]{0,3}(?:number|num\b|nbr\b|no\b|nr\b|id\b(?:[ \t]{0,2}(?:number|no\b|#))?|#)")
# a mortgage's number in the lenders' register: the lender's 7 digits, 10 of the loan and a check digit. It counts without its label on a page about a mortgage
_MIN = re.compile(r"(?<![\w.,$/\-])(1\d{6}[ \-]?\d{10}[ \-]?\d)(?![\w\-])")
# a receipt's own number, which a table may repeat under "Account no."
_RECEIPT = re.compile(r"(?i)\breceipt[ \t]{0,2}(?:number\b|no\b|num\b|#)[^\w\n«»]{0,8}(\d[\d \-]{4,18}\d)(?![\w\-])")
_MORTGAGE = re.compile(r"(?i)\b(?:mortgages?|deed of trust|loan (?:no|num\w*|id|agreement|amount)|promissory note|mers)\b")
# a tax ID as its form calls it: "Payer's federal ID no.", "FEIN", "Employer identification number (EIN)"
_TAXID = (r"(?<![a-z])(?:itin|f?ein|p?tin|irs(?=[ \t]{0,2}(?:#|no\b|num|id\b))|tax(?:payer)?(?:['’‘]?s)?[ _]?(?:id(?:entification)?|[l1|]d)|fed(?:eral|\.)?[ _]id(?:entification)?"
          r"|(?:payer|payor|payee|employer|recipient['’‘]?s|lender['’‘]?s|borrower['’‘]?s)(?:['’‘]?s)?(?:[ _]{1,2}(?:federal|state|tax|employer))*[ _]{1,2}(?:id|i\.d\.?|identification))(?![a-z])"
          r"(?:[^\w\n«»]{0,4}(?:number|num|nbr|no|nr|f?ein|tin|is)\b){0,4}[^\w\n«»]{0,8}(?:\n[^\w\n«»]{0,12})?")
_AFTER_PASSPORT = re.compile(r"(?i)\bpassport\b[^\d«»]{0,30}?\b((?=[A-Z0-9]*\d{6})[A-Z]{0,2}\d{6,9})\b")
_SHORT = r"(\d{3}[ .\-]\d\d[ .\-]\d{3}|\d{3}[ .\-]\d[ .\-]\d{4}|\d\d[ .\-]\d\d[ .\-](?!19|20)\d{4}|(?!19|20)\d{8})"
# how the money goes, in brackets after the number. Not a day, and not a phone number
_HOW = re.compile(r"(?i)(?<![\w.,$€£/\-+])(?!(?:19|20)\d\d-\d\d-\d\d|\d\d-\d\d-(?:19|20)\d\d|\d{3}-\d{3}-\d{4})(\d[\d\-]{5,17}\d)[ \t]{0,2}"
                  r"\((?:ach|(?:fed)?wires?|direct deposits?)(?:(?: ?[&/,] ?| and | or )(?:ach|wires?|direct deposits?|paper|electronic))*(?: only| transfers?)?\)")
_LICENCE = re.compile(r"(?i:\bdriver['’]?s?['’]? licen[sc]e)\b[^«»]{0,80}?(?<![\w#/=.\-])([A-Z]\d{7})(?![\w\-])")
RULES = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), 0),
    ("API key or token", re.compile(
        r"\b(?:sk-(?:ant-|proj-|or-|svcacct-)?[A-Za-z0-9_\-]{16,}|(?:sk|rk|pk|whsec)_(?:live|test)_[A-Za-z0-9]{12,}|whsec_[A-Za-z0-9+/=]{16,}"
        r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_\-]{16,}|hf_[A-Za-z0-9]{20,}"
        r"|xox[abeoprs]-[A-Za-z0-9\-]{10,}|xapp-[A-Za-z0-9\-]{10,}|AIza[0-9A-Za-z_\-]{30,}|ya29\.[0-9A-Za-z_\-.]{20,}"
        r"|1//0[0-9A-Za-z_\-]{30,}|GOCSPX-[0-9A-Za-z_\-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}|SG\.[\w\-]{16,}\.[\w\-]{16,}"
        r"|tskey-[a-z]+-[A-Za-z0-9\-]{10,}|ntn_[A-Za-z0-9]{30,}|secret_[A-Za-z0-9]{40,}|lin_(?:api|oauth)_[A-Za-z0-9]{20,}"
        r"|access-(?:sandbox|development|production)-[0-9a-f\-]{30,}|npm_[A-Za-z0-9]{30,}|dop_v1_[0-9a-f]{40,}|r8_[A-Za-z0-9]{30,}"
        r"|\d{8,10}:AA[A-Za-z0-9_\-]{30,}|eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,})"), 0),
    ("API key or token", re.compile(
        r"(?i)\bbearer\s+([A-Za-z0-9_\-.=+/]{20,})"), 1),
    ("API key or token", re.compile(
        r"(?i)(?:api[_ \-]?key|apikey|secret[_ \-]?key|client[_ \-]?secret|access[_ \-]?token|auth[_ \-]?token|refresh[_ \-]?token"
        r"|bot[_ \-]?token|\btoken|\bsecret|(?<![A-Z0-9_])[A-Z0-9_]+_(?:KEY|TOKEN|SECRET))[\"'`*]*\s*(?:is|=|:|=>)\s*[\"'`*]*"
        r"(?=[A-Za-z0-9_\-.+/=]*\d)(?=[A-Za-z0-9_\-.+/=]*[A-Za-z])([A-Za-z0-9_\-.+/=]{16,})"), 1),
    ("password", re.compile(r"(?i)://[^\s:/@]+:([^\s:/@]{3,})@"), 1),
    ("password", re.compile(
        _KEYWORD + r"[\"'`*]*\s*(?:(?i:is|was)\s*:?|=|:|=>|→)\s*[\"'`*]*(?!(?i:the|a|an|not|your|my|reset|required|protected|expired"
        r"|changed|incorrect|wrong|and|or|for|in|to|on|set|null|none|true|false|str|string|os|env|process|self|<|\$|\{|\*{3}|«|\.{3}|https?)\b)"
        r"([^\s\"'`,;<>«»]{4,64})"), 1),
    ("one-time code", re.compile(
        r"(?i)(?:verification|security|login|log-in|sign-?in|one[- ]?time|access|confirmation|authentication|2fa|otp)\s*(?:pass)?code"
        r"[^\d\n]{0,40}?\b(\d{3}[ \-]?\d{3,5}|\d{4})\b"), 1),
    ("one-time code", re.compile(r"(?i)\b(\d{4,8}|\d{3}[ \-]\d{3})\s+is\s+your\b[^.\n]{0,40}\bcode"), 1),
    ("government ID number", re.compile(r"(?<![\d\-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d\-])"), 0),
    ("government ID number", re.compile(
        r"(?i)\b(?:ssn|social security(?: number| no\.?| #)?|itin|ein|taxpayer id(?:entification)?(?: number)?|passport(?: number| no\.?| #)"
        r"|driver'?s? licen[sc]e(?: number| no\.?| #)|licen[sc]e (?:number|no\.?|#))\s*(?:is|:|#|=)?\s*(?=[A-Z0-9\-]*\d{4})([A-Z0-9][A-Z0-9\-]{6,14})\b"), 1),
    ("bank account or routing number", re.compile(
        r"(?i)\b(?:account|acct|a/c|routing|aba|rtn|transit)\.?\s*(?:number|num|no\.?|nbr|#)?\s*(?:is|:|#|=)?\s*(\d[\d \-]{6,18}\d)\b"), 1),
    ("bank account or routing number", re.compile(
        r"(?i)(?<![\d\-])(\d{7,17})\s*[|:\-]?\s*(?:routing|account (?:number|no\.?|#)|acct)\b"), 1),
    ("PIN or door code", re.compile(r"\b(?:PIN|Pin|pin)\s*[:#]?\s*(\d{3}(?:[ \-]\d{3}){1,3})(?=\s*#)"), 1),            # a meeting's, in groups
    ("PIN or door code", re.compile(
        r"(?i)\b(?:pin(?: code| number)?|cvv2?|cvc2?|security code|(?:door|gate|garage|entry|building|alarm|safe|lock ?box|lock|callbox|call box)"
        r" ?(?:code|combination|pin))[\"'`*]*\s*(?:is|=|:|#|-)?\s*[\"'`*#]*(\d{3,8})(?!\d|[./]\d)"), 1),
    # codes people pass on in a chat: "dial 1234#", or a number within a line or two of "the gate code"
    ("PIN or door code", _DIALLED, 1),
    ("PIN or door code", re.compile(
        r"(?i)\b(?:door|gate|garage|entry|entrance|alarm|safe|lock ?box|key ?box|key ?pad|lock|buzzer|call ?box)\b[^\n]{0,20}?"
        r"\b(?:code|combination|pin|passcode)\b(?:(?!«)[\s\S]){0,120}?(?<![\d.$:/\-+(])(\d{4,8})(?![\d:/\-]|\.\d)"), 1),
    ("PIN or door code", re.compile(
        r"(?i)(?<![\d.$:/\-+(])(\d{4,8})(?![\d:/\-]|\.\d)[^\n\d]{0,30}\b(?:door|gate|garage|entry|alarm|lock ?box|key ?pad|buzzer|call ?box)\b"
        r"[^\n]{0,12}\b(?:code|combination|pin|passcode)\b"), 1),
    ("PIN or door code", re.compile(
        r"(?i)\b(?:code|combination|pin|passcode)\b[^\n«]{0,20}\b(?:door|gate|garage|entry|alarm|lock ?box|key ?pad|buzzer|call ?box)\b"
        r"[^\n«]{0,15}?(?<![\d.$:/\-+(])(\d{4,8})(?![\d:/\-]|\.\d)"), 1),
    ("PIN or door code", re.compile(r"(?<!\d)(\d{4,8})\s*(?:[|:\-]\s*)?(?:PIN|CVV|CVC)\b"), 1),
    ("PIN or door code", re.compile(r"\b(?:PIN|Pin|pin)(?: (?:code|number|Code|Number|CODE))?\s*[:#]\s*(?=[A-Z0-9]*\d)([A-Z0-9]{3,16})\b"), 1),
    ("PIN or door code", re.compile(
        r"(?i)\b(?:buzz|dial|press|enter|punch in)\s+(?:in\s+)?[#*]?(\d{3,6})\b(?=[^.\n]{0,60}\b(?:street|gate|door|building|lobby"
        r"|entrance|call ?box|key ?pad|elevator)\b)"), 1),
    ("gift card code", re.compile(
        r"(?i)\b(?:gift ?card|gift certificate|e-?gift|claim|redemption|redeem)\s*(?:code|number|no\.?|#)\s*(?:is|:|#)?\s*"
        r"(?=[A-Z0-9\-]*\d)([A-Z0-9][A-Z0-9\-]{7,24})\b"), 1),
    ("one-time code", re.compile(
        r"(?i)\bcode\b[^\d\n«]{0,12}(\d{4,8})\b(?=[^.\n]{0,25}\b(?:log|sign|verif|continue|confirm|access your|authenticat))"), 1),
    ("one-time code", re.compile(
        r"(?i)\b(?:logging in|log in|signing in|sign in|verify\w*)\b[^\d\n«]{0,60}\b(\d{4,8})\b(?=[^\n]{0,40}\bcode\b)"), 1),
    # texted codes: "Your Account Code is: 123456". Post, area and discount codes are not secrets.
    ("one-time code", re.compile(
        r"(?i)(?<!zip )(?<!zip)(?<!postal )(?<!area )(?<!country )(?<!promo )(?<!discount )(?<!error )(?<!status )\bcodes?\b"
        r"(?:\s+(?:is|was|are))?\s*[:#\-]?\s*(\d{4,8}|\d{3}[ \-]\d{3})\b(?![/\-]\d)"), 1),
    ("PIN or door code", re.compile(
        r"(?i)\b(?:door|gate|garage|entry|building|alarm|lock ?box|key ?pad|buzzer)\s+code\b(?:\s+(?:is|was))?\s*:?\s*"
        r"([A-Z]{0,2}[#*]?\d{3,8}[#*]?[A-Z]?)\b"), 1),
    # the secret part of a sign-in, reset or invite link
    ("link token", re.compile(
        r"(?i)[?&;](?:tok|token|key|code|sig|signature|auth|otp|ticket|secret|jwt|t|k|hash|oobcode|magic\w*|reset\w*|confirmation\w*)=(?!«)"
        r"(?=[^\s&\"'<>)]*\d)(?=[^\s&\"'<>)]*[A-Za-z])([^\s&\"'<>)«]{20,})"), 1),
    ("link token", re.compile(
        r"(?i)https?://[^\s\"'<>)«]*?(?:reset|password|log-?in|sign-?in|magic|verify|activat|confirm)[^\s\"'<>)«]*?[/=]"
        r"(?=[A-Za-z0-9_\-.~%]*\d)(?=[A-Za-z0-9_\-.~%]*[A-Za-z])([A-Za-z0-9_\-.~%]{24,})"), 1),
    ("bank account or routing number", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b"), 0),
    # after its label also one that a scan or a typing mistake made invalid
    ("bank account or routing number", re.compile(
        r"\b(?i:iban)\b(?i:[ \t]{0,2}(?:number|no|nr)\b)?[^\w«»]{0,12}([A-Z]{2}[ \t]?\d{2}(?:[ \t]?[A-Z0-9]){10,30}(?!\w)"
        r"|[A-Za-z]{2}[ \t]?\d{2}(?:[ \t]?[A-Za-z]{4})?(?:[ \t]?(?=[A-Za-z]{0,3}\d)[A-Za-z0-9]{4}){2,7}(?:[ \t]?\d{1,3}\b)?)"), 1),
    # spelled out, as a voicemail's transcript writes it: "4 8 2 1", "4. 8. 2. 1.", "four eight two one", "48 21"
    ("one-time code", re.compile(r"(?i)" + _NOT + r"(?:" + _CODE + r")" + _WORK + r"[^\d\n«]{0,30}?(?<!\d)(\d(?:[ .,\-]{1,2}\d){3,9})(?![\d/])"), 1),
    ("one-time code", re.compile(r"(?i)" + _NOT + r"(?:" + _CODE + r")" + _WORK + r"[^\d\n«§]{0,30}?(?<![\d$])(\d{2}[ \-]\d{2}(?:[ \-]\d{2})?)(?![\d:/%]|-\d)"), 1),
    ("one-time code", re.compile(r"(?i)" + _NOT + r"(?:" + _CODE + r")" + _WORK + r"\W[^\n«]{0,30}?\b(" + _DIGIT + r"(?:[ ,.\-]+" + _DIGIT + r"){3,9})\b"), 1),
    ("one-time code", re.compile(r"(?i)«hidden: [^«»\n]{1,40}»[^\d\n«]{0,20}\b(?:again|repeat)\w*\b[^\d\n«]{0,20}?(\d(?:[ .,\-]{0,2}\d){3,9})(?![\d/])"), 1),
    # "OTP 482913", "Enter 482 913 in the app to sign in", "Use 482913 to verify"
    ("one-time code", re.compile(r"\bOTP\b[^\d\n«]{0,20}(\d{4,8}|\d{3}[ \-]\d{3})\b"), 1),
    ("one-time code", re.compile(r"(?i)\b(?:use|enter|type)\s+(\d{4,8}|\d{3}[ \-]\d{3})\b(?=[^.\n]{0,40}\b(?:log|sign|verif|confirm|authenticat))"), 1),
    ("one-time code", re.compile(r"(?:(?i:verification|security|log-?in|sign-?in|one-time|access|confirmation) (?i:code))(?: (?i:is))?\s{0,6}:?\s{0,6}(?=[A-Z\-]*\d)([A-Z0-9]{3,5}-[A-Z0-9]{3,5})\b"), 1),
    # on a line of its own under the sentence that announces it, as in a mail
    ("one-time code", re.compile(r"(?i)" + _NOT + r"\b(?:pass)?codes?\b[^\d\n«]{0,60}\n\s{0,6}(\d{4,8}|\d{3}[ \-]\d{3}|\d(?: \d){3,7})[ \t]*(?=\n|$)"), 1),
    # the answer to a question in a chat
    ("password", re.compile(r"(?i)" + _NOT + r"\b(?:code|combination|pin|passcode|password|pw)\b[^\n«]{0,20}\?\n[^\n:]{1,40}: (?:it'?s |its |it is )?(?=[^\s«]*\d)([^\s«]{4,40})[.!]?(?=\n|$)"), 1),
    ("password", re.compile(r"(?i)\b(?:pw|pwd|pass)\b\s*(?:is|=|:)\s*(?![$#€£])(?=[^\s«]*\d)([^\s\"'`,;<>«»]{4,64})"), 1),
    ("password", re.compile(r"(?i)\bwi-?fi\b[^\n«/<>()\[\]]{0,40}?: ?[^\n«/<>()\[\]:]{1,40} / (?=[^\s«]*\d)(?=[^\s«]*[A-Za-z]{3})([^\s«/<>()\[\]]{6,63})"), 1),
    ("PIN or door code", re.compile(r"(?i)\b(?:safe|lock|locker|padlock)\b(?: (?:is|code|combo|combination|number)|:)*\s*(\d{1,2}-\d{1,2}-\d{1,2})(?![\d\-/])"), 1),
    ("government ID number", re.compile(r"(?i)\b(?:ssn|social security)(?: number| no\.?)?\s*(?:is|:)?\s*(\d{3}[ .]\d{2}[ .]\d{4})\b"), 1),
    # other languages
    ("one-time code", re.compile(r"(?i)" + _NOT + r"\b(?:c[óo]digo|codice|(?:bestätigungs|sicherheits|verifizierungs|zugangs|einmal|verificatie|bevestigings|beveiligings|toegangs)?code|kod|kode|koodi)\b[^\d\n«]{0,40}?\b(?:es|é|è|est|lautet|ist|is|jest|er|on|:)\s*:?\s*(\d{4,8}|\d{3}[ \-]\d{3})\b(?![/\-]\d)"), 1),
    ("one-time code", re.compile(r"(?:验证码|驗證碼|認証コード|確認コード|인증번호|код)[^\d\n«]{0,12}(\d{4,8})(?!\d)"), 1),
    # a code or a number on a line of its own under its label, in brackets or behind a "#", and as bank forms write them
    ("one-time code", re.compile(r"(?i)(?:one[- ]?time|verification|verify|log-?in|sign-?in|authenticat\w*|\botp\b|passcode|access your account)[^«»]{0,300}?\n" + _LINE
                                 + r"((?!(?:19|20)\d\d\s)\d{4,8}|\d{3}[ \-]\d{3})" + _LINE + r"(?=\n[^«»]{0,200}?(?:expire|valid|only be used|do not share|don't share|didn.t request|did not request|\d+ min))"), 1),
    ("one-time code", re.compile(r"(?i)\b(?:otp|one[- ]?time (?:password|passcode|pin|code))\b[^\n«»]{0,120}\n" + _LINE + r"(?:\n" + _LINE + r"){0,3}([A-Z0-9]{4,10})" + _LINE + r"(?=\n)"), 1),
    ("one-time code", re.compile(r"(?i)" + _NOT_TRIP + r"\bcodes?[*_]*\s*:[*_\s]*(\d{4,8}|\d{3}[ \-]\d{3})(?![\w/\-])(?=[^«»]{0,160}?(?:expire|valid for|sign|log|verif))"), 1),
    ("password", re.compile(r"(?i)\b(?:password|passwd|passphrase|passcode|pw|p/w)[*_]*(?:[ \t]*[:=\-])?[ \t\r*_]*\n" + _LINE
                            + r"((?=[^\s]*(?:\d|[@#$%^&]))(?!https?:|\[|<|«|\w+@)[^\s«»<>\[\]]{5,40})" + _LINE + r"(?=\n|$)"), 1),
    ("password", re.compile(r"(?i)\b(?:pw|p/w|pass|passwd|wi-?fi(?: password| key| pass)?|network key)[*_]*\s*[:=][*_ \t]*((?=[^\s]*\d)(?!https?:)[^\s«»<>,;]{6,40})"), 1),
    ("PIN or door code", re.compile(r"(?i)\b(?:door|gate|garage|entry|entrance|building|alarm|lock ?box|key ?box|key ?pad|buzzer|call ?box|safe)\b[^\n«»]{0,20}?\b(?:code|pin|combination|combo)\b"
                                    r"[^\d«»$]{0,40}?[(\[#* ](\d{3,8})(?![\d,/:%]|\.\d|-\d)"), 1),
    ("government ID number", _AFTER_PASSPORT, 1),
    ("government ID number", re.compile(r"(?i)\b(?:ssn|social security|itin|ein|tax(?:payer)? ?id(?:entification)?)\b[*_ \t]*(?:number|no\.?|#)?[*_ \t:#\-]*\n?[*_ \t]*(\d{2}-?\d{7}|\d{3}-?\d{2}-?\d{4})(?![\d\-])"), 1),
    ("government ID number", re.compile(r"(?i)" + _TAXID + r"(\d{2}[ \-]?\d{7}|\d{3}-?\d{2}-?\d{4})(?![\d\-])"), 1),
    ("bank account or routing number", re.compile(r"(?i)\b(?:account|acct|a/c|iban)\.?\s*(?:number|num|no|nbr|#)[^\d«»\n]{0,40}\n?[ \t\r\n*_:#]*" + _DAY + r"(\d(?:[ \-]{0,3}\d){6,18})(?![\w])"), 1),
    ("bank account or routing number", re.compile(r"(?i)\brouting\b[^\d«»]{0,60}?(?<![\d\-])(\d{9})(?![\d\-])"), 1),
    ("bank account or routing number", re.compile(r"(?i)\baccount\b[^\d«»\n]{0,40}#\s*" + _DAY + r"(\d(?:[ \-]?\d){7,16})(?![\w])"), 1),
    # a loan's own number, and not the number of an application, a case or a loan officer
    ("bank account or routing number", re.compile(r"(?i)" + _LOAN + r"[^\w\n«»]{0,8}(?:\n[^\w\n«»]{0,12})?" + _DAY + r"(\d(?:[ \-]?\d){5,18})(?![\w])"), 1),
    ("bank account or routing number", re.compile(r"(?i)" + _LOAN + r"\b[^\d«»]{0,40}?(?<![\w\-])(\d{9,19})(?![\w\-])"), 1),
    # a mortgage's number in the lenders' shared register (MIN, 18 digits), after its label or on a page about a mortgage
    ("bank account or routing number", re.compile(r"\bMIN\b(?i:[ \t]{0,2}(?:number|no|nr)\b)?[^\w«»]{0,16}(\d{7}[ \-]?\d{10}[ \-]?\d)(?![\d\-])"), 1),
    ("bank account or routing number", _MIN, 1),
    # the row of values under a row of headings, as on a settlement statement: "7. Loan number  8. Mortgage insurance case number"
    ("bank account or routing number", re.compile(r"(?i)" + _LOAN + r"\b[^\n«»]{4,80}\n[^\n«»]{0,80}?(?<![\w\-.,$/])(\d{9,19})[ \t\r]*(?=\n|$)"), 1),
    ("bank account or routing number", re.compile(      # the line for the machine on a payment slip, with the shorter groups before and after it
        r"(?<![\w.%=/\-])((?:\d{1,20}[ \t]{1,3}){0,4}\d{30,99}(?:[ \t]{1,3}\d{1,20}){0,4})(?![\w%=\-])"), 1),
    ("PIN or door code", re.compile(r"(?i)\bclaim id\b[^\d«»]{0,40}?\bpin\b[^\d«»]{0,20}(\d{6,14})\b"), 1),
    ("password", re.compile(r"(?i)\b(?:password|passwd|passphrase|pass)[*_]*[ \t]+(?!(?:reset|expires?|must|should|will|was|is)\b)((?=[^\s]*[A-Za-z])(?=[^\s]*\d)(?!https?:)[A-Za-z0-9!@#$%^&?+]{6,24})(?![\w=:@./\-])"), 1),
    ("password", re.compile(r"(?i)\b(?:password|passwd|passphrase)[*_]*[ \t]*:[*_ \t\r]*\n" + _LINE + r"((?!https?:|\[|<|«)[^\s«»<>\[\]]{5,40})" + _LINE + r"(?=\n|$)"), 1),
    ("card number", re.compile(r"(?i)\b(?:visa|mastercard|amex|american express|card)[ \t]*(?:number|no\.?|#)[^\d«»\n]{0,30}\n?[ \t]*(\d(?:[ \-]?\d){11,18})(?![\w])"), 1),
    ("PIN or door code", re.compile(r"(?i)(?:\bcvv2?|\bcvc2|\bcard cvc)\b[^\d«»\n]{0,20}(\d{3,4})\b"), 1),
    ("one-time code", re.compile(r"(?i)\baccess code\b[^\d«»\n]{0,20}?(\d{4,12}|\d{3}(?:[ \-]\d{3}){1,3})(?![\w/\-])"), 1),
    ("gift card code", re.compile(r"(?i)\byour code\b[^\w«»]{0,20}((?=[A-Z0-9\-]*\d)(?=[A-Z0-9\-]*[A-Z])[A-Z0-9][A-Z0-9\-]{11,24})\b"), 1),
    ("one-time code", re.compile(r"(?im)^[^\w\n«]{0,4}(\d{4,8}|\d{3}[ \-]\d{3})\b(?=[^\d\n«»]{0,40}\b(?:log-?in|sign-?in|verification|security|access|recovery|one[- ]?time)\s+(?:code|passcode|pin)\b)"), 1),
    ("PIN or door code", re.compile(r"(?i)\bthe code has been entered\b[^\d«»]{0,20}(\d{4,8})\b"), 1),
    # numbers without a label of their own, known by what stands beside them.
    # "DL D1234567", and the same form after "Driver's license or state ID number"
    ("government ID number", re.compile(r"\b(?:DL|CDL|D\.L\.|OLN)(?: ?(?i:number|num|no)\b)?[^\w\n«»]{0,6}(?:\n[^\w\n«»]{0,6})?([A-Z]\d ?\d{6})(?![\w\-])"), 1),
    ("government ID number", re.compile(r"(?i:\b(?:DL|CDL|D\.L\.|driver['’]?s?['’]? licen[sc]e) ?(?:number|num|no|#)[^\w\n«»]{0,6})(\d{7,9})(?![\w\-])"), 1),
    ("government ID number", _LICENCE, 1),
    ("government ID number", re.compile(r"(?<![\w ])[ \t]?([A-Z](?: \d){7})(?! ?\w ?\d)(?=[^«»]{0,60}(?i:\bdriver['’]?s?['’]? licen[sc]e))"), 1),        # in the boxes of a form, above its label
    # a Social Security number that lost a digit. Without its label 123-45-678 is a parcel of land
    ("government ID number", re.compile(r"(?i)\b(?:ssn|social security)(?:[ \t]{0,2}(?:numbers?|num|no|#))?[^\w\n«»]{0,8}(?:\n[^\w\n«»]{0,6})?" + _SHORT + r"(?![\w\-/]|\.\d)"), 1),
    ("government ID number", re.compile(r"(?i)(?<![\w.,/\-=#+$()])" + _SHORT + r"[ \t]{0,4}\n?[ \t]{0,4}social security (?:num|no\b|#)"), 1),
    # "Checking account X-123456789", "123-456789-1 (ACH)", and a loan with a short number
    ("bank account or routing number", re.compile(r"(?i)\b(?:checking|savings|account|acct)\b[^\w\n«»]{0,4}[x*]{1,8}[ \t\-]{0,3}(\d{7,17})(?![\w\-])"), 1),
    ("bank account or routing number", _HOW, 1),
    ("bank account or routing number", re.compile(r"(?i)(?<!library )" + _LOAN + r"[^\w\n«»]{0,8}(?:(?:is|was)\b[^\w\n«»]{0,6})?(\d{5,18})(?![\w]|[.,/\-]\d)"), 1),
    # a brokerage account has letters in it or a dash: each broker's own form, near its name and the word "account"
    ("bank account or routing number", re.compile(r"(?i:\b(?:apex clearing|fidelity|schwab|merrill|pershing|e\*?trade|morgan stanley|ameritrade|brokerage)\b)[^«»]{0,120}?(?i:\b(?:account|acct))\b[^\d«»]{0,24}?"
                                                  r"(?<![\w.,/\-=])(?!(?:19|20)\d\d-(?:19|20)\d\d|1545-)([XYZ]\d\d-?\d{6}|\d[A-Z]{2}-?\d{5}|\d{4}-\d{4})(?![\w\-/=]|\.\d)"), 1),
    # a number written as a company's tax ID is, on a page about taxes: _taxes() says which pages those are
    ("government ID number", re.compile(r"(?<![\w\-./])\d{2}[ \t]?-[ \t]?\d{7}(?![\w\-]|\.\d)"), 0),
    # a Social Security number that a scan misread: "§23-45-6789", "l23-4S-6789"
    ("government ID number", re.compile(r"(?<![\w\-./§$|!])(?=[^\n]{0,10}[A-Za-z§$|!])[0-9OoQDIl|!iSs§$ZzBGbgq]{3}[\-~][0-9OoQDIl|!iSs§$ZzBGbgq]{2}[\-~][0-9OoQDIl|!iSs§$ZzBGbgq]{4}(?![\w\-])"), 0),
]
_DASHED, _MISREAD = RULES[-2][1], RULES[-1][1]
_LETTER_DAY = re.compile(r"[A-Za-z](?:0\d|1[0-2]|[0-3]\d)-[0-3]\d-(?:19|20)\d\d\Z")      # "S12-31-2026"
# Identifiers a caller has to hand back unchanged. A link is not here: one that carries a
# secret is dropped where the record is built (engine/connectors.py).
IDS = {"id", "ref", "record_id", "belief_id", "proposal_id", "entity_id", "next"}
_CARD = re.compile(r"(?<![\d.\-/=_A-Za-z])(?:\d[ \-]?){12,18}\d(?![\d\-/_A-Za-z])")


# ---- what stays readable: a number that a person looks up or that a form asks for, and that opens nothing by itself.
# Member, patient, customer, claim, loyalty, order and booking numbers, also where a form only says "account number".
# Passwords, keys, sign-in and door codes, card, bank and government numbers stay hidden, and so does an account
# number when nothing says whose it is.
_BANK = re.compile(
    r"(?i)\b(?:bank(?:ing|ers?)?|checking|savings|routing|r/?t ?(?:no|number|#)|iban|swift|bic|wire|ach|direct (?:deposit|debit)|deposit slip|brokerage|securities"
    r"|401 ?\(?k\)?|ira|hsa|custodian|escrow|mortgage|loan|lender|credit card|debit card|card ?member|minimum payment|payroll|earnings statement|net pay|intermediary"
    r"|(?-i:CDs?)\s+(?:accounts?|rates?|terms?|maturity|ladder)|certificates? of deposit|apy|deposits?|withdrawals?|interest (?:rate|earned|paid)|total balances?|money market|statement of account|beneficiary|credit union|dividends?|1099|w-?2|1098|payer|recipient's|taxpayer|konto|girokonto|compte|cuenta|conto"
    r"|jp ?morgan|chase|wells fargo|citi(?:bank)?|bofa|capital one|pnc|truist|ally|sofi|chime|marcus|discover|synchrony|everbank|goldman|morgan stanley|merrill|schwab|fidelity|vanguard"
    r"|e\*?trade|robinhood|ameritrade|wealthfront|betterment|coinbase|kraken|binance|hsbc|barclays|lloyds|natwest|santander|monzo|revolut|wise|n26|ing"
    r"|venmo|zelle|paypal|cash ?app|amex|american express|mastercard|visa)\b")
# right after the number: it is a bank's, whatever its label calls it
_ROW = re.compile(r"(?i)\b(?:bank(?: name)?\s*[:#]|routing|iban|swift|bic|aba|beneficiary|checking|savings)")
_PAYCARD = re.compile(r"(?i)\b(?:visa|master ?card|amex|american express|discover|credit card|debit card|card ?(?:holder|member)s?)\b")
_OTHER = re.compile(
    r"(?i)\b(?:member(?:ship)?(?! (?:fdic|sipc|nyse|finra))|loyalty|rewards?|miles|mileage|frequent fl[iy]er|insurance(?! corp)|insurer|policy(?:holder| no| num)|subscriber|health ?plan"
    r"|patient|mrn?|medical|clinic|hospital|laborator(?:y|ies)|specimen|physician|dob|date of birth|electric|gas company|utilit(?:y|ies)|kwh|con ?ed(?:ison)?|pg ?& ?(?:amp; ?)?e|pge|pse ?& ?g|comed|fpl|eversource|entergy|xcel energy|duke energy|dominion energy|national grid|british gas|edf|water|sewer|internet|wireless|broadband|at&t|verizon|t-?mobile|vodafone|comcast|xfinity|spectrum|hoa|homeowners"
    r"|condominium|condo|strata|property tax(?:es)?|tax (?:collector|assessor)|(?:apartment|unit|home|property) owners|parcel|assessor|customer(?! (?:service|care|support|agreement))|client id|aws|amazon web services|order|invoice|shipment|tracking|ups|fedex|usps|dhl"
    r"|airlines?|hotel|flight|booking|reservation|subscription|library|museum|gym|studio|points|bonvoy|skymiles|aadvantage|mileage ?plus|trueblue|avios)\b")
# a home's own account with its association: "Property: 12 Example Street, Unit 4. Account number: ...", and not "Example Bank, National Association"
_UNIT = re.compile(r"(?i)\b(?:unit|apt\.?|apartment|lot)[ \t]{0,3}#?[ \t]{0,3}\d")
_HOME = re.compile(r"(?i)\bproperty:|(?<!national )\bassociation\b|\b(?:assessments?|(?:association|maintenance|monthly) (?:dues|fees?)|property manage(?:r|ment))\b")
# the slip of a card or loan bill, which holds the whole number in one long line of digits
_LAND = re.compile(r"(?i)\bproperty tax|\btax (?:collector|assessor)\b")
# who collects income tax. Its account numbers are government numbers, also in a file that somebody named "property tax"
_INCOME = re.compile(r"(?i)\bfranchise tax board\b|\binternal revenue service\b|\b(?:department|dept\.?|division|bureau) of (?:revenue|taxation|the treasury)\b|\b(?:personal|state|federal) income tax")
_SLIP = re.compile(r"(?i)\b(?:remit|payments?|amount (?:due|enclosed)|enclosed|statement|minimum due|p\.? ?o\.? box)\b")
_PARCEL = re.compile(r"(?i)\b(?:tracking|shipment|shipping|usps|ups|fedex|dhl|label|receipt|voucher|ballot)\b")
LINE = 20                           # so many digits in a row are no number that somebody would look up
# a scanned cheque: the number on it is the payer's bank account, whoever it was written to
_CHEQUE = re.compile(r"(?i)\b(?:pay to the|to the order of|post(?:ed)? date)\b")
_LABEL = (
    r"(?:member(?:ship)?|loyalty|rewards?|bonvoy|honors|skymiles|aadvantage|mileage ?plus|rapid ?rewards|trueblue|avios|frequent[ -]?fl[iy]er|miles|mileage|subscriber|policy|insurance|insured"
    r"|health plan|group|rx ?(?:bin|grp|group|pcn)|customer|client|patient|medical record|mrn?|specimen|order|booking|reservation|itinerary|confirmation|ticket|record locator|reference|case|claim"
    r"|invoice|tracking|shipment|aws|hoa|parcel|permit|provider|npi|library)")
_AFTER = r"\b[^\d\n«»]{0,28}?(?:\n[^\d\n«»]{0,12})?$"
_NEAR = re.compile(r"(?i)\b" + _LABEL + _AFTER)
_JUST = (r"(?:['’]s)?(?:[ \-/_*]{0,3}\b(?:card|account|program|plan|club|id|number|num|no|nr|code|control|is))*[^\w\n«»]{0,6}(?:\n[^\w\n«»]{0,12})?$")
_TIGHT = re.compile(r"(?i)\b(?:" + _LABEL + r"|club|id|control|barcode|meeting|imei|serial)" + _JUST)
_NEVER = re.compile(r"(?i)\b(?:ssn|social security|passport|tax|ein|itin|driver|password|passcode|pin|otp|verif\w*|cvv2?|bank|routing|checking|savings|iban|beneficiary|visa|mastercard|amex|credit|debit|gift)\b")
_LOGIN = re.compile(r"(?i)\b(?:sign(?:ing)?[ -]?(?:in|up)|log(?:ging)?[ -]?(?:in|on)|login|verif\w*|otp|one[- ]?time|authenticat\w*|2fa|expires?|security|password|don.t share|never share|access code)\b"
                    r"|(?i:e-?mail|gmail|outlook|icloud) account")
_DOOR = re.compile(r"(?i)\b(?:doors?|gate|garage|lock\w*|entry|enter|entrance|building|lobby|buzz\w*|dial|press|code|pin|passcode|password|call ?box|key ?pad|elevator|combination|combo|meeting|conference|join|tap|zoom|alarm|safe)\b")
_TRAVEL = re.compile(r"(?i)\b(?:booking|reservation|reserved?|flight|airlines?|hotel|check[ -]?in|itinerary|order|ticket|airbnb|vrbo|stay|guests?|rental|restaurant|table|appointment|tour|delivery|pick ?up)\b")
_PLAINCODE = re.compile(
    r"(?i)\b(?:naics|sic|cpt|icd(?:-?10)?|hcpcs|hs|product|order|item|model|mail|search|subject|study|safety|building|residential|electrical|mechanical|plumbing|energy|fire|standards|administrative"
    r"|historical|reference|color|colour|project|cost|job|department|dept|billing|procedure|diagnosis|booking|reservation|tariff|vehicle|penal|civil|tax)\s+codes?\b[^\w«]{0,6}$")
_TRADE = re.compile(r"(?i)\b(?:contractors?|builders?|plumb\w+|electricians?|brokers?|realtors?|real estate|construction|improvement|roofing|estimator|inspect\w*|bankers?|nurs\w+|physicians?|pharmac\w+|notary|nmls)\b"
                    r"|\b(?:insurance|life|agents?|agency|medical|dental|professional|business|liquor|software|sales\w*)\s+licen[sc]e\b")
# the board that gives a trade its licence, or a state's name before a number in digits only, which no driver's licence there is
_BOARD = re.compile(r"(?i)\b(?:cslb|c\.s\.l\.b\.|(?:cal)?(?:dre|bre)|contractors?\b[^\n]{0,20}\blic(?:en[sc]e)?s?\b|bonded (?:and|&) insured|insured (?:and|&) bonded)\b")
_CALIFORNIA = re.compile(r"(?i)\b(?:ca|calif(?:ornia)?)\.? (?:state )?(?:contractors? |insurance )?lic(?:en[sc]e)?\b[^\w\n]{0,4}(?:(?:number|no|num)\b)?[^\w\n]{0,6}(?:is )?$")
# a signature: the trade a few lines above "License # 01234567", each with the form its own licences have, and nothing a person fills in about themselves
_BUILDS = re.compile(r"(?i)\b(?:contractors?|plumb(?:er|ing)|electricians?|electric|construction|remodel\w*|renovations?|roof(?:er|ing)|landscap\w+)\b")
_SELLS = re.compile(r"(?i)\b(?:brokers?|brokerage|realtors?|realty|real estate)\b")
_INSURES = re.compile(r"(?i)\binsurance\b")
_PERSON = re.compile(r"(?i)\b(?:dob|birth\w*|born|applicants?|tenants?|renters?|passengers?|ssn|social security|vehicle|rental car|issued|expir\w+)\b")
_DRIVER = re.compile(r"(?i)\b(?:driver'?s?|driving|dl|dmv|state id|identification|class|sex|height)\b")


# pages about taxes, where 12-3456789 is somebody's tax ID, and what such a number is called when it is something else
_TAXES = re.compile(
    r"(?i)(?<![a-z])(?:f?ein|itin|ssn|irs|w-?2[cg]?|w-?9|109[89](?:-?[a-z]{1,4})?|(?:form|schedule) ?(?:9\d\d|1\d{3}|k-?1)|(?-i:P?TINs?))(?![a-z0-9])|\btaxpayer|\bsocial security\b|\b501 ?\(?c"
    r"|\btax[ _](?:[il1|]d|ident|return|year|form|statement|withh|exempt|deductible)|\b(?:income|federal|state|payroll|withholding)[ _](?:income[ _])?tax|\bfed(?:eral|\.)?[ _](?:id|identification|employer)\b"
    r"|\b(?:payers?|payors?|payees?|employers?|donees?|transferors?|nonprofit|borrowers?)\b|(?<!intended )\brecipient(?:['’‘]?s|\(s\)|[ /]*(?:tin|identification))\b")
_NO_TAXID = re.compile(r"(?i)(?:\b" + _LABEL + r"|\b(?:part|item|sku|model|serial|product|catalog|file|folio|escrow|license|licence|phone|tel|fax|ext|p\.?o\.?|purchase order|job|project|lot|docket|loan|account|acct))" + _JUST)


def _taxes(text, a, b, about) -> bool:
    """Whether text[a:b], written as a tax ID is, stands on a page about taxes and nothing right before it calls it something else."""
    near = text[max(0, a - 70):a]                       # "SSN, ITIN, FEIN or file no." is a tax ID all the same
    return (not _NO_TAXID.search(near) or bool(re.search(r"\b(?:FEIN|ITIN|EIN)\b", near))) and bool(_TAXES.search(about) or _TAXES.search(text[max(0, a - 400):a] + " # " + text[b:b + 250]))


# ---- what stands before a number near the word passport or licence
_ITS = re.compile(r"(?i)\b(?:passport|passeport|reisepass|pasaporte|travel document)\b(?:[ \t/\-]{0,3}\b(?:id|book|card|document|serial|or|and|number|num|no|nr)\b\.?)*[^\w]{0,10}$")
_THEIRS = re.compile(r"(?i)\blicen[sc]e\b(?:[^\w\n]{0,3}\b(?:or|and|state|id|card|identification|number|num|no)\b)*[^\w]{0,12}$")
_FAR = re.compile(r"(?i)\b(?:" + _LABEL + r"|account|acct)\b[^\d\n«»]{0,28}[^\w«»]{0,8}$")
_CALLED = re.compile(r"(?i)\b(?:(?!(?:passport|passeport|travel|document|book|card|identification|state|its|the|or|and|id)\b)[a-z]{2,}['’]?s?[ \t]{1,3}(?:number|num|no|nr|id|code)\b"
                     r"|phone|telephone|tel|mobile|cell|fax|call|text|known travell?er|ktn|pass ?id|global entry|redress|account|acct|routing|zip|amount|total)" + _JUST)


def _others(near) -> bool:
    """Whether the end of `near` calls the number that follows something else than a passport's or a licence's."""
    return bool(_TIGHT.search(near) or _CALLED.search(near))


def _not_theirs(rx, near) -> bool:
    """"Driver's license at pickup. Order number A1234567", "Passport and booking number 123456789\""""
    if rx is _LICENCE:
        return not _THEIRS.search(near) and (_others(near) or bool(_FAR.search(near)))
    return not _ITS.search(near) and _others(near)


# ---- companies the owner named, because the words above cannot hold every local one
_mine = None                        # ({"customer": pattern, "bank": pattern}, stamp)


def use_companies(customer=(), bank=()) -> None:
    """Names to know besides the ones above: `customer`, whose account numbers are customer numbers and stay readable, and
    `bank`, whose account numbers are hidden. Nothing turns it off."""
    global _mine
    names = {"customer": sorted(filter(None, customer)), "bank": sorted(filter(None, bank))}
    found = {}
    for kind, given in names.items():
        if given:
            one = r"(?i)(?<!\w)(?:%s)" % "|".join(r"\s+".join(map(re.escape, n.split())) for n in given)
            found.update({kind: re.compile(one + r"(?!\w)"), kind + " near": re.compile(one + _AFTER), kind + " just": re.compile(one + _JUST)})
    _mine = (found, hashlib.sha256(repr(names).encode()).hexdigest()[:12]) if found else None


# ---- kinds of numbers that the owner wants to see. A rule for another kind still hides the same number
KINDS = ("passport",)
_shown = frozenset()
# "Passport, SSN 123456789": named beside the word passport, so the number may be that
_NOT_PASSPORT = re.compile(r"(?i)(?<![a-z])(?:ssn|social|tax|itin|ein|driver|licen[sc]e|acc(?:oun)?t|(?<!passport )card|credit|debit|bank|routing|iban|aba|visa|pin|password"
                           r"|(?:pass|security|access|verification|one[ -]?time)[ \-]?code)(?![a-z])")


def use_readable(kinds=()) -> None:
    """Leave these kinds of numbers readable from now on (KINDS). Nothing turns it off."""
    global _shown
    wrong = sorted(set(kinds) - set(KINDS))
    if wrong:
        raise ValueError("readable: unknown kind %s (known: %s)" % (", ".join(wrong), ", ".join(KINDS)))
    _shown = frozenset(kinds)


def _wanted(kind, m, a) -> bool:
    """Whether the number at `a` was found by the word passport before it, and the owner wants to see those."""
    label = m.string[m.start():a]
    return "passport" in _shown and kind == "government ID number" and label[:8].lower() == "passport" and not _NOT_PASSPORT.search(label)


def _named(kind, text):
    return bool(_mine and kind in _mine[0] and _mine[0][kind].search(text))


def _bank(text):
    return bool(_BANK.search(text)) or _named("bank", text)


def _other(text):
    return bool(_OTHER.search(text)) or _named("customer", text) or bool(_UNIT.search(text) and _HOME.search(text))


def _sender(text, a, b, about):
    """Whether text[a:b] is the short number that a text message came from: "72975: Your code is 482913"."""
    if not re.fullmatch(r"\d{5,6}", text[a:b]) or text[b:b + 1] != ":" or text[max(0, a - 1):a] not in ("", "\n"):
        return False
    if re.fullmatch(r"\W*%s\W*" % text[a:b], about) or ("\n" + text).count("\n%s:" % text[a:b]) > 1:       # the conversation's name, or two lines of it
        return True
    line = text[b + 1:b + 400].split("\n", 1)[0]                        # the code itself stands further on
    number = r"(?:«hidden: |(?:\d{4,8}|\d{3}[ \-]\d{3})\b)"
    return bool(re.search(r"(?i)\b(?:(?:code|pin|otp|passcode|password)(?: is| was)?[:\s#]{1,4}|(?:use|enter) )" + number + "|^ ?" + number, line))


def _readable(kind, rx, text, a, b, about=""):
    """Whether text[a:b], which a rule for `kind` matched, may stay. `about` is the record's title."""
    if kind in ("private key", "API key or token", "password", "link token"):
        return False
    near, before = text[max(0, a - 70):a], text[max(0, a - 300):a]
    here = before + " # " + text[b:b + 120]
    label = (bool(_NEAR.search(near)) or _named("customer near", near)) and not _NEVER.search(near[-45:])
    if kind == "bank account or routing number":
        if (re.search(r"(?i)\b(?:routing|aba|iban|transit)\b[^\d]{0,25}$", near) or re.match(r"[A-Z]{2}\d\d", text[a:b])
                or re.match(r"[^\w]{0,3}(?i:routing)", text[b:b + 14])):
            return False
        if re.search(r"\+[\d \-]{0,4}$", near):                         # a phone number
            return True
        if b - a >= 30 and re.search(r"\d{30}", text[a:b]):
            return not _SLIP.search(here) or bool(_PARCEL.search(here))
        if rx is _HOW:                      # the word beside it says what it is, on a page about money and with no label that says whose
            return (label and not _bank(near[-45:])) or not re.search(r"(?i)\b(?:banks?|routing|aba|accounts?|acct|transfers?|deposits?|beneficiary|payments?|funds?|balance)\b", here)
        page = text[max(0, a - 3000):b + 3000]
        if _INCOME.search(page) and not _LAND.search(page):
            about = re.sub(r"(?i)\bproperty tax(?:es)?\b|\btax (?:collector|assessor)\b", " ", about)
            if not label and _INCOME.search(here):
                return False
        cheque = _CHEQUE.search(here)
        banks = _bank(about) or _bank(near) or _ROW.search(text[b:b + 120]) or _named("bank", text[b:b + 120])
        if label and not banks:
            return True
        # "through June 30": the period of a statement, unless the title says property tax: that is the year of the bill
        if not _LAND.search(about) and re.search(r"(?i)\bthrough\b[^\n]{0,24}\n?[^\d\n]{0,30}$|\bthrough\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", near):
            return False
        if about and _other(about) and not banks and not _CHEQUE.search(text, max(0, a - 1500), b + 1500):     # a file about a home can hold scanned cheques
            return True
        return not cheque and not _bank(here) and not _bank(about) and _other(here)
    if kind == "card number":
        around = text[max(0, a - 90):a] + " # " + text[b:b + 60]
        # "cc# to order it for your cell. 4111 ... 09/28 123": a card's date after it, or "cc" before it
        if _PAYCARD.search(about) or re.search(r"(?i)\bcc ?(?:#|no\b|num)", around) or re.match(r"\W{0,4}(?:0?[1-9]|1[0-2]) ?[/\-] ?\d{2}(?:\d\d)?(?!\d)", text[b:b + 14]):
            return False
        if re.search(r"(?i)\b(?:visa|master ?card|amex|american express|discover|credit|debit|cvv2?|cvc|exp(?:iry|ires|iration)?\.?|card ?(?:holder|member)s?|billing)\b", around):
            return False
        # the label has to stand right before it: "the customer paid with 4111 ..." is about a card
        return (not _NEVER.search(near[-45:]) and (bool(_TIGHT.search(near)) or (_named("customer just", near) and not _bank(around) and not _bank(about)))) or bool(
            re.search(r"(?i)\b(?:tel|telefon|telefax|fax|phone|cell|mobile)(?: (?:number|no))?[.:#]{0,2} ?\+?$", near))
    if kind == "government ID number":
        # a post office box, unless the number is written as a Social Security number is
        if re.search(r"(?i)\bp\.? ?o\.? ?box[^\w]{0,4}$", near):
            return not re.fullmatch(r"\d{3}[ .\-]\d{2}[ .\-]\d{4}", text[a:b])
        # a contractor's or a broker's licence is on their website. One that nothing describes may be a driver's.
        lic = re.search(r"(?i)\blicen[sc]e\b[^\d\n]{0,24}$", near)
        trade = _TRADE.search(near) or (re.fullmatch(r"\d{6,8}", text[a:b]) and (_CALIFORNIA.search(near) or _BOARD.search(near + " # " + text[b:b + 60])))
        wide = text[max(0, a - 400):a] + " # " + text[b:b + 150]
        if not trade and not _PERSON.search(wide):
            trade = any(re.fullmatch(form, text[a:b]) and rx.search(wide) for form, rx in ((r"\d{6,7}", _BUILDS), (r"0\d{7}", _SELLS), (r"0[A-Z]\d{5}", _INSURES)))
        return bool(lic) and bool(trade) and not _DRIVER.search(here) and not re.fullmatch(r"[A-Z]\d{7,8}", text[a:b])
    if kind == "gift card code":
        return bool(re.search(r"(?i)\bclaim\s*(?:number|no\.?|#)[^\w]{0,6}(?:is\s*)?$", near)) and not re.search(r"(?i)\b(?:gift|redeem|redemption|prize|voucher)\b", here)
    if kind == "one-time code":
        if _sender(text, a, b, about):
            return True
        if _LOGIN.search(re.sub(r"(?i)check[ -]?in", "", here[-420:])):
            return False
        return bool(_PLAINCODE.search(near)) or (bool(re.search(r"(?i)\b(?:confirmation|booking|reservation|order)\b[^\d\n]{0,20}$", near)) and bool(_TRAVEL.search(here + " " + about)))
    phone = re.search(r"\+(\d[\d ().\-]{2,18})$", near) if kind == "PIN or door code" else None
    if phone and len(re.sub(r"\D", "", phone[1])) <= 9 <= len(re.sub(r"\D", "", phone[1] + text[a:b])) <= 13:
        return True                                     # the end of the number to dial, before "PIN"
    if kind == "PIN or door code":
        if rx is _DIALLED:                      # any number before a "#" or a "*": only a code where the words say so
            line = text[text.rfind("\n", 0, a) + 1:a] + (text[b:] + "\n").split("\n", 1)[0]
            said = re.sub(r"«[^»]*»?|^[^«]{0,40}»", " ", text[max(0, a - 80):a])
            return bool(re.search(r"[A-Za-z]{2}", line)) and not _DOOR.search(said + " # " + text[b:b + 50])
        return bool(re.fullmatch(r"(?:19|20)\d\d", text[a:b])) and bool(re.search(r"(?i)\b(?:building|fire|safety|residential|state)\s+code\b[^\w]{0,6}$", near))
    return False


# ---- a secret that a record names once with its label can stand there again without one: in the title, in a second line, in a link
_AGAIN = ("card number", "password", "one-time code", "PIN or door code", "government ID number", "bank account or routing number", "gift card code", "API key or token")


def _sure(kind, text, a, b, about=""):
    """Whether the words around the hidden text[a:b] say what it is. It is then hidden everywhere in its record, also
    where another line calls it a customer number."""
    if kind == "bank account or routing number":
        return bool(_bank(text[max(0, a - 70):a]) or _bank(about) or _ROW.search(text[b:b + 120]))
    here = text[max(0, a - 300):a] + " # " + text[b:b + 120]
    return bool(_LOGIN.search(here)) if kind == "one-time code" else True


# what a number is called where it stays readable although a bank's number in the same record looks the same
_OWNER = re.compile(r"(?i)\b(?:member(?:ship)?|patient|medical record|mrn?|claim|loyalty|rewards?|miles|mileage|frequent[ -]?fl[iy]er|bonvoy|skymiles|aadvantage"
                    r"|customer|client|subscriber|policy|booking|reservation|order)(?:['’]s)?"
                    r"(?:[ \-/_*]{0,3}\b(?:card|id|number|num|no|nr|code|is))*[^\w\n«»]{0,6}(?:\n[^\w\n«»]{0,12})?$")
_NUMBERS = ("card number", "government ID number", "bank account or routing number")
_GAP = r"[\s.\-\u2010-\u2015_*]{0,3}"


# ---- a copy to read: numbers are also written with soft hyphens, long dashes, wide digits and signs that nobody sees
class _Signs(dict):
    """What str.translate puts for a sign: dashes, spaces and digits in their plain form, nothing for one that cannot be seen."""
    def __missing__(self, o):
        c = chr(o)
        kind = unicodedata.category(c) if o > 126 else ""
        if kind == "Cf" or o == 0x34F or 0xFE00 <= o <= 0xFE0F:
            v = ""
        elif kind == "Pd" or o in (0x2212, 0x2043):
            v = "-"
        elif kind == "Zs":
            v = " "
        elif kind == "Nd":
            v = str(unicodedata.decimal(c))
        elif 0xFF01 <= o <= 0xFF5E:
            v = chr(o - 0xFEE0)
        else:
            v = {0x2028: "\n", 0x2029: "\n", 0x2024: "."}.get(o, c)
        self[o] = v
        return v


_SIGNS = _Signs()


def _plain(text) -> str:
    return text if text.isascii() else text.translate(_SIGNS)


class _Cuts:
    """The replacements made in the plain copy of a text, by their place in the text itself."""
    def __init__(self, text):
        self.text, self.made = text, []
        self.at = [i for i, c in enumerate(text) if _SIGNS[ord(c)]]         # the place of each sign of the copy

    def put(self, text, spans):
        """`text`, the copy as it is now, with [(start, end, mark)] replaced"""
        out, at, pos = [], [], 0
        for a, b, mark in spans:
            self.made.append((self.at[a], self.at[b - 1] + 1, mark))
            out += [text[pos:a], mark]
            at += self.at[pos:a] + [self.at[a]] * len(mark)
            pos = b
        self.at = at + self.at[pos:]
        return "".join(out) + text[pos:]

    def sub(self, rx, new, text):
        """rx.sub(new, text), where new() puts at most one mark in place of a part of the match"""
        spans = []
        for m in rx.finditer(text):
            old, got = m[0], new(m)
            if got != old:
                a = next(i for i, (x, y) in enumerate(zip(old, got)) if x != y)
                z = next(i for i, (x, y) in enumerate(zip(reversed(old), reversed(got))) if x != y)
                spans.append((m.start() + a, m.end() - z, got[a:len(got) - z]))
        return self.put(text, spans) if spans else text

    def result(self):
        out, pos = [], 0
        for a, b, mark in sorted(self.made):
            out += [self.text[pos:a], mark]
            pos = b
        return "".join(out) + self.text[pos:]


def _on_plain(text, work):
    """work(copy, cuts) on the plain copy of the text, and what it replaced there replaced in the text itself"""
    plain = _plain(text)
    if plain == text:
        return work(text, None)
    if work(plain, None) == plain:
        return text
    cuts = _Cuts(text)
    work(plain, cuts)
    return cuts.result()


def again(text, seen):
    """`text` with what mask() hid in the same record hidden everywhere else in it, a long number also where it is
    written with other spaces or dashes. `seen` is what mask() filled:
    {"hid": {value: kind}, "ok": the values it left readable, "sure": those hidden whatever else the record calls them}."""
    return _on_plain(text, lambda t, cuts: _again(t, seen, cuts)) if text else text


def _again(text, seen, cuts):
    def bare(v):
        return re.sub(r"[\W_]", "", v).lower()
    swap = cuts.sub if cuts else lambda rx, new, t: rx.sub(new, t)
    ok, sure, squeezed = {bare(v) for v in seen["ok"]}, {bare(v) for v in seen.get("sure", ())}, bare(text)
    for v, kind in seen["hid"].items():
        plain = bare(v)
        if (kind not in _AGAIN or (plain in ok and plain not in sure) or len(plain) < 4 or not re.search(r"\d", v) or plain not in squeezed
                or re.fullmatch(r"(?:19|20)\d\d(?:[01]\d[0-3]\d)?", plain)                                     # a year, a day
                or (kind in ("PIN or door code", "one-time code") and len(plain) in (10, 11) and plain.isdigit())):   # a phone number
            continue
        long = len(plain) >= 9 and plain.isdigit()
        left, right = (r"(?<!\d)", r"(?!\d)") if long else (r"(?<!\w)", r"(?!\w)")
        if len(plain) < 6:                              # not a price, a time, a date or a part of a longer number
            left, right = r"(?<![\w$€£.,:/\-])(?<!\d )", r"(?![\w%]|[ .,:/\-]\d)"
        what = left + ("(?:%s|%s)" % (re.escape(v), _GAP.join(plain)) if kind in _NUMBERS and len(plain) >= 8 else re.escape(v)) + right
        if long and kind == "government ID number":     # a scan often glues words, or a form's other digits, to one
            what = "%s|%s|%s" % (re.escape(v), plain, what)

        def hide(m, kind=kind, v=v):
            run = re.search(r"\d*\Z", m.string[max(0, m.start() - 20):m.start()])[0] + m[0] + re.match(r"\d*", m.string[m.end():m.end() + 20])[0]
            if m[0] != v and run.isdigit() and len(m[0]) < len(run) <= 11:
                return m[0]                             # the first digits of a phone number
            if re.fullmatch(r"(?:[0-2]?\d|3[01])([ .\-])(?:[0-2]?\d|3[01])\1(?:19|20)\d\d", m[0]) or (kind.startswith("bank") and _OWNER.search(m.string[max(0, m.start() - 70):m.start()])):
                return m[0]                             # a day, a member's number
            return "«hidden: %s»" % kind
        text = swap(re.compile(what, re.I), hide, text)
        if long and kind in _NUMBERS:                   # inside a long line of digits, as on a payment slip
            text = swap(re.compile(r"(?<!\d)\d{%d,}(?!\d)" % LINE), lambda m, kind=kind, plain=plain: "«hidden: %s»" % kind if plain in m[0] else m[0], text)
    return text


# Changes with the rules: text hidden by older rules can be told from text hidden by these.
READABLE = 11                       # raise it when _readable() or again() changes what they decide
VERSION = hashlib.sha256("\n".join([r.pattern for _k, r, _g in RULES]
                                   + [r.pattern for r in (_BANK, _ROW, _PAYCARD, _OTHER, _UNIT, _HOME, _CHEQUE, _SLIP, _PARCEL, _LAND, _INCOME, _NEAR, _TIGHT, _NEVER, _LOGIN, _DOOR, _TRAVEL, _PLAINCODE, _TRADE, _BOARD, _CALIFORNIA, _BUILDS, _SELLS, _INSURES, _PERSON, _DRIVER, _OWNER, _TAXES, _NO_TAXID, _MORTGAGE, _RECEIPT, _ITS, _THEIRS, _CALLED, _FAR)]
                                   + [str(READABLE)]).encode()).hexdigest()[:12]


# ---- numbers the owner named: hidden wherever they stand, with or without a label
_known = None                       # (key, {fingerprint: kind}, lengths, stamp)
_PART = re.compile(r"\d+|[A-Za-z]+")
_BETWEEN = re.compile(_GAP)
_APART = re.compile(r"[\W_]{0,5}")   # between the digits of a long one, for example in the boxes of a form
SHORTEST = 7                        # a shorter number stands in too many places by chance


def bare_number(v) -> str:
    """A number as it is compared: without spaces and signs, letters in capitals."""
    return re.sub(r"[\W_]", "", _plain(str(v))).upper()


def fingerprint(number, key: bytes) -> str:
    """How a known number is written down: its length and a keyed hash. The length says which pieces of a text to try."""
    n = bare_number(number)
    return "%d:%s" % (len(n), hmac.digest(key, n.encode(), "sha256").hex())


def use_known(key=None, numbers=None) -> None:
    """Hide these numbers from now on: {fingerprint: kind}. Nothing, or an empty list, turns it off."""
    global _known
    if not key or not numbers:
        _known = None
        return
    stamp = hashlib.sha256(repr(sorted(numbers.items())).encode()).hexdigest()[:12]
    _known = key, dict(numbers), frozenset(int(k.split(":", 1)[0]) for k in numbers), stamp


def version() -> str:
    """VERSION, and what the owner added: numbers to hide, companies to know, kinds to show. Text masked under another
    version is read again."""
    return VERSION + ("+" + _known[3] if _known else "") + ("~" + _mine[1] if _mine else "") + ("".join("^" + k for k in sorted(_shown)))


def _known_spans(text, known):
    """[(start, end, kind)] of every known number in the text, in order. One of 9 digits or more is found wherever its digits
    follow each other, also inside a longer run, and the whole run is then taken. A shorter one, or one with letters, is found only
    where it stands by itself, may be glued to a word, or has zeros before it: inside longer numbers it would turn up by chance."""
    key, numbers, sizes, _stamp = known
    parts, most, spans = list(_PART.finditer(text)), max(sizes), []

    def kind_of(s):
        return numbers.get("%d:%s" % (len(s), hmac.digest(key, s.encode(), "sha256").hex())) if len(s) in sizes else None
    for i, first in enumerate(parts):
        if first[0].isdigit() or len(first[0]) <= 4:         # letters only as they start a number: "D1234567"
            s, end, lines = "", first.start(), False
            for m in parts[i:i + most]:
                gap = text[end:m.start()]
                if s and not _BETWEEN.fullmatch(gap):
                    break
                lines = lines or (bool(s) and "\n" in gap)
                s, end = s + m[0].upper(), m.end()
                zeros = len(first[0]) - len(first[0].lstrip("0")) if first[0][0] == "0" else 0      # "000123456789"
                if len(s) - zeros > most:
                    break
                for skip in {0, zeros}:
                    if len(s) - skip >= 9 and s.isdigit():               # found below
                        continue
                    kind = kind_of(s[skip:])
                    if kind and not (lines and len(s) - skip < 9):       # short ones on two lines are two numbers
                        spans.append((first.start() + skip, end, kind))
    long, digits, owner = sorted(n for n in sizes if n >= 9), [], []

    def look():
        """the digits collected so far, tried in every window"""
        run = "".join(digits)
        for n in long:
            for k in range(len(run) - n + 1):
                kind = numbers.get("%d:%s" % (n, hmac.digest(key, run[k:k + n].encode(), "sha256").hex()))
                if kind:
                    spans.append((owner[k][0], owner[k + n - 1][1], kind))
    for m in parts if long else ():
        if m[0].isdigit() and digits and not _APART.fullmatch(text[owner[-1][1]:m.start()]) or not m[0].isdigit() and digits:
            look()
            digits, owner = [], []
        if m[0].isdigit():
            digits.append(m[0])
            owner += [m.span()] * len(m[0])
    look()
    out = []
    for a, b, kind in sorted(spans):
        if out and a < out[-1][1]:
            out[-1] = out[-1][0], max(b, out[-1][1]), out[-1][2]
        else:
            out.append((a, b, kind))
    return out


def known_kinds(text) -> set:
    """The kinds of the known numbers that show in a text, for a check of what Chronicle gives out."""
    known = _known                          # read once: another thread may take the list away
    return {kind for _a, _b, kind in _known_spans(_plain(text), known)} if known and text else set()


def _luhn(d):
    t = 0
    for i, ch in enumerate(reversed(d)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        t += n
    return t % 10 == 0


def _is_card(s):
    d = re.sub(r"\D", "", s)
    ok = ((d[0] == "4" and len(d) in (13, 16, 19)) or (d[:2] in ("34", "37") and len(d) == 15)
          or (len(d) == 16 and (51 <= int(d[:2]) <= 55 or 2221 <= int(d[:4]) <= 2720 or d[:4] == "6011" or d[:2] == "65"
                                or d[:2] == "35")) or (len(d) == 14 and d[:2] in ("36", "38", "30")))
    return ok and _luhn(d) and len(set(d)) > 1


def _is_iban(s):
    s = s.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    return int("".join(str(int(c, 36)) for c in s[4:] + s[:4])) % 97 == 1


def mask(text, hits=None, about="", seen=None):
    """The text with every secret replaced. `about` is the title of the record it is from.
    `hits` (a dict) collects counts by kind, `seen` what was hidden and what was left, for again()."""
    if not text or len(text) < 4:                # the shortest code there is a rule for: "123#"
        return text
    seen = {"hid": {}, "ok": set(), "sure": set()} if seen is None else seen
    about = _plain(about)
    return _on_plain(text, lambda t, cuts: _mask(t, hits if cuts or t is text else None, about, seen, cuts))       # counted once


def _mask(text, hits, about, seen, cuts):
    swap = cuts.sub if cuts else lambda rx, new, t: rx.sub(new, t)

    def note(kind):
        if hits is not None:
            hits[kind] = hits.get(kind, 0) + 1
        return "«hidden: %s»" % kind

    receipts = {bare_number(v) for v in _RECEIPT.findall(text)}
    known = _known
    if known:                               # first, so that no rule hides a part of one and leaves the rest
        spans = [(a, b, note(kind)) for a, b, kind in _known_spans(text, known)]
        text = (cuts or _Cuts(text)).put(text, spans) if spans else text

    for _ in range(60):                     # again until nothing changes: a label can have several codes after it
        before = text
        for kind, rx, group in RULES:
            def sub(m, kind=kind, group=group):
                v = m.group(group)
                if "«" in v or (kind.startswith("bank") and group == 0 and not _is_iban(v)):
                    return m.group(0)
                a, b = m.span(group)
                if receipts and kind.startswith("bank") and bare_number(v) in receipts:
                    return m[0]
                if m.re is _MIN and not (_luhn(re.sub(r"\D", "", v)) and _MORTGAGE.search(about + " # " + m.string)):
                    return m[0]
                if m.re in (_LICENCE, _AFTER_PASSPORT) and _not_theirs(m.re, m.string[max(0, a - 70):a]):
                    return m[0]
                if m.re is _DASHED and not _taxes(m.string, a, b, about) or m.re is _MISREAD and (sum(c.isdigit() for c in v) < 7 or _LETTER_DAY.match(v)):
                    return m.group(0)
                if text.rfind("«hidden: ", max(0, m.start() - 45), m.start()) > text.rfind("»", 0, m.start()):   # the word "code" in our own mark is no label
                    return m.group(0)
                if _wanted(kind, m, a):                 # and not in seen["ok"]: a rule for another kind may still hide it
                    return m.group(0)
                if _readable(kind, m.re, m.string, a, b, about):
                    seen["ok"].add(v)
                    return m.group(0)
                if seen["hid"].get(v) not in ("card number", "government ID number"):      # called an account further on, it stays one
                    seen["hid"][v] = kind
                if _sure(kind, m.string, a, b, about):
                    seen.setdefault("sure", set()).add(v)
                return m.group(0)[:a - m.start()] + note(kind) + m.group(0)[b - m.start():]
            text = swap(rx, sub, text)
        if text == before:
            break

    def card(m):
        v = m.group(0)
        if not _is_card(v) or _readable("card number", m.re, m.string, *m.span(), about):
            return v
        seen["hid"][v] = "card number"
        seen.setdefault("sure", set()).add(v)
        return note("card number")
    text = swap(_CARD, card, text)
    return _again(text, seen, cuts) if seen["hid"] else text


def _repeated(a, b) -> int:
    """How much of the end of piece `a` the next piece `b` says again."""
    return next((k for k in range(min(len(a), len(b), 1000), 19, -1) if a.endswith(b[:k])), 0)


def _across(a, b, same, seen):
    """[(start, end, kind)] of the numbers that the cut between two neighbouring pieces went through, in a + b[same:]."""
    rest = max(0, len(a) - same - 200)
    whole, cut = a[rest:] + b[same:same + 200], len(a) - rest
    text, at, known = _plain(whole), _Cuts(whole).at, _known
    spans = _known_spans(text, known) if known else []
    for v, kind in seen["hid"].items():
        if kind in _NUMBERS and len(bare_number(v)) >= 7:
            spans += [(m.start(), m.end(), kind) for m in re.finditer(r"(?<!\d)%s(?!\d)" % _GAP.join(bare_number(v)), text, re.I)]
    spans = [(at[x], at[y - 1] + 1, kind) for x, y, kind in spans]
    return [(rest + x, rest + y, kind) for x, y, kind in spans if x < cut and y > cut - same]


def _without(text, spans):
    """`text` with a mark in place of every (start, end, mark), of which some may touch"""
    out, pos, last = [], 0, None
    for x, y, mark in sorted(spans):
        x, y = max(x, 0), min(y, len(text))
        if x >= y or y <= pos:
            continue
        out += [text[pos:x], mark] if last is None or x > pos else []
        pos, last = y, mark
    return "".join(out) + text[pos:]


def mask_parts(parts, about=""):
    """The pieces of one long text, each masked by itself, for a store that hands a file over in pieces. What the whole
    text labels in one piece is hidden in all of them, also where the cut fell between a label and its number or went
    through the number. Pieces next to each other may repeat some text."""
    parts = [p or "" for p in parts]
    same = [_repeated(a, b) for a, b in zip(parts, parts[1:])]
    seen, about = {"hid": {}, "ok": set(), "sure": set()}, _plain(about)
    mask("\n".join(parts), about=about, seen=seen)
    whole = "".join(p[k:] for p, k in zip(parts, [0, *same]))
    cuts, starts = _Cuts(whole), []
    _mask(_plain(whole), None, about, seen, cuts)
    for p, k in zip(parts, [0, *same]):
        starts.append((starts[-1][1] if starts else 0) - k)
        starts[-1] = starts[-1], starts[-1] + len(p)
    # a secret that stands in several pieces is taken out of each of them; one inside a piece is found there again
    cut = [[] for _ in parts]
    for x, y, mark in cuts.made:
        at = [i for i, (a, b) in enumerate(starts) if x < b and y > a]
        if not any(a <= x and y <= b for a, b in (starts[i] for i in at)):
            for i in at:
                cut[i].append((x - starts[i][0], y - starts[i][0], mark))
    for i, k in enumerate(same):
        a, b = parts[i], parts[i + 1]
        # a few signs that are the same may be repeated text or chance: a number is looked for both ways
        for n in {k, *(n for n in range(1, min(len(a), len(b), 19) + 1) if a.endswith(b[:n]))}:
            for x, y, kind in _across(a, b, n, seen):
                mark = "«hidden: %s»" % kind
                cut[i].append((x, y, mark))
                cut[i + 1].append((x - len(a) + n, y - len(a) + n, mark))
    return [again(mask(_without(p, spans), about=about), seen) for p, spans in zip(parts, cut)]


def _record(o):
    return any(k in o for k in ("id", "title", "text"))


def _sweep(o, seen):
    """again() for every string that belongs to one record"""
    if isinstance(o, str):
        return again(o, seen)
    if isinstance(o, dict):
        return {k: v if (k in IDS and not isinstance(v, (dict, list, tuple))) or (isinstance(v, dict) and _record(v)) else _sweep(v, seen) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [v if isinstance(v, dict) and _record(v) else _sweep(v, seen) for v in o]
    return o


def mask_all(o, hits=None, about="", seen=None):
    """Mask every string inside a result. What one field of a record hides is hidden in its other fields too."""
    if isinstance(o, str):
        return mask(o, hits, about, seen)
    if isinstance(o, dict):
        about, top = str(o.get("title") or about), seen is None or _record(o)
        seen = {"hid": {}, "ok": set(), "sure": set()} if top else seen
        out = {k: v if k in IDS and not isinstance(v, (dict, list, tuple)) else mask_all(v, hits, about, seen) for k, v in o.items()}
        return _sweep(out, seen) if top and seen["hid"] else out
    if isinstance(o, (list, tuple)):
        return [mask_all(v, hits, about, seen) for v in o]
    return o
