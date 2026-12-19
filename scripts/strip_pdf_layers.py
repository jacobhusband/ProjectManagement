# --- strip_pdf_layers.py ---
# Removes PDF optional-content layer metadata while preserving page content.

import os
import sys
import tempfile

from pypdf import PdfReader, PdfWriter


def _catalog_ocg_count(pdf_path):
    reader = PdfReader(pdf_path)
    root = reader.trailer.get("/Root")
    if root is None:
        return 0, False
    root_obj = root.get_object()
    has_props = "/OCProperties" in root_obj
    if not has_props:
        return 0, False
    oc_props = root_obj["/OCProperties"].get_object()
    ocgs = oc_props.get("/OCGs")
    if ocgs is None:
        return 0, True
    ocgs_obj = ocgs.get_object()
    return (len(ocgs_obj) if hasattr(ocgs_obj, "__len__") else 0), True


def _verify_layer_free(pdf_path):
    remaining, has_props = _catalog_ocg_count(pdf_path)
    if remaining:
        raise RuntimeError(
            f"PDF layer cleanup verification failed: {remaining} layer(s) remain."
        )
    if has_props:
        raise RuntimeError(
            "PDF layer cleanup verification failed: OCProperties still exists."
        )


def strip_pdf_layers(pdf_path):
    """Remove optional-content groups from a PDF in place.

    Returns the number of OCG entries present before cleanup.
    """
    if not os.path.isfile(pdf_path):
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    removed_count, has_props = _catalog_ocg_count(pdf_path)
    if removed_count == 0 and not has_props:
        return 0

    reader = PdfReader(pdf_path)
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    if "/OCProperties" in writer._root_object:
        del writer._root_object["/OCProperties"]

    output_dir = os.path.dirname(os.path.abspath(pdf_path)) or "."
    fd, temp_path = tempfile.mkstemp(
        prefix=".strip-pdf-layers-",
        suffix=".pdf",
        dir=output_dir,
    )
    os.close(fd)
    try:
        with open(temp_path, "wb") as fh:
            writer.write(fh)
        _verify_layer_free(temp_path)
        os.replace(temp_path, pdf_path)
        temp_path = ""
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass

    return removed_count


def main(argv):
    if len(argv) != 2:
        print("Usage: python strip_pdf_layers.py <pdf_path>", file=sys.stderr)
        return 2

    pdf_path = argv[1]
    try:
        removed_count = strip_pdf_layers(pdf_path)
    except Exception as exc:
        print(f"Error removing PDF layers: {exc}", file=sys.stderr)
        return 1

    if removed_count:
        print(f"PDF layer cleanup: removed {removed_count} optional content group(s).")
    else:
        print("PDF layer cleanup: no optional content groups found.")
    print(f"PDF layer cleanup verified: {pdf_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
