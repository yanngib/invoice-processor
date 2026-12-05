"""Policy engine: plain rules decide. No LLM, no I/O, deterministic and explainable.

Order of evaluation:
  1. critical flag | >= block_hard_count hard flags | soft score >= block_soft_score  -> BLOCK
  2. checker error / missing checker                                                   -> HOLD (fail-closed)
  3. 1 hard flag | soft >= hold_soft_score | amount > hold_amount | bank changed
     | any UNKNOWN (required evidence missing, incl. cold start)                       -> HOLD
  4. otherwise                                                                         -> AUTO_APPROVE

BLOCK is evaluated before fail-closed because both stop payment and BLOCK carries more
information; a failing checker can never turn a BLOCK into an approval.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ..schemas import Finding, FindingStatus, Outcome, PolicyDecision, Severity


@dataclass(frozen=True)
class Policy:
    version: str
    hash: str
    raw: dict[str, Any]

    @property
    def thresholds(self) -> dict[str, Any]:
        return self.raw["thresholds"]

    def cfg(self, section: str) -> dict[str, Any]:
        return self.raw.get(section, {})

    @property
    def required_checkers(self) -> list[str]:
        return list(self.raw.get("required_checkers", ["identity", "bank", "billing"]))


def load_policy(path: str) -> Policy:
    data = Path(path).read_bytes()
    raw = yaml.safe_load(data)
    return Policy(version=str(raw["version"]), hash=hashlib.sha256(data).hexdigest(), raw=raw)


def classify(policy: Policy, f: Finding) -> Finding:
    """Attach severity/weight from policy. Unknown codes are HARD (fail-safe)."""
    spec = policy.raw.get("flags", {}).get(f.code)
    sev = Severity(spec["severity"]) if spec else Severity.hard
    weight = float(spec.get("weight", 0.0)) if spec and sev == Severity.soft else None
    return f.model_copy(update={"severity": sev, "weight": weight})


def soft_score(weights: list[float]) -> float:
    """Noisy-OR: 1 - prod(1 - w)."""
    return round(1.0 - math.prod(1.0 - w for w in weights), 4) if weights else 0.0


def decide(policy: Policy, findings: list[Finding], completed: set[str],
           errors: list[dict[str, Any]], amount: float) -> PolicyDecision:
    th = policy.thresholds
    classified = [classify(policy, f) for f in findings]
    flags = [f for f in classified if f.status == FindingStatus.flag]
    unknowns = [f for f in classified if f.status == FindingStatus.unknown]
    crit = [f for f in flags if f.severity == Severity.critical]
    hard = [f for f in flags if f.severity == Severity.hard]
    soft = [f for f in flags if f.severity == Severity.soft]
    score = soft_score([f.weight or 0.0 for f in soft])
    bank_changed = any(f.code == "BANK_CHANGED" for f in flags)
    missing = [c for c in policy.required_checkers if c not in completed]

    reasons: list[str] = []
    outcome, rule = Outcome.auto_approve, "clean"

    if crit:
        outcome, rule = Outcome.block, "critical_flag"
        reasons += [f"critical: {f.code}" for f in crit]
    elif len(hard) >= th["block_hard_count"]:
        outcome, rule = Outcome.block, "multiple_hard_flags"
        reasons += [f"hard: {f.code}" for f in hard]
    elif score >= th["block_soft_score"]:
        outcome, rule = Outcome.block, "soft_score_block"
        reasons.append(f"soft score {score} >= {th['block_soft_score']}")
        reasons += [f"soft: {f.code}({f.weight})" for f in soft]
    elif errors or missing:
        outcome, rule = Outcome.hold, "fail_closed"
        reasons += [f"checker error: {e.get('agent')}: {e.get('error')}" for e in errors]
        reasons += [f"checker missing: {c}" for c in missing]
    else:
        if hard:
            reasons += [f"hard: {f.code}" for f in hard]
        if score >= th["hold_soft_score"]:
            reasons.append(f"soft score {score} >= {th['hold_soft_score']}")
            reasons += [f"soft: {f.code}({f.weight})" for f in soft]
        if amount > th["hold_amount"]:
            reasons.append(f"amount {amount:,.2f} > {th['hold_amount']:,}")
        if bank_changed and not hard:
            reasons.append("bank details changed")
        if unknowns:
            reasons += [f"unknown evidence: {f.code}" for f in unknowns]
        if reasons:
            outcome, rule = Outcome.hold, "hold_rule"

    needs_two = outcome == Outcome.block or bank_changed
    rc = policy.cfg("review")
    required = rc.get("approvals_bank_change_or_block", 2) if needs_two else rc.get("approvals_normal", 1)

    return PolicyDecision(
        outcome=outcome, rule=rule, reasons=reasons, soft_score=score, hard_count=len(hard),
        critical_count=len(crit), unknown_count=len(unknowns), policy_version=policy.version,
        policy_hash=policy.hash, findings=classified, errors=errors, bank_changed=bank_changed,
        required_approvals=int(required),
    )
