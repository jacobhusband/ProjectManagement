import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["ACIES_NONINTERACTIVE"] = "1"

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import project_setup
from main import Api


def _touch(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_templates(root):
    tpl = root / "Company Files" / "Electrical" / "CAD Template"
    for name in ("E-0 Cover sheet.dwg", "E-1 Power.dwg", "E-2 Lighting.dwg", "E-7 SLD Panel Schedules.dwg"):
        _touch(tpl / name, name)
    for name in ("E00.00 Cover sheet.dwg", "E01.00 Power.dwg"):
        _touch(tpl / "Florida" / "24X36" / name, name)
    _touch(tpl / "x-TB.dwg", "titleblock")
    _touch(tpl / "rename_dwgs.py", "print()")
    _touch(tpl / "plot.log", "log")
    panels = _touch(root / "Company Files" / "Electrical" / "Panels.xls", "panels")
    return tpl, panels


class NamingTests(unittest.TestCase):
    def test_formats_every_style(self):
        self.assertEqual("E07.00 SLD.dwg", project_setup.rename_sheet_file("E-7 SLD.dwg", "E00.00"))
        self.assertEqual("E7.0 SLD.dwg", project_setup.rename_sheet_file("E-7 SLD.dwg", "E0.0"))
        self.assertEqual("E-7 SLD.dwg", project_setup.rename_sheet_file("E07.00 SLD.dwg", "E-0"))
        self.assertEqual("E-7.0 SLD.dwg", project_setup.rename_sheet_file("E-7 SLD.dwg", "E-0.0"))
        # E-0 keeps a non-zero sheet instead of dropping it.
        self.assertEqual("E-2.1 Lighting.dwg", project_setup.rename_sheet_file("E2.1 Lighting.dwg", "E-0"))

    def test_classifies_architect_sheet_codes(self):
        self.assertEqual("E0.0", project_setup.classify_sheet_code("A2.0"))
        self.assertEqual("E-0", project_setup.classify_sheet_code("A-1"))
        self.assertEqual("E00.00", project_setup.classify_sheet_code("A02.01"))
        self.assertEqual("E-0.0", project_setup.classify_sheet_code("A-2.1"))
        self.assertEqual("", project_setup.classify_sheet_code("A101"))
        self.assertEqual(["A2.0"], project_setup.extract_sheet_codes("THREE60-AMARA-CD-A2.0 RCP.pdf"))

    def test_project_name_keys(self):
        self.assertEqual("bofa", project_setup.client_key("BofA - Peppertree Plaza"))
        self.assertEqual("bofa", project_setup.client_key("BofA, 10422 San Pablo Ave., El Cerrito, CA"))
        self.assertEqual("FL", project_setup.project_state("BofA, 5590 W. Sample Rd., Margate, FL"))
        self.assertEqual(
            project_setup.architect_key(r"\\server\projects2\Gensler\BAC\2024\241870 BofA"),
            project_setup.architect_key(r"M:\Gensler\BAC\2025\251298 BofA"),
        )


class TemplateAndPlanTests(unittest.TestCase):
    def test_discovers_sets_and_prefers_state_set(self):
        with tempfile.TemporaryDirectory() as temp:
            tpl, _ = _make_templates(Path(temp))
            sets = project_setup.discover_template_sets(tpl)
            self.assertEqual(["", "Florida/24X36"], [item["id"] for item in sets])
            self.assertEqual(4, len(sets[0]["sheets"]))
            self.assertEqual("Florida/24X36", project_setup.recommend_template_set(sets, "FL"))
            self.assertEqual("", project_setup.recommend_template_set(sets, "CA"))

    def test_plan_and_execute_never_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tpl, panels = _make_templates(root)
            project = root / "261800 BofA, 1 Main St., Fresno, CA"
            electrical = project / "Electrical"
            existing = _touch(electrical / "E01.00 Power.dwg", "keep me")
            sets = project_setup.discover_template_sets(tpl)
            items = project_setup.build_plan(
                template_set=sets[0],
                style="E00.00",
                electrical_folder=str(electrical),
                xrefs_folder=str(project / "Xrefs"),
                titleblock_sources=project_setup.find_titleblock_sources(tpl),
                panels_workbook=str(panels),
                project_id="261800",
                folders=["Checkset", "Energy Forms"],
            )
            labels = [item["label"] for item in items]
            self.assertIn("E00.00 Cover sheet.dwg", labels)
            self.assertIn("E07.00 SLD Panel Schedules.dwg", labels)
            self.assertIn("261800 Panels.xls", labels)
            self.assertIn("Xrefs\\x-TB.dwg", labels)
            self.assertTrue(next(item for item in items if item["label"] == "E01.00 Power.dwg")["exists"])

            summary = project_setup.execute_plan(items)
            self.assertEqual([], summary["failed"])
            self.assertEqual("keep me", existing.read_text(encoding="utf-8"))
            self.assertTrue((electrical / "Checkset").is_dir())
            self.assertTrue((electrical / "Energy Forms").is_dir())
            self.assertTrue((electrical / "261800 Panels.xls").is_file())
            self.assertTrue((project / "Xrefs" / "x-TB.dwg").is_file())
            self.assertEqual(1, len(summary["skipped"]))
            self.assertFalse((electrical / "rename_dwgs.py").exists())


class DecisionTests(unittest.TestCase):
    def _history_projects(self, root, client, style_name):
        projects = []
        for index in range(3):
            path = root / "Gensler" / "BAC" / "2025" / f"25010{index} {client}, Somewhere, CA"
            _touch(path / "Electrical" / style_name)
            projects.append({"id": f"25010{index}", "name": f"{client}, Somewhere, CA", "path": str(path)})
        return projects

    def test_local_decision_follows_same_client_history(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            projects = self._history_projects(root, "BofA", "E01.00 Power.dwg")
            project = root / "Gensler" / "BAC" / "2026" / "261900 BofA, New Site, CA"
            project.mkdir(parents=True)

            def electrical_for(item):
                folder = os.path.join(item["path"], "Electrical")
                return folder if os.path.isdir(folder) else ""

            evidence = project_setup.gather_evidence(
                str(project), "BofA, New Site, CA", "", "", "",
                projects=projects, electrical_folder_for=electrical_for,
            )
            self.assertEqual(3, len(evidence["history"]))
            decision = project_setup.decide_locally(evidence)
            self.assertEqual("E00.00", decision["style"])
            self.assertGreater(decision["confidence"], 0.9)

    def test_no_evidence_uses_last_style_then_template_default(self):
        evidence = project_setup.gather_evidence("", "Someone, CA", "", "", "")
        self.assertEqual("E-0", project_setup.decide_locally(evidence)["style"])
        evidence["lastStyle"] = "E0.0"
        self.assertEqual("E0.0", project_setup.decide_locally(evidence)["style"])

    def test_decision_1_payload_and_answer(self):
        captured = {}

        class FakeResponse:
            def raise_for_status(self):
                return None

            def json(self):
                return {"answers": {
                    "sheet_style": {"choice": "E0.0", "confidence": 0.91, "probabilities": {"E0.0": 0.91}},
                    "template_set": {"choice": "standard", "confidence": 0.8},
                }}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_post(url, headers=None, json=None, timeout=None, allow_redirects=None):
            captured.update(url=url, headers=headers, json=json)
            return FakeResponse()

        evidence = {
            "projectName": "AAA, South Jordan, UT",
            "state": "UT",
            "existingElectrical": {"samples": []},
            "arch": {"samples": ["A2.0"]},
            "history": [],
            "lastStyle": "",
        }
        sets = [{"id": "", "label": "Standard", "sheets": [{"fileName": "E-1 Power.dwg"}]},
                {"id": "Florida/24X36", "label": "Florida / 24X36", "sheets": [{"fileName": "E01.00 Power.dwg"}]}]
        with patch.object(project_setup.requests, "post", side_effect=fake_post):
            result, reason = project_setup.decide_with_decision_1(evidence, sets, "key-123")
        self.assertIsNone(reason)
        self.assertEqual("E0.0", result["style"])
        self.assertEqual("", result["templateSet"])
        self.assertEqual(project_setup.DECISION_URL, captured["url"])
        self.assertEqual("gemini-decision-1", captured["json"]["model"])
        self.assertEqual(set(project_setup.STYLE_IDS), set(captured["json"]["questions"]["sheet_style"]["criteria"]))
        self.assertIn("template_set", captured["json"]["questions"])

    def test_decision_1_without_key_falls_back(self):
        result, reason = project_setup.decide_with_decision_1({}, [], "")
        self.assertIsNone(result)
        self.assertIn("local naming rules", reason)


class ApiTests(unittest.TestCase):
    def _api(self, projects):
        api = Api.__new__(Api)
        api.test_mode = True
        api.get_user_settings = lambda: {}
        api.get_tasks = lambda: projects
        api._resolve_panel_schedule_api_key = lambda: ""
        return api

    def test_preview_then_run_copies_templates(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tpl, panels = _make_templates(root)
            project = root / "Clients" / "2026" / "261950 Charles Schwab, 1 Wall St., La Jolla, CA"
            (project / "Electrical" / "Calculations").mkdir(parents=True)
            (project / "Xrefs").mkdir()
            past = root / "Clients" / "2025" / "250945 Charles Schwab, Atlanta, GA"
            _touch(past / "Electrical" / "E1.1 LIGHTING PLAN.dwg")
            projects = [{"id": "250945", "name": "Charles Schwab, Atlanta, GA", "path": str(past)}]
            api = self._api(projects)
            options = {"templateFolder": str(tpl), "panelsWorkbook": str(panels)}

            preview = api.preview_project_setup(str(project), None, options)
            self.assertEqual("success", preview["status"], preview)
            self.assertEqual("261950", preview["projectId"])
            self.assertEqual("E0.0", preview["decision"]["style"])
            self.assertEqual("", preview["recommendedTemplateSet"])
            self.assertEqual(["x-TB.dwg"], preview["titleblocks"])
            self.assertEqual(["Checkset", "Energy Forms"], preview["folders"])

            result = api.run_project_setup({
                "projectRoot": preview["projectRoot"],
                "projectId": preview["projectId"],
                "style": "E0.0",
                "templateSetId": "",
                "templateFolder": str(tpl),
                "panelsWorkbook": str(panels),
                "folders": ["Checkset", "Energy Forms"],
                "excludedSources": ["E-7 SLD Panel Schedules.dwg"],
            })
            self.assertEqual("success", result["status"], result)
            electrical = project / "Electrical"
            self.assertTrue((electrical / "E0.0 Cover sheet.dwg").is_file())
            self.assertTrue((electrical / "E1.0 Power.dwg").is_file())
            self.assertFalse((electrical / "E7.0 SLD Panel Schedules.dwg").exists())
            self.assertTrue((electrical / "261950 Panels.xls").is_file())
            self.assertTrue((electrical / "Checkset").is_dir())
            self.assertTrue((project / "Xrefs" / "x-TB.dwg").is_file())

            again = api.run_project_setup({
                "projectRoot": preview["projectRoot"], "style": "E0.0", "templateSetId": "",
                "templateFolder": str(tpl), "panelsWorkbook": str(panels),
            })
            # Only the sheet left out the first time is new; everything else is skipped untouched.
            self.assertEqual(["E7.0 SLD Panel Schedules.dwg"], [os.path.basename(p) for p in again["copied"]])
            self.assertEqual(7, len(again["skipped"]))

    def test_preview_without_activity_opens_no_tray_entry(self):
        # A status with no activity id makes the tray open an entry nothing ever completes.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tpl, panels = _make_templates(root)
            project = root / "261952 Somewhere, CA"
            project.mkdir()
            api = self._api([])
            calls = []
            api._notify_tool_status = lambda *args, **kwargs: calls.append((args, kwargs))
            preview = api.preview_project_setup(
                str(project), None, {"templateFolder": str(tpl), "panelsWorkbook": str(panels)}
            )
            self.assertEqual("success", preview["status"], preview)
            self.assertEqual([], calls)

    def test_preview_reports_missing_template_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp) / "261951 Somewhere, CA"
            project.mkdir()
            api = self._api([])
            result = api.preview_project_setup(str(project), None, {"templateFolder": str(Path(temp) / "nope")})
            self.assertEqual("template_folder_missing", result["code"])

    def test_run_rejects_unknown_style(self):
        with tempfile.TemporaryDirectory() as temp:
            api = self._api([])
            result = api.run_project_setup({"projectRoot": temp, "style": "X9"})
            self.assertEqual("error", result["status"])


if __name__ == "__main__":
    unittest.main()
