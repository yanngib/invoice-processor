"""Simulator import: extraction-workbench result -> InvoiceIn -> pipeline."""
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from invoiceguard.schemas import InvoiceIn

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "console"))
from workbench import build_submission, previous_month, workbench_invoices  # noqa: E402

from test_invoice_details import DETAILS  # noqa: E402

RESULT = {"schema_version": "1.0", "source_file": "INV3145.pdf", "page_count": 1, "status": "valid",
          "invoice_count": 1, "invoices": [DETAILS], "issues": []}


def envelope(**over):
    kw = dict(submission_id="wb-1", vendor_id="V001", vendor_name="Acme Data Consulting Ltd", channel="email",
              received_at=datetime(2026, 12, 3, 9, tzinfo=timezone.utc), sender_address="billing@acmedata.co.uk",
              email_auth={"spf": "pass", "dkim": "pass", "dmarc": "pass"}, iban="GB82WEST12345698765432",
              account_holder="Acme Data Consulting Ltd", period=(date(2026, 11, 1), date(2026, 11, 30)),
              extraction_confidence=0.95)
    kw.update(over)
    return kw


def test_accepts_result_export_array_and_single_invoice():
    assert [f["label"] for f in workbench_invoices(RESULT)] == ["INV3145.pdf · #1 · INV3145 · 274.39 NZD · valid"]
    export = [RESULT, {"source_file": "b.pdf", "status": "unfinished", "invoices": None}]
    assert len(workbench_invoices(export)) == 1
    assert workbench_invoices(DETAILS)[0]["invoice"]["invoice_number"] == "INV3145"
    assert workbench_invoices({"nope": 1}) == []


def test_built_submission_validates_and_drops_workbench_only_keys():
    doc = build_submission(DETAILS, **envelope())
    assert "evidence" not in doc["invoice"] and "validation" not in doc["invoice"]
    inv = InvoiceIn.model_validate(doc)
    assert (inv.invoice.number, inv.invoice.amount, str(inv.invoice.total)) == ("INV3145", 274.39, "274.39")
    assert inv.invoice.period_end == date(2026, 11, 30) and inv.email_auth.dmarc == "pass"


def test_whatsapp_envelope_has_phone_and_no_email_auth():
    doc = build_submission(DETAILS, **envelope(channel="whatsapp", sender_phone="+447700900101", sender_address=None,
                                               email_auth=None))
    assert doc["sender"]["phone"] == "+447700900101" and "email_auth" not in doc
    InvoiceIn.model_validate(doc)


def test_previous_month():
    assert previous_month(date(2026, 12, 3)) == (date(2026, 11, 1), date(2026, 11, 30))
    assert previous_month(date(2026, 1, 15)) == (date(2025, 12, 1), date(2025, 12, 31))


def test_workbench_invoice_through_pipeline(svc):
    # The pasted NZ invoice claimed as V001: wrong supplier, other customer, wrong currency -> never auto-approved.
    res = svc.submit(InvoiceIn.model_validate(build_submission(DETAILS, **envelope())))
    assert res["status"] in ("HOLD", "BLOCK")
    assert {"ID_SUPPLIER_NAME_MISMATCH", "BILL_CUSTOMER_MISMATCH", "BILL_CURRENCY_MISMATCH"} <= set(res["finding_codes"])
