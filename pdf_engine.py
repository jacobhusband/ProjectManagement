"""Shared PDF engine built on pypdf (structure/merge/write) + lazy pypdfium2 (render/text/geometry).

Replaces PyMuPDF (fitz) to cut ~30 MB from the desktop bundle. Functions that only
inspect structure, merge pages, or generate simple overlays stay pure pypdf so the
CLI helper (acies-pdf-tools.exe) never has to import PDFium.
"""
from __future__ import annotations

import ctypes
import io
import math
import os
import re
import tempfile
import zlib
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

from pypdf import PdfReader, PdfWriter, Transformation
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    RectangleObject,
    StreamObject,
)


def _load_pdfium():
    import pypdfium2 as pdfium
    return pdfium


def _load_pdfium_raw():
    import pypdfium2.raw as pdfium_c
    return pdfium_c


def _load_pil():
    from PIL import Image
    return Image


# ---------------------------------------------------------------------------
# Metadata & structure (pure pypdf)
# ---------------------------------------------------------------------------

def page_count(path) -> int:
    reader = PdfReader(str(path))
    return len(reader.pages)


def is_encrypted(path) -> bool:
    reader = PdfReader(str(path))
    return bool(reader.is_encrypted)


def get_ocg_count(path) -> int:
    reader = PdfReader(str(path))
    root = reader.trailer.get("/Root")
    if root is None:
        return 0
    root_obj = root.get_object()
    oc_props = root_obj.get("/OCProperties")
    if oc_props is None:
        return 0
    oc_obj = oc_props.get_object()
    ocgs = oc_obj.get("/OCGs")
    if ocgs is None:
        return 0
    ocgs_obj = ocgs.get_object()
    return len(ocgs_obj) if hasattr(ocgs_obj, "__len__") else 0


def has_ocgs(path) -> bool:
    return get_ocg_count(path) > 0


def has_ocproperties(path) -> bool:
    reader = PdfReader(str(path))
    root = reader.trailer.get("/Root")
    if root is None:
        return False
    return "/OCProperties" in root.get_object()


def strip_ocgs(pdf_path) -> int:
    """Remove /OCProperties from the PDF catalog in place; return prior OCG count."""
    pdf_path = str(pdf_path)
    if not os.path.isfile(pdf_path):
        raise FileNotFoundError(f"PDF not found: {pdf_path}")
    reader = PdfReader(pdf_path)
    ocg_count = get_ocg_count(pdf_path)
    has_props = has_ocproperties(pdf_path)
    if ocg_count == 0 and not has_props:
        return 0

    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    if "/OCProperties" in writer._root_object:
        del writer._root_object["/OCProperties"]

    output_dir = os.path.dirname(os.path.abspath(pdf_path)) or "."
    fd, temp_path = tempfile.mkstemp(prefix=".strip-pdf-layers-", suffix=".pdf", dir=output_dir)
    os.close(fd)
    try:
        with open(temp_path, "wb") as fh:
            writer.write(fh)
        remaining = get_ocg_count(temp_path)
        if remaining or has_ocproperties(temp_path):
            raise RuntimeError(f"PDF layer cleanup verification failed: {remaining} layer(s) remain.")
        os.replace(temp_path, pdf_path)
        temp_path = ""
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
    return ocg_count


def _page_dimensions(page) -> Tuple[float, float]:
    box = page.cropbox if page.cropbox is not None else page.mediabox
    w = abs(float(box.width))
    h = abs(float(box.height))
    rot = int(page.get("/Rotate") or 0) % 360
    if rot in (90, 270):
        return h, w
    return w, h


def get_page_dimensions(path, page_index: int = 0) -> Tuple[float, float]:
    """Return displayed (width_pt, height_pt) accounting for /Rotate."""
    reader = PdfReader(str(path))
    return _page_dimensions(reader.pages[page_index])


