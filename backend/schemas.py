"""JSON output contract (schema_version 1.0) and the structured-output models used with the
vision provider. Monetary amounts and quantities are decimal *strings*; unknown values are null."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.0"

DecimalStr = Annotated[str, Field(pattern=r"^-?\d+(\.\d+)?$")]
IsoDate = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]

ResultStatus = Literal["valid", "needs_review", "failed"]
Severity = Literal["error", "warning", "info"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- output contract


class Issue(Strict):
    code: str
    field: str | None = None
    severity: Severity
    message: str
    observed: str | None = None
    expected: str | None = None


class Check(Strict):
    name: str
    result: Literal["passed", "failed", "skipped"]
    reason: str | None = None


class Evidence(Strict):
    field: str
    page: int | None = None
    image_id: str | None = None
    bbox: list[float] | None = None  # normalized [x0, y0, x1, y1]; only when actually known
    observed_text: str | None = None
    attempt: int = 0


class Supplier(Strict):
    name: str | None = None
    address: str | None = None
    tax_id: str | None = None


class Customer(Strict):
    name: str | None = None
    address: str | None = None


class LineItem(Strict):
    description: str | None = None
    quantity: DecimalStr | None = None
    unit_price: DecimalStr | None = None
    amount: DecimalStr | None = None


class TaxLine(Strict):
    rate: DecimalStr | None = None  # percent, e.g. "20"
    base: DecimalStr | None = None
    amount: DecimalStr | None = None


class InvoiceValidation(Strict):
    status: ResultStatus
    issues: list[Issue] = []
    recovery_attempts: int = 0
    checks: list[Check] = []


class Invoice(Strict):
    source_pages: list[int]
    invoice_number: str | None = None
    invoice_date: IsoDate | None = None
    due_date: IsoDate | None = None
    supplier: Supplier = Supplier()
    customer: Customer = Customer()
    currency: str | None = None
    line_items: list[LineItem] = []
    subtotal: DecimalStr | None = None
    discount: DecimalStr | None = None
    shipping: DecimalStr | None = None
    fees: DecimalStr | None = None
    tax: DecimalStr | None = None
    tax_breakdown: list[TaxLine] = []
    total: DecimalStr | None = None
    evidence: list[Evidence] = []
    validation: InvoiceValidation


class FileResult(Strict):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    source_file: str
    page_count: int
    status: ResultStatus
    invoice_count: int
    invoices: list[Invoice]
    issues: list[Issue] = []


# --------------------------------------------------------------------------- provider I/O
# These models are sent to the vision model as structured-output schemas. They are kept
# simple (no regex constraints): values are normalised and checked in Python afterwards.


class ImageClassification(Strict):
    image_id: str
    kind: Literal["invoice", "invoice_continuation", "non_invoice", "unreadable"]
    rotation_needed: Literal[0, 90, 180, 270] = Field(
        description="Clockwise rotation that would make the text upright"
    )
    note: str | None = None


class RegionRef(Strict):
    image_id: str
    bbox_px: list[int] | None = Field(
        default=None,
        description="[x0, y0, x1, y1] in pixels of the image as you see it; only when the "
        "image holds more than one invoice, otherwise null",
    )


class InvoiceGroup(Strict):
    group_id: str
    regions: list[RegionRef] = Field(description="Image regions in reading order")
    ambiguous: bool
    ambiguity_reason: str | None = None


class IdentifyResult(Strict):
    images: list[ImageClassification]
    invoices: list[InvoiceGroup]
    warnings: list[str]


class ExtractedParty(Strict):
    name: str | None
    address: str | None
    tax_id: str | None


class ExtractedLine(Strict):
    description: str | None
    quantity: str | None
    unit_price: str | None
    amount: str | None


class ExtractedTax(Strict):
    rate: str | None
    base: str | None
    amount: str | None


class ExtractedEvidence(Strict):
    field: str = Field(description="Field path, e.g. total, supplier.name, line_items[2].amount")
    image_id: str
    observed_text: str = Field(description="Text exactly as printed on the document")


class ExtractedInvoice(Strict):
    document_type: Literal["invoice", "credit_note", "receipt", "proforma", "other"]
    invoice_number: str | None
    invoice_date: str | None = Field(description="YYYY-MM-DD only when unambiguous, else null")
    due_date: str | None = Field(description="YYYY-MM-DD only when unambiguous, else null")
    supplier: ExtractedParty
    customer: ExtractedParty
    currency: str | None = Field(description="ISO 4217 code only when printed or unambiguous")
    prices_include_tax: bool | None
    line_items: list[ExtractedLine]
    line_items_complete: bool | None = Field(
        description="false if some line items are cut off, unreadable or on a missing page"
    )
    subtotal: str | None
    discount: str | None
    shipping: str | None
    fees: str | None
    tax: str | None
    tax_breakdown: list[ExtractedTax]
    total: str | None
    evidence: list[ExtractedEvidence]
    unreadable_fields: list[str] = Field(description="Field paths present but not legible")


RecoveryActionName = Literal[
    "focused_extraction",
    "rotate",
    "crop",
    "enhance",
    "inspect_line_items",
    "inspect_totals",
    "alternate_prompt",
    "stop",
]


class RecoveryDecision(Strict):
    action: RecoveryActionName
    image_id: str | None = Field(description="Image the action applies to")
    rotate_degrees: Literal[90, 180, 270] | None
    crop_box_px: list[int] | None = Field(description="[x0, y0, x1, y1] in pixels of the image as you see it")
    enhance_mode: Literal["contrast", "sharpen", "denoise", "binarize"] | None
    fields: list[str] = Field(description="Field paths to re-extract")
    reason: str = Field(description="One short operational sentence; no document content")
