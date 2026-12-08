"""Tests for the AI Intake Proposals staging queue, backend API, markup, and specs."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import intake_proposals
from test_data_file_storage import Api, main_module

REPO_ROOT = Path(__file__).resolve().parents[1]


class IntakeProposalNormalizationTests(unittest.TestCase):
    def test_parses_markdown_fenced_json_and_normalizes_fields(self):
        fenced = """Here are the proposals from your Outlook inbox:
```json
{
  "proposals": [
    {
      "type": "deliverable",
      "confidence": "HIGH",
      "summary": "Client requested Record Documents after final invoice.",
      "project": { "id": "251406", "name": "BofA - Peppertree Plaza" },
      "deliverable": {
        "name": "Record Documents",
        "due": "2026-12-10",
        "status": "waiting",
        "notes": "Joseph Omole noted formal request coming mid-next week.",
        "tasks": ["- Collect redlines", "Prepare final PDFs"]
      },
      "email": {
        "subject": "RE: 251406 Record Documents",
        "sender": "Joseph Omole <jomole@example.com>",
        "receivedAt": "2026-12-03",
        "url": "https://outlook.office.com/mail/id/abc123",
        "excerpt": "Final invoice and record docs request expected next week."
      }
    }
  ]
}
```"""
        items = intake_proposals.parse_intake_payload(fenced, default_source="Pasted JSON")
        self.assertEqual(1, len(items))
        prop = items[0]
        self.assertEqual("new_deliverable", prop["type"])
        self.assertEqual("pending", prop["status"])
        self.assertEqual("high", prop["confidence"])
        self.assertEqual("251406", prop["project"]["id"])
        self.assertEqual("Record Documents", prop["deliverable"]["name"])
        self.assertEqual("12/10/2026", prop["deliverable"]["due"])
        self.assertEqual("Waiting", prop["deliverable"]["status"])
        self.assertEqual(["- Collect redlines", "Prepare final PDFs"], prop["deliverable"]["tasks"])
        self.assertEqual("https://outlook.office.com/mail/id/abc123", prop["email"]["url"])

    def test_leaves_blank_or_invalid_due_dates_empty(self):
        self.assertEqual("", intake_proposals.normalize_due_date(""))
        self.assertEqual("", intake_proposals.normalize_due_date("mid-next week"))
        self.assertEqual("01/05/2027", intake_proposals.normalize_due_date("1/5/27"))
        self.assertEqual("12/18/2026", intake_proposals.normalize_due_date("2026-12-18T14:00:00Z"))

    def test_update_deliverable_preserves_empty_status_meaning_keep_current(self):
        items = intake_proposals.parse_intake_payload(
            {
                "type": "update_deliverable",
                "project": {"id": "251406"},
                "targetDeliverableName": "100% CD",
                "deliverable": {"notes": "Client pushed review to Friday."},
            }
        )
        self.assertEqual("update_deliverable", items[0]["type"])
        self.assertEqual("", items[0]["deliverable"]["status"])
        self.assertEqual("100% CD", items[0]["targetDeliverableName"])


class IntakeProposalStoreAndApiTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="acies-intake-proposals-")
        self.addCleanup(self._temp.cleanup)
        self.data_dir = Path(self._temp.name)
        patcher = patch.object(main_module, "get_app_data_dir", return_value=str(self.data_dir))
        patcher.start()
        self.addCleanup(patcher.stop)
        main_module._DATA_FILE_VERIFIED_SIGNATURES.clear()
        main_module._consume_data_recovery_notices()
        self.api = Api.__new__(Api)

    def test_auto_ingests_queue_files_dedupes_and_quarantines_bad_json(self):
        queue_dir = self.data_dir / "intake_queue"
        queue_dir.mkdir(parents=True, exist_ok=True)

        good_payload = {
            "proposals": [
                {
                    "type": "new_deliverable",
                    "project": {"id": "251406", "name": "BofA - Peppertree Plaza"},
                    "deliverable": {"name": "Record Documents", "status": "Waiting"},
                    "email": {"subject": "RE: 251406 Record Docs", "url": "https://outlook.office.com/mail/1"},
                }
            ]
        }
        (queue_dir / "01_batch.json").write_text(json.dumps(good_payload), encoding="utf-8")
        (queue_dir / "02_duplicate.json").write_text(json.dumps(good_payload), encoding="utf-8")
        (queue_dir / "03_broken.json").write_text("{not valid json", encoding="utf-8")

        result = self.api.get_intake_proposals()
        self.assertEqual("success", result["status"])
        self.assertEqual(1, result["pendingCount"])
        self.assertEqual(1, len(result["proposals"]))
        self.assertEqual(1, result["newlyIngestedCount"])

        # Good files moved to processed/, broken moved to errors/
        self.assertTrue((queue_dir / "processed" / "01_batch.json").is_file())
        self.assertTrue((queue_dir / "processed" / "02_duplicate.json").is_file())
        self.assertTrue((queue_dir / "errors" / "03_broken.json").is_file())
        self.assertFalse((queue_dir / "01_batch.json").exists())

    def test_import_approve_dismiss_restore_and_clear_lifecycle(self):
        payload = [
            {
                "type": "new_project",
                "project": {"id": "260101", "name": "New Branch"},
                "deliverable": {"name": "Site Survey", "due": "12/15/2026"},
            },
            {
                "type": "new_deliverable",
                "project": {"id": "251406"},
                "deliverable": {"name": "Plan Check Response"},
            },
        ]
        imported = self.api.import_intake_proposals(json.dumps(payload), "Pasted JSON")
        self.assertEqual("success", imported["status"])
        self.assertEqual(2, imported["addedCount"])
        self.assertEqual(2, imported["pendingCount"])

        id1, id2 = imported["addedIds"]

        approved = self.api.update_intake_proposal_status(
            id1, "approved", {"action": "new_project", "label": "Created project 260101"}
        )
        self.assertEqual("success", approved["status"])
        self.assertEqual(1, approved["pendingCount"])
        self.assertEqual("approved", approved["proposal"]["status"])
        self.assertEqual("Created project 260101", approved["proposal"]["appliedTarget"]["label"])

        dismissed = self.api.update_intake_proposal_status(id2, "dismissed")
        self.assertEqual(0, dismissed["pendingCount"])

        restored = self.api.update_intake_proposal_status(id2, "pending")
        self.assertEqual(1, restored["pendingCount"])
        self.assertEqual("pending", restored["proposal"]["status"])

        cleared = self.api.clear_reviewed_intake_proposals("approved")
        self.assertEqual(1, cleared["removedCount"])
        self.assertEqual(1, cleared["pendingCount"])
        self.assertEqual([id2], [p["id"] for p in cleared["proposals"]])


class IntakeProposalMarkupAndPackagingTests(unittest.TestCase):
    def test_header_button_and_review_dialog_markup_exist(self):
        html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
        for element_id in (
            "intakeProposalsBtn",
            "intakeProposalsBadge",
            "intakeProposalsDlg",
            "intakePendingPill",
            "intakeImportDrawer",
            "intakeJsonInput",
            "intakeImportPasteBtn",
            "intakeImportFileBtn",
            "intakeCopyPromptBtn",
            "intakeApproveAllBtn",
            "intakeDismissAllBtn",
            "intakeProposalsList",
        ):
            self.assertIn(f'id="{element_id}"', html)
        self.assertIn("intake_proposals.css", html)
        self.assertIn("intake_proposals_ui.js", html)

    def test_both_pyinstaller_specs_bundle_intake_assets(self):
        for spec_name in ("ACIES Scheduler.spec", "build-config/ACIES Scheduler.spec"):
            spec_text = (REPO_ROOT / spec_name).read_text(encoding="utf-8")
            with self.subTest(spec=spec_name):
                self.assertIn("intake_proposals.css", spec_text)
                self.assertIn("intake_proposals_ui.js", spec_text)


if __name__ == "__main__":
    unittest.main()
