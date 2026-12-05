from conftest import FakeProvider, INVOICE_LINES, decision, ev, extracted, identify_all, make_pdf, scan_image
from backend.agent import Agent
from backend.schemas import FileResult
from backend.tools.extraction import ProviderError


def run(provider, pdf, settings, tmp_path):
    events = []
    agent = Agent(provider, settings, lambda stage, sev, msg, **kw: events.append((stage, sev, msg, kw)))
    result = agent.run(pdf, pdf.name, tmp_path / "work")
    FileResult.model_validate(result.model_dump())  # schema valid
    return result, events


def test_clean_invoice_is_valid(simple_pdf, settings, tmp_path):
    p = FakeProvider(extracts=[extracted()])
    r, events = run(p, simple_pdf, settings, tmp_path)
    assert r.status == "valid" and r.invoice_count == 1
    inv = r.invoices[0]
    assert (inv.total, inv.tax, inv.currency, inv.source_pages) == ("864.00", "64.00", "USD", [1])
    assert inv.validation.recovery_attempts == 0
    assert all(e.page == 1 for e in inv.evidence)
    assert not [c for c in p.calls if c[0] == "decide"]


def test_total_mismatch_recovered_with_evidence(simple_pdf, settings, tmp_path):
    p = FakeProvider(extracts=[extracted(total="850.00"), extracted(total="864.00")], decisions=[decision()])
    r, events = run(p, simple_pdf, settings, tmp_path)
    inv = r.invoices[0]
    assert r.status == "valid" and inv.total == "864.00"
    assert inv.validation.recovery_attempts == 1
    total_ev = [e for e in inv.evidence if e.field == "total"]
    assert total_ev and total_ev[0].attempt == 1
    assert any(e[0] == "recovering" and "Retrying totals region" in e[2] for e in events)


def test_correction_without_evidence_is_rejected(simple_pdf, settings, tmp_path):
    p = FakeProvider(extracts=[extracted(total="850.00"), extracted(total="864.00", evidence_total=False)],
                     decisions=[decision()])
    r, _ = run(p, simple_pdf, settings, tmp_path)
    inv = r.invoices[0]
    assert inv.total == "850.00"  # original kept
    assert r.status == "needs_review"
    assert any(i.code == "TOTAL_MISMATCH" for i in inv.validation.issues)


def test_retry_limit_enforced(simple_pdf, settings, tmp_path):
    # Each attempt "changes" the total but never fixes it; actions differ so it does not stall.
    reads = [extracted(total="850.00"), extracted(total="851.00"), extracted(total="850.00"), extracted(total="851.00"), extracted(total="850.00")]
    ds = [decision("inspect_totals"), decision("enhance", enhance_mode="contrast"), decision("crop", crop_box_px=[0, 0, 500, 500]), decision("alternate_prompt")]
    settings.max_recovery_attempts = 3
    p = FakeProvider(extracts=reads, decisions=ds)
    r, _ = run(p, simple_pdf, settings, tmp_path)
    inv = r.invoices[0]
    assert inv.validation.recovery_attempts <= 3
    assert len([c for c in p.calls if c[0] == "decide"]) <= 3
    assert r.status == "needs_review"


def test_no_progress_stops_early(simple_pdf, settings, tmp_path):
    p = FakeProvider(extracts=[extracted(total="850.00")], decisions=[decision()])
    r, events = run(p, simple_pdf, settings, tmp_path)
    assert r.invoices[0].validation.recovery_attempts == 2
    assert any("no progress" in e[2] for e in events)


def test_stop_decision(simple_pdf, settings, tmp_path):
    p = FakeProvider(extracts=[extracted(currency=None)], decisions=[decision("stop", fields=[])])
    r, _ = run(p, simple_pdf, settings, tmp_path)
    inv = r.invoices[0]
    assert inv.currency is None and r.status == "needs_review"
    assert inv.validation.recovery_attempts == 0


