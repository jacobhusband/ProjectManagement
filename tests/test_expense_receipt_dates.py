import base64
import datetime
import io
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


def _install_stubs():
    for name, attrs in (
        ("webview", {"windows": [], "create_window": lambda *a, **k: None, "start": lambda *a, **k: None}),
        ("dotenv", {"load_dotenv": lambda *a, **k: False}),
    ):
        try:
            __import__(name)
        except Exception:
            module = types.ModuleType(name)
            for key, value in attrs.items():
                setattr(module, key, value)
            sys.modules[name] = module
    try:
        from google import genai as _genai  # noqa: F401
        from google.genai import types as _types  # noqa: F401
    except Exception:
        google_module = sys.modules.get("google") or types.ModuleType("google")
        google_module.__path__ = getattr(google_module, "__path__", [])
        genai_module = types.ModuleType("google.genai")
        genai_module.types = types.ModuleType("google.genai.types")
        google_module.genai = genai_module
        sys.modules["google"] = google_module
        sys.modules["google.genai"] = genai_module
        sys.modules["google.genai.types"] = genai_module.types


_install_stubs()

import main as main_module  # noqa: E402
from main import Api  # noqa: E402
from PIL import Image as PILImage  # noqa: E402


def _jpeg_bytes(date_original=None, date_time=None):
    image = PILImage.new("RGB", (40, 60), (240, 240, 240))
    exif = image.getexif()
    if date_time:
        exif[0x0132] = date_time
    if date_original:
        exif.get_ifd(0x8769)[0x9003] = date_original
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def _png_bytes():
    buffer = io.BytesIO()
    PILImage.new("RGB", (10, 10), (0, 0, 0)).save(buffer, format="PNG")
    return buffer.getvalue()


def _data_url(data, mime):
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


class ExpenseReceiptDateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        return str(path)

    def test_reads_photo_date_taken_before_other_exif_dates(self):
        path = self._write("receipt.jpg", _jpeg_bytes("2026:10:06 12:31:09", "2026:11:01 08:00:00"))
        self.assertEqual(main_module.extract_expense_receipt_date(path), ("2026-10-06", "photo"))

    def test_falls_back_to_exif_datetime(self):
        path = self._write("edited.jpg", _jpeg_bytes(date_time="2026:10:07 09:15:00"))
        self.assertEqual(main_module.extract_expense_receipt_date(path), ("2026-10-07", "photo"))

    def test_ignores_unset_camera_clock(self):
        path = self._write("blank.jpg", _jpeg_bytes("0000:00:00 00:00:00"))
        self.assertEqual(main_module.extract_expense_receipt_date(path), ("", ""))

    def test_image_without_exif_has_no_date(self):
        path = self._write("screenshot.png", _png_bytes())
        self.assertEqual(main_module.extract_expense_receipt_date(path), ("", ""))

    def test_reads_pdf_creation_date(self):
        pdf = b"%PDF-1.4\n1 0 obj << /Producer (x) /CreationDate (D:20261008143000-07'00') >> endobj\n%%EOF"
        path = self._write("uber.pdf", pdf)
        self.assertEqual(main_module.extract_expense_receipt_date(path), ("2026-10-08", "pdf"))

    def test_unreadable_file_has_no_date(self):
        path = self._write("broken.jpg", b"not an image")
        self.assertEqual(main_module.extract_expense_receipt_date(path), ("", ""))


class SaveExpenseReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = Api.__new__(Api)
        self.patcher = patch.object(
            main_module, "get_app_data_path",
            side_effect=lambda name="": os.path.join(self.tmp.name, name),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_saves_dropped_photo_and_returns_its_date(self):
        result = self.api.save_expense_receipt(
            {"name": "IMG_2041.JPG", "dataUrl": _data_url(_jpeg_bytes("2026:10:06 12:31:09"), "image/jpeg")},
            {"weekKey": "2026-10-04"},
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["date"], "2026-10-06")
        self.assertEqual(result["dateSource"], "photo")
        self.assertEqual(result["filename"], "IMG_2041.JPG")
        saved = Path(result["path"])
        self.assertTrue(saved.is_file())
        self.assertEqual(saved.parent, Path(self.tmp.name, "expense_receipts", "2026-10-04"))

    def test_uses_file_modified_time_when_photo_has_no_date(self):
        modified = datetime.datetime(2026, 10, 9, 18, 0, 0)
        result = self.api.save_expense_receipt(
            {
                "name": "screenshot.png",
                "dataUrl": _data_url(_png_bytes(), "image/png"),
                "lastModified": modified.timestamp() * 1000,
            },
            {"weekKey": "2026-10-04"},
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual((result["date"], result["dateSource"]), ("2026-10-09", "file"))

    def test_rejects_non_receipt_files_and_unsafe_week_folders(self):
        rejected = self.api.save_expense_receipt(
            {"name": "notes.txt", "dataUrl": _data_url(b"hello", "text/plain")}, {}
        )
        self.assertEqual(rejected["status"], "error")

        result = self.api.save_expense_receipt(
            {"name": "../../evil.png", "dataUrl": _data_url(_png_bytes(), "image/png")},
            {"weekKey": "../../outside"},
        )
        self.assertEqual(result["status"], "success", result)
        receipts_root = Path(self.tmp.name, "expense_receipts").resolve()
        self.assertIn(receipts_root, Path(result["path"]).resolve().parents)

    def test_picker_dates_use_exif_then_modified_time(self):
        photo = Path(self.tmp.name, "photo.jpg")
        photo.write_bytes(_jpeg_bytes("2026:10:05 10:00:00"))
        plain = Path(self.tmp.name, "plain.png")
        plain.write_bytes(_png_bytes())
        stamp = datetime.datetime(2026, 10, 8, 9, 0, 0).timestamp()
        os.utime(plain, (stamp, stamp))

        result = self.api.get_expense_receipt_dates([str(photo), str(plain), str(Path(self.tmp.name, "gone.jpg"))])
        receipts = result["receipts"]
        self.assertEqual((receipts[0]["date"], receipts[0]["dateSource"]), ("2026-10-05", "photo"))
        self.assertEqual((receipts[1]["date"], receipts[1]["dateSource"]), ("2026-10-08", "file"))
        self.assertEqual((receipts[2]["date"], receipts[2]["dateSource"]), ("", ""))


if __name__ == "__main__":
    unittest.main()
