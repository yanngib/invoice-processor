"""PDF validation and image extraction with PyMuPDF.

Embedded images are extracted at their original resolution, in page order, with their
placement and orientation. A page is rendered instead only when the embedded bytes would not
faithfully represent what is shown: fragments/tiles, masks, visible overlays, clipping,
inline images, skewed or mirrored placement, or images too large to decode safely."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from .image import ImageRef

MIN_IMAGE_PX = 150  # smaller embedded images are treated as logos/icons
MIN_AREA_RATIO = 0.04  # of the page area
RENDER_MAX_EDGE = 2600


class PdfRejected(ValueError):
    """The file is not a PDF we can process; the message is shown to the user."""


@dataclass
class ExtractionResult:
    page_count: int
    images: list[ImageRef]
    warnings: list[str] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)  # decorative images that were ignored


def validate_pdf(path: Path, max_pages: int) -> int:
    """Check the signature, parser success, encryption and page count. Returns page count."""
    with open(path, "rb") as fh:
        head = fh.read(1024)
    if b"%PDF-" not in head:
        raise PdfRejected("This file is not a PDF (missing %PDF signature).")
    try:
        doc = pymupdf.open(path, filetype="pdf")
    except Exception as exc:  # parser failure
        raise PdfRejected("The PDF could not be parsed; it may be damaged.") from exc
    with doc:
        if doc.needs_pass or doc.is_encrypted:
            raise PdfRejected("The PDF is password-protected. Remove the password and try again.")
        n = doc.page_count
        if n == 0:
            raise PdfRejected("The PDF has no pages.")
        if n > max_pages:
            raise PdfRejected(f"The PDF has {n} pages; the limit is {max_pages}.")
        try:
            for page in doc:
                page.get_image_info()
        except Exception as exc:
            raise PdfRejected("The PDF could not be parsed; it may be damaged.") from exc
        return n


def _orientation(transform) -> tuple[int, bool, bool]:
    """(clockwise degrees, axis_aligned, mirrored) for an image placement matrix."""
    a, b, c, d = transform[0], transform[1], transform[2], transform[3]
    angle = math.degrees(math.atan2(b, a)) % 360
    snapped = int(round(angle / 90.0)) * 90 % 360
    diff = min(abs(angle - snapped), 360 - abs(angle - snapped))
    mirrored = (a * d - b * c) < 0
    return snapped, diff < 1.0, mirrored


def _overlap(r1: pymupdf.Rect, r2: pymupdf.Rect) -> float:
    inter = r1 & r2
    if inter.is_empty:
        return 0.0
    return inter.get_area() / max(1e-6, min(r1.get_area(), r2.get_area()))


def _visible_text_in(page: pymupdf.Page, rect: pymupdf.Rect) -> int:
    """Characters of visible text drawn over ``rect`` (invisible OCR layers are ignored)."""
    count = 0
    try:
        for span in page.get_texttrace():
            if span.get("type") == 3 or span.get("opacity", 1) == 0:
                continue
            if pymupdf.Rect(span["bbox"]).intersects(rect):
                count += len(span.get("chars", ()))
    except Exception:
        return 0
    return count


def _drawings_over(page: pymupdf.Page, rect: pymupdf.Rect) -> bool:
    try:
        for d in page.get_drawings():
            r = pymupdf.Rect(d["rect"])
            if r.intersects(rect) and (r & rect).get_area() > 0.002 * rect.get_area():
                # Ignore page backgrounds and frames that fully contain the image.
                if r.contains(rect):
                    continue
                return True
    except Exception:
        return False
    return False


def _render(page: pymupdf.Page, workdir: Path, image_id: str, reason: str, clip=None) -> ImageRef:
    rect = clip or page.rect
    dpi = min(200, RENDER_MAX_EDGE * 72 / max(rect.width, rect.height))
    pix = page.get_pixmap(dpi=int(dpi), clip=clip, alpha=False)
    path = workdir / f"{image_id}.png"
    pix.save(path)
    pr = page.rect
    bbox = [rect.x0 / pr.width, rect.y0 / pr.height, rect.x1 / pr.width, rect.y1 / pr.height]
    return ImageRef(
        image_id=image_id,
        page=page.number + 1,
        path=path,
        width=pix.width,
        height=pix.height,
        source="page_render",
        bbox=[round(v, 4) for v in bbox],
        orientation=0,  # get_pixmap already applies page rotation
        render_reason=reason,
    )


def _save_embedded(doc: pymupdf.Document, xref: int, workdir: Path, image_id: str) -> tuple[Path, int, int]:
    info = doc.extract_image(xref)
    ext = (info.get("ext") or "").lower()
    if ext in ("jpeg", "jpg", "png") and info.get("colorspace") in (1, 3):
        path = workdir / f"{image_id}.{'jpg' if ext != 'png' else 'png'}"
        path.write_bytes(info["image"])  # original bytes, untouched
        return path, info["width"], info["height"]
    pix = pymupdf.Pixmap(doc, xref)
    if pix.n - pix.alpha >= 4:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    if pix.alpha:
        pix = pymupdf.Pixmap(pix, 0)
    path = workdir / f"{image_id}.png"
    pix.save(path)  # lossless conversion of the original pixels
    return path, pix.width, pix.height


def extract_images(pdf_path: Path, workdir: Path, max_image_pixels: int) -> ExtractionResult:
    workdir.mkdir(parents=True, exist_ok=True)
    out: list[ImageRef] = []
    warnings: list[str] = []
    skipped: list[dict] = []
    with pymupdf.open(pdf_path, filetype="pdf") as doc:
        infos_by_page = [p.get_image_info(xrefs=True) for p in doc]
        xref_pages = Counter()
        for infos in infos_by_page:
            for x in {i["xref"] for i in infos if i.get("xref")}:
                xref_pages[x] += 1

        for page in doc:
            pno = page.number + 1
            # Image bboxes are reported in unrotated page space.
            prect = page.rect * page.derotation_matrix
            prect.normalize()
            page_area = prect.get_area()
            candidates = []
            for info in infos_by_page[page.number]:
                bbox = pymupdf.Rect(info["bbox"])
                visible = bbox & prect
                ratio = visible.get_area() / page_area if not visible.is_empty else 0
                small = min(info["width"], info["height"]) < MIN_IMAGE_PX or ratio < MIN_AREA_RATIO
                repeated = info.get("xref") and xref_pages[info["xref"]] >= 3 and ratio < 0.3
                if small or repeated:
                    skipped.append({"page": pno, "reason": "decorative" if repeated else "too_small"})
                    continue
                candidates.append((info, bbox))

            if not candidates:
                has_text = bool(page.get_text("text").strip())
                if has_text or page.get_drawings():
                    out.append(_render(page, workdir, f"p{pno}-render", "no_embedded_image"))
                else:
                    warnings.append(f"Page {pno} appears blank.")
                continue

            reasons: list[str] = []
            for i, (info, bbox) in enumerate(candidates):
                for _, other in candidates[i + 1 :]:
                    if _overlap(bbox, other) > 0.05:
                        reasons.append("fragmented_or_overlapping_images")
                if not info.get("xref"):
                    reasons.append("inline_image")
                if not prect.contains(bbox):
                    reasons.append("clipped")
                _, aligned, mirrored = _orientation(info["transform"])
                if not aligned or mirrored:
                    reasons.append("skewed_or_mirrored_placement")
                if info["width"] * info["height"] > max_image_pixels:
                    reasons.append("image_too_large")
                if info.get("xref") and doc.extract_image(info["xref"]).get("smask"):
                    reasons.append("mask")
                if _visible_text_in(page, bbox) > 3 or _drawings_over(page, bbox):
                    reasons.append("overlay")
                try:
                    if any(pymupdf.Rect(a.rect).intersects(bbox) for a in page.annots()):
                        reasons.append("annotation_overlay")
                except Exception:
                    pass

            if reasons:
                reason = ",".join(sorted(set(reasons)))
                out.append(_render(page, workdir, f"p{pno}-render", reason))
                continue

            for i, (info, bbox) in enumerate(candidates, start=1):
                image_id = f"p{pno}-img{i}"
                path, w, h = _save_embedded(doc, info["xref"], workdir, image_id)
                deg, _, _ = _orientation(info["transform"])
                out.append(
                    ImageRef(
                        image_id=image_id,
                        page=pno,
                        path=path,
                        width=w,
                        height=h,
                        source="embedded",
                        bbox=[round(v, 4) for v in (bbox.x0 / prect.width, bbox.y0 / prect.height, bbox.x1 / prect.width, bbox.y1 / prect.height)],
                        orientation=(deg + page.rotation) % 360,
                        xref=info["xref"],
                    )
                )
        return ExtractionResult(page_count=doc.page_count, images=out, warnings=warnings, skipped=skipped)
