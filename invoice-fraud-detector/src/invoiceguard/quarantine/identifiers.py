"""Canonicalisation + validation of untrusted identifiers (IBAN, phone, domain, BIC)."""
from __future__ import annotations

import re
import unicodedata

# --- IBAN -------------------------------------------------------------------------
_IBAN_LEN = {
    "AD": 24, "AE": 23, "AL": 28, "AT": 20, "AZ": 28, "BA": 20, "BE": 16, "BG": 22, "BH": 22, "BR": 29,
    "CH": 21, "CR": 22, "CY": 28, "CZ": 24, "DE": 22, "DK": 18, "DO": 28, "EE": 20, "ES": 24, "FI": 18,
    "FO": 18, "FR": 27, "GB": 22, "GE": 22, "GI": 23, "GL": 18, "GR": 27, "GT": 28, "HR": 21, "HU": 28,
    "IE": 22, "IL": 23, "IS": 26, "IT": 27, "JO": 30, "KW": 30, "KZ": 20, "LB": 28, "LI": 21, "LT": 20,
    "LU": 20, "LV": 21, "MC": 27, "MD": 24, "ME": 22, "MK": 19, "MR": 27, "MT": 31, "MU": 30, "NL": 18,
    "NO": 15, "PK": 24, "PL": 28, "PS": 29, "PT": 25, "QA": 29, "RO": 24, "RS": 22, "SA": 24, "SE": 24,
    "SI": 19, "SK": 24, "SM": 27, "TN": 24, "TR": 26, "UA": 29, "VA": 22, "VG": 24, "XK": 20,
}


def normalize_account(value: str | None) -> str | None:
    """Uppercase, strip everything that is not alphanumeric (also unicode spaces/dashes)."""
    if not value:
        return None
    v = unicodedata.normalize("NFKC", value).upper()
    v = re.sub(r"[^A-Z0-9]", "", v)
    return v or None


def iban_valid(iban: str) -> bool:
    """ISO 13616 mod-97 + per-country length."""
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", iban):
        return False
    expected = _IBAN_LEN.get(iban[:2])
    if expected is not None and len(iban) != expected:
        return False
    rearranged = iban[4:] + iban[:4]
    digits = "".join(str(int(c, 36)) for c in rearranged)
    return int(digits) % 97 == 1


