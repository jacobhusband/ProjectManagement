# --- merge_pdfs.py ---
# Merges PDF files using pure-Python pypdf (no PyMuPDF/PDFium dependency).

import io
import os
import re
import sys
import tempfile

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)


def _label_from_pdf_path(pdf_path):
    stem = os.path.splitext(os.path.basename(pdf_path))[0].strip()
    cleaned = re.sub(r"-Model$", "", stem, flags=re.IGNORECASE).strip()
    return cleaned or stem


def _pdf_escape_text(text):
    safe = str(text or "").encode("latin-1", "replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _estimate_text_width(text, font_size):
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


def _make_label_overlay_page(page_width, page_height, label):
    """Build a transparent 1-page overlay with a white-backed top-left label."""
    base_font = max(8.0, min(18.0, min(page_width, page_height) * 0.012))
    margin = base_font * 0.75
    pad_x = base_font * 0.5
    pad_y = base_font * 0.3
    max_text_width = max(40.0, page_width - 2 * margin - 2 * pad_x)
    text_width = _estimate_text_width(label, base_font)
    font_size = base_font
    if text_width > max_text_width and text_width > 0:
        font_size = max(6.0, base_font * (max_text_width / text_width))
        text_width = _estimate_text_width(label, font_size)

    box_height = font_size + 2 * pad_y
    box_width = min(page_width - 2 * margin, text_width + 2 * pad_x)
    bx0 = margin
    by0 = page_height - margin - box_height
    tx = bx0 + pad_x
    ty = by0 + pad_y + font_size * 0.18
    ops = (
        f"q\n"
        f"1 1 1 rg 0.35 0.35 0.35 RG 0.6 w\n"
        f"{bx0:.2f} {by0:.2f} {box_width:.2f} {box_height:.2f} re B\n"
        f"0.08 0.08 0.08 rg\n"
        f"BT /F1 {font_size:.2f} Tf {tx:.2f} {ty:.2f} Td ({_pdf_escape_text(label)}) Tj ET\n"
        f"Q\n"
    ).encode("latin-1", "replace")

    overlay_writer = PdfWriter()
    ov_page = overlay_writer.add_blank_page(width=page_width, height=page_height)
    font_dict = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    font_ref = overlay_writer._add_object(font_dict)
    ov_page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
    })
    stream = DecodedStreamObject()
    stream.set_data(ops)
    ov_page[NameObject("/Contents")] = overlay_writer._add_object(stream)
    buf = io.BytesIO()
    overlay_writer.write(buf)
    buf.seek(0)
    return PdfReader(buf).pages[0]


def _stamp_label_on_page(page, label):
    """Stamp a small white-backed label in the visual top-left corner of a pypdf page."""
    if not label:
        return
    rot = int(page.get("/Rotate") or 0) % 360
    if rot != 0:
        page.transfer_rotation_to_content()
    box = page.cropbox if page.cropbox is not None else page.mediabox
    pw, ph = abs(float(box.width)), abs(float(box.height))
    if pw <= 0 or ph <= 0:
        return
    overlay = _make_label_overlay_page(pw, ph, label)
    page.merge_page(overlay)


def _apply_modelspace_metadata(writer, label_ranges):
    """Apply PDF /PageLabels and outline bookmarks for (start_page, page_count, label)."""
    if not label_ranges:
        return
    nums = ArrayObject()
    for start_page, page_count, label in label_ranges:
        nums.append(NumberObject(start_page))
        if page_count == 1:
            nums.append(DictionaryObject({NameObject("/P"): TextStringObject(label)}))
        else:
            nums.append(DictionaryObject({
                NameObject("/P"): TextStringObject(f"{label} - "),
                NameObject("/S"): NameObject("/D"),
                NameObject("/St"): NumberObject(1),
            }))
        writer.add_outline_item(label, start_page)
    writer._root_object[NameObject("/PageLabels")] = DictionaryObject({
        NameObject("/Nums"): nums,
    })


