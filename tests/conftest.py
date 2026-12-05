from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
import pymupdf
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.config import Settings  # noqa: E402
from backend.schemas import (  # noqa: E402
    ExtractedEvidence, ExtractedInvoice, ExtractedLine, ExtractedParty, IdentifyResult,
    ImageClassification, InvoiceGroup, RecoveryDecision, RegionRef,
)


def scan_image(lines: list[str], size=(1200, 1600), noise=True) -> bytes:
    """A synthetic 'photographed' invoice as JPEG bytes."""
    w, h = size
    img = np.full((h, w, 3), 245, np.uint8)
    for i, t in enumerate(lines):
        cv2.putText(img, t, (60, 120 + i * 70), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (30, 30, 30), 3)
    if noise:
        rng = np.random.default_rng(0)
        img = np.clip(img.astype(np.int16) + rng.integers(-12, 12, img.shape), 0, 255).astype(np.uint8)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    assert ok
    return buf.tobytes()


def make_pdf(path: Path, pages: list[list[bytes]], overlay_text: str | None = None, logo: bytes | None = None,
             rotate_image: int = 0, encrypt: bool = False) -> Path:
    doc = pymupdf.open()
    for imgs in pages:
        page = doc.new_page(width=595, height=842)
        if logo:
            page.insert_image(pymupdf.Rect(20, 20, 60, 60), stream=logo)
        n = len(imgs)
        for i, data in enumerate(imgs):
            top = 80 + i * (720 / n)
            page.insert_image(pymupdf.Rect(40, top, 555, top + 720 / n - 10), stream=data, rotate=rotate_image)
        if overlay_text:
            page.insert_text((100, 400), overlay_text, fontsize=24, color=(1, 0, 0))
    kw = {}
    if encrypt:
        kw = dict(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
    doc.save(path, **kw)
    return path


INVOICE_LINES = ["INVOICE INV-042", "Date 2026-12-01", "ABC Consulting", "Consulting 8 x 100.00 = 800.00",
                 "Subtotal 800.00", "Tax 64.00", "Total USD 864.00"]


@pytest.fixture
def settings() -> Settings:
    return Settings(provider="fake", max_concurrent_jobs=2, max_recovery_attempts=3, _env_file=None)


@pytest.fixture
def simple_pdf(tmp_path) -> Path:
    return make_pdf(tmp_path / "invoice_001.pdf", [[scan_image(INVOICE_LINES)]])


def ev(field, text, image_id="p1-img1"):
    return ExtractedEvidence(field=field, image_id=image_id, observed_text=text)


def extracted(total="864.00", tax="64.00", evidence_total=True, **over) -> ExtractedInvoice:
    data = dict(
        document_type="invoice",
        invoice_number="INV-042",
        invoice_date="2026-12-01",
        due_date=None,
        supplier=ExtractedParty(name="ABC Consulting", address=None, tax_id=None),
        customer=ExtractedParty(name="XYZ Corporation", address=None, tax_id=None),
        currency="USD",
        prices_include_tax=False,
        line_items=[ExtractedLine(description="Consulting", quantity="8", unit_price="100.00", amount="800.00")],
        line_items_complete=True,
        subtotal="800.00", discount=None, shipping=None, fees=None,
        tax=tax, tax_breakdown=[], total=total,
        evidence=[ev("invoice_number", "INV-042"), ev("subtotal", "800.00"), ev("tax", tax or "")]
        + ([ev("total", total)] if evidence_total and total else []),
        unreadable_fields=[],
    )
    data.update(over)
    return ExtractedInvoice(**data)


def identify_all(image_ids: list[str], groups: list[list[str]] | None = None, kinds: dict | None = None, ambiguous=False):
    kinds = kinds or {}
    groups = groups if groups is not None else [image_ids]
    return IdentifyResult(
        images=[ImageClassification(image_id=i, kind=kinds.get(i, "invoice"), rotation_needed=0, note=None) for i in image_ids],
        invoices=[InvoiceGroup(group_id=f"inv{n + 1}", regions=[RegionRef(image_id=i) for i in g], ambiguous=ambiguous,
                               ambiguity_reason="pages may be separate invoices" if ambiguous else None)
                  for n, g in enumerate(groups)],
        warnings=[],
    )


class FakeProvider:
    """Scripted provider: ``extracts`` and ``decisions`` are consumed in order."""

    def __init__(self, identify=None, extracts=None, decisions=None, identify_fn=None):
        self._identify = identify
        self.identify_fn = identify_fn
        self.extracts = list(extracts or [])
        self.decisions = list(decisions or [])
        self.calls: list[tuple] = []

    def identify(self, images):
        self.calls.append(("identify", [i.image_id for i in images]))
        if self.identify_fn:
            return self.identify_fn(images)
        return self._identify or identify_all([i.image_id for i in images])

    def extract(self, images, fields=None, previous=None, issues=None, alternate=False):
        self.calls.append(("extract", [i.image_id for i in images], fields, alternate))
        item = self.extracts.pop(0) if len(self.extracts) > 1 else self.extracts[0]
        if isinstance(item, Exception):
            raise item
        return item

    def decide(self, images, values, issues, history):
        self.calls.append(("decide", [i["code"] for i in issues], len(history)))
        d = self.decisions.pop(0) if len(self.decisions) > 1 else self.decisions[0]
        return d


def decision(action="inspect_totals", fields=("total",), **kw) -> RecoveryDecision:
    base = dict(action=action, image_id="p1-img1", rotate_degrees=None, crop_box_px=None, enhance_mode=None,
                fields=list(fields), reason="re-read totals")
    base.update(kw)
    return RecoveryDecision(**base)
