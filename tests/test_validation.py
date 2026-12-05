from backend.schemas import Customer, Invoice, InvoiceValidation, LineItem, Supplier
from backend.tools.validation import Context, normalize_date, normalize_decimal, validate_invoice


def inv(**kw):
    base = dict(
        source_pages=[1], invoice_number="INV-1", invoice_date="2026-12-01", supplier=Supplier(name="ABC"),
        customer=Customer(name="XYZ"), currency="USD",
        line_items=[LineItem(description="a", quantity="8", unit_price="100.00", amount="800.00")],
        subtotal="800.00", tax="64.00", total="864.00", validation=InvoiceValidation(status="needs_review"),
    )
    base.update(kw)
    return Invoice(**base)


def codes(issues):
    return {i.code for i in issues}


def test_valid_invoice():
    status, issues, checks = validate_invoice(inv())
    assert status == "valid" and issues == []
    assert {c.name: c.result for c in checks}["total"] == "passed"


def test_total_mismatch_reports_observed_and_expected():
    status, issues, _ = validate_invoice(inv(total="850.00"))
    assert status == "needs_review"
    tm = next(i for i in issues if i.code == "TOTAL_MISMATCH")
    assert (tm.observed, tm.expected, tm.severity, tm.field) == ("850.00", "864.00", "error", "total")


def test_rounding_tolerance_one_minor_unit():
    assert validate_invoice(inv(total="864.01"))[0] == "valid"
    assert validate_invoice(inv(total="864.02"))[0] == "needs_review"


def test_zero_decimal_currency():
    i = inv(currency="JPY", line_items=[LineItem(quantity="2", unit_price="500", amount="1000")],
            subtotal="1000", tax="100", total="1101")
    assert validate_invoice(i)[0] == "valid"  # 1 yen tolerance
    i.total = "1102"
    assert "TOTAL_MISMATCH" in codes(validate_invoice(i)[1])


def test_line_and_subtotal_mismatch():
    i = inv(line_items=[LineItem(quantity="8", unit_price="100.00", amount="700.00")])
    c = codes(validate_invoice(i)[1])
    assert {"LINE_AMOUNT_MISMATCH", "SUBTOTAL_MISMATCH"} <= c


def test_missing_required_fields_are_warnings():
    status, issues, _ = validate_invoice(inv(currency=None, invoice_number=None))
    assert status == "needs_review"
    missing = {i.field for i in issues if i.code == "MISSING_FIELD"}
    assert missing == {"currency", "invoice_number"}
    assert all(i.severity == "warning" for i in issues)


def test_tax_inclusive_skips_instead_of_mismatch():
    i = inv(subtotal=None, tax="20.00", total="120.00",
            line_items=[LineItem(quantity="1", unit_price="120.00", amount="120.00")])
    status, issues, checks = validate_invoice(i, Context(prices_include_tax=True))
    assert "TOTAL_MISMATCH" not in codes(issues)


def test_unknown_tax_skips_total_check():
    status, issues, checks = validate_invoice(inv(tax=None, total="900.00"))
    assert "TOTAL_MISMATCH" not in codes(issues)
    assert {c.name: c.result for c in checks}["total"] == "skipped"


def test_incomplete_lines_skip_subtotal():
    i = inv(subtotal="1500.00", total="1564.00")
    status, issues, checks = validate_invoice(i, Context(line_items_complete=False))
    assert "SUBTOTAL_MISMATCH" not in codes(issues)
    assert "LINE_ITEMS_INCOMPLETE" in codes(issues)


def test_unusable_invoice_is_failed():
    i = Invoice(source_pages=[1], validation=InvoiceValidation(status="needs_review"))
    assert validate_invoice(i)[0] == "failed"


def test_normalize_decimal():
    assert normalize_decimal("1.234,50 €") == ("1234.50", True)
    assert normalize_decimal("$1,234.5") == ("1234.5", True)
    assert normalize_decimal("(12.00)") == ("-12.00", True)
    assert normalize_decimal("0.10") == ("0.10", True)
    assert normalize_decimal("12,000") == ("12000", True)
    assert normalize_decimal("abc") == (None, False)
    assert normalize_decimal(None) == (None, True)


def test_normalize_date():
    assert normalize_date("2026-12-01") == ("2026-12-01", True)
    assert normalize_date("01/12/2026")[0] is None
