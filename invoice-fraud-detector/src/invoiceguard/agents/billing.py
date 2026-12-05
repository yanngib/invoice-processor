"""Billing agent: invoicing period/window, duplicates, numbering sequence, amount range, currency,
PO, urgency / bank-change wording (from quarantined TextSignals), velocity, flag history."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from .common import CheckContext, CheckResult, flag, unknown

A = "billing"
_NUM = re.compile(r"^(.*?)(\d+)$")


def _prev_month(d: date) -> tuple[date, date]:
    first_this = d.replace(day=1)
    last_prev = first_this - timedelta(days=1)
    return last_prev.replace(day=1), last_prev


def _parse_seq(number: str) -> tuple[str, int] | None:
    m = _NUM.match(number.strip())
    return (m.group(1), int(m.group(2))) if m else None


def check_billing(ctx: CheckContext) -> CheckResult:
    r = CheckResult(A)
    inv, v, repo = ctx.inv, ctx.vendor, ctx.repo
    cfg = ctx.policy.cfg("billing")

    # --- text signals (quarantined booleans) -------------------------------------
    r.checks_run.append("text_signals")
    if inv.text_signals.injection_attempt:
        r.findings.append(flag(A, "TEXT_INJECTION_ATTEMPT", "Invoice text tries to instruct the system"))
    if inv.text_signals.urgency:
        r.findings.append(flag(A, "TEXT_URGENCY_LANGUAGE", "Urgency / pressure wording"))
    if inv.text_signals.bank_change:
        r.findings.append(flag(A, "TEXT_BANK_CHANGE_LANGUAGE", "Text announces new or changed bank details"))

    r.checks_run.append("extraction_confidence")
    if inv.extraction_confidence is not None and inv.extraction_confidence < cfg.get("low_extraction_confidence", 0.8):
        r.findings.append(flag(A, "BILL_LOW_EXTRACTION_CONFIDENCE", "Extractor was not confident",
                               confidence=round(inv.extraction_confidence, 2)))

    if v is None or ctx.vendor_id is None:
        r.findings.append(unknown(A, "BILL_VENDOR_UNRESOLVED", "No vendor profile; billing baseline unavailable"))
        return r
    vid, iid = ctx.vendor_id, ctx.invoice_id

    # --- currency ------------------------------------------------------------------
    r.checks_run.append("currency")
    if inv.currency != v.currency:
        r.findings.append(flag(A, "BILL_CURRENCY_MISMATCH", "Currency differs from the contract currency",
                               invoice=inv.currency, contract=v.currency))

    # --- duplicates ----------------------------------------------------------------
    r.checks_run.append("duplicates")
    dups = repo.invoices_with_number(vid, inv.number, iid)
    if dups:
        r.findings.append(flag(A, "BILL_DUPLICATE", "Invoice number already submitted", number=inv.number, previous=len(dups)))
    elif inv.period_end:
        near = repo.near_duplicates(vid, inv.amount, inv.period_end.isoformat(), iid)
        if near:
            r.findings.append(flag(A, "BILL_NEAR_DUPLICATE", "Same amount and period already submitted under another number",
                                   previous=len(near)))

    # --- period / window -----------------------------------------------------------
    r.checks_run.append("period")
    received = inv.received_at
    rdate = received.date()
    if v.cadence == "monthly":
        exp_start, exp_end = _prev_month(rdate)
        grace = cfg.get("window_grace_days", 0)
        if not (v.window_start_day <= rdate.day <= v.window_end_day + grace):
            r.findings.append(flag(A, "BILL_OUTSIDE_WINDOW", "Received outside the vendor's invoicing window",
                                   received=rdate.isoformat(), window=f"day {v.window_start_day}-{v.window_end_day}"))
        if inv.period_end is None or inv.period_start is None:
            r.findings.append(unknown(A, "BILL_PERIOD_MISSING", "No invoicing period on the invoice"))
        else:
            if inv.period_end > rdate:
                r.findings.append(flag(A, "BILL_PERIOD_FUTURE", "Invoiced period ends in the future",
                                       period_end=inv.period_end.isoformat()))
            elif (inv.period_start, inv.period_end) != (exp_start, exp_end):
                r.findings.append(flag(A, "BILL_PERIOD_MISMATCH", "Period is not the expected previous month",
                                       period=f"{inv.period_start}..{inv.period_end}", expected=f"{exp_start}..{exp_end}"))
            if repo.trusted_for_period(vid, inv.period_end.isoformat(), iid):
                r.findings.append(flag(A, "BILL_PERIOD_ALREADY_BILLED", "A verified invoice already covers this period",
                                       period_end=inv.period_end.isoformat()))

    # --- history-based checks use TRUSTED episodes only ------------------------------
    trusted = repo.trusted_invoices(vid, iid)
    min_hist = ctx.policy.thresholds["min_verified_history"]
    r.checks_run.append("cold_start")
    if len(trusted) < min_hist:
        r.findings.append(unknown(A, "BILL_COLD_START", "Too little verified history to establish a baseline",
                                  verified=len(trusted), required=min_hist))

    r.checks_run.append("amount_range")
    base = repo.amount_baseline(vid, iid)
    if base and base["n"] >= cfg.get("amount_min_baseline", 3):
        scale = max(1.4826 * base["mad"], 0.05 * base["median"], 1.0)
        z = (inv.amount - base["median"]) / scale
        if abs(z) >= cfg.get("amount_zscore_extreme", 8.0):
            r.findings.append(flag(A, "BILL_AMOUNT_EXTREME", "Amount is far outside the vendor's normal range",
                                   amount=inv.amount, median=round(base["median"], 2), z=round(z, 1)))
        elif abs(z) >= cfg.get("amount_zscore_soft", 3.5):
            r.findings.append(flag(A, "BILL_AMOUNT_ANOMALY", "Amount is unusual for this vendor",
                                   amount=inv.amount, median=round(base["median"], 2), z=round(z, 1)))

    r.checks_run.append("sequence")
    cur = _parse_seq(inv.number)
    seqs = [(s, x["number"]) for x in trusted if (s := _parse_seq(x["number"])) is not None]
    same_prefix = [s[1] for s, _ in seqs if cur and s[0] == cur[0]]
    if cur and same_prefix:
        last = max(same_prefix)
        if cur[1] < last:
            r.findings.append(flag(A, "BILL_SEQ_REGRESSION", "Invoice number lower than the latest verified one",
                                   number=inv.number, latest=last))
        elif cur[1] - last > 1:
            r.findings.append(flag(A, "BILL_SEQ_GAP", "Gap in the invoice number sequence",
                                   number=inv.number, latest=last))
    elif cur and seqs and v.invoice_prefix and cur[0] != v.invoice_prefix:
        r.findings.append(flag(A, "BILL_SEQ_GAP", "Invoice numbering format differs from the vendor's usual prefix",
                               prefix=cur[0], usual=v.invoice_prefix))

    # --- purchase order ------------------------------------------------------------
    r.checks_run.append("purchase_order")
    if inv.po_number:
        po = repo.get_po(inv.po_number)
        if not po or po["vendor_id"] != vid or po["status"] != "open" or po["currency"] != inv.currency:
            r.findings.append(flag(A, "BILL_PO_INVALID", "PO is unknown, closed, or belongs to another vendor/currency",
                                   po=inv.po_number))
        elif inv.amount > (po["amount_total"] - po["amount_billed"]) + 0.005:
            r.findings.append(flag(A, "BILL_PO_OVERRUN", "Invoice exceeds the remaining PO balance",
                                   po=inv.po_number, remaining=round(po["amount_total"] - po["amount_billed"], 2)))
    elif v.requires_po:
        r.findings.append(flag(A, "BILL_PO_MISSING", "Vendor requires a PO but none was quoted"))

    # --- velocity and flag history ---------------------------------------------------
    r.checks_run.append("velocity")
    since = received - timedelta(hours=cfg.get("velocity_window_hours", 24))
    recent = repo.recent_invoices(vid, since, iid)
    if len(recent) + 1 > cfg.get("velocity_max_invoices", 3):
        r.findings.append(flag(A, "BILL_VELOCITY", "Unusual burst of invoices from this vendor", count=len(recent) + 1))

    r.checks_run.append("flag_history")
    n_flagged = repo.recent_flagged(vid, received - timedelta(days=cfg.get("flag_history_days", 30)), iid)
    if n_flagged >= cfg.get("flag_history_count", 2):
        r.findings.append(flag(A, "BILL_FLAG_HISTORY", "Vendor has recent unresolved flagged invoices", count=n_flagged))
    return r
