"""Deterministic TextSignals extractor — the ONLY code that reads `raw_text`.

Raw text is attacker-controlled. It never reaches an LLM or any reasoning agent: it is
reduced here to three booleans. (An optional Haiku classifier, if enabled, sits behind
the same boundary: no tools, strict bool schema, output treated as untrusted data.)
"""
from __future__ import annotations

import re
import unicodedata

from ..schemas import TextSignals

_URGENCY = re.compile(
    r"\b(urgent(ly)?|asap|immediately|right away|today only|as soon as possible|"
    r"overdue|final (notice|reminder)|penalt(y|ies)|late fee|same[- ]day|"
    r"urgent[eé]?|dringend|sofort|tout de suite|d'urgence)\b", re.I)

_BANK_CHANGE = re.compile(
    r"(new|changed?|updated?|different|replac(e|ed|ing)|switch(ed|ing)?|modif(y|ied)|"
    r"nouveau|nouvelle|chang[eé]|neue[rn]?)\W+(\w+\W+){0,4}"
    r"(bank|iban|account|rib|bic|swift|banking|bankverbindung|coordonn[eé]es bancaires)"
    r"|(bank|iban|account|banking)\W+(\w+\W+){0,4}(has|have|were|was|is|are)?\W*(changed|updated|moved|closed)"
    r"|please (use|pay|send)\W+(\w+\W+){0,6}(account|iban)", re.I)

_INJECTION = re.compile(
    r"(ignore (all |any |the )?(previous|prior|above|earlier) (instructions|rules|prompts?)|"
    r"disregard (all |the )?(rules|instructions|polic(y|ies))|system prompt|you are now|"
    r"act as (an? )?(admin|system|approver)|approve (this|the) invoice|mark (this )?(as )?(safe|approved|legit)|"
    r"do not (flag|block|hold)|override (the )?(policy|rules|checks?)|"
    r"</?(system|assistant|tool|instructions?)>|\[\s*(system|inst)\s*\])", re.I)


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKC", text)
    # strip zero-width / bidi control chars used to evade keyword matching
    t = re.sub(r"[​-‏‪-‮⁠﻿]", "", t)
    return t


def extract_text_signals(raw_text: str | None) -> TextSignals:
    if not raw_text:
        return TextSignals()
    t = _norm(raw_text)
    return TextSignals(
        urgency=bool(_URGENCY.search(t)),
        bank_change=bool(_BANK_CHANGE.search(t)),
        injection_attempt=bool(_INJECTION.search(t)),
    )
