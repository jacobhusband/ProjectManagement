"""AI-proposed email filing: the agent names an email and a folder, the app saves it."""

import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import local_agent_service as las
from test_deliverable_email_archive import Attachment
from test_page_email_attachment_backend import Api, _FakeMailItem, _FakeSelection


def _mail(subject, received, entry_id, attachments=()):
    mail = _FakeMailItem(subject=subject, entry_id=entry_id)
    mail.Class = 43
    mail.ReceivedTime = received
    mail.SentOn = received
    mail.Attachments = _FakeSelection(attachments)
    return mail


class _Items:
    def __init__(self, mails):
        self._mails = list(mails)
        self._index = 0

    def Sort(self, prop, descending):
        attr = prop.strip("[]")
        self._mails.sort(key=lambda m: getattr(m, attr), reverse=descending)

    def GetFirst(self):
        self._index = 0
        return self.GetNext()

    def GetNext(self):
        if self._index >= len(self._mails):
            return None
        self._index += 1
        return self._mails[self._index - 1]


class _Namespace:
    def __init__(self, inbox=(), sent=()):
        self.folders = {6: list(inbox), 5: list(sent)}

    def GetItemFromID(self, entry_id):
        for mail in self.folders[6] + self.folders[5]:
            if mail.EntryID == entry_id:
                return mail
        raise RuntimeError("The message could not be found.")

    def GetDefaultFolder(self, folder_id):
        return type("Folder", (), {"Items": _Items(self.folders[folder_id])})()


def _local(hour, minute=0):
    # pywin32 hands back Outlook's local times labelled as UTC.
    return datetime.datetime(2026, 12, 11, hour, minute, tzinfo=datetime.timezone.utc)


class NormalizeEmailSaveTests(unittest.TestCase):
    def test_extracts_and_normalizes_entries(self):
        reply = """Two emails to file.

```json
{"emailSaves": [
  {"messageId": "ENTRY-1", "subject": "RE: Lighting", "receivedAt": "2026-12-11T10:54:15",
   "projectId": "260512", "category": "Submittals", "discipline": "elec",
   "description": "Lighting Submittal: Rev 1", "attachments": ["a.pdf"]},
  {"messageId": "ENTRY-2", "projectId": "260157", "category": "RFIs", "description": "Pre-Bid RFIs",
   "date": "2026-12-08"},
  {"messageId": "ENTRY-3", "projectId": "260157", "category": "submittal", "description": "No discipline"},
  {"messageId": "ENTRY-4", "projectId": "260157", "category": "../escape", "description": "Bad"},
  {"projectId": "260157", "category": "rfi", "description": "Nothing to find it by"}
]}
```"""
        actions = las.extract_agent_actions_from_text(reply)
        saves = actions["emailSaves"]
        self.assertEqual(2, saves["count"])
        first, second = saves["items"]
        self.assertEqual("submittal", first["category"])
        self.assertEqual("Electrical", first["discipline"])
        self.assertEqual("2026-12-11 Lighting Submittal_ Rev 1", first["folderName"])
        self.assertEqual("Submittals\\Electrical\\2026-12-11 Lighting Submittal_ Rev 1", first["destination"])
        self.assertEqual("RFI\\2026-12-08 Pre-Bid RFIs", second["destination"])
        self.assertEqual("Two emails to file.", las.format_clean_assistant_response(reply, actions))

    def test_bare_block_gets_a_summary_line(self):
        reply = '```json\n{"emailSaves": [{"messageId": "X", "projectId": "1", "category": "rfi", "description": "D"}]}\n```'
        actions = las.extract_agent_actions_from_text(reply)
        self.assertEqual(
            "1 email ready to file. Save each one below.",
            las.format_clean_assistant_response(reply, actions),
        )

    def test_agent_is_told_how_to_file_emails(self):
        self.assertIn("emailSaves", las.INTAKE_PROPOSALS_SCHEMA_MD)


class SaveEmailToProjectTests(unittest.TestCase):
    def setUp(self):
        self.api = Api.__new__(Api)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "260512 AAA Newark"
        self.root.mkdir()
        self.project = {"id": "260512", "name": "AAA Newark", "path": str(self.root)}
        self.lighting = _mail("RE: Lighting", _local(10, 54), "ENTRY-1", [Attachment("Lighting.pdf")])
        self.other = _mail("RE: Lighting", _local(9, 0), "ENTRY-2")
        self.namespace = _Namespace(inbox=[self.lighting, self.other])

    def save(self, **overrides):
        payload = {
            "messageId": "ENTRY-1", "subject": "RE: Lighting", "receivedAt": "2026-12-11T10:54:00",
            "projectId": "260512", "category": "submittal", "discipline": "Electrical",
            "description": "Lighting Submittal",
        }
        payload.update(overrides)
        with patch.object(self.api, "_find_project_record_by_id", return_value=self.project), \
                patch.object(self.api, "_get_desktop_outlook_namespace", return_value=(None, self.namespace)), \
                patch.object(self.api, "_run_with_outlook_com", side_effect=lambda callback: callback()):
            return self.api.ai_agent_save_email_to_project(payload)

    def test_saves_message_and_attachments_by_entry_id(self):
        result = self.save()
        self.assertEqual("success", result["status"], result)
        folder = self.root / "Submittals" / "Electrical" / "2026-12-11 Lighting Submittal"
        self.assertEqual(folder, Path(result["folder"]))
        self.assertEqual(1, result["attachmentCount"])
        self.assertTrue((folder / "Lighting.pdf").exists())
        self.assertEqual(folder / "RE_ Lighting.msg", Path(result["emailPath"]))
        self.assertTrue(Path(result["emailPath"]).exists())
        self.assertEqual(["Lighting.pdf", "RE_ Lighting.msg"], sorted(p.name for p in folder.iterdir()))

    def test_finds_message_by_subject_and_utc_time_without_entry_id(self):
        # Connector times are real UTC; Outlook's are local, 8 hours behind here.
        result = self.save(messageId="", receivedAt="2026-12-11T18:54:00Z")
        self.assertEqual("success", result["status"], result)
        self.assertIsNotNone(self.lighting.saved_to)
        self.assertIsNone(self.other.saved_to)

    def test_falls_back_when_entry_id_is_stale(self):
        result = self.save(messageId="GONE", receivedAt="2026-12-11T09:00:30")
        self.assertEqual("success", result["status"], result)
        self.assertIsNotNone(self.other.saved_to)

    def test_unknown_message_saves_nothing(self):
        result = self.save(messageId="", subject="Something else")
        self.assertEqual("error", result["status"])
        self.assertFalse((self.root / "Submittals").exists())

    def test_rejects_missing_project_folder_and_bad_category(self):
        self.assertEqual("error", self.save(category="../../escape")["status"])
        self.project["path"] = str(self.root / "missing")
        self.assertEqual("error", self.save()["status"])
        self.project["path"] = ""
        self.assertEqual("error", self.save()["status"])

    def test_uses_local_folder_when_working_locally(self):
        local = self.root.parent / "local copy"
        local.mkdir()
        self.project.update(workLocally=True, localProjectPath=str(local))
        result = self.save(category="correspondence")
        self.assertEqual("success", result["status"], result)
        self.assertEqual(local / "Documents" / "Correspondence", Path(result["folder"]).parent)


if __name__ == "__main__":
    unittest.main()
