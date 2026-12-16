import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import pymupdf
import requests
from docx import Document

import word_reviews as word
from local_agent_service import ensure_antigravity_headless_settings_file


class WordReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.source = self.folder / "question.pdf"
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 50), "Moved panel LP to room 104")
            doc.save(self.source)
        self.data = {"items": [
            dict(discipline="Electrical", sheet="E2.1", change="Moved panel LP to room 104."),
            dict(discipline="Electrical", sheet="E2.1", change="Updated LP callout."),
            dict(discipline="Electrical", sheet="E3.1", change="Revised panel schedule.")]}

    def test_scoped_mcp(self):
        def run(provider, folder, prompt, url):
            self.assertIn("question.pdf", prompt)
            self.assertNotIn(str(self.folder), prompt)
            def read(index):
                return requests.post(url, timeout=3, json=dict(jsonrpc="2.0", id=1, method="tools/call",
                    params=dict(name="read_page", arguments=dict(file=index, page=1)))).json()["result"]
            self.assertTrue(read(0)["isError"])
            self.assertTrue(read(2)["isError"])
            self.assertIn("room 104", read(1)["content"][0]["text"])
            return json.dumps(self.data)
        service = Mock()
        service.run_word_review.side_effect = run
        for provider in ("claude", "codex", "antigravity"):
            with self.subTest(provider=provider):
                self.assertEqual(word.generate("Narrative", "", str(self.source), [], provider, service), self.data)
        service.run_word_review.side_effect = None
        service.run_word_review.return_value = json.dumps(self.data)
        with self.assertRaisesRegex(ValueError, "did not read"):
            word.generate("Narrative", "", str(self.source), [], "codex", service)

    def test_antigravity_workspace_config(self):
        url = "http://127.0.0.1:54321/review-test"
        settings = ensure_antigravity_headless_settings_file(str(self.folder), url)
        config = json.loads((self.folder / ".agents" / "mcp_config.json").read_text())
        self.assertEqual(config, {"mcpServers": {"acies": {"serverUrl": url}}})
        permissions = json.loads(Path(settings).read_text())["permissions"]
        for tool in ("list_files", "get_document_index", "search_text", "read_page", "read_region"):
            self.assertIn(f"mcp(acies/{tool})", permissions["allow"])
        self.assertNotIn("mcp(*)", permissions["allow"])
        self.assertEqual(set(permissions["deny"]), {"command(*)", "write_file(*)"})

    def test_mcp_index_search_region_excel_and_progress(self):
        import openpyxl
        import review_mcp

        xlsx = self.folder / "Panels.xlsx"
        wb = openpyxl.Workbook()
        ws1 = wb.active
        ws1.title = "LP"
        ws1.append(["Circuit", "Load", "Breaker"])
        ws1.append(["1", "Lighting", "20A/1P"])
        ws2 = wb.create_sheet("MDP")
        ws2.append(["Feeder", "Amps"])
        ws2.append(["Panel LP", "225A"])
        wb.save(xlsx)

        pdf = self.folder / "Plans.pdf"
        with pymupdf.open() as doc:
            p1 = doc.new_page(width=612, height=792)
            p1.insert_text((50, 50), "E01.00 POWER PLAN\nPanel LP located in Room 104")
            p2 = doc.new_page(width=612, height=792)
            p2.insert_text((50, 50), "E02.00 LIGHTING PLAN\nType F1 luminaire 277V")
            doc.save(pdf)

        progress_file = self.folder / "progress.json"
        with review_mcp.serve([pdf, xlsx], progress=progress_file) as (url, accessed):
            def call(name, arguments):
                return requests.post(url, timeout=5, json=dict(
                    jsonrpc="2.0", id=1, method="tools/call",
                    params=dict(name=name, arguments=arguments),
                )).json()["result"]

            files_res = json.loads(call("list_files", {})["content"][0]["text"])
            self.assertEqual([f["pages"] for f in files_res], [2, 2])

            idx = json.loads(call("get_document_index", {"file": 1})["content"][0]["text"])
            self.assertEqual(idx["pages"][0]["sheet"], "E01.00")
            self.assertEqual(idx["pages"][1]["sheet"], "E02.00")

            hits = json.loads(call("search_text", {"file": 1, "query": "Type F1"})["content"][0]["text"])
            self.assertEqual(hits["matches"][0]["page"], 2)

            xls_hits = json.loads(call("search_text", {"file": 2, "query": "225A"})["content"][0]["text"])
            self.assertEqual(xls_hits["matches"][0]["sheet"], "MDP")
            xls_page = call("read_page", {"file": 2, "page": 2})["content"][0]["text"]
            self.assertIn("Panel LP | 225A", xls_page)

            img_res = call("read_page", {"file": 1, "page": 1, "image": True})["content"]
            self.assertIn("Room 104", img_res[0]["text"])
            self.assertEqual(img_res[-1]["type"], "image")

            reg_res = call("read_region", {"file": 1, "page": 1, "x0": 0.0, "y0": 0.0, "x1": 0.6, "y1": 0.3})["content"]
            self.assertIn("Region", reg_res[0]["text"])
            self.assertEqual(reg_res[-1]["type"], "image")

            self.assertTrue(progress_file.is_file())
            progress = json.loads(progress_file.read_text())
            self.assertEqual(progress["totalFiles"], 2)
            self.assertIn(1, accessed.indexed_files)
            self.assertIn(2, accessed.searched_files)

    def test_narrative_previous_pdf_pre_diff_and_prose_json_parsing(self):
        prev_pdf = self.folder / "Prev.pdf"
        curr_pdf = self.folder / "Curr.pdf"
        with pymupdf.open() as doc:
            p1 = doc.new_page()
            p1.insert_text((50, 50), "E01.00\nPanel LP in Room 101")
            p2 = doc.new_page()
            p2.insert_text((50, 50), "E02.00\nUnchanged lighting sheet")
            doc.save(prev_pdf)
        with pymupdf.open() as doc:
            p1 = doc.new_page()
            p1.insert_text((50, 50), "E01.00\nPanel LP relocated to Room 104")
            p2 = doc.new_page()
            p2.insert_text((50, 50), "E02.00\nUnchanged lighting sheet")
            p3 = doc.new_page()
            p3.insert_text((50, 50), "E03.00\nNew panel schedule sheet")
            doc.save(curr_pdf)

        diff = word.compare_pdf_sets(prev_pdf, curr_pdf)
        self.assertEqual([s["sheet"] for s in diff["addedSheets"]], ["E03.00"])
        self.assertEqual([s["sheet"] for s in diff["changedSheets"]], ["E01.00"])
        self.assertEqual(diff["unchangedCount"], 1)

        def run(provider, folder, prompt, url):
            self.assertIn("previous_issue", prompt)
            self.assertIn("Automated sheet-level pre-diff", prompt)
            for idx in (1, 2):
                requests.post(url, timeout=3, json=dict(jsonrpc="2.0", id=idx, method="tools/call",
                    params=dict(name="read_page", arguments=dict(file=idx, page=1)))).raise_for_status()
            return "Here is the narrative JSON:\n```json\n" + json.dumps(self.data) + "\n```\nDone."

        service = Mock()
        service.run_word_review.side_effect = run
        result = word.generate("Narrative", "", str(curr_pdf), [], "codex", service,
                               previous_pdf=str(prev_pdf), discipline="Electrical")
        self.assertEqual(result, self.data)

    def test_plan_check_discipline_filter_allows_targeted_search(self):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 50), "Architectural Comment 1: Check door hardware.")
            doc.new_page().insert_text((50, 50), "Electrical Comment 2: Verify Panel LP AIC rating.")
            doc.save(self.source)

        def run(provider, folder, prompt, url):
            self.assertIn("ELECTRICAL ONLY", prompt)
            requests.post(url, timeout=3, json=dict(jsonrpc="2.0", id=1, method="tools/call",
                params=dict(name="search_text", arguments=dict(file=1, query="Electrical")))).raise_for_status()
            requests.post(url, timeout=3, json=dict(jsonrpc="2.0", id=2, method="tools/call",
                params=dict(name="read_page", arguments=dict(file=1, page=2)))).raise_for_status()
            return json.dumps(dict(reviewer="", phone="", address="", email="", review_number="PR-1",
                items=[dict(sheet="E01.00", comment="2. Verify Panel LP AIC rating.", response="Confirmed 22kAIC.")]))

        service = Mock()
        service.run_word_review.side_effect = run
        out = word.generate("Plan Check", "", str(self.source), [], "codex", service, discipline="Electrical")
        self.assertEqual(len(out["items"]), 1)

    def test_word_review_queue_async_update_and_cancel(self):
        queue = word.WordReviewQueue(self.folder / "queue")

        def run(provider, folder, prompt, url, cancel_event=None):
            requests.post(url, timeout=3, json=dict(jsonrpc="2.0", id=1, method="tools/call",
                params=dict(name="read_page", arguments=dict(file=1, page=1)))).raise_for_status()
            return json.dumps(self.data)

        service = Mock()
        service.run_word_review.side_effect = run
        job = queue.start("Narrative", "", str(self.source), [], "codex", service, project="250421")
        queue.threads.get(job["id"]) and queue.threads[job["id"]].join(timeout=5)
        done = queue.get(job["id"])
        self.assertEqual(done["status"], "ready")
        self.assertEqual(done["itemCount"], 3)

        edited = dict(self.data, items=[dict(discipline="Electrical", sheet="E2.1", change="Updated panel LP.")])
        updated = queue.update_draft(job["id"], edited)
        self.assertEqual(updated["itemCount"], 1)
        self.assertEqual(len(queue.list(kind="Narrative", project="250421")), 1)

    def test_antigravity_plan_check_requires_all_source_pages(self):
        with pymupdf.open() as doc:
            for number in (1, 2):
                doc.new_page().insert_text((50, 50), f"Comment {number}")
            doc.save(self.source)
        def run(provider, folder, prompt, url):
            self.assertFalse(list(Path(folder).glob("file_*")))
            requests.post(url, timeout=3, json=dict(jsonrpc="2.0", id=1, method="tools/call",
                params=dict(name="read_page", arguments=dict(file=1, page=1)))).raise_for_status()
            return "{}"
        service = Mock()
        service.run_word_review.side_effect = run
        with self.assertRaisesRegex(ValueError, "skipped pages"):
            word.generate("Plan Check", "", str(self.source), [], "antigravity", service)

    def test_narrative_template(self):
        target = self.folder / "draft.docx"
        args = ("templates/Narrative of Changes.docx", target, "Narrative", self.data,
                {"deliverableName": "Bulletin 2"}, "December 16, 2026")
        word.save_draft(*args)
        text = [p.text for p in Document(target).paragraphs]
        self.assertEqual(text[0], "Bulletin 2")
        self.assertEqual(text.count("E2.1"), 1)
        self.assertIn("Revised panel schedule.", text)
        self.assertNotIn("placeholder", text)
        self.assertNotIn("Mechanical", text)
        with self.assertRaises(FileExistsError):
            word.save_draft(*args)

    def test_plan_check_table(self):
        doc = Document()
        table = doc.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "E-1"
        table.cell(0, 1).text = ""
        table.cell(0, 1).add_paragraph("Response: ")
        draft = word.validate("Plan Check", dict(reviewer="", phone="", address="", email="", review_number="",
            items=[dict(sheet="E1", comment="1. Location?", response="Room 104."),
                   dict(sheet="[Verify]", comment="2. Rating?", response="[Verify] Confirm rating.")]))
        word.plan_check(doc, draft)
        self.assertEqual(len(table.rows), 2)
        self.assertIn("Response: Room 104.", table.cell(0, 1).text)
        self.assertIn("[Verify]", table.cell(1, 1).text)
        with self.assertRaises(ValueError):
            word.validate("Plan Check", {"items": []})
