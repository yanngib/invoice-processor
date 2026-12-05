"""Shared helpers for checker agents. Checkers are deterministic, read-only, and return
Findings that carry STRUCTURED, SANITISED evidence only."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..memory.readrepo import ReadRepo
from ..policy.engine import Policy
from ..quarantine.identifiers import sanitize_evidence_str
from ..schemas import Finding, FindingStatus, NormalizedInvoice, VendorProfile


@dataclass
class CheckContext:
    inv: NormalizedInvoice
    invoice_id: str
    vendor: VendorProfile | None
    vendor_id: str | None
    repo: ReadRepo
    policy: Policy
    pepper: str


@dataclass
class CheckResult:
    agent: str
    findings: list[Finding] = field(default_factory=list)
    checks_run: list[str] = field(default_factory=list)


def clean(evidence: dict[str, Any]) -> dict[str, Any]:
    """Sanitise every string in evidence (some originate from the attacker)."""
    out: dict[str, Any] = {}
    for k, v in evidence.items():
        if isinstance(v, str):
            out[k] = sanitize_evidence_str(v)
        elif isinstance(v, (list, tuple)):
            out[k] = [sanitize_evidence_str(x) if isinstance(x, str) else x for x in v]
        else:
            out[k] = v
    return out


def flag(agent: str, code: str, message: str, **evidence: Any) -> Finding:
    return Finding(code=code, agent=agent, status=FindingStatus.flag, message=message, evidence=clean(evidence))


def unknown(agent: str, code: str, message: str, **evidence: Any) -> Finding:
    return Finding(code=code, agent=agent, status=FindingStatus.unknown, message=message, evidence=clean(evidence))