def looks_like_iban(v: str) -> bool:
    return bool(re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", v))


def bic_country(bic: str | None) -> str | None:
    if not bic:
        return None
    b = re.sub(r"[^A-Z0-9]", "", bic.upper())
    if len(b) not in (8, 11):
        return None
    return b[4:6]


# --- phone ------------------------------------------------------------------------
def normalize_phone(value: str | None, default_cc: str | None = None) -> str | None:
    """Best-effort E.164: keep a leading + , convert 00 -> +, strip separators."""
    if not value:
        return None
    v = unicodedata.normalize("NFKC", value).strip()
    plus = v.startswith("+")
    digits = re.sub(r"\D", "", v)
    if not digits:
        return None
    if not plus and digits.startswith("00"):
        digits, plus = digits[2:], True
    if not plus and default_cc:
        digits = default_cc.lstrip("+") + digits.lstrip("0")
        plus = True
    if not plus:
        return None
    if not (8 <= len(digits) <= 15):
        return None
    return "+" + digits


# --- email / domain ---------------------------------------------------------------
_EMAIL_RE = re.compile(r"^[^@\s<>]+@([^@\s<>]+)$")


def parse_email(value: str | None) -> tuple[str | None, str | None]:
    """Return (email, domain) lowercased; tolerate 'Name <a@b.c>' form."""
    if not value:
        return None, None
    m = re.search(r"<([^>]+)>", value)
    v = (m.group(1) if m else value).strip().lower()
    mm = _EMAIL_RE.match(v)
    if not mm:
        return None, None
    return v, to_unicode_domain(mm.group(1).strip("."))


def to_unicode_domain(domain: str) -> str:
    """Decode punycode labels so lookalike comparison happens on what the human sees."""
    parts = []
    for label in domain.lower().split("."):
        if label.startswith("xn--"):
            try:
                label = label.encode("ascii").decode("idna")
            except Exception:
                pass
        parts.append(label)
    return ".".join(parts)


# Common cross-script / digit confusables -> ASCII skeleton
_CONFUSABLES = {
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i", "ј": "j", "ѕ": "s",
    "ԁ": "d", "ɡ": "g", "ο": "o", "ν": "v", "ι": "i", "α": "a", "ρ": "p", "τ": "t", "ı": "i",
    "0": "o", "1": "l", "3": "e", "5": "s", "8": "b",
}


def skeleton(label: str) -> str:
    s = unicodedata.normalize("NFKC", label.lower())
    s = "".join(_CONFUSABLES.get(ch, ch) for ch in s)
    s = s.replace("rn", "m").replace("vv", "w").replace("-", "")
    return s


def edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a or not b:
        return max(len(a), len(b))
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def registrable(domain: str) -> tuple[str, str]:
    """(name, tld) with a tiny heuristic for 2-level public suffixes (co.uk etc.)."""
    labels = domain.split(".")
    if len(labels) >= 3 and labels[-2] in {"co", "com", "org", "net", "gov", "ac"} and len(labels[-1]) == 2:
        return labels[-3], ".".join(labels[-2:])
    if len(labels) >= 2:
        return labels[-2], labels[-1]
    return domain, ""


def domain_relation(candidate: str, known: list[str], max_dist: int = 2) -> tuple[str, str | None]:
    """Classify candidate vs onboarded domains.

    Returns ("exact"|"subdomain"|"lookalike"|"different", matched_known_domain)
    """
    cand = to_unicode_domain(candidate)
    for k in known:
        k = to_unicode_domain(k)
        if cand == k:
            return "exact", k
    for k in known:
        k = to_unicode_domain(k)
        if cand.endswith("." + k):
            return "subdomain", k
    cname, ctld = registrable(cand)
    for k in known:
        k = to_unicode_domain(k)
        kname, ktld = registrable(k)
        same_skel = skeleton(cname) == skeleton(kname)
        dist = edit_distance(cname, kname)
        # same name, other TLD (acme.com vs acme.co) or typo / homoglyph of the name
        if (cname == kname and ctld != ktld) or same_skel or (0 < dist <= max_dist and len(kname) >= 5):
            return "lookalike", k
        # name embedding e.g. acme-consulting.com vs acmeconsulting.com / acme.com.evil.io
        if kname in cname and cname != kname:
            return "lookalike", k
        if k in cand and cand != k:
            return "lookalike", k
    return "different", None


def name_similarity(a: str | None, b: str | None) -> float:
    """Token-set similarity for account-holder names, in [0, 1]."""
    import difflib

    def norm(s: str) -> str:
        s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
        s = re.sub(r"\b(ltd|llc|inc|gmbh|sarl|sas|sa|bv|ag|limited|corp|co|the)\b", " ", s)
        return " ".join(re.sub(r"[^a-z0-9 ]", " ", s).split())

    if not a or not b:
        return 0.0
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    ta, tb = " ".join(sorted(na.split())), " ".join(sorted(nb.split()))
    return max(difflib.SequenceMatcher(None, na, nb).ratio(), difflib.SequenceMatcher(None, ta, tb).ratio())


def sanitize_evidence_str(v: object, limit: int = 64) -> str:
    """Evidence values can originate from the attacker. Keep only a tame character set."""
    s = unicodedata.normalize("NFKC", str(v))
    s = re.sub(r"[^A-Za-z0-9 .@_+:/*\-]", "?", s)
    return s[:limit]


_URL = re.compile(r"(https?://|www\.)\S+", re.I)
_MAIL = re.compile(r"\b[\w.+-]+@[\w-]+(\.[\w-]+)+\b")
_LONGNUM = re.compile(r"(?<![A-Za-z0-9])\+?\d[\d\s().-]{6,}\d")
_IBANLIKE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b")


def sanitize_text(v: object, limit: int = 240) -> str:
    """For LLM-produced prose shown to reviewers: keep punctuation, but strip control chars and
    neutralise anything a reviewer could be tricked into acting on (links, emails, phone/IBAN-like strings)."""
    s = unicodedata.normalize("NFKC", str(v))
    s = "".join(ch for ch in s if ch.isprintable() or ch == " ")
    s = _URL.sub("[link removed]", s)
    s = _MAIL.sub("[email removed]", s)
    s = _IBANLIKE.sub("[account removed]", s)
    s = _LONGNUM.sub("[number removed]", s)
    return " ".join(s.split())[:limit]