def test_rotate_action_creates_derived_image(simple_pdf, settings, tmp_path):
    p = FakeProvider(extracts=[extracted(total=None), extracted()],
                     decisions=[decision("rotate", rotate_degrees=90, fields=["total"])])
    r, events = run(p, simple_pdf, settings, tmp_path)
    assert r.status == "valid"
    assert any("Rotating p1-img1 by 90" in e[2] for e in events)


def test_non_invoice_pdf_fails_without_invented_data(simple_pdf, settings, tmp_path):
    ident = identify_all(["p1-img1"], groups=[], kinds={"p1-img1": "non_invoice"})
    p = FakeProvider(identify=ident, extracts=[extracted()])
    r, _ = run(p, simple_pdf, settings, tmp_path)
    assert r.status == "failed" and r.invoice_count == 0 and r.invoices == []
    assert any(i.code == "NO_INVOICES_FOUND" for i in r.issues)


def test_multi_page_and_multi_invoice_groups(tmp_path, settings):
    pdf = make_pdf(tmp_path / "multi.pdf", [[scan_image(INVOICE_LINES)], [scan_image(["page 2"])], [scan_image(["other"])]])
    ident = identify_all(["p1-img1", "p2-img1", "p3-img1"], groups=[["p1-img1", "p2-img1"], ["p3-img1"]])
    p = FakeProvider(identify=ident, extracts=[extracted(), extracted(invoice_number="INV-043")])
    r, _ = run(p, pdf, settings, tmp_path)
    assert r.invoice_count == 2
    assert [i.source_pages for i in r.invoices] == [[1, 2], [3]]
    assert not [i for i in r.issues if i.code == "PAGE_UNACCOUNTED"]


def test_ambiguous_grouping_and_unaccounted_page_are_flagged(tmp_path, settings):
    pdf = make_pdf(tmp_path / "amb.pdf", [[scan_image(["a"])], [scan_image(["b"])], [scan_image(["c"])]])
    ident = identify_all(["p1-img1", "p2-img1", "p3-img1"], groups=[["p1-img1", "p2-img1"]], ambiguous=True)
    ident.images = ident.images[:2]  # page 3 not classified at all
    p = FakeProvider(identify=ident, extracts=[extracted()])
    r, _ = run(p, pdf, settings, tmp_path)
    assert r.status == "needs_review"
    assert any(i.code == "AMBIGUOUS_GROUPING" for i in r.invoices[0].validation.issues)
    assert any(i.code == "PAGE_UNACCOUNTED" for i in r.issues)


def test_one_invoice_failing_does_not_stop_others(tmp_path, settings):
    pdf = make_pdf(tmp_path / "two.pdf", [[scan_image(["a"])], [scan_image(["b"])]])
    ident = identify_all(["p1-img1", "p2-img1"], groups=[["p1-img1"], ["p2-img1"]])
    p = FakeProvider(identify=ident, extracts=[ProviderError("boom"), extracted()])
    r, _ = run(p, pdf, settings, tmp_path)
    assert [i.validation.status for i in r.invoices] == ["failed", "valid"]
    assert r.status == "needs_review"


def test_invalid_numbers_become_null_with_issue(simple_pdf, settings, tmp_path):
    p = FakeProvider(extracts=[extracted(tax="sixty four")], decisions=[decision("stop", fields=[])])
    r, _ = run(p, simple_pdf, settings, tmp_path)
    inv = r.invoices[0]
    assert inv.tax is None
    assert any(i.code == "INVALID_NUMBER" and i.field == "tax" for i in inv.validation.issues)


def test_export_preserves_decimal_strings(simple_pdf, settings, tmp_path):
    p = FakeProvider(extracts=[extracted(total="864.00")])
    r, _ = run(p, simple_pdf, settings, tmp_path)
    js = r.model_dump_json()
    assert '"total":"864.00"' in js and '"quantity":"8"' in js
