"""Masking for logs, spans and audit payloads. Nothing sensitive leaves in clear."""
from __future__ import annotations

import logging
import re
from typing import Any

_IBAN = re.compile(r"\b([A-Z]{2}\d{2})[A-Z0-9 ]{8,30}([A-Z0-9]{4})\b")
_PHONE = re.compile(r"(\+?\d[\d\s().-]{7,}\d)")
_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+)\b")

SENSITIVE_KEYS = {"iban", "account_number", "account", "phone", "sender_phone", "raw_text", "password", "token", "secret"}
# Structured, non-personal values that the phone pattern would otherwise mangle
# (ISO dates, money amounts, quantities, tax rates, company tax ids).
STRUCTURED_KEYS = {"invoice_date", "due_date", "period_start", "period_end", "received_at", "quantity", "unit_price",
                   "amount", "subtotal", "discount", "shipping", "fees", "tax", "total", "rate", "base", "tax_id"}


def mask_iban(v: str) -> str:
    n = re.sub(r"[^A-Za-z0-9]", "", v).upper()
    return f"{n[:2]}**…{n[-4:]}" if len(n) > 6 else "****"


def mask_phone(v: str) -> str:
    d = re.sub(r"\D", "", v)
    return f"+{'*' * max(len(d) - 4, 0)}{d[-4:]}" if d else "****"


def mask_text(s: str) -> str:
    s = _IBAN.sub(lambda m: f"{m.group(1)}**…{m.group(2)}", s)
    s = _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", s)
    s = _PHONE.sub(lambda m: mask_phone(m.group(1)), s)
    return s


def mask_obj(obj: Any, _key: str = "") -> Any:
    """Recursively mask dict/list/str. Keys in SENSITIVE_KEYS are always masked/dropped."""
    if isinstance(obj, dict):
        return {k: mask_obj(v, k) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [mask_obj(v, _key) for v in obj]
    if isinstance(obj, str):
        k = _key.lower()
        if k == "raw_text":
            return "[quarantined]"
        if k in {"iban", "account_number", "account"}:
            return mask_iban(obj)
        if k in {"phone", "sender_phone", "callback_number", "dialed"}:
            return mask_phone(obj)
        if k in {"password", "token", "secret"}:
            return "[redacted]"
        if k in STRUCTURED_KEYS:
            return obj
        return mask_text(obj)
    return obj


class MaskingFilter(logging.Filter):
    """Logging filter that masks the formatted message."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        record.msg, record.args = mask_text(msg), ()
        return True
