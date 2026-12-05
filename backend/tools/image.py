"""Image transforms (rotate / crop / enhance) and encoding for the vision model.

Originals are never modified: every transform writes a new derived file and returns its
transformation metadata. Enhancement can improve legibility but never restores detail that
is not in the source pixels, and upsampling is never presented as doing so."""

from __future__ import annotations

import base64
import math
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

# High-resolution vision tier (Claude 4.7 and later).
MODEL_MAX_EDGE = 2576
MODEL_MAX_TOKENS = 4784
MIN_CROP_PX = 32


@dataclass
class ImageRef:
    image_id: str
    page: int  # 1-based
    path: Path
    width: int
    height: int
    source: str  # "embedded" | "page_render" | "derived"
    bbox: list[float] | None = None  # normalized placement on the page
    orientation: int = 0  # clockwise degrees needed to show the image as displayed on the page
    xref: int | None = None
    derived_from: str | None = None
    transform: dict = field(default_factory=dict)
    render_reason: str | None = None

    def meta(self) -> dict:
        return {
            "image_id": self.image_id,
            "page": self.page,
            "width": self.width,
            "height": self.height,
            "source": self.source,
            "bbox": self.bbox,
            "orientation": self.orientation,
            "derived_from": self.derived_from,
            "transform": self.transform or None,
            "render_reason": self.render_reason,
        }


def load(path: Path) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"cannot decode image {path.name}")
    return img


def save(img: np.ndarray, path: Path) -> None:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise ValueError("cannot encode image")
    path.write_bytes(buf.tobytes())


def rotate(img: np.ndarray, degrees: int) -> np.ndarray:
    degrees %= 360
    if degrees == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if degrees == 180:
        return cv2.rotate(img, cv2.ROTATE_180)
    if degrees == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    if degrees == 0:
        return img
    raise ValueError("rotation must be a multiple of 90 degrees")


def clamp_box(box: list[int], width: int, height: int) -> list[int] | None:
    """Clamp an [x0, y0, x1, y1] box to the image; None if it is degenerate or too small."""
    if len(box) != 4:
        return None
    x0, y0, x1, y1 = (int(v) for v in box)
    x0, x1 = sorted((max(0, min(width, x0)), max(0, min(width, x1))))
    y0, y1 = sorted((max(0, min(height, y0)), max(0, min(height, y1))))
    if x1 - x0 < MIN_CROP_PX or y1 - y0 < MIN_CROP_PX:
        return None
    return [x0, y0, x1, y1]


def crop(img: np.ndarray, box: list[int]) -> np.ndarray:
    x0, y0, x1, y1 = box
    return img[y0:y1, x0:x1].copy()


def enhance(img: np.ndarray, mode: str) -> np.ndarray:
    if mode == "contrast":
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)
        l = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(l)
        return cv2.cvtColor(cv2.merge((l, a, b)), cv2.COLOR_LAB2BGR)
    if mode == "sharpen":
        blur = cv2.GaussianBlur(img, (0, 0), 2.0)
        return cv2.addWeighted(img, 1.6, blur, -0.6, 0)
    if mode == "denoise":
        return cv2.fastNlMeansDenoisingColored(img, None, 7, 7, 7, 21)
    if mode == "binarize":
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)
        return cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR)
    raise ValueError(f"unknown enhance mode {mode!r}")


def resized_size(width: int, height: int, max_edge: int = MODEL_MAX_EDGE, max_tokens: int = MODEL_MAX_TOKENS) -> tuple[int, int]:
    """Largest aspect-preserving size the vision model processes without resizing."""

    def fits(w: int, h: int) -> bool:
        return (
            math.ceil(w / 28) * 28 <= max_edge
            and math.ceil(h / 28) * 28 <= max_edge
            and math.ceil(w / 28) * math.ceil(h / 28) <= max_tokens
        )

    if fits(width, height):
        return width, height
    if height > width:
        h, w = resized_size(height, width, max_edge, max_tokens)
        return w, h
    aspect = width / height
    lo, hi = 1, width
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            lo = mid
        else:
            hi = mid
    return lo, max(round(lo / aspect), 1)


@dataclass
class ModelImage:
    """An image as sent to the model. ``scale`` maps model pixels back to source pixels."""

    image_id: str
    media_type: str
    data_b64: str
    width: int
    height: int
    scale: float
    label: str


def for_model(ref: ImageRef, img: np.ndarray | None = None, label: str | None = None) -> ModelImage:
    img = load(ref.path) if img is None else img
    h, w = img.shape[:2]
    nw, nh = resized_size(w, h)
    if (nw, nh) != (w, h):
        img = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise ValueError("cannot encode image for the model")
    return ModelImage(
        image_id=ref.image_id,
        media_type="image/jpeg",
        data_b64=base64.standard_b64encode(buf.tobytes()).decode("ascii"),
        width=nw,
        height=nh,
        scale=w / nw,
        label=label or f"image_id={ref.image_id} (page {ref.page}, {nw}x{nh}px)",
    )


def upright(ref: ImageRef, workdir: Path) -> ImageRef:
    """Derived copy rotated to the orientation it is displayed at on the page."""
    if ref.orientation % 360 == 0:
        return ref
    img = rotate(load(ref.path), ref.orientation)
    return derive(ref, img, workdir, "display_orientation", {"rotate": ref.orientation})


def derive(parent: ImageRef, img: np.ndarray, workdir: Path, op: str, params: dict) -> ImageRef:
    root = parent.derived_from or parent.image_id
    n = 1
    while (workdir / f"{root}-d{n}.png").exists():
        n += 1
    image_id = f"{root}-d{n}"
    path = workdir / f"{image_id}.png"
    save(img, path)
    h, w = img.shape[:2]
    return ImageRef(
        image_id=image_id,
        page=parent.page,
        path=path,
        width=w,
        height=h,
        source="derived",
        bbox=parent.bbox,
        derived_from=root,
        transform={"op": op, "params": params, "parent": parent.image_id},
    )
