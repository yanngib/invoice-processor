"""Golden scenarios through the real LangGraph pipeline (fresh DB per scenario)."""
import json
from pathlib import Path

import pytest

from invoiceguard.evals import run_scenario

ROOT = Path(__file__).resolve().parents[2]
FILES = sorted((ROOT / "data" / "scenarios").glob("*.json"))


@pytest.mark.parametrize("f", FILES, ids=[f.stem for f in FILES])
def test_scenario(f):
    doc = json.loads(f.read_text(encoding="utf-8"))
    exp = doc["expected"]
    res = run_scenario(doc)
    codes = set(res["finding_codes"])
    assert res["status"] == exp["outcome"], (res["reasons"], codes)
    assert set(exp["must_include"]) <= codes
    assert not (set(exp["must_exclude"]) & codes)
    assert res["chain_ok"]
    if exp["outcome"] == "AUTO_APPROVE":
        assert res["payment"] == "PENDING"
    else:
        assert res["payment"] is None, "a held/blocked invoice must never reach the payment outbox"


@pytest.mark.parametrize("failing", ["identity", "bank", "billing"])
def test_checker_crash_fails_closed(failing):
    doc = json.loads((ROOT / "data" / "scenarios" / "01_legit_email.json").read_text(encoding="utf-8"))
    doc["inject_failure"] = failing
    res = run_scenario(doc)
    assert res["status"] == "HOLD" and res["rule"] == "fail_closed"
    assert res["payment"] is None


def test_checker_timeout_fails_closed(svc):
    import time

    from invoiceguard.schemas import InvoiceIn
    svc.deps.checker_timeout_s = 0.2
    svc.deps.checkers["identity"] = lambda ctx: time.sleep(1.0)
    doc = json.loads((ROOT / "data" / "scenarios" / "01_legit_email.json").read_text(encoding="utf-8"))
    res = svc.submit(InvoiceIn.model_validate(doc["invoice"]))
    assert res["status"] == "HOLD" and res["payment"] is None
