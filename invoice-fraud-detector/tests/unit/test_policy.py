from pathlib import Path

import pytest

from invoiceguard.policy.engine import decide, load_policy, soft_score
from invoiceguard.schemas import Finding, FindingStatus, Outcome

POLICY = load_policy(str(Path(__file__).resolve().parents[2] / "config" / "policy.yaml"))
ALL = {"identity", "bank", "billing"}


def F(code, status=FindingStatus.flag):
    return Finding(code=code, agent="t", status=status)


def run(codes, amount=1000, completed=ALL, errors=()):
    fs = [c if isinstance(c, Finding) else F(c) for c in codes]
    return decide(POLICY, fs, set(completed), list(errors), amount)


def test_noisy_or():
    assert soft_score([]) == 0
    assert soft_score([0.5, 0.5]) == 0.75


def test_clean_auto_approves():
    assert run([]).outcome == Outcome.auto_approve


def test_one_small_soft_flag_does_not_hold():
    assert run(["BILL_SEQ_GAP"]).outcome == Outcome.auto_approve     # 0.20 < 0.25


def test_soft_score_hold_threshold():
    d = run(["BILL_SEQ_GAP", "BILL_PO_MISSING"])                    # 1-(.8*.8)=0.36
    assert d.outcome == Outcome.hold and d.soft_score == 0.36


def test_soft_score_block_threshold():
    d = run(["TEXT_BANK_CHANGE_LANGUAGE", "TEXT_URGENCY_LANGUAGE", "BILL_SEQ_GAP", "BILL_PERIOD_MISMATCH"])
    assert d.soft_score >= 0.6 and d.outcome == Outcome.block and d.rule == "soft_score_block"


def test_one_hard_flag_holds():
    d = run(["ID_AUTH_FAIL"])
    assert d.outcome == Outcome.hold and d.hard_count == 1


def test_two_hard_flags_block():
    assert run(["ID_AUTH_FAIL", "BANK_CHANGED"]).outcome == Outcome.block


def test_critical_blocks_alone():
    d = run(["BANK_THREAT_HIT"])
    assert d.outcome == Outcome.block and d.rule == "critical_flag"


def test_amount_over_limit_always_holds_even_if_clean():
    assert run([], amount=25000.01).outcome == Outcome.hold
    assert run([], amount=25000).outcome == Outcome.auto_approve    # strictly above


def test_bank_change_alone_holds_and_needs_two_approvals():
    d = run(["BANK_CHANGED"])
    assert d.outcome == Outcome.hold and d.bank_changed and d.required_approvals == 2


def test_block_needs_two_approvals_normal_hold_one():
    assert run(["ID_AUTH_FAIL", "BANK_CHANGED"]).required_approvals == 2
    assert run(["ID_AUTH_FAIL"]).required_approvals == 1


def test_unknown_evidence_is_not_clear():
    d = run([F("BILL_COLD_START", FindingStatus.unknown)])
    assert d.outcome == Outcome.hold and d.unknown_count == 1


def test_fail_closed_on_checker_error():
    d = run([], errors=[{"agent": "bank", "error": "boom"}], completed={"identity", "billing"})
    assert d.outcome == Outcome.hold and d.rule == "fail_closed"


def test_fail_closed_on_missing_checker_even_without_error_record():
    assert run([], completed={"identity", "bank"}).outcome == Outcome.hold


def test_error_never_downgrades_a_block():
    d = run(["BANK_THREAT_HIT"], errors=[{"agent": "billing", "error": "x"}], completed={"identity", "bank"})
    assert d.outcome == Outcome.block


def test_unknown_flag_code_is_treated_as_hard():
    d = run(["SOMETHING_NEW"])
    assert d.outcome == Outcome.hold and d.hard_count == 1


def test_decision_carries_policy_hash():
    d = run([])
    assert d.policy_hash == POLICY.hash and len(d.policy_hash) == 64
