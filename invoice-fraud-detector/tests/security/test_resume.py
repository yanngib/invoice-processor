"""Crash recovery: an invoice ingested but never decided is re-run on restart."""
from invoiceguard.quarantine.normalize import normalize, payload_hash
from invoiceguard.schemas import InvoiceIn
from conftest import load_scenario


def _crash_after_ingest(svc, scenario: str, iid: str):
    inv = InvoiceIn.model_validate(load_scenario(scenario)["invoice"])
    n = normalize(inv, svc.settings.account_pepper)
    # simulate a crash right after ingest: the invoice row exists, the graph never produced a decision
    svc.store.insert_invoice(iid, n, payload_hash(inv), "V001" if scenario in ("01", "05") else "V003")
    assert svc.db.one("SELECT 1 AS x FROM decisions WHERE invoice_id=?", (iid,)) is None


def test_email_invoice_resumes_to_the_same_decision_as_a_fresh_run(svc):
    _crash_after_ingest(svc, "01", "inv_crashed")
    assert svc.resume_incomplete() == ["inv_crashed"]
    assert svc.result("inv_crashed")["status"] == "AUTO_APPROVE"      # all evidence was persisted
    assert svc.audit.verify()["ok"]
    assert svc.resume_incomplete() == []                               # idempotent


def test_whatsapp_invoice_resumes_fail_closed_because_sender_phone_is_not_persisted(svc):
    _crash_after_ingest(svc, "02", "inv_crashed_wa")                   # V003 whatsapp, genuine number
    assert svc.resume_incomplete() == ["inv_crashed_wa"]
    res = svc.result("inv_crashed_wa")
    assert res["status"] == "HOLD" and res["payment"] is None
    assert "ID_PHONE_MISSING" in res["finding_codes"]                  # unknown evidence is not clear


def test_resume_ignores_seeded_history_and_decided_invoices(svc):
    svc.submit(InvoiceIn.model_validate(load_scenario("01")["invoice"]))
    assert svc.resume_incomplete() == []