def get_pages_dimensions(path, max_pages: Optional[int] = None) -> List[Tuple[float, float]]:
    """Return displayed (width_pt, height_pt) for pages, opening the PDF once."""
    reader = PdfReader(str(path))
    total = len(reader.pages)
    limit = total if max_pages is None else min(total, max(0, int(max_pages)))
    return [_page_dimensions(reader.pages[i]) for i in range(limit)]


def has_annots_or_widgets(path) -> bool:
    reader = PdfReader(str(path))
    root = reader.trailer.get("/Root")
    if root is not None:
        acro = root.get_object().get("/AcroForm")
        if acro is not None:
            fields = acro.get_object().get("/Fields")
            if fields is not None and len(fields.get_object()) > 0:
                return True
    for page in reader.pages:
        annots = page.get("/Annots")
        if annots is not None and len(annots.get_object()) > 0:
            return True
    return False


def normalize_page_rotation(pypdf_page):
    """Bake any /Rotate entry into the page's content stream and reset /Rotate to 0."""
    rot = int(pypdf_page.get("/Rotate") or 0) % 360
    if rot != 0:
        pypdf_page.transfer_rotation_to_content()
    return pypdf_page


# ---------------------------------------------------------------------------
# Annotation/form flattening (pypdfium2)
# ---------------------------------------------------------------------------

def bake_pdf(src_path, dst_path) -> None:
    """Flatten annotations and form widgets into static page content."""
    pdfium = _load_pdfium()
    pdfium_c = _load_pdfium_raw()
    doc = pdfium.PdfDocument(str(src_path))
    try:
        for i in range(len(doc)):
            page = doc[i]
            try:
                pdfium_c.FPDFPage_Flatten(page.raw, pdfium_c.FLAT_NORMALDISPLAY)
            finally:
                page.close()
        doc.save(str(dst_path))
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# Coordinate helpers
# ---------------------------------------------------------------------------

