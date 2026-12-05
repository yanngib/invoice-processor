"""Invoice detail fields (supplier/customer, line items, totals) as produced by the extraction workbench."""
import copy
import json
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from invoiceguard.quarantine.normalize import normalize
from invoiceguard.schemas import InvoiceBody, InvoiceIn

DETAILS = {
    "invoice_number": "INV3145",
    "invoice_date": "2025-11-24",
    "due_date": "2025-12-20",
    "supplier": {
        "name": "Soteria Group Ltd",
        "address": "PO Box 210, Dargaville 0340, Northland, NEW ZEALAND",
        "tax_id": "110-294-174",
    },
    "customer": {"name": "The Door Shed Limited", "address": "6a Morrin Road, Panmure, Auckland 1072, 1072"},
    "currency": "NZD",
    "line_items": [
        {"description": "FSM600ML - Infernoguard 600ml Mastic Foils -", "quantity": "12.00", "unit_price": "15.30", "amount": "183.60"},
        {"description": "FREIGHTO - Freight Out -", "quantity": "1.00", "unit_price": "55.00", "amount": "55.00"},
    ],
    "subtotal": "238.60",
    "discount": None,
    "shipping": None,
    "fees": None,
    "tax": "35.79",
    "tax_breakdown": [{"rate": "15", "base": None, "amount": "35.79"}],
    "total": "274.39",
    # workbench-only keys are ignored
    "source_pages": [1],
    "evidence": [],
    "validation": {"status": "valid", "issues": [], "recovery_attempts": 0},
}


def submission(body: dict) -> dict:
    return {"submission_id": "wb1", "vendor_id": "V001", "vendor_name": "Soteria Group Ltd", "channel": "email",
            "received_at": "2025-11-25T09:00:00+00:00", "sender": {"address": "accounts@soteria.co.nz"},
            "invoice": body}


def test_workbench_fields_map_onto_core_fields():
    b = InvoiceBody.model_validate(DETAILS)
    assert (b.number, b.date, b.amount, b.currency) == ("INV3145", date(2025, 11, 24), 274.39, "NZD")
    assert b.due_date == date(2025, 12, 20)
    assert b.supplier.name == "Soteria Group Ltd" and b.supplier.tax_id == "110-294-174"
    assert b.customer.name == "The Door Shed Limited"
    assert [li.amount for li in b.line_items] == [Decimal("183.60"), Decimal("55.00")]
    assert b.tax_breakdown[0].rate == Decimal("15") and b.tax_breakdown[0].base is None
    assert (b.subtotal, b.tax, b.total, b.discount) == (Decimal("238.60"), Decimal("35.79"), Decimal("274.39"), None)


def test_decimal_strings_keep_precision_in_json():
    dumped = InvoiceBody.model_validate(DETAILS).model_dump(mode="json")
    assert dumped["line_items"][0]["quantity"] == "12.00"
    assert dumped["subtotal"] == "238.60" and dumped["total"] == "274.39"


def test_existing_payload_shape_still_valid():
    b = InvoiceBody.model_validate({"number": "ACM-0006", "date": "2026-12-03", "currency": "GBP", "amount": 8200})
    assert b.line_items == [] and b.supplier is None and b.total is None


def test_both_names_must_agree():
    body = {**DETAILS, "number": "INV3145", "date": "2025-11-24", "amount": "274.39"}
    InvoiceBody.model_validate(body)  # same values: fine
    for key, value in [("number", "INV9999"), ("date", "2025-11-25"), ("amount", 999)]:
        with pytest.raises(ValidationError, match="disagree"):
            InvoiceBody.model_validate({**body, key: value})


def test_field_bounds():
    long = copy.deepcopy(DETAILS)
    long["supplier"]["address"] = "x" * 501
    with pytest.raises(ValidationError):
        InvoiceBody.model_validate(long)
    with pytest.raises(ValidationError):
        InvoiceBody.model_validate({**DETAILS, "line_items": [{"amount": "1"}] * 501})