def label_modelspace_pdf(pdf_path):
    """Stamp label, page label, and bookmark onto an existing single-DWG modelspace PDF."""
    if not os.path.isfile(pdf_path):
        print(f"Error: PDF not found: {pdf_path}", file=sys.stderr)
        sys.exit(1)
    label = _label_from_pdf_path(pdf_path)
    output_dir = os.path.dirname(os.path.abspath(pdf_path)) or "."
    fd, temp_path = tempfile.mkstemp(prefix=".label-", suffix=".pdf", dir=output_dir)
    os.close(fd)
    try:
        reader = PdfReader(pdf_path)
        if len(reader.pages) == 0:
            raise ValueError("PDF contains zero pages.")
        writer = PdfWriter()
        writer.append(reader)
        for page in writer.pages:
            _stamp_label_on_page(page, label)
        _apply_modelspace_metadata(writer, [(0, len(writer.pages), label)])
        with open(temp_path, "wb") as fh:
            writer.write(fh)
        os.replace(temp_path, pdf_path)
        temp_path = ""
        print(f"Labeled modelspace PDF '{label}': {pdf_path}")
    except Exception as e:
        print(f"Error labeling modelspace PDF {pdf_path}: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def merge_pdfs(output_path, input_paths, label_modelspace=False):
    """Merges multiple PDF files into a single PDF document using pypdf."""
    if not input_paths:
        print("Error: No input PDF files were provided.", file=sys.stderr)
        sys.exit(1)

    try:
        writer = PdfWriter()
        failed_files = []
        merged_count = 0
        label_ranges = []
        for pdf_path in input_paths:
            try:
                reader = PdfReader(pdf_path)
                page_count = len(reader.pages)
                if page_count == 0:
                    raise ValueError("PDF contains zero pages.")
                start_page = len(writer.pages)
                writer.append(reader)
                if label_modelspace:
                    label = _label_from_pdf_path(pdf_path)
                    for offset in range(page_count):
                        _stamp_label_on_page(writer.pages[start_page + offset], label)
                    label_ranges.append((start_page, page_count, label))
                merged_count += 1
                print(f"Successfully processed: {pdf_path}")
            except Exception as e:
                print(f"Error processing file {pdf_path}: {e}", file=sys.stderr)
                failed_files.append(pdf_path)

        if failed_files:
            print(
                f"Failed to merge {len(failed_files)} of {len(input_paths)} PDF(s); output file not created.",
                file=sys.stderr,
            )
            sys.exit(1)

        if len(writer.pages) > 0:
            if label_modelspace and label_ranges:
                _apply_modelspace_metadata(writer, label_ranges)
            with open(output_path, "wb") as fh:
                writer.write(fh)
            print(f"\nSuccessfully merged {merged_count} PDF(s) into: {output_path}")
        else:
            print("No pages were successfully merged. Output file not created.", file=sys.stderr)
            sys.exit(1)

    except Exception as e:
        print(f"A critical error occurred during the PDF merging process: {e}", file=sys.stderr)
        sys.exit(1)


def _expand_input_args(raw_args):
    """Expand '@manifest.txt' entries (UTF-8 newline-delimited PDF paths)."""
    expanded = []
    for arg in raw_args:
        if arg.startswith("@") and len(arg) > 1:
            manifest_path = arg[1:]
            with open(manifest_path, "r", encoding="utf-8-sig") as handle:
                for line in handle:
                    path = line.strip()
                    if path:
                        expanded.append(path)
        else:
            expanded.append(arg)
    return expanded


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) == 2 and args[0] == "--label-only":
        label_modelspace_pdf(args[1])
        sys.exit(0)

    label_modelspace = False
    if args and args[0] == "--label-modelspace":
        label_modelspace = True
        args = args[1:]

    if len(args) < 2:
        print("Usage: python merge_pdfs.py [--label-modelspace] <output_path> <input_path1> <input_path2> ... (or @manifest.txt)", file=sys.stderr)
        sys.exit(1)

    output_file = args[0]
    try:
        input_files = _expand_input_args(args[1:])
    except OSError as exc:
        print(f"Error reading merge manifest: {exc}", file=sys.stderr)
        sys.exit(1)

    merge_pdfs(output_file, input_files, label_modelspace=label_modelspace)
