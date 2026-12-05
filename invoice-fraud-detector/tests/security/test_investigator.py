"""Investigator guard rails, tested with a fake Anthropic client (no network)."""
from types import SimpleNamespace as NS

import pytest

from invoiceguard.agents.investigator import Investigator
from invoiceguard.schemas import InvoiceIn
from invoiceguard.services import build_services
from conftest import load_scenario, make_settings
from invoiceguard.seed import seed_vendors

ROOT_DATA = None


def tool_use(name, input_=None, id_="t1"):
    return NS(type="tool_use", name=name, input=input_ or {}, id=id_)


class FakeClient:
    """Plays back a list of responses; records every call."""

    def __init__(self, script, tokens=100):
        self.script, self.calls, self.tokens = list(script), [], tokens
        self.messages = NS(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        content = self.script.pop(0)
        return NS(content=content, usage=NS(input_tokens=self.tokens, output_tokens=self.tokens), stop_reason="tool_use")


GOOD = {"summary": "Bank changed on WhatsApp.", "suspicion_ranking": ["Bank account changed"],
        "verify_steps": ["Call vendor"], "questions": ["Did you change bank?"]}


def make_svc(tmp_path, client, **settings_kw):
    st = make_settings(tmp_path)
    for k, v in settings_kw.items():
        setattr(st, k, v)
    st.anthropic_api_key = "fake"
    s = build_services(st, investigator_client=client)
    from conftest import ROOT
    seed_vendors(s, str(ROOT / "data" / "seed_vendors.json"))
    return s


def run_hold(s):
    return s.submit(InvoiceIn.model_validate(load_scenario("05")["invoice"]))


def brief_of(s, res):
    import json
    return json.loads(s.db.one("SELECT brief_json FROM decisions WHERE invoice_id=?", (res["invoice_id"],))["brief_json"])


def test_no_api_key_uses_template(svc):
    res = run_hold(svc)
    b = brief_of(svc, res)
    assert res["status"] == "HOLD" and b["source"] == "template"
    assert b["callback_number"] == "+447700900101" and "onboarding" in b["callback_script"].lower()
    assert b["suspicion_ranking"] and b["verify_steps"]


def test_llm_path_uses_read_only_tools_then_submit(tmp_path):
    fc = FakeClient([[tool_use("get_vendor_profile")], [tool_use("get_invoice_history", {"limit": 3})], [tool_use("submit_brief", GOOD)]])
    s = make_svc(tmp_path, fc)
    b = brief_of(s, run_hold(s))
    assert b["source"] == "llm" and b["steps_used"] == 3
    # the model only ever received structured findings, never raw text, and had exactly 4 tools
    assert {t["name"] for t in fc.calls[0]["tools"]} == {"get_vendor_profile", "get_invoice_history", "get_open_pos", "submit_brief"}
    assert "findings_json" in fc.calls[0]["messages"][0]["content"]


def test_callback_number_is_overwritten_even_if_model_injects_one(tmp_path):
    evil = {**GOOD, "summary": "Call +44 7700 900999 now", "verify_steps": ["Phone 00447700900999 or mail evil@x.io https://evil.io"],
            "callback_number": "+447700900999"}
    s = make_svc(tmp_path, FakeClient([[tool_use("submit_brief", evil)]]))
    b = brief_of(s, run_hold(s))
    blob = str(b)
    assert b["callback_number"] == "+447700900101"
    assert "900999" not in blob and "evil" not in blob


def test_disallowed_tool_falls_back_to_template(tmp_path):
    s = make_svc(tmp_path, FakeClient([[tool_use("approve_payment", {"invoice_id": "x"})]]))
    res = run_hold(s)
    b = brief_of(s, res)
    assert b["source"] == "template" and any("PermissionError" in n for n in b["notes"])
    assert res["status"] == "HOLD" and res["payment"] is None      # and it certainly did not approve anything


def test_step_budget_enforced(tmp_path):
    fc = FakeClient([[tool_use("get_open_pos")]] * 10)
    s = make_svc(tmp_path, fc, investigator_max_steps=2)
    b = brief_of(s, run_hold(s))
    assert b["source"] == "template" and len(fc.calls) == 2


def test_token_budget_enforced(tmp_path):
    fc = FakeClient([[tool_use("get_open_pos")]] * 10, tokens=5000)
    s = make_svc(tmp_path, fc, investigator_max_tokens=6000)
    b = brief_of(s, run_hold(s))
    assert b["source"] == "template" and len(fc.calls) == 1


def test_api_error_falls_back_to_template(tmp_path):
    class Boom:
        messages = NS(create=lambda **kw: (_ for _ in ()).throw(RuntimeError("api down")))
    s = make_svc(tmp_path, Boom())
    assert brief_of(s, run_hold(s))["source"] == "template"


def test_investigator_only_runs_on_hold(tmp_path):
    fc = FakeClient([[tool_use("submit_brief", GOOD)]])
    s = make_svc(tmp_path, fc)
    s.submit(InvoiceIn.model_validate(load_scenario("01")["invoice"]))       # AUTO_APPROVE
    s.submit(InvoiceIn.model_validate(load_scenario("17")["invoice"]))       # BLOCK
    assert fc.calls == []
