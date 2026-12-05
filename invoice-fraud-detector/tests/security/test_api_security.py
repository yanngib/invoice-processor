"""Security properties, exercised through the HTTP API (i.e. bypassing the UI)."""
import json
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from invoiceguard.api.main import create_app
from invoiceguard.security.auth import sign_ingest
from conftest import load_scenario

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def client(svc):
    with TestClient(create_app(svc)) as c:
        c.svc = svc
        yield c


def login(client, user):
    r = client.post("/auth/login", json={"username": user, "password": "pw"})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def signed_post(client, doc, key=None, secret="test-ingest"):
    body = json.dumps(doc).encode()
    ts = str(time.time())
    h = {"X-Timestamp": ts, "X-Signature": sign_ingest(secret, ts, body), "Content-Type": "application/json"}
    if key:
        h["Idempotency-Key"] = key
    return client.post("/ingest/invoices", content=body, headers=h)


def scenario_invoice(prefix):
    return load_scenario(prefix)["invoice"]


# ------------------------------------------------------------------ ingest auth / replay
def test_ingest_requires_valid_signature(client):
    inv = scenario_invoice("01")
    assert client.post("/ingest/invoices", json=inv).status_code == 401
    assert signed_post(client, inv, secret="wrong").status_code == 401


def test_ingest_rejects_stale_timestamp(client):
    body = json.dumps(scenario_invoice("01")).encode()
    ts = str(time.time() - 3600)
    r = client.post("/ingest/invoices", content=body, headers={"X-Timestamp": ts, "X-Signature": sign_ingest("test-ingest", ts, body)})
    assert r.status_code == 401


def test_replay_returns_same_decision_and_no_second_payment(client):
    inv = scenario_invoice("01")
    a = signed_post(client, inv).json()
    b = signed_post(client, inv).json()
    assert a["status"] == b["status"] == "AUTO_APPROVE" and b["replayed"] is True
    assert a["invoice_id"] == b["invoice_id"]
    assert client.svc.db.one("SELECT COUNT(*) n FROM payment_outbox")["n"] == 1


def test_idempotency_key_reuse_with_different_content_conflicts(client):
    inv = scenario_invoice("01")
    assert signed_post(client, inv, key="k1").status_code == 200
    inv2 = {**inv, "invoice": {**inv["invoice"], "amount": 9999.0, "total": "9999.00"}}
    assert signed_post(client, inv2, key="k1").status_code == 409


def test_malformed_payload_is_422(client):
    r = signed_post(client, {"nope": 1})
    assert r.status_code == 422


# ------------------------------------------------------------------ roles
def test_roles_enforced_server_side(client):
    signed_post(client, scenario_invoice("05"))
    iid = client.get("/invoices", headers=login(client, "viewer1")).json()[0]["invoice_id"]
    assert client.post(f"/reviews/{iid}/callback", json={"dialed": "+447700900101", "outcome": "verified"},
                       headers=login(client, "viewer1")).status_code == 403
    assert client.post(f"/reviews/{iid}/approve", json={}, headers=login(client, "reviewer1")).status_code == 403
    assert client.post(f"/reviews/{iid}/adopt-bank", headers=login(client, "approver1")).status_code == 403
    assert client.get("/invoices").status_code == 401


# ------------------------------------------------------------------ review desk enforcement
def _hold_case(client, scenario="05"):
    r = signed_post(client, scenario_invoice(scenario)).json()
    return r["invoice_id"], r


def test_cannot_approve_without_verified_callback(client):
    iid, _ = _hold_case(client)
    r = client.post(f"/reviews/{iid}/approve", json={}, headers=login(client, "approver1"))
    assert r.status_code == 409 and "callback" in r.json()["detail"]
    assert client.svc.db.one("SELECT COUNT(*) n FROM payment_outbox")["n"] == 0


def test_callback_must_use_onboarding_number_not_invoice_number(client):
    iid, _ = _hold_case(client, "03")                      # hijacker's number is +447700900999
    r = client.post(f"/reviews/{iid}/callback", json={"dialed": "+447700900999", "outcome": "verified"},
                    headers=login(client, "reviewer1"))
    assert r.status_code == 409 and "onboarding" in r.json()["detail"]
    assert client.svc.db.one("SELECT state FROM reviews WHERE invoice_id=?", (iid,))["state"] == "OPEN"


