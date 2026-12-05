"""Turn extraction-workbench output into an InvoiceGuard submission.

The workbench reads the document (supplier, customer, lines, totals) but knows nothing about how
the invoice arrived. The envelope (vendor, channel, sender, email auth, bank, period, PO) comes from
the person using the simulator, or in production from the mail/WhatsApp gateway."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

# Workbench keys we pass on. Its other keys (source_pages, evidence, validation) are not sent.
INVOICE_KEYS = ("invoice_number", "invoice_date", "due_date", "supplier", "customer", "currency", "line_items",
                "subtotal", "discount", "shipping", "fees", "tax", "tax_breakdown", "total")


def workbench_invoices(doc: Any) -> list[dict[str, Any]]:
    """Accept a workbench result file, an "Export all" array of results, or a single invoice object.
    Returns [{"label", "source_file", "status", "invoice"}] for each invoice found."""
    results = doc if isinstance(doc, list) else [doc]
    out = []
    for res in results:
        if not isinstance(res, dict):
            continue
        if "invoices" not in res and ("invoice_number" in res or "total" in res):
            res = {"source_file": None, "invoices": [res]}
        for i, inv in enumerate(res.get("invoices") or []):
            if not isinstance(inv, dict):
                continue
            status = (inv.get("validation") or {}).get("status")
            label = " · ".join(str(x) for x in (res.get("source_file") or "invoice", f"#{i + 1}", inv.get("invoice_number"),
                                                  f"{inv.get('total')} {inv.get('currency') or ''}".strip(), status) if x)
            out.append({"label": label, "source_file": res.get("source_file"), "status": status, "invoice": inv})
    return out


def previous_month(d: date) -> tuple[date, date]:
    first = d.replace(day=1)
    last_prev = first - timedelta(days=1)
    return last_prev.replace(day=1), last_prev


def build_submission(inv: dict[str, Any], *, submission_id: str, vendor_id: str | None, vendor_name: str | None,
                     channel: str, received_at: datetime, sender_address: str | None = None,
                     sender_phone: str | None = None, reply_to: str | None = None,
                     email_auth: dict[str, str | None] | None = None, iban: str | None = None,
                     account_number: str | None = None, account_holder: str | None = None,
                     period: tuple[date, date] | None = None, po_number: str | None = None,
                     extraction_confidence: float | None = None) -> dict[str, Any]:
    body = {k: inv.get(k) for k in INVOICE_KEYS if k in inv}
    if period:
        body["period_start"], body["period_end"] = period[0].isoformat(), period[1].isoformat()
    if po_number:
        body["po_number"] = po_number
    sender: dict[str, Any] = {"display_name": vendor_name}
    if channel == "email":
        sender.update(address=sender_address or None, reply_to=reply_to or None)
    else:
        sender["phone"] = sender_phone or None
    doc: dict[str, Any] = {
        "submission_id": submission_id, "vendor_id": vendor_id or None, "vendor_name": vendor_name or None,
        "channel": channel, "received_at": received_at.isoformat(), "sender": sender, "invoice": body,
        "bank": {"iban": iban or None, "account_number": account_number or None, "account_holder": account_holder or None},
        "extraction_confidence": extraction_confidence,
    }
    if channel == "email":
        doc["email_auth"] = email_auth or {}
    return doc
