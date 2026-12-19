import importlib.util
import tempfile
import unittest
from pathlib import Path

import pypdf
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, TextStringObject
import pdf_engine


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "strip_pdf_layers.py"

spec = importlib.util.spec_from_file_location("strip_pdf_layers", SCRIPT_PATH)
strip_pdf_layers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(strip_pdf_layers)


def _ink_count(pdf_path):
    img = pdf_engine.render_page_pil(pdf_path, 0, dpi=72, grayscale=False)
    data = img.tobytes()
    return sum(
        1
        for index in range(0, len(data), 3)
        if data[index:index + 3] != b"\xff\xff\xff"
    )


def _ocg_count(pdf_path):
    reader = pypdf.PdfReader(str(pdf_path))
    oc_props = reader.trailer["/Root"].get("/OCProperties")
    if oc_props is None:
        return 0
    oc_dict = oc_props.get_object()
    return len(oc_dict.get("/OCGs") or [])


def _catalog_ocproperties_type(pdf_path):
    reader = pypdf.PdfReader(str(pdf_path))
    return "null" if "/OCProperties" not in reader.trailer["/Root"] else "dict"


class StripPdfLayersTests(unittest.TestCase):
    def test_layered_pdf_becomes_layer_free_without_deleting_content(self):
        with tempfile.TemporaryDirectory(prefix="acies-strip-layers-") as temp_dir:
            pdf_path = Path(temp_dir) / "layered.pdf"
            writer = pypdf.PdfWriter()
            page = pypdf.PageObject.create_blank_page(width=320, height=220)
            font = writer._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }))
            visible_ocg = writer._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/OCG"),
                NameObject("/Name"): TextStringObject("visible layer"),
            }))
            hidden_ocg = writer._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/OCG"),
                NameObject("/Name"): TextStringObject("hidden layer"),
            }))
            writer._root_object[NameObject("/OCProperties")] = DictionaryObject({
                NameObject("/OCGs"): ArrayObject([visible_ocg, hidden_ocg]),
                NameObject("/D"): DictionaryObject({
                    NameObject("/ON"): ArrayObject([visible_ocg]),
                    NameObject("/OFF"): ArrayObject([hidden_ocg]),
                    NameObject("/Order"): ArrayObject([visible_ocg, hidden_ocg]),
                }),
            })
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
                NameObject("/Properties"): DictionaryObject({
                    NameObject("/OC1"): visible_ocg,
                    NameObject("/OC2"): hidden_ocg,
                }),
            })
            stream = DecodedStreamObject()
            stream.set_data(
                b"q /OC /OC1 BDC 0 0 0 rg BT /F1 28 Tf 35 150 Td (VISIBLE CONTENT) Tj ET EMC "
                b"/OC /OC2 BDC 0 0 0 rg BT /F1 28 Tf 35 80 Td (HIDDEN CONTENT) Tj ET EMC Q"
            )
            page[NameObject("/Contents")] = writer._add_object(stream)
            writer.add_page(page)
            with open(pdf_path, "wb") as fh:
                writer.write(fh)

            before_ink = _ink_count(pdf_path)
            self.assertEqual(2, _ocg_count(pdf_path))
            self.assertGreater(before_ink, 0)

            removed = strip_pdf_layers.strip_pdf_layers(str(pdf_path))

            self.assertEqual(2, removed)
            self.assertEqual(0, _ocg_count(pdf_path))
            self.assertEqual("null", _catalog_ocproperties_type(pdf_path))
            self.assertGreater(
                _ink_count(pdf_path),
                before_ink,
                "Hidden layer content should become visible, not be deleted.",
            )

    def test_non_layered_pdf_is_successful_noop(self):
        with tempfile.TemporaryDirectory(prefix="acies-strip-layers-") as temp_dir:
            pdf_path = Path(temp_dir) / "plain.pdf"
            writer = pypdf.PdfWriter()
            page = pypdf.PageObject.create_blank_page(width=200, height=120)
            font = writer._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }))
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
            })
            stream = DecodedStreamObject()
            stream.set_data(b"q 0 0 0 rg BT /F1 20 Tf 30 60 Td (PLAIN PDF) Tj ET Q")
            page[NameObject("/Contents")] = writer._add_object(stream)
            writer.add_page(page)
            with open(pdf_path, "wb") as fh:
                writer.write(fh)

            before_ink = _ink_count(pdf_path)
            before_bytes = pdf_path.read_bytes()

            removed = strip_pdf_layers.strip_pdf_layers(str(pdf_path))

            self.assertEqual(0, removed)
            self.assertEqual(0, _ocg_count(pdf_path))
            self.assertEqual("null", _catalog_ocproperties_type(pdf_path))
            self.assertEqual(before_ink, _ink_count(pdf_path))
            self.assertEqual(before_bytes, pdf_path.read_bytes())


if __name__ == "__main__":
    unittest.main()