def _display_rect_to_pdfium_rect(page, clip_box: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    """Convert displayed top-left clip_box (x0, y0, x1, y1) to PDFium unrotated (left, bottom, right, top)."""
    x0, y0, x1, y1 = clip_box
    pw, ph = page.get_size()  # displayed width, height in PDFium!
    # Convert displayed top-left Y-down -> displayed bottom-left Y-up
    dl, dr = x0, x1
    db, dt = ph - y1, ph - y0
    rot = page.get_rotation() % 360
    if rot == 0:
        return (dl, db, dr, dt)
    # Use PDFium's raw page-to-device mapping? Simpler: map displayed corners via page media box
    raw_l, raw_b, raw_r, raw_t = page.get_mediabox()
    mw, mh = raw_r - raw_l, raw_t - raw_b
    if rot == 90:
        # Inverse of _pdfium_point_to_display_bl: dl = ry - rb, db = mw - (rx - rl)
        pts = [(raw_r - y, raw_b + x) for x in (dl, dr) for y in (db, dt)]
    elif rot == 180:
        pts = [(raw_r - x, raw_t - y) for x in (dl, dr) for y in (db, dt)]
    elif rot == 270:
        # Inverse of _pdfium_point_to_display_bl: dl = mh - (ry - rb), db = rx - rl
        pts = [(raw_l + y, raw_t - x) for x in (dl, dr) for y in (db, dt)]
    else:
        return (dl, db, dr, dt)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _pdfium_point_to_display_bl(raw_x: float, raw_y: float, mb, rot: int) -> Tuple[float, float]:
    """Convert raw PDFium (x, y) to displayed bottom-left (x, y) in points."""
    rl, rb, rr, rt = mb
    x = raw_x - rl
    y = raw_y - rb
    mw = rr - rl
    mh = rt - rb
    rot = rot % 360
    if rot == 90:
        return (y, mw - x)
    if rot == 180:
        return (mw - x, mh - y)
    if rot == 270:
        return (mh - y, x)
    return (x, y)


# ---------------------------------------------------------------------------
# Rendering (pypdfium2 -> PIL)
# ---------------------------------------------------------------------------

def render_page_pil(path, page_index: int = 0, dpi: Optional[float] = None, scale: Optional[float] = None,
                    clip_box: Optional[Tuple[float, float, float, float]] = None, grayscale: bool = False):
    """Render a PDF page to a PIL Image (RGB or L)."""
    pdfium = _load_pdfium()
    if scale is None:
        scale = (float(dpi) / 72.0) if dpi else 1.0
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[page_index]
        try:
            if clip_box is not None:
                pw, ph = page.get_size()
                x0, y0, x1, y1 = clip_box
                left = max(0.0, x0)
                top = max(0.0, y0)
                right = min(pw, x1)
                bottom = min(ph, y1)
                # Render the full page? No, use PDFium crop=(left, bottom, right, top) in unrotated?
                # Safer & rotation-proof: render with full scale only when tiny, or compute pixel crop
                bitmap = page.render(scale=scale, grayscale=grayscale)
                img = bitmap.to_pil()
                px0 = max(0, int(round(left * scale)))
                py0 = max(0, int(round(top * scale)))
                px1 = min(img.width, max(px0 + 1, int(round(right * scale))))
                py1 = min(img.height, max(py0 + 1, int(round(bottom * scale))))
                img = img.crop((px0, py0, px1, py1)).copy()
            else:
                bitmap = page.render(scale=scale, grayscale=grayscale)
                img = bitmap.to_pil().copy()
        finally:
            page.close()
    finally:
        doc.close()
    target_mode = "L" if grayscale else "RGB"
    if img.mode != target_mode:
        img = img.convert(target_mode)
    return img


def render_page_jpeg(path, page_index: int = 0, dpi: Optional[float] = None, scale: Optional[float] = None,
                     clip_box: Optional[Tuple[float, float, float, float]] = None, quality: int = 86) -> bytes:
    img = render_page_pil(path, page_index=page_index, dpi=dpi, scale=scale, clip_box=clip_box, grayscale=False)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Text & vector extraction (pypdfium2)
# ---------------------------------------------------------------------------

def extract_page_text(path, page_index: int = 0,
                      clip_box: Optional[Tuple[float, float, float, float]] = None) -> str:
    """Extract text from a page (or optional top-left display clip_box)."""
    pdfium = _load_pdfium()
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[page_index]
        try:
            textpage = page.get_textpage()
            try:
                if clip_box is None:
                    return textpage.get_text_range() or ""
                left, bottom, right, top = _display_rect_to_pdfium_rect(page, clip_box)
                return textpage.get_text_bounded(left=left, bottom=bottom, right=right, top=top) or ""
            finally:
                textpage.close()
        finally:
            page.close()
    finally:
        doc.close()


def extract_all_pages_text(path) -> List[str]:
    """Open once and return extracted text for every page."""
    pdfium = _load_pdfium()
    out = []
    doc = pdfium.PdfDocument(str(path))
    try:
        for i in range(len(doc)):
            page = doc[i]
            try:
                tp = page.get_textpage()
                try:
                    out.append(tp.get_text_range() or "")
                finally:
                    tp.close()
            finally:
                page.close()
    finally:
        doc.close()
    return out


def extract_words_with_boxes(path, page_index: int = 0,
                             clip_box: Optional[Tuple[float, float, float, float]] = None) -> List[Tuple[float, float, float, float, str]]:
    """Return list of (x0, y0, x1, y1, word) in displayed top-left points."""
    pdfium = _load_pdfium()
    words: List[Tuple[float, float, float, float, str]] = []
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[page_index]
        try:
            pw, ph = page.get_size()
            mb = page.get_mediabox()
            rot = page.get_rotation() % 360
            tp = page.get_textpage()
            try:
                n = tp.count_chars()
                cur_chars = []
                cur_box = None

                def flush():
                    nonlocal cur_chars, cur_box
                    if cur_chars and cur_box is not None:
                        w_text = "".join(cur_chars).strip()
                        if w_text:
                            x0, y0, x1, y1 = cur_box
                            if clip_box is None or (x1 >= clip_box[0] and x0 <= clip_box[2] and y1 >= clip_box[1] and y0 <= clip_box[3]):
                                words.append((x0, y0, x1, y1, w_text))
                    cur_chars = []
                    cur_box = None

                for idx in range(n):
                    ch = tp.get_text_range(idx, 1)
                    if not ch or ch.isspace():
                        flush()
                        continue
                    l, b, r, t = tp.get_charbox(idx)
                    dl1, db1 = _pdfium_point_to_display_bl(l, b, mb, rot)
                    dl2, db2 = _pdfium_point_to_display_bl(r, t, mb, rot)
                    x0, x1 = min(dl1, dl2), max(dl1, dl2)
                    y0, y1 = ph - max(db1, db2), ph - min(db1, db2)
                    if cur_box is None:
                        cur_box = [x0, y0, x1, y1]
                    else:
                        cur_box[0] = min(cur_box[0], x0)
                        cur_box[1] = min(cur_box[1], y0)
                        cur_box[2] = max(cur_box[2], x1)
                        cur_box[3] = max(cur_box[3], y1)
                    cur_chars.append(ch)
                flush()
            finally:
                tp.close()
        finally:
            page.close()
    finally:
        doc.close()
    return words


def extract_text_lines_with_boxes(path, page_index: int = 0,
                                  clip_box: Optional[Tuple[float, float, float, float]] = None) -> List[dict]:
    """Return text lines with displayed top-left bbox and font size estimate."""
    pdfium = _load_pdfium()
    pdfium_c = _load_pdfium_raw()
    lines_out: List[dict] = []
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[page_index]
        try:
            pw, ph = page.get_size()
            mb = page.get_mediabox()
            rot = page.get_rotation() % 360
            tp = page.get_textpage()
            try:
                n_rects = tp.count_rects()
                for ri in range(n_rects):
                    l, b, r, t = tp.get_rect(ri)
                    dl1, db1 = _pdfium_point_to_display_bl(l, b, mb, rot)
                    dl2, db2 = _pdfium_point_to_display_bl(r, t, mb, rot)
                    x0, x1 = min(dl1, dl2), max(dl1, dl2)
                    y0, y1 = ph - max(db1, db2), ph - min(db1, db2)
                    if clip_box is not None:
                        if x1 < clip_box[0] or x0 > clip_box[2] or y1 < clip_box[1] or y0 > clip_box[3]:
                            continue
                    text = (tp.get_text_bounded(left=l - 0.5, bottom=b - 0.5, right=r + 0.5, top=t + 0.5) or "").strip()
                    text = re.sub(r"\s+", " ", text)
                    if not text:
                        continue
                    w, h = x1 - x0, y1 - y0
                    is_vertical = (h > w * 1.8 and len(text) >= 2)
                    lines_out.append({
                        "text": text,
                        "bbox": (x0, y0, x1, y1),
                        "font_size": w if is_vertical else h,
                        "is_vertical": is_vertical,
                    })
            finally:
                tp.close()
        finally:
            page.close()
    finally:
        doc.close()
    return lines_out


def _mul_matrix(m1, m2):
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply_matrix(m, x, y):
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def extract_vector_lines_inches(path, page_index: int = 0) -> List[List[float]]:
    """Return vector line segments >= 1 inch as [x0, y0, x1, y1] in displayed lower-left inches."""
    pdfium = _load_pdfium()
    pdfium_c = _load_pdfium_raw()
    segments: List[List[float]] = []

    def add_seg(ax, ay, bx, by, mb, rot):
        dx0, dy0 = _pdfium_point_to_display_bl(ax, ay, mb, rot)
        dx1, dy1 = _pdfium_point_to_display_bl(bx, by, mb, rot)
        if max(abs(dx0 - dx1), abs(dy0 - dy1)) >= 72.0:
            segments.append([dx0 / 72.0, dy0 / 72.0, dx1 / 72.0, dy1 / 72.0])

    def walk_obj(obj, parent_m, mb, rot, depth=0):
        if depth > 6:
            return
        otype = pdfium_c.FPDFPageObj_GetType(obj)
        mat = pdfium_c.FS_MATRIX()
        if pdfium_c.FPDFPageObj_GetMatrix(obj, ctypes.byref(mat)):
            obj_m = (mat.a, mat.b, mat.c, mat.d, mat.e, mat.f)
        else:
            obj_m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        m = _mul_matrix(parent_m, obj_m)
        if otype == pdfium_c.FPDF_PAGEOBJ_FORM:
            count = pdfium_c.FPDFFormObj_CountObjects(obj)
            for idx in range(count):
                child = pdfium_c.FPDFFormObj_GetObject(obj, idx)
                if child:
                    walk_obj(child, m, mb, rot, depth + 1)
        elif otype == pdfium_c.FPDF_PAGEOBJ_PATH:
            n_seg = pdfium_c.FPDFPath_CountSegments(obj)
            prev_pt = None
            start_pt = None
            fx = ctypes.c_float()
            fy = ctypes.c_float()
            for si in range(n_seg):
                seg = pdfium_c.FPDFPath_GetPathSegment(obj, si)
                if not seg:
                    continue
                stype = pdfium_c.FPDFPathSegment_GetType(seg)
                if not pdfium_c.FPDFPathSegment_GetPoint(seg, ctypes.byref(fx), ctypes.byref(fy)):
                    continue
                px, py = _apply_matrix(m, float(fx.value), float(fy.value))
                if stype == pdfium_c.FPDF_SEGMENT_MOVETO:
                    start_pt = (px, py)
                    prev_pt = (px, py)
                elif stype == pdfium_c.FPDF_SEGMENT_LINETO:
                    if prev_pt is not None:
                        add_seg(prev_pt[0], prev_pt[1], px, py, mb, rot)
                    prev_pt = (px, py)
                else:
                    prev_pt = (px, py)
                if pdfium_c.FPDFPathSegment_GetClose(seg) and start_pt is not None and prev_pt is not None:
                    add_seg(prev_pt[0], prev_pt[1], start_pt[0], start_pt[1], mb, rot)
                    prev_pt = start_pt

    try:
        doc = pdfium.PdfDocument(str(path))
        try:
            page = doc[page_index]
            try:
                mb = page.get_mediabox()
                rot = page.get_rotation() % 360
                n = pdfium_c.FPDFPage_CountObjects(page.raw)
                ident = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                for i in range(n):
                    obj = pdfium_c.FPDFPage_GetObject(page.raw, i)
                    if obj:
                        walk_obj(obj, ident, mb, rot, 0)
            finally:
                page.close()
        finally:
            doc.close()
    except Exception:
        return []
    return segments


# ---------------------------------------------------------------------------
# PDF creation, merging, and overlays (pure pypdf + PIL)
# ---------------------------------------------------------------------------

def merge_pdf_files(input_paths: Sequence, output_path) -> int:
    """Merge PDF files into output_path; returns total page count."""
    writer = PdfWriter()
    for p in input_paths:
        writer.append(str(p))
    total = len(writer.pages)
    with open(str(output_path), "wb") as fh:
        writer.write(fh)
    return total


def _pdf_escape_text(text: str) -> str:
    # Helvetica uses WinAnsi / Latin-1; replace unsupported glyphs cleanly.
    safe = str(text or "").encode("latin-1", "replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def estimate_helvetica_width(text: str, font_size: float) -> float:
    """Approximate Type1 Helvetica string width in points (good within ~5%)."""
    narrow = set("ijlI.,:;!'|()[]{}` ")
    wide = set("mwMWGOQ@%")
    units = 0.0
    for ch in str(text or ""):
        if ch in narrow:
            units += 0.28
        elif ch in wide:
            units += 0.80
        elif ch.isupper():
            units += 0.66
        else:
            units += 0.52
    return units * font_size


def _make_helvetica_font_dict():
    return DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })


