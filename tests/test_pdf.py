import pytest

from conftest import INVOICE_LINES, make_pdf, scan_image
from backend.tools.pdf import PdfRejected, extract_images, validate_pdf


def test_single_embedded_scan_is_extracted_at_original_resolution(tmp_path):
    data = scan_image(INVOICE_LINES)
    pdf = make_pdf(tmp_path / "a.pdf", [[data]])
    assert validate_pdf(pdf, 50) == 1
    res = extract_images(pdf, tmp_path / "img", 60_000_000)
    assert len(res.images) == 1
    ref = res.images[0]
    assert (ref.image_id, ref.page, ref.source, ref.width, ref.height) == ("p1-img1", 1, "embedded", 1200, 1600)
    assert ref.path.read_bytes() == data  # original bytes untouched
    assert ref.bbox and 0 <= ref.bbox[0] < ref.bbox[2] <= 1


def test_logo_is_ignored_and_multiple_pages_in_order(tmp_path):
    logo = scan_image(["LOGO"], size=(80, 80), noise=False)
    pdf = make_pdf(tmp_path / "b.pdf", [[scan_image(["page one"])], [scan_image(["page two"])]], logo=logo)
    res = extract_images(pdf, tmp_path / "img", 60_000_000)
    assert [(i.image_id, i.page) for i in res.images] == [("p1-img1", 1), ("p2-img1", 2)]
    assert len(res.skipped) == 2


def test_two_invoices_on_one_page(tmp_path):
    pdf = make_pdf(tmp_path / "c.pdf", [[scan_image(["A"]), scan_image(["B"])]])
    res = extract_images(pdf, tmp_path / "img", 60_000_000)
    assert [i.image_id for i in res.images] == ["p1-img1", "p1-img2"]


def test_visible_overlay_forces_page_render(tmp_path):
    pdf = make_pdf(tmp_path / "d.pdf", [[scan_image(INVOICE_LINES)]], overlay_text="PAID")
    res = extract_images(pdf, tmp_path / "img", 60_000_000)
    assert len(res.images) == 1 and res.images[0].source == "page_render"
    assert "overlay" in res.images[0].render_reason


def test_rotated_placement_records_orientation(tmp_path):
    pdf = make_pdf(tmp_path / "e.pdf", [[scan_image(INVOICE_LINES)]], rotate_image=90)
    res = extract_images(pdf, tmp_path / "img", 60_000_000)
    assert res.images[0].source == "embedded"
    assert res.images[0].orientation in (90, 270)


def test_oversized_image_falls_back_to_render(tmp_path):
    pdf = make_pdf(tmp_path / "f.pdf", [[scan_image(INVOICE_LINES)]])
    res = extract_images(pdf, tmp_path / "img", max_image_pixels=1000)
    assert res.images[0].source == "page_render" and "image_too_large" in res.images[0].render_reason


def test_rejections(tmp_path):
    bad = tmp_path / "x.pdf"
    bad.write_bytes(b"hello")
    with pytest.raises(PdfRejected, match="not a PDF"):
        validate_pdf(bad, 50)
    broken = tmp_path / "y.pdf"
    broken.write_bytes(b"%PDF-1.7\n garbage garbage")
    with pytest.raises(PdfRejected):
        validate_pdf(broken, 50)
    enc = make_pdf(tmp_path / "z.pdf", [[scan_image(["x"])]], encrypt=True)
    with pytest.raises(PdfRejected, match="password"):
        validate_pdf(enc, 50)
    many = make_pdf(tmp_path / "m.pdf", [[scan_image(["x"])]] * 3)
    with pytest.raises(PdfRejected, match="limit is 2"):
        validate_pdf(many, 2)
