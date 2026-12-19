import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
import pdf_engine

import review_context as context
from submittal_reviews import ReviewQueue


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "Account" / "2026" / "123456 Project"
        self.root.mkdir(parents=True)
        env = patch.dict(os.environ, APPDATA=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.source = self.root / "question.pdf"
        self.source.write_bytes(pdf_engine.text_to_pdf_bytes("Can we reuse panel LP?"))
        self.plan = self.root / "Electrical set.pdf"
        self.plan.write_bytes(b"plan")

    def select(self, kind, key=""):
        return context.select(str(self.root), kind, "Panel LP", [self.source], key, "https://example.invalid")

    def test_optional_prototype_and_previous_issue(self):
        self.assertEqual([f["path"] for f in self.select("Submittal")["files"]], [str(self.plan)])
        proto = self.home / "prototype.pdf"
        proto.write_bytes(b"prototype")
        folder = self.home / "AciesPdfEditor"
        folder.mkdir()
        (folder / "account-prototypes.json").write_text(json.dumps({
            "Accounts": {"ACCOUNT": {"PrototypePdfPath": str(proto)}}}))
        old = self.root / "Electrical old.pdf"
        old.write_bytes(b"older")
        os.utime(old, (100000, 100000))
        self.assertEqual([f["path"] for f in self.select("Submittal")["files"]], [str(self.plan), str(proto)])
        self.assertEqual([f["path"] for f in self.select("Narrative")["files"]], [str(self.plan), str(old)])

    @patch("review_context.requests.post")
    def test_all_tools_send_bounded_evidence_and_honor_empty_selection(self, post):
        (self.root / "billing invoice.pdf").write_bytes(b"private")
        response = post.return_value.__enter__.return_value
        response.json.return_value = {"answers": {"ref_0": {"choice": "skip", "confidence": .97}}}
        for kind in context.GUIDANCE:
            with self.subTest(kind=kind):
                result = self.select(kind, "key")
                self.assertEqual(result["files"], [])
                payload = post.call_args.kwargs["json"]
                self.assertEqual(payload["model"], "gemini-decision-2")
                prompt = payload["input"][0]["text"]
                self.assertIn(context.guidance_for(kind), prompt)
                self.assertNotIn("question.pdf", prompt)
                self.assertNotIn("invoice", prompt)
                self.assertNotIn(str(self.home), prompt)
                self.assertIn("reuse panel LP", str(payload["input"]))
                self.assertEqual(payload["input"][-1]["type"], "image")
        response.json.return_value = {"answers": {"ref_0": {"choice": "../fake.pdf", "confidence": 1}}}
        self.assertIn("local", self.select("Plan Check", "key")["message"])

    @patch("submittal_reviews.launch")
    @patch("review_context.requests.post")
    def test_rfi_packet_and_references_are_distinct(self, post, launch):
        launch.return_value.poll.return_value = None
        screenshot = self.root / "site.png"
        Image.new("RGB", (12, 12)).save(screenshot)
        survey = self.root / "Electrical survey report.docx"
        survey.write_bytes(b"report")
        def decide(*args, **kwargs):
            payload = kwargs["json"]
            self.assertEqual(sum(part["type"] == "image" for part in payload["input"]), 2)
            prompt = payload["input"][0]["text"]
            tags = json.loads(prompt.split("Notes and inventory: ")[1])[1]
            answers = {tag: dict(choice="include" if row[0] == "Survey" else "skip", confidence=.92)
                       for tag, row in tags.items()}
            post.return_value.__enter__.return_value.json.return_value = dict(answers=answers)
            return post.return_value
        post.side_effect = decide
        queue = ReviewQueue(self.home / "queue")
        row = queue.start("123456", "dlv", str(self.source), str(self.root), "Reuse?", "codex", "RFI",
                          dict(confirmed=True, folder=str(self.root), additional=[str(screenshot)]), "key", "url")
        request = json.loads((queue.root / row["id"] / "request.json").read_text())
        self.assertEqual([r["path"] for r in request["References"]], [str(survey)])
        self.assertEqual(len(request["RfiSources"]), 2)
        self.assertIn("1 of 2", row["selectionMessage"])

    def test_date_aware_sorting_classification_candidates_and_submittals(self):
        rev_dir = self.root / "PDF" / "2026-05-01 Permit Revision"
        rev_dir.mkdir(parents=True)
        newer_issue = rev_dir / "E01.00 Power.pdf"
        newer_issue.write_bytes(b"new issue")
        os.utime(newer_issue, (1700000000, 1700000000))

        old_dir = self.root / "Archive" / "2025-01-10"
        old_dir.mkdir(parents=True)
        older_issue_touched = old_dir / "E01.00 Power.pdf"
        older_issue_touched.write_bytes(b"old issue")
        os.utime(older_issue_touched, (1800000000, 1800000000))

        sched = self.root / "Electrical" / "250421 Panels.xlsx"
        sched.parent.mkdir(parents=True, exist_ok=True)
        sched.write_bytes(b"xlsx")

        rows, _ = context.inventory(self.root, [self.source])
        by_path = {r["path"]: r for r in rows}
        self.assertEqual(by_path[str(newer_issue)]["kind"], "Electrical")
        self.assertEqual(by_path[str(newer_issue)]["issueDate"], "2026-05-01")
        self.assertEqual(by_path[str(sched)]["kind"], "Schedule")
        elec_paths = [r["path"] for r in rows if r["kind"] == "Electrical"]
        self.assertLess(elec_paths.index(str(newer_issue)), elec_paths.index(str(older_issue_touched)))

        selected = self.select("Plan Check")
        self.assertGreaterEqual(len(selected["candidates"]), len(selected["files"]))

        sub_dir = self.root / "Submittals" / "Electrical" / "2026-06-01 Lighting"
        sub_dir.mkdir(parents=True)
        pkg = sub_dir / "Lighting Fixtures Submittal.pdf"
        pkg.write_bytes(b"submittal")
        marked = sub_dir / "Lighting Fixtures Submittal_Reviewed.pdf"
        marked.write_bytes(b"reviewed")
        found = context.suggest_submittals(str(self.root), "Lighting Fixtures", [])
        self.assertEqual([f["path"] for f in found["files"]], [str(pkg)])
        self.assertEqual(found["selected"], str(pkg))

    def test_mechanical_discipline_classifies_and_selects_mechanical_sets(self):
        mech = self.root / "PDF" / "2026-04-01 M2.1 Mechanical Plan.pdf"
        mech.parent.mkdir(parents=True)
        mech.write_bytes(b"mech")
        mep = self.root / "MEP set.pdf"
        mep.write_bytes(b"mep")

        rows, _ = context.inventory(self.root, [self.source], "Mechanical")
        kinds = {Path(r["path"]).name: r["kind"] for r in rows}
        self.assertEqual(kinds[mech.name], "Mechanical")
        self.assertEqual(kinds[self.plan.name], "Electrical")
        self.assertEqual(kinds[mep.name], "Mechanical")
        # Electrical stays the default, and a combined MEP set follows the active discipline.
        rows, _ = context.inventory(self.root, [self.source])
        self.assertEqual({Path(r["path"]).name: r["kind"] for r in rows}[mep.name], "Electrical")

        picked = context.select(str(self.root), "Submittal", "", [self.source], "", "https://example.invalid",
                                discipline="Mechanical")
        picked_kinds = {f["kind"] for f in picked["files"]}
        self.assertIn("Mechanical", picked_kinds)
        self.assertNotIn("Electrical", picked_kinds)
        self.assertIn("mechanical plans", context.guidance_for("Submittal", "Mechanical"))
        self.assertIn("equipment schedules", context.guidance_for("Plan Check", "Mechanical"))

    @patch("review_context.requests.post")
    def test_plumbing_prompt_names_the_discipline(self, post):
        post.return_value.__enter__.return_value.json.return_value = {
            "answers": {"ref_0": {"choice": "skip", "confidence": .9}}}
        context.select(str(self.root), "RFI", "", [self.source], "key", "https://example.invalid",
                       discipline="Plumbing")
        prompt = post.call_args.kwargs["json"]["input"][0]["text"]
        self.assertIn("plumbing and architectural sets", prompt)
        self.assertNotIn("electrical and architectural", prompt)

    def test_submittals_in_the_active_discipline_folder_rank_first(self):
        elec = self.root / "Submittals" / "Electrical" / "Pump Submittal.pdf"
        plumb = self.root / "Submittals" / "Plumbing" / "Pump Submittal.pdf"
        for path, stamp in ((elec, 1800000000), (plumb, 1700000000)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"pdf")
            os.utime(path, (stamp, stamp))
        found = context.suggest_submittals(str(self.root), "Pump", [], discipline="Plumbing")
        self.assertEqual(found["files"][0]["path"], str(plumb))
        found = context.suggest_submittals(str(self.root), "Pump", [])
        self.assertEqual(found["files"][0]["path"], str(elec))