def make_label_overlay_page(
    page_width: float,
    page_height: float,
    box_tl: Tuple[float, float, float, float],
    text: str,
    font_size: float,
    bg_rgb: Tuple[float, float, float] = (1.0, 1.0, 1.0),
    border_rgb: Optional[Tuple[float, float, float]] = (0.35, 0.35, 0.35),
    text_rgb: Tuple[float, float, float] = (0.08, 0.08, 0.08),
    pad_x: float = 4.0,
    baseline_offset_from_bottom: float = 4.0,
):
    """Build a transparent 1-page pypdf overlay with a box and Helvetica label (top-left coords)."""
    x0, y0, x1, y1 = box_tl
    # Convert top-left box to bottom-left PDF coordinates
    bx0, by0 = x0, page_height - y1
    bw, bh = x1 - x0, y1 - y0
    ops = ["q"]
    ops.append(f"{bg_rgb[0]:.3f} {bg_rgb[1]:.3f} {bg_rgb[2]:.3f} rg")
    if border_rgb is not None:
        ops.append(f"{border_rgb[0]:.3f} {border_rgb[1]:.3f} {border_rgb[2]:.3f} RG 0.6 w")
        ops.append(f"{bx0:.2f} {by0:.2f} {bw:.2f} {bh:.2f} re B")
    else:
        ops.append(f"{bx0:.2f} {by0:.2f} {bw:.2f} {bh:.2f} re f")
    tx = bx0 + pad_x
    ty = by0 + baseline_offset_from_bottom
    ops.append(f"{text_rgb[0]:.3f} {text_rgb[1]:.3f} {text_rgb[2]:.3f} rg")
    ops.append(f"BT /F1 {font_size:.2f} Tf {tx:.2f} {ty:.2f} Td ({_pdf_escape_text(text)}) Tj ET")
    ops.append("Q")
    stream_bytes = "\n".join(ops).encode("latin-1", "replace")

    writer = PdfWriter()
    page = writer.add_blank_page(width=page_width, height=page_height)
    font_ref = writer._add_object(_make_helvetica_font_dict())
    res = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
    })
    page[NameObject("/Resources")] = res
    content = DecodedStreamObject()
    content.set_data(stream_bytes)
    page[NameObject("/Contents")] = writer._add_object(content)
    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    return PdfReader(buf).pages[0]