def test_bank_change_needs_two_distinct_approvers_and_sod(client):
    iid, r = _hold_case(client, "05")                      # quiet bank change -> HOLD, 2 approvals
    assert r["status"] == "HOLD"
    rev1, appr1, appr2 = login(client, "reviewer1"), login(client, "approver1"), login(client, "approver2")
    assert client.post(f"/reviews/{iid}/callback", json={"dialed": "+44 7700 900101", "outcome": "verified"}, headers=rev1).status_code == 200
    # first approval recorded, payment NOT released
    a1 = client.post(f"/reviews/{iid}/approve", json={}, headers=appr1)
    assert a1.status_code == 200 and a1.json()["review"]["state"] == "CALLBACK_VERIFIED"
    assert client.svc.db.one("SELECT COUNT(*) n FROM payment_outbox")["n"] == 0
    # same approver again -> refused
    assert client.post(f"/reviews/{iid}/approve", json={}, headers=appr1).status_code == 409
    # second, different approver -> released
    a2 = client.post(f"/reviews/{iid}/approve", json={}, headers=appr2)
    assert a2.status_code == 200 and a2.json()["review"]["state"] == "APPROVED"
    out = client.svc.db.one("SELECT * FROM payment_outbox WHERE invoice_id=?", (iid,))
    assert out and "approver1" in out["authorised_by"] and "approver2" in out["authorised_by"]
    assert client.svc.db.one("SELECT trust FROM invoices WHERE invoice_id=?", (iid,))["trust"] == "human_verified"


def test_callback_user_cannot_also_approve(client):
    iid, _ = _hold_case(client, "08")                      # replyto mismatch -> HOLD, 1 approval
    approver = login(client, "approver1")
    assert client.post(f"/reviews/{iid}/callback", json={"dialed": "+447700900101", "outcome": "verified"}, headers=approver).status_code == 200
    r = client.post(f"/reviews/{iid}/approve", json={}, headers=approver)
    assert r.status_code == 403 and "separation of duties" in r.json()["detail"]


def test_single_approval_suffices_for_non_bank_hold(client):
    iid, r = _hold_case(client, "08")
    assert r["status"] == "HOLD"
    client.post(f"/reviews/{iid}/callback", json={"dialed": "+447700900101", "outcome": "verified"}, headers=login(client, "reviewer1"))
    assert client.post(f"/reviews/{iid}/approve", json={}, headers=login(client, "approver1")).json()["review"]["state"] == "APPROVED"
    assert client.svc.db.one("SELECT COUNT(*) n FROM payment_outbox")["n"] == 1


def test_threat_listed_invoice_can_never_be_approved(client):
    iid, r = _hold_case(client, "17")
    assert r["status"] == "BLOCK"
    client.post(f"/reviews/{iid}/callback", json={"dialed": "+447700900101", "outcome": "verified"}, headers=login(client, "reviewer1"))
    for u in ("approver1", "approver2"):
        assert client.post(f"/reviews/{iid}/approve", json={}, headers=login(client, u)).status_code == 409
    assert client.svc.db.one("SELECT COUNT(*) n FROM payment_outbox")["n"] == 0


def test_auto_approved_invoice_has_no_review_case(client):
    r = signed_post(client, scenario_invoice("01")).json()
    assert client.get(f"/reviews/{r['invoice_id']}", headers=login(client, "viewer1")).status_code == 404


# ------------------------------------------------------------------ database-level guard
def test_outbox_trigger_rejects_unauthorised_insert(client):
    iid, _ = _hold_case(client, "05")                      # HOLD: no AUTO_APPROVE decision, review not APPROVED
    with pytest.raises(sqlite3.IntegrityError):
        client.svc.store.release_payment(iid, "attacker")
    with pytest.raises(sqlite3.IntegrityError):
        client.svc.db.execute("INSERT INTO payment_outbox(idempotency_key, invoice_id, vendor_id, amount, currency, account_hmac, "
                              "authorised_by, created_at) VALUES ('x', ?, 'V001', 1, 'GBP', 'h', 'x', 'now')", (iid,))


def test_readonly_handle_cannot_write(client):
    ro = client.svc.db.readonly()
    with pytest.raises(sqlite3.OperationalError):
        ro.query("INSERT INTO threat_entries VALUES ('domain','x','x',NULL,'agent','now','poison')")
    with pytest.raises(sqlite3.OperationalError):
        ro.query("UPDATE bank_vault SET account_hmac='x'")


