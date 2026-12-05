"""InvoiceIn -> NormalizedInvoice. raw_text is consumed here and dropped."""
from __future__ import annotations

import json

from ..schemas import InvoiceIn, NormalizedInvoice
from ..security.hashing import account_hmac, last4, sha256_hex
from . import identifiers as ids
from .text_signals import extract_text_signals


def payload_hash(inv: InvoiceIn) -> str:
    """Stable hash of the full submission (used to detect idempotency-key reuse with new content)."""
    return sha256_hex(json.dumps(inv.model_dump(mode="json"), sort_keys=True, separators=(",", ":")))


def normalize(inv: InvoiceIn, pepper: str) -> NormalizedInvoice:
    email, domain = ids.parse_email(inv.sender.address)
    reply_email, reply_domain = ids.parse_email(inv.sender.reply_to)

    raw_acct = inv.bank.iban or inv.bank.account_number
    norm = ids.normalize_account(raw_acct)
    kind = valid = country = None
    if norm:
        if ids.looks_like_iban(norm):
            kind, valid, country = "iban", ids.iban_valid(norm), norm[:2]
        else:
            kind = "account"

    return NormalizedInvoice(
        submission_id=inv.submission_id,
        idempotency_key=inv.idempotency_key or inv.submission_id,
        claimed_vendor_id=inv.vendor_id,
        vendor_name=inv.vendor_name,
        channel=inv.channel,
        received_at=inv.received_at,
        sender_email=email,
        sender_domain=domain,
        sender_display_name=inv.sender.display_name,
        reply_to_email=reply_email,
        reply_to_domain=reply_domain,
        sender_phone=ids.normalize_phone(inv.sender.phone),
        email_auth=inv.email_auth,
        number=inv.invoice.number.strip(),
        invoice_date=inv.invoice.date,
        period_start=inv.invoice.period_start,
        period_end=inv.invoice.period_end,
        currency=inv.invoice.currency.upper(),
        amount=round(inv.invoice.amount, 2),
        po_number=(inv.invoice.po_number or "").strip() or None,
        due_date=inv.invoice.due_date,
        supplier=inv.invoice.supplier,
        customer=inv.invoice.customer,
        line_items=inv.invoice.line_items,
        subtotal=inv.invoice.subtotal,
        discount=inv.invoice.discount,
        shipping=inv.invoice.shipping,
        fees=inv.invoice.fees,
        tax=inv.invoice.tax,
        tax_breakdown=inv.invoice.tax_breakdown,
        total=inv.invoice.total,
        account_hmac=account_hmac(pepper, norm) if norm else None,
        account_last4=last4(norm) if norm else None,
        account_kind=kind,
        iban_valid=valid,
        account_country=country,
        bic=(inv.bank.bic or "").upper() or None,
        bic_country=ids.bic_country(inv.bank.bic),
        account_holder=inv.bank.account_holder,
        extraction_confidence=inv.extraction_confidence,
        text_signals=extract_text_signals(inv.raw_text),
    )