def text_to_pdf_bytes(text: str, width: float = 612, height: float = 792,
                      margin: float = 42, fontsize: float = 10) -> bytes:
    """Render plain text onto one or more US Letter pages using Helvetica."""
    line_height = fontsize * 1.35
    max_width = width - 2 * margin
    avg_char_w = fontsize * 0.54
    max_chars = max(20, int(max_width / avg_char_w))
    lines: List[str] = []
    for raw_line in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not raw_line:
            lines.append("")
            continue
        while len(raw_line) > max_chars:
            cut = raw_line.rfind(" ", 0, max_chars)
            if cut <= 0:
                cut = max_chars
            lines.append(raw_line[:cut].rstrip())
            raw_line = raw_line[cut:].lstrip()
        lines.append(raw_line)
    if not lines:
        lines = [""]

    lines_per_page = max(1, int((height - 2 * margin) / line_height))
    writer = PdfWriter()
    font_ref = writer._add_object(_make_helvetica_font_dict())
    for start in range(0, len(lines), lines_per_page):
        chunk = lines[start:start + lines_per_page]
        page = writer.add_blank_page(width=width, height=height)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
        })
        ops = ["BT", f"/F1 {fontsize:.2f} Tf", f"{line_height:.2f} TL", f"{margin:.2f} {height - margin - fontsize:.2f} Td"]
        for idx, line in enumerate(chunk):
            if idx > 0:
                ops.append("T*")
            ops.append(f"({_pdf_escape_text(line)}) Tj")
        ops.append("ET")
        content = DecodedStreamObject()
        content.set_data("\n".join(ops).encode("latin-1", "replace"))
        page[NameObject("/Contents")] = writer._add_object(content)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def image_to_pdf_bytes(img_or_bytes, page_width: float = 612, page_height: float = 792,
                       rect_tl: Optional[Tuple[float, float, float, float]] = None,
                       margin: float = 18) -> bytes:
    """Create a 1-page PDF embedding a PIL image (or encoded image bytes) fitted inside rect_tl."""
    Image = _load_pil()
    if isinstance(img_or_bytes, (bytes, bytearray)):
        img = Image.open(io.BytesIO(img_or_bytes))
    else:
        img = img_or_bytes
    if img.mode != "RGB":
        img = img.convert("RGB")
    if rect_tl is None:
        rx0, ry0, rx1, ry1 = margin, margin, page_width - margin, page_height - margin
    else:
        rx0, ry0, rx1, ry1 = rect_tl
    box_w, box_h = max(1.0, rx1 - rx0), max(1.0, ry1 - ry0)
    scale = min(box_w / max(1, img.width), box_h / max(1, img.height))
    draw_w, draw_h = img.width * scale, img.height * scale
    draw_x = rx0 + (box_w - draw_w) / 2.0
    draw_y = page_height - (ry0 + (box_h + draw_h) / 2.0)

    jpeg_buf = io.BytesIO()
    img.save(jpeg_buf, format="JPEG", quality=90)
    jpeg_data = jpeg_buf.getvalue()

    writer = PdfWriter()
    page = writer.add_blank_page(width=page_width, height=page_height)
    img_stream = StreamObject()
    img_stream._data = jpeg_data
    img_stream.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(img.width),
        NameObject("/Height"): NumberObject(img.height),
        NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
        NameObject("/BitsPerComponent"): NumberObject(8),
        NameObject("/Filter"): NameObject("/DCTDecode"),
    })
    img_ref = writer._add_object(img_stream)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): img_ref}),
    })
    ops = f"q {draw_w:.2f} 0 0 {draw_h:.2f} {draw_x:.2f} {draw_y:.2f} cm /Im0 Do Q"
    content = DecodedStreamObject()
    content.set_data(ops.encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(content)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def make_rgba_png_overlay_page(page_width: float, page_height: float,
                               png_bytes: bytes, rect_tl: Tuple[float, float, float, float]):
    """Build a transparent 1-page pypdf overlay containing an RGBA PNG (with /SMask alpha)."""
    Image = _load_pil()
    img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    rgb_data = zlib.compress(img.convert("RGB").tobytes(), level=1)
    alpha_data = zlib.compress(img.getchannel("A").tobytes(), level=1)

    x0, y0, x1, y1 = rect_tl
    draw_w, draw_h = x1 - x0, y1 - y0
    draw_x, draw_y = x0, page_height - y1

    writer = PdfWriter()
    page = writer.add_blank_page(width=page_width, height=page_height)

    smask = StreamObject()
    smask._data = alpha_data
    smask.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(img.width),
        NameObject("/Height"): NumberObject(img.height),
        NameObject("/ColorSpace"): NameObject("/DeviceGray"),
        NameObject("/BitsPerComponent"): NumberObject(8),
        NameObject("/Filter"): NameObject("/FlateDecode"),
    })
    smask_ref = writer._add_object(smask)

    im = StreamObject()
    im._data = rgb_data
    im.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(img.width),
        NameObject("/Height"): NumberObject(img.height),
        NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
        NameObject("/BitsPerComponent"): NumberObject(8),
        NameObject("/Filter"): NameObject("/FlateDecode"),
        NameObject("/SMask"): smask_ref,
    })
    im_ref = writer._add_object(im)

    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): DictionaryObject({NameObject("/Ov0"): im_ref}),
    })
    ops = f"q {draw_w:.2f} 0 0 {draw_h:.2f} {draw_x:.2f} {draw_y:.2f} cm /Ov0 Do Q"
    content = DecodedStreamObject()
    content.set_data(ops.encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(content)
    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    return PdfReader(buf).pages[0]