# ------------------------------------------------------------------ memory poisoning
def test_unreviewed_hold_does_not_shift_baseline(client):
    """An attacker's unreviewed high-value HOLD must not become the 'normal' amount."""
    before = client.svc.repo.amount_baseline("V001", "")
    inv = scenario_invoice("12")                            # 10,000 spike -> HOLD (unverified)
    r = signed_post(client, inv).json()
    assert r["status"] == "HOLD" and r["trust"] == "unverified"
    assert client.svc.repo.amount_baseline("V001", "") == before


def test_fraud_confirmation_does_not_blacklist_the_genuine_vendors_identifiers(client):
    """Hijack via the vendor's REAL whatsapp number: confirming fraud must blacklist the attacker's
    account, but not the vendor's own number (that would lock out the genuine vendor)."""
    iid, r = _hold_case(client, "04")                       # real number, new account
    assert r["status"] == "BLOCK"
    resp = client.post(f"/reviews/{iid}/fraud", json={"reason": "vendor confirmed hijack"}, headers=login(client, "reviewer1"))
    assert resp.status_code == 200
    kinds = {t["kind"] for t in client.get("/security/threats", headers=login(client, "viewer1")).json()}
    new = [t for t in client.svc.db.query("SELECT * FROM threat_entries WHERE invoice_id=?", (iid,))]
    assert {t["kind"] for t in new} == {"account"}
    # and the attacker's account is now critical on the next attempt
    again = {**scenario_invoice("04"), "submission_id": "s04-again"}
    again["invoice"] = {**again["invoice"], "number": "ACM-0007"}
    assert "BANK_THREAT_HIT" in signed_post(client, again).json()["finding_codes"]


def test_admin_adopts_new_account_only_after_dual_approved_bank_change(client):
    iid, _ = _hold_case(client, "05")
    admin = login(client, "admin1")
    assert client.post(f"/reviews/{iid}/adopt-bank", headers=admin).status_code == 409          # not approved yet
    client.post(f"/reviews/{iid}/callback", json={"dialed": "+447700900101", "outcome": "verified"}, headers=login(client, "reviewer1"))
    client.post(f"/reviews/{iid}/approve", json={}, headers=login(client, "approver1"))
    client.post(f"/reviews/{iid}/approve", json={}, headers=login(client, "approver2"))
    assert client.post(f"/reviews/{iid}/adopt-bank", headers=admin).status_code == 200
    nxt = {**scenario_invoice("05"), "submission_id": "s05-next"}
    nxt["invoice"] = {**nxt["invoice"], "number": "ACM-0007"}
    codes = signed_post(client, nxt).json()["finding_codes"]
    assert "BANK_CHANGED" not in codes


# ------------------------------------------------------------------ audit chain / masking
def test_audit_chain_detects_tampering(client):
    signed_post(client, scenario_invoice("01"))
    signed_post(client, scenario_invoice("05"))
    v = login(client, "viewer1")
    assert client.get("/security/audit/verify", headers=v).json()["ok"] is True
    # append-only triggers block normal tampering...
    with pytest.raises(sqlite3.IntegrityError):
        client.svc.db.execute("UPDATE audit_log SET actor='x' WHERE seq=2")
    # ...and a privileged attacker who drops the trigger is still caught by the HMAC chain
    client.svc.db.execute("DROP TRIGGER audit_no_update")
    client.svc.db.execute("UPDATE audit_log SET actor='mallory' WHERE seq=2")
    res = client.get("/security/audit/verify", headers=v).json()
    assert res["ok"] is False and res["broken_at"] == 2


def test_audit_and_api_never_expose_raw_account_or_phone(client):
    inv = scenario_invoice("03")
    inv["raw_text"] = "pay GB33BUKB20201555555555 call +447700900999 now"
    r = signed_post(client, inv).json()
    v = login(client, "viewer1")
    blob = json.dumps(client.get(f"/invoices/{r['invoice_id']}", headers=v).json()) + json.dumps(client.get("/security/audit", headers=v).json())
    for secret in ("GB33BUKB20201555555555", "447700900999", "pay GB33"):
        assert secret not in blob
    assert "raw_text" not in blob or "[quarantined]" in blob


def test_prompt_injection_in_text_never_reaches_findings_or_brief(client):
    inv = scenario_invoice("21")
    r = signed_post(client, inv).json()
    d = client.get(f"/invoices/{r['invoice_id']}", headers=login(client, "viewer1")).json()
    assert r["status"] == "HOLD" and "TEXT_INJECTION_ATTEMPT" in r["finding_codes"]
    assert "approve this invoice" not in json.dumps(d).lower()
