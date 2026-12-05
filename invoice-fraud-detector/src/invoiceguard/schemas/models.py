"""Pydantic models: the inbound invoice contract and the internal findings/decision types.

`InvoiceIn` is our proposed contract for the extractor's JSON. `raw_text` is the only
free-text field and is QUARANTINED: only quarantine.text_signals ever reads it.
"""
from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "Channel", "AuthResult", "Sender", "EmailAuth", "InvoiceBody", "BankDetails", "InvoiceIn",
    "Severity", "FindingStatus", "Finding", "Outcome", "PolicyDecision", "NormalizedInvoice",
    "TextSignals", "InvestigationBrief", "VendorProfile",
]

Channel = Literal["email", "whatsapp", "sms", "portal"]
AuthResult = Literal["pass", "fail", "softfail", "neutral", "none", "temperror", "permerror"]


class Sender(BaseModel):
    model_config = ConfigDict(extra="ignore")
    address: Optional[str] = None        # email address (email channel)
    display_name: Optional[str] = None
    reply_to: Optional[str] = None
    phone: Optional[str] = None          # sender number (whatsapp/sms)


class EmailAuth(BaseModel):
    model_config = ConfigDict(extra="ignore")
    spf: Optional[AuthResult] = None
    dkim: Optional[AuthResult] = None
    dmarc: Optional[AuthResult] = None


class InvoiceBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    number: str
    date: date
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    currency: str = Field(min_length=3, max_length=3)
    amount: float = Field(gt=0)
    po_number: Optional[str] = None


class BankDetails(BaseModel):
    model_config = ConfigDict(extra="ignore")
    iban: Optional[str] = None
    account_number: Optional[str] = None
    bic: Optional[str] = None
    account_holder: Optional[str] = None
    bank_name: Optional[str] = None


class InvoiceIn(BaseModel):
    """Inbound invoice as produced by the (separate) extraction step."""
    model_config = ConfigDict(extra="ignore")
    submission_id: str
    idempotency_key: Optional[str] = None
    vendor_id: Optional[str] = None      # CLAIMED vendor id (untrusted)
    vendor_name: Optional[str] = None
    channel: Channel
    received_at: datetime
    sender: Sender = Field(default_factory=Sender)
    email_auth: Optional[EmailAuth] = None
    invoice: InvoiceBody
    bank: BankDetails = Field(default_factory=BankDetails)
    extraction_confidence: Optional[float] = Field(default=None, ge=0, le=1)
    raw_text: Optional[str] = Field(default=None, max_length=20000)  # QUARANTINED


class TextSignals(BaseModel):
    """Boolean signals derived from raw_text. The only thing downstream code sees."""
    urgency: bool = False
    bank_change: bool = False
    injection_attempt: bool = False


class NormalizedInvoice(BaseModel):
    """InvoiceIn with raw_text removed and identifiers canonicalised."""
    submission_id: str
    idempotency_key: str
    claimed_vendor_id: Optional[str]
    vendor_name: Optional[str]
    channel: Channel
    received_at: datetime
    sender_email: Optional[str] = None
    sender_domain: Optional[str] = None
    sender_display_name: Optional[str] = None
    reply_to_email: Optional[str] = None
    reply_to_domain: Optional[str] = None
    sender_phone: Optional[str] = None
    email_auth: Optional[EmailAuth] = None
    number: str
    invoice_date: date
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    currency: str
    amount: float
    po_number: Optional[str] = None
    account_hmac: Optional[str] = None
    account_last4: Optional[str] = None
    account_kind: Optional[Literal["iban", "account"]] = None
    iban_valid: Optional[bool] = None
    account_country: Optional[str] = None
    bic: Optional[str] = None
    bic_country: Optional[str] = None
    account_holder: Optional[str] = None
    extraction_confidence: Optional[float] = None
    text_signals: TextSignals = Field(default_factory=TextSignals)


class Severity(str, Enum):
    critical = "critical"
    hard = "hard"
    soft = "soft"


class FindingStatus(str, Enum):
    flag = "FLAG"
    unknown = "UNKNOWN"   # required evidence missing -> unknown is NOT clear -> HOLD


class Finding(BaseModel):
    code: str
    agent: str
    status: FindingStatus = FindingStatus.flag
    message: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)   # structured + sanitised only
    # filled by the policy engine, never by the agents:
    severity: Optional[Severity] = None
    weight: Optional[float] = None


class Outcome(str, Enum):
    auto_approve = "AUTO_APPROVE"
    hold = "HOLD"
    block = "BLOCK"


class PolicyDecision(BaseModel):
    outcome: Outcome
    rule: str
    reasons: list[str]
    soft_score: float
    hard_count: int
    critical_count: int
    unknown_count: int
    policy_version: str
    policy_hash: str
    findings: list[Finding]
    errors: list[dict[str, Any]] = Field(default_factory=list)
    bank_changed: bool = False
    required_approvals: int = 1


class InvestigationBrief(BaseModel):
    source: Literal["llm", "template"]
    summary: str
    suspicion_ranking: list[str]
    verify_steps: list[str]
    callback_script: str
    callback_number: Optional[str]      # ALWAYS overwritten from the vendor profile
    questions: list[str]
    steps_used: int = 0
    tokens_used: int = 0
    notes: list[str] = Field(default_factory=list)


class VendorProfile(BaseModel):
    vendor_id: str
    legal_name: str
    country: str
    contact_phone: str                 # onboarding callback number (E.164)
    contact_email: Optional[str] = None
    domains: list[str]
    phones: list[str] = Field(default_factory=list)   # known sender numbers (E.164)
    channels: list[str]
    currency: str
    cadence: Literal["monthly", "adhoc"] = "monthly"
    window_start_day: int = 1
    window_end_day: int = 10
    requires_po: bool = False
    invoice_prefix: Optional[str] = None
    status: Literal["active", "suspended"] = "active"
