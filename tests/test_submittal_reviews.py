import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from submittal_reviews import ReviewQueue
import rfi_reviews
import review_mcp
import requests
import pypdf
import pdf_engine
from PIL import Image


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pdf = self.root / "Original package.pdf"
        self.pdf.write_bytes(b"original")
        self.queue = ReviewQueue(self.root)
        self.args = ("123456", "dlv_test", str(self.pdf), "", "Check controls", "codex")
        launch = patch("submittal_reviews.launch")
        self.launch = launch.start()
        self.addCleanup(launch.stop)
        self.launch.return_value.poll.return_value = None

    def test_review_survives_restart_and_reopens_by_id(self):
        row = self.queue.start(*self.args)
        job = row["id"]
        self.launch.assert_called_once_with("--pm-review", job, [self.pdf], self.root / job)
        self.assertEqual(row["status"], "running")
        with self.assertRaises(ValueError):
            self.queue.start(*self.args)
        with self.assertRaises(ValueError):
            self.queue.open(job)
        folder = self.root / job
        request = json.loads((folder / "request.json").read_text())
        self.assertEqual(request["Focus"], "Check controls")
        (folder / "result.json").write_text('{"status":"ready","count":2}')
        restarted = ReviewQueue(self.root)
        self.assertEqual(restarted.list()[0]["count"], 2)
        restarted.open(job)
        self.launch.assert_called_with("--pm-open", job)
        self.assertEqual(self.pdf.read_bytes(), b"original")
        request["modified"] = 0
        (folder / "request.json").write_text(json.dumps(request))
        with self.assertRaisesRegex(ValueError, "changed"):
            restarted.open(job)

    def test_crash_allows_retry_and_keeps_old_request(self):
        self.launch.return_value.poll.return_value = 1
        self.assertEqual(self.queue.start(*self.args)["status"], "failed")
        self.launch.return_value.poll.return_value = None
        self.assertEqual(self.queue.start(*self.args)["status"], "running")
        self.assertEqual(len(ReviewQueue(self.root).list()), 2)

    def test_rfi_and_legacy_history(self):
        with self.assertRaises(ValueError):
            self.queue.start(*self.args, "Other")
        with self.assertRaisesRegex(ValueError, "Confirm"):
            self.queue.start(*self.args, "RFI")
        row = self.queue.start(*self.args, "RFI", {"confirmed": True, "folder": str(self.root)})
        request = self.root / row["id"] / "request.json"
        data = json.loads(request.read_text())
        self.assertEqual(data.pop("ReviewType"), "RFI")
        self.assertEqual(ReviewQueue(self.root).list()[0]["reviewType"], "RFI")
        request.write_text(json.dumps(data))
        self.assertEqual(self.queue.list()[0]["reviewType"], "Submittal")

    def test_bad_input_never_launches(self):
        with self.assertRaises(ValueError):
            self.queue.open("../invalid")
        self.pdf.unlink()
        with self.assertRaises(ValueError):
            self.queue.start(*self.args)
        self.launch.assert_not_called()

    @patch("submittal_reviews.review_context.select", side_effect=AssertionError("Unexpected reselection"))
    def test_explicit_selection_drives_mcp(self, _select):
        plan = self.root / "Plan.pdf"
        plan.write_bytes(b"test")
        item = dict(kind="Manual", path=str(plan))
        row = self.queue.start(*self.args, approved=[item, item, dict(path=str(self.pdf))])
        folder = self.root / row["id"]
        self.launch.assert_called_once_with("--pm-review", row["id"], [self.pdf, plan], folder)
        data = json.loads((folder / "request.json").read_text())
        self.assertEqual(data["References"], [item])
        self.assertTrue(data["ReviewedSelection"])
        self.assertNotIn("127.0.0.1", str(data))

    @patch("submittal_reviews.review_context.select", side_effect=AssertionError("Unexpected reselection"))
    def test_rfi_source_only(self, _select):
        row = self.queue.start(*self.args, "RFI", dict(confirmed=True, folder=str(self.root)), approved=[])
        self.launch.assert_called_once_with("--pm-review", row["id"], [self.pdf], self.root / row["id"])

    def test_missing_approved_reference_blocks_launch(self):
        with self.assertRaisesRegex(ValueError, "unavailable reference"):
            self.queue.start(*self.args, approved=[dict(path=str(self.root / "Missing.pdf"))])
        self.launch.assert_not_called()

    def test_antigravity_uses_mcp_for_both_pdf_tools(self):
        plan = self.root / "Reference.pdf"
        plan.write_bytes(b"test")
        for kind in ("Submittal", "RFI"):
            with self.subTest(kind=kind):
                row = self.queue.start("123456", kind, str(self.pdf), str(self.root), "", "antigravity",
                                       kind, dict(confirmed=True, folder=str(self.root)),
                                       approved=[dict(kind="Manual", path=str(plan))])
                self.launch.assert_called_with("--pm-review", row["id"], [self.pdf, plan], self.root / row["id"])
                self.assertIn("MCP", row["selectionMessage"])

    def test_mcp_receipt_requires_every_file(self):
        paths = [self.root / "question.pdf", self.root / "plan.pdf"]
        for path in paths:
            path.write_bytes(pdf_engine.text_to_pdf_bytes(path.name))
        receipt = self.root / "references-read"
        with review_mcp.serve(paths, receipt) as (url, accessed):
            for index in (1, 1, 2):
                response = requests.post(url, timeout=5, json=dict(jsonrpc="2.0", id=index, method="tools/call",
                    params=dict(name="read_page", arguments=dict(file=index, page=1, image=index == 2))))
                content = response.json()["result"]["content"]
                self.assertIn("Page 1 of 1", content[0]["text"])
                self.assertEqual(receipt.exists(), index == 2)
            self.assertEqual(content[-1]["type"], "image")
            self.assertEqual(accessed, {(1, 1), (2, 1)})

    @patch("rfi_reviews.requests.post")
    def test_folder_decision_only_uses_names_and_known_choices(self, post):
        folder = self.root / "RFI" / "RFI 007 lighting"
        folder.mkdir(parents=True)
        (folder.parent / "RFI 17").mkdir()
        question = folder / "private.png"
        question.write_bytes(b"private")
        args = (str(self.root), "RFI #7", [str(question)], "key", "gemini-decision-2", "https://example.invalid")
        response = post.return_value.__enter__.return_value
        answer = {"choice": "folder_0", "confidence": .9}
        response.json.return_value = {"answers": {"folder": answer}}
        result = rfi_reviews.suggest(*args)
        self.assertEqual(result["selected"], str(folder))
        self.assertIn("gemini-decision-2", result["message"])
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "gemini-decision-2")
        self.assertNotIn(self.root.name, json.dumps(payload))
        self.assertNotIn("private", json.dumps(payload))
        answer["choice"] = "invented"
        self.assertFalse(rfi_reviews.suggest(*args)["selected"])
        self.assertEqual(rfi_reviews.suggest(*args[:3], "", *args[4:])["selected"], str(folder))

    @patch("rfi_reviews.requests.post")
    def test_question_decision_compares_pdf_and_screenshot_previews(self, post):
        screenshot = self.root / "image001.png"
        Image.new("RGB", (1500, 500), "white").save(screenshot)
        self.pdf.write_bytes(pdf_engine.text_to_pdf_bytes("Reference"))
        files = [str(self.pdf), str(screenshot)]
        args = (str(self.root), "RFI 4", files, "key", "gemini-decision-2", "https://example.invalid")
        answer = {"choice": "file_1", "confidence": .93}
        post.return_value.__enter__.return_value.json.return_value = {"answers": {"question": answer}}
        self.assertEqual(rfi_reviews.suggest_question(*args)["selected"], str(screenshot))
        payload = post.call_args.kwargs["json"]
        images = [p for p in payload["input"] if p["type"] == "image"]
        self.assertEqual(len(images), 2)
        self.assertTrue(all(p["data"].startswith("/9j/") for p in images))
        self.assertNotIn(self.root.name, json.dumps(payload))
        answer["confidence"] = .4
        self.assertEqual(rfi_reviews.suggest_question(*args)["selected"], "")

    def test_screenshot_packet_and_folder_boundary(self):
        folder = self.root / "RFI 7"
        folder.mkdir()
        screenshot = folder / "Question.png"
        image = Image.new("RGBA", (800, 400), (255, 255, 255, 0))
        image.paste("black", (380, 180, 420, 220))
        image.save(screenshot)
        original = screenshot.read_bytes()
        plan = folder / "Reference.pdf"
        plan.write_bytes(pdf_engine.text_to_pdf_bytes("Sheet E1"))
        self.assertEqual(rfi_reviews.list_files(str(folder)), [str(screenshot), str(plan)])
        args = (*self.args[:2], str(screenshot), *self.args[3:], "RFI")
        selection = {"folder": str(folder), "confirmed": True, "additional": [str(self.pdf)]}
        with self.assertRaises(ValueError):
            self.queue.start(*args, selection)
        self.launch.assert_not_called()
        selection["additional"] = [str(plan)]
        row = self.queue.start(*args, selection)
        self.assertEqual(Path(row["pdf"]).parent, self.root / row["id"])
        self.assertEqual(len(pypdf.PdfReader(row["pdf"]).pages), 2)
        img = pdf_engine.render_page_pil(row["pdf"], 0, dpi=72, grayscale=False)
        self.assertEqual(img.getpixel((306, 396)), (0, 0, 0))
        self.assertEqual(img.getpixel((60, 60)), (255, 255, 255))
        self.assertIn("Sheet E1", pdf_engine.extract_page_text(row["pdf"], 1))
        self.assertEqual(screenshot.read_bytes(), original)

    def test_submittal_preset_cancel_and_xlsx_reference(self):
        sched = self.root / "Panels.xlsx"
        sched.write_bytes(b"xlsx-bytes")
        row = self.queue.start(
            *self.args,
            approved=[dict(kind="Schedule", path=str(sched))],
            preset="lighting_fixtures",
        )
        folder = self.root / row["id"]
        req = json.loads((folder / "request.json").read_text())
        self.assertIn("Lighting Fixtures Submittal Focus", req["Focus"])
        self.assertEqual(req["Preset"], "lighting_fixtures")
        self.assertEqual(req["UserFocus"], "Check controls")

        cancelled = self.queue.cancel(row["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.launch.return_value.terminate.assert_called_once()

    def test_rfi_docx_and_eml_packet_and_preview(self):
        from docx import Document

        folder = self.root / "RFI 12"
        folder.mkdir()
        docx_path = folder / "RFI 12 Question.docx"
        doc = Document()
        doc.add_paragraph("Can we substitute 208V lighting circuit for 277V in Storage 105?")
        doc.save(docx_path)

        eml_path = folder / "Contractor Email.eml"
        eml_path.write_text(
            "From: contractor@example.com\nSubject: RFI 12 Clarification\n\nPlease confirm fixture voltage.\n",
            encoding="utf8",
        )

        listed = rfi_reviews.list_files(str(folder))
        self.assertIn(str(docx_path), listed)
        self.assertIn(str(eml_path), listed)
        self.assertTrue(rfi_reviews.preview(docx_path).startswith("/9j/"))
        self.assertTrue(rfi_reviews.preview(eml_path).startswith("/9j/"))

        out_pdf, context_note = rfi_reviews.make_packet([docx_path, eml_path], folder)
        self.assertIn("RFI 12 Question.docx", context_note)
        self.assertEqual(len(pypdf.PdfReader(str(out_pdf)).pages), 2)
        self.assertIn("Storage 105", pdf_engine.extract_page_text(out_pdf, 0))
        self.assertIn("RFI 12 Clarification", pdf_engine.extract_page_text(out_pdf, 1))

    def test_bundled_editor_path_used_when_frozen(self):
        import sys
        import local_agent_service
        import submittal_reviews

        meipass = self.root / "_internal"
        bundled_exe = meipass / "AciesPdfEditor" / "AciesPdfEditor.App.exe"
        bundled_exe.parent.mkdir(parents=True)
        bundled_exe.write_bytes(b"exe")
        with patch.dict("os.environ", {"ACIES_PDF_EDITOR": ""}, clear=False), patch.object(
            sys, "frozen", True, create=True
        ), patch.object(sys, "_MEIPASS", str(meipass), create=True):
            self.assertEqual(submittal_reviews.editor_path(), bundled_exe)
            self.assertEqual(
                Path(local_agent_service.find_acies_pdf_editor_exe()),
                bundled_exe,
            )
