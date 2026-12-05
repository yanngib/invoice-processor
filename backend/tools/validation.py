"""Deterministic validation with Decimal arithmetic.

Schema validity (types, statuses, keys) is enforced by Pydantic. This module checks
financial validity: required fields, line amounts, subtotal, total, tax breakdown and dates.
Checks whose inputs are unknown or whose basis is unclear are *skipped with a reason* rather
than forced into a mismatch."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from ..schemas import Check, Invoice, Issue, ResultStatus

REQUIRED_FIELDS = ["supplier.name", "invoice_number", "invoice_date", "currency", "total"]

# ISO 4217 minor units that differ from 2.
MINOR_UNITS = {
    **dict.fromkeys(["BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF", "UGX", "UYI", "VND", "VUV", "XAF", "XOF", "XPF"], 0),
    **dict.fromkeys(["BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"], 3),
    "CLF": 4,
    "UYW": 4,
}

_DEC_RE = re.compile(r"^-?\d+(\.\d+)?$")


def normalize_decimal(raw: str | None) -> tuple[str | None, bool]:
    """Turn a printed number into a canonical decimal string, preserving its precision.

    Returns (value, ok). ``ok`` is False when the input was present but not a number."""
    if raw is None:
        return None, True
    s = str(raw).strip()
    if not s:
        return None, True
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1]
    if s.endswith("-"):
        neg, s = True, s[:-1]
    s = re.sub(r"[^\d,.\-]", "", s.replace("−", "-"))
    if s.startswith("-"):
        neg, s = True, s[1:]
    if not s or not re.search(r"\d", s) or "-" in s:
        return None, False
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        thou = "." if dec == "," else ","
        s = s.replace(thou, "").replace(dec, ".")
    elif "," in s:
        s = s.replace(",", "") if re.fullmatch(r"\d{1,3}(,\d{3})+", s) else s.replace(",", ".")
    elif s.count(".") > 1:
        s = s.replace(".", "") if re.fullmatch(r"\d{1,3}(\.\d{3})+", s) else s
    if not _DEC_RE.match(s):
        return None, False
    s = s.lstrip("0") or "0"
    if s.startswith("."):
        s = "0" + s
    return ("-" + s if neg and s.strip("0.") else s), True


def normalize_date(raw: str | None) -> tuple[str | None, bool]:
    if raw is None or not str(raw).strip():
        return None, True
    s = str(raw).strip()
    try:
        return date.fromisoformat(s[:10]).isoformat(), len(s) == 10
    except ValueError:
        return None, False


def D(v: str | None) -> Decimal | None:
    if v is None:
        return None
    try:
        return Decimal(v)
    except InvalidOperation:
        return None


@dataclass
class Context:
    """Extraction facts that affect which checks apply."""

    document_type: str = "invoice"
    prices_include_tax: bool | None = None
    line_items_complete: bool | None = None
    unreadable_fields: list[str] = field(default_factory=list)
    extra_issues: list[Issue] = field(default_factory=list)  # e.g. ambiguity, number format


def _exponent(inv: Invoice) -> int:
    if inv.currency and inv.currency.upper() in MINOR_UNITS:
        return MINOR_UNITS[inv.currency.upper()]
    if inv.currency and re.fullmatch(r"[A-Z]{3}", inv.currency.upper()):
        return 2
    # Unknown currency: use the precision actually printed.
    amounts = [inv.subtotal, inv.tax, inv.total, inv.discount] + [li.amount for li in inv.line_items]
    places = [len(a.split(".")[1]) for a in amounts if a and "." in a]
    return max(places) if places else 2


def _get(inv: Invoice, path: str):
    obj = inv
    for part in path.split("."):
        obj = getattr(obj, part, None)
    return obj


def validate_invoice(inv: Invoice, ctx: Context | None = None, tolerance_units: int = 1) -> tuple[ResultStatus, list[Issue], list[Check]]:
    ctx = ctx or Context()
    issues: list[Issue] = list(ctx.extra_issues)
    checks: list[Check] = []
    exp = _exponent(inv)
    tol = Decimal(tolerance_units) * (Decimal(1).scaleb(-exp))
    fmt = lambda d: str(d.quantize(Decimal(1).scaleb(-exp))) if exp >= 0 else str(d)  # noqa: E731

    # Required fields -----------------------------------------------------------------
    missing = [f for f in REQUIRED_FIELDS if _get(inv, f) in (None, "")]
    for f in missing:
        unreadable = f in ctx.unreadable_fields
        issues.append(Issue(code="MISSING_FIELD", field=f, severity="warning",
                            message=f"{f} is {'present but unreadable' if unreadable else 'not found'}"))
    checks.append(Check(name="required_fields", result="failed" if missing else "passed",
                        reason=f"missing: {', '.join(missing)}" if missing else None))

    if inv.currency and not re.fullmatch(r"[A-Z]{3}", inv.currency):
        issues.append(Issue(code="INVALID_CURRENCY", field="currency", severity="warning",
                            message="Currency is not an ISO 4217 code", observed=inv.currency))

    if ctx.document_type not in ("invoice", "credit_note"):
        issues.append(Issue(code="DOCUMENT_TYPE", field=None, severity="warning",
                            message=f"Document looks like a {ctx.document_type.replace('_', ' ')}, not an invoice"))

    # Dates -----------------------------------------------------------------------------
    if inv.invoice_date and inv.due_date and inv.due_date < inv.invoice_date:
        issues.append(Issue(code="DUE_BEFORE_INVOICE_DATE", field="due_date", severity="warning",
                            message="Due date is earlier than invoice date",
                            observed=inv.due_date, expected=f">= {inv.invoice_date}"))

    # Line amounts ----------------------------------------------------------------------
    line_checks = 0
    for i, li in enumerate(inv.line_items):
        q, up, amt = D(li.quantity), D(li.unit_price), D(li.amount)
        if q is None or up is None or amt is None:
            continue
        line_checks += 1
        expected = q * up
        if abs(expected - amt) > tol:
            # A per-unit discount or tax-inclusive line basis would explain a difference.
            issues.append(Issue(code="LINE_AMOUNT_MISMATCH", field=f"line_items[{i}].amount", severity="error",
                                message=f"Line {i + 1}: quantity × unit price differs from amount",
                                observed=li.amount, expected=fmt(expected)))
    checks.append(Check(name="line_amounts",
                        result="skipped" if not line_checks else
                        ("failed" if any(x.code == "LINE_AMOUNT_MISMATCH" for x in issues) else "passed"),
                        reason=None if line_checks else "no line with quantity, unit price and amount"))

    # Subtotal --------------------------------------------------------------------------
    sub = D(inv.subtotal)
    line_amounts = [D(li.amount) for li in inv.line_items]
    line_sum = sum(line_amounts, Decimal(0)) if inv.line_items and all(a is not None for a in line_amounts) else None
    if ctx.line_items_complete is False:
        issues.append(Issue(code="LINE_ITEMS_INCOMPLETE", field="line_items", severity="warning",
                            message="Some line items appear to be missing or unreadable"))
        checks.append(Check(name="subtotal", result="skipped", reason="line items incomplete"))
    elif sub is None or line_sum is None:
        checks.append(Check(name="subtotal", result="skipped",
                            reason="no subtotal" if sub is None else "line amounts missing"))
    elif abs(line_sum - sub) > tol:
        if ctx.prices_include_tax:
            checks.append(Check(name="subtotal", result="skipped", reason="tax-inclusive line prices"))
        else:
            issues.append(Issue(code="SUBTOTAL_MISMATCH", field="subtotal", severity="error",
                                message="Sum of line amounts differs from subtotal",
                                observed=inv.subtotal, expected=fmt(line_sum)))
            checks.append(Check(name="subtotal", result="failed"))
    else:
        checks.append(Check(name="subtotal", result="passed"))

    # Tax breakdown ---------------------------------------------------------------------
    tax = D(inv.tax)
    breakdown = [D(t.amount) for t in inv.tax_breakdown]
    if inv.tax_breakdown and tax is not None and all(b is not None for b in breakdown):
        bsum = sum(breakdown, Decimal(0))
        if abs(bsum - tax) > tol * len(breakdown):
            issues.append(Issue(code="TAX_BREAKDOWN_MISMATCH", field="tax", severity="error",
                                message="Tax breakdown does not add up to tax total",
                                observed=inv.tax, expected=fmt(bsum)))
            checks.append(Check(name="tax_breakdown", result="failed"))
        else:
            checks.append(Check(name="tax_breakdown", result="passed"))
    if tax is None and len(breakdown) and all(b is not None for b in breakdown):
        tax = sum(breakdown, Decimal(0))

    # Total -----------------------------------------------------------------------------
    total = D(inv.total)
    base = sub if sub is not None else (line_sum if ctx.line_items_complete is not False else None)
    if total is None or base is None:
        checks.append(Check(name="total", result="skipped",
                            reason="no total" if total is None else "no subtotal or complete line items"))
    else:
        others = sum((D(x) or Decimal(0) for x in (inv.shipping, inv.fees)), Decimal(0))
        disc = abs(D(inv.discount) or Decimal(0))
        expected_wo_tax = base - disc + others
        if ctx.prices_include_tax and abs(expected_wo_tax - total) <= tol:
            checks.append(Check(name="total", result="passed", reason="tax-inclusive prices"))
        elif tax is None:
            if abs(expected_wo_tax - total) <= tol:
                checks.append(Check(name="total", result="passed", reason="no tax stated"))
            else:
                checks.append(Check(name="total", result="skipped", reason="tax amount unknown"))
                issues.append(Issue(code="TOTAL_UNVERIFIED", field="total", severity="warning",
                                    message="Total could not be verified because the tax amount is unknown",
                                    observed=inv.total))
        elif ctx.prices_include_tax:
            checks.append(Check(name="total", result="skipped", reason="tax-inclusive prices with separate tax"))
        else:
            expected = expected_wo_tax + tax
            if abs(expected - total) > tol:
                issues.append(Issue(code="TOTAL_MISMATCH", field="total", severity="error",
                                    message="Extracted total differs from sum",
                                    observed=inv.total, expected=fmt(expected)))
                checks.append(Check(name="total", result="failed"))
            else:
                checks.append(Check(name="total", result="passed"))
    if total is not None and total < 0 and ctx.document_type != "credit_note":
        issues.append(Issue(code="NEGATIVE_TOTAL", field="total", severity="warning",
                            message="Total is negative; this may be a credit note", observed=inv.total))

    status: ResultStatus = "valid"
    if any(i.severity in ("error", "warning") for i in issues):
        status = "needs_review"
    if is_unusable(inv):
        status = "failed"
    return status, issues, checks


def is_unusable(inv: Invoice) -> bool:
    """No identifying or financial data at all: extraction did not produce a usable invoice."""
    return not any([inv.invoice_number, inv.supplier.name, inv.total, inv.subtotal, inv.line_items])


RECOVERABLE = {
    "MISSING_FIELD", "LINE_AMOUNT_MISMATCH", "SUBTOTAL_MISMATCH", "TOTAL_MISMATCH",
    "TAX_BREAKDOWN_MISMATCH", "TOTAL_UNVERIFIED", "LINE_ITEMS_INCOMPLETE", "INVALID_NUMBER", "INVALID_DATE",
}


def recoverable(issues: list[Issue]) -> list[Issue]:
    return [i for i in issues if i.code in RECOVERABLE and i.severity in ("error", "warning")]


def issue_score(issues: list[Issue]) -> int:
    """Lower is better; used to decide whether a recovery attempt made progress."""
    return sum(10 if i.severity == "error" else 3 if i.severity == "warning" else 0 for i in issues)