def test_normalize_carries_details():
    n = normalize(InvoiceIn.model_validate(submission(DETAILS)), "pepper")
    assert n.number == "INV3145" and n.amount == 274.39
    assert n.supplier.name == "Soteria Group Ltd" and n.due_date == date(2025, 12, 20)
    assert len(n.line_items) == 2 and n.tax == Decimal("35.79")


def test_submit_stores_details(svc):
    res = svc.submit(InvoiceIn.model_validate(submission(DETAILS)))
    row = svc.db.one("SELECT normalized_json, number, amount FROM invoices WHERE invoice_id=?", (res["invoice_id"],))
    stored = json.loads(row["normalized_json"])
    assert (row["number"], row["amount"]) == ("INV3145", 274.39)
    assert stored["supplier"]["tax_id"] == "110-294-174"
    assert stored["line_items"][1]["description"] == "FREIGHTO - Freight Out -"
    assert stored["total"] == "274.39"
    assert res["status"] in ("AUTO_APPROVE", "HOLD", "BLOCK")


# ------------------------------------------------------------------ checks on the detail fields
from invoiceguard.agents.billing import totals_problems  # noqa: E402
from invoiceguard.agents.identity import normalize_tax_id  # noqa: E402


def norm_with(**over):
    body = {**DETAILS, **over}
    return normalize(InvoiceIn.model_validate(submission(body)), "pepper")


def test_consistent_totals_have_no_problems():
    assert totals_problems(norm_with()) == []


def test_total_edited():
    probs = totals_problems(norm_with(total="284.39", amount=None))
    assert [p["check"] for p in probs] == ["total"] and probs[0]["computed"] == "274.39"


def test_line_and_subtotal_and_breakdown_mismatches():
    lines = copy.deepcopy(DETAILS["line_items"])
    lines[0]["amount"] = "193.60"
    probs = totals_problems(norm_with(line_items=lines, tax_breakdown=[{"rate": "15", "base": None, "amount": "30.00"}]))
    assert {p["check"] for p in probs} == {"line_1", "subtotal", "tax_breakdown"}


def test_discount_shipping_fees_are_applied():
    n = norm_with(discount="10.00", shipping="5.00", fees="5.00", total="274.39", amount=None)
    assert totals_problems(n) == []  # 238.60 - 10 + 5 + 5 + 35.79 = 274.39


def test_missing_inputs_skip_checks():
    n = norm_with(line_items=[{"description": "x", "amount": None}], subtotal=None, tax=None, tax_breakdown=[])
    assert totals_problems(n) == []


def test_tax_id_comparison_ignores_formatting():
    assert normalize_tax_id("110-294-174") == normalize_tax_id("110 294 174") == "110294174"
    assert normalize_tax_id("gb 123.456.789") == "GB123456789"


def test_new_flags_are_configured_in_policy():
    from pathlib import Path

    from invoiceguard.policy.engine import load_policy
    pol = load_policy(str(Path(__file__).resolve().parents[2] / "config" / "policy.yaml"))
    assert pol.cfg("billing")["customer_names"]
    for code in ("ID_SUPPLIER_NAME_MISMATCH", "ID_SUPPLIER_NAME_PARTIAL", "ID_SUPPLIER_TAX_ID_MISMATCH",
                 "BILL_TOTALS_INCONSISTENT", "BILL_CUSTOMER_MISMATCH"):
        assert code in pol.raw["flags"], code


def test_masking_keeps_structured_values_but_still_masks_free_text():
    from invoiceguard.security.masking import mask_obj
    m = mask_obj({"invoice_date": "2026-12-03", "total": "150000.00", "supplier": {"tax_id": "110-294-174",
                  "address": "call +44 7700 900101"}, "line_items": [{"amount": "123456.78"}], "phone": "+447700900101"})
    assert m["invoice_date"] == "2026-12-03" and m["total"] == "150000.00"
    assert m["supplier"]["tax_id"] == "110-294-174" and m["line_items"][0]["amount"] == "123456.78"
    assert "+44 7700 900101" not in m["supplier"]["address"]
    assert m["phone"] != "+447700900101"
