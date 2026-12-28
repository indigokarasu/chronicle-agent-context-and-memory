"""
Chronicle — hide secrets in text read out of other stores.

`credentials.py` redacts credentials before Chronicle writes them. This module is for the
other direction: text that a connector or the memory server is about to hand to an agent
and that Chronicle did not write, such as a message, a file or a contact note. It covers
more kinds, because those stores hold more kinds: private keys, API keys and tokens,
passwords, PINs and door codes, one-time codes, gift card codes, the secret part of
sign-in and reset links, card numbers, bank account and routing numbers, and US
government ID numbers. A hidden value reads `«hidden: <kind>»`.

It is a filter over text, not a guarantee: a secret nobody labelled as one can pass.

Stdlib only, no package-relative imports.
"""

from __future__ import annotations

import hashlib
import re

_KEYWORD = r"(?i:pass(?:word|code|phrase)|passwd|pwd)"
# words a code follows, and words before "code" that mean something that is not secret
_DIGIT = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
# "the code review is at 12 30" is about work, not about a secret
_WORK = r"(?! (?:review|freeze|base|change|merge|push|walk|sprint|jam|camp|class|club)\b)"
_CODE = r"(?:pass|\b)(?:code|pin)s?\b|\bpassword\b|\bcombination\b|\botp\b|\bcodes?\b"
_NOT = r"(?<!zip )(?<!zip)(?<!postal )(?<!area )(?<!country )(?<!promo )(?<!discount )(?<!error )(?<!status )(?<!dress )(?<!qr )(?<!bar )(?<!source )"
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
    ("PIN or door code", re.compile(
        r"(?i)\b(?:pin(?: code| number)?|cvv2?|cvc2?|security code|(?:door|gate|garage|entry|building|alarm|safe|lock ?box|lock|callbox|call box)"
        r" ?(?:code|combination|pin))[\"'`*]*\s*(?:is|=|:|#|-)?\s*[\"'`*#]*(\d{3,8})(?!\d|[./]\d)"), 1),
    # codes people pass on in a chat: "dial 1234#", or a number within a line or two of "the gate code"
    ("PIN or door code", re.compile(r"(?<![\w#&;/=.\-])([*#]?\d{3,8})\s?[#*](?![\w*])"), 1),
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
]
# Identifiers a caller has to hand back unchanged. A link is not here: one that carries a
# secret is dropped where the record is built (engine/connectors.py).
IDS = {"id", "ref", "record_id", "belief_id", "proposal_id", "entity_id", "next"}
_CARD = re.compile(r"(?<![\d.\-/=_A-Za-z])(?:\d[ \-]?){12,18}\d(?![\d\-/_A-Za-z])")


# Changes with the rules: text hidden by older rules can be told from text hidden by these.
VERSION = hashlib.sha256("\n".join(r.pattern for _k, r, _g in RULES).encode()).hexdigest()[:12]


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


def mask(text, hits=None):
    """The text with every secret replaced. `hits` (a dict) collects counts by kind."""
    if not text or len(text) < 4:                # the shortest code there is a rule for: "123#"
        return text

    def note(kind):
        if hits is not None:
            hits[kind] = hits.get(kind, 0) + 1
        return "«hidden: %s»" % kind

    for _ in range(60):                     # again until nothing changes: a label can have several codes after it
        before = text
        for kind, rx, group in RULES:
            def sub(m, kind=kind, group=group):
                v = m.group(group)
                if "«" in v or (kind.startswith("bank") and group == 0 and not _is_iban(v)):
                    return m.group(0)
                a, b = m.span(group)
                return m.group(0)[:a - m.start()] + note(kind) + m.group(0)[b - m.start():]
            text = rx.sub(sub, text)
        if text == before:
            break
    return _CARD.sub(lambda m: note("card number") if _is_card(m.group(0)) else m.group(0), text)


def mask_all(o, hits=None):
    """Mask every string inside a result."""
    if isinstance(o, str):
        return mask(o, hits)
    if isinstance(o, dict):
        return {k: v if k in IDS and not isinstance(v, (dict, list, tuple)) else mask_all(v, hits) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [mask_all(v, hits) for v in o]
    return o
