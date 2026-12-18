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

    def test_decision_2_payload_and_answer(self):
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
            result, reason = project_setup.decide_with_decision_2(evidence, sets, "key-123")
        self.assertIsNone(reason)
        self.assertEqual("E0.0", result["style"])
        self.assertEqual("", result["templateSet"])
        self.assertEqual(project_setup.DECISION_URL, captured["url"])
        self.assertEqual("gemini-decision-2", captured["json"]["model"])
        self.assertEqual(set(project_setup.STYLE_IDS), set(captured["json"]["questions"]["sheet_style"]["criteria"]))
        self.assertIn("template_set", captured["json"]["questions"])

    def test_decision_2_without_key_falls_back(self):
        result, reason = project_setup.decide_with_decision_2({}, [], "")
        self.assertIsNone(result)
        self.assertIn("local naming rules", reason)


class ApiTests(unittest.TestCase):
    def test_branch_copy_preserves_layout_files_and_guards_against_generic_setup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tpl, _ = _make_templates(root)
            branch = tpl / "Charles Schwab"
            names = ["E2.1 POWER AND SYSTEM PLAN.dwg", "E5.5 AV.dwg", "E6.1 ENERGY.dwg",
                     "E_MEP1.1 COORDINATION.dwg"]
            for name in names + ["x-TB.dwg", "WLstamp.tiff", "old.bak"]:
                _touch(branch / name, name)
            project = root / "Charles Schwab" / "261234 Branch"
            project.mkdir(parents=True)
            api = self._api([])
            options = dict(templateFolder=str(tpl), panelsWorkbook="")
            preview = api.preview_project_setup(str(project), None, options)
            profile = preview["accountSet"]
            self.assertEqual(str(branch), profile["folder"])
            self.assertEqual(names[2:], profile["optional"])
            self.assertNotIn("Charles Schwab", [s["id"] for s in preview["templateSets"]])
            req = dict(options, projectRoot=str(project), style="E0.0", templateSetId=profile["id"],
                       accountSource=str(branch), accountFiles=names, excludedSources=names[2:],
                       includeTitleblock=False)
            for override in (dict(autoSetupBackgrounds=True), dict(includeTitleblock=True),
                             dict(accountSource=temp), dict(accountFiles=[])):
                self.assertEqual("error", api.run_project_setup({**req, **override})["status"])
            result = api.run_project_setup(req)
            self.assertEqual("success", result["status"], result)
            self.assertEqual(names[:2], [Path(p).name for p in result["copied"]])
            self.assertEqual(names[0], (project / "Electrical" / names[0]).read_text())
            self.assertFalse(api.run_project_setup(req)["copied"])

    def test_novi_cleanup_uses_one_matching_pair_and_never_overwrites(self):
        import cad_accounts as accounts
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "novi"
            _touch(source / accounts.POWER)
            project = root / "260868 Charles Schwab Geneva"
            x = project / "Xrefs"
            _touch(x / "X-252-49_BS.dwg")
            _touch(x / "X-252-51_TB.dwg")
            with patch.object(accounts, "schwab_sources", return_value=[(source, "Novi 260944 (local)")]):
                profile = accounts.account_set(str(project), "", temp)
            self.assertIsNone(accounts.power_inputs(profile, x, "260868"))
            _touch(x / "X-252-49_TB.dwg")
            pair = accounts.power_inputs(profile, x, "260868")
            self.assertEqual("X-252-49_TB.dwg", pair["titleblock"])
            self.assertIsNone(accounts.power_inputs(profile, x, "260944"))
            paths = dict(xrefsFolder=x, electricalFolder=project / "Electrical")
            existing = _touch(paths["electricalFolder"] / accounts.POWER_FOLDER / accounts.POWER, "keep")
            with self.assertRaises(FileExistsError):
                accounts.clean_power(profile, paths, "260868", pair)
            self.assertEqual("keep", existing.read_text())
            _touch(x / "X-252-51_BS.dwg")
            self.assertIsNone(accounts.power_inputs(profile, x, "260868"))
            with self.assertRaises(ValueError):
                accounts.clean_power(profile, paths, "260868", pair)

    def test_schwab_scope_maps_layouts_and_plan_references(self):
        import schwab_set
        jobs = {}
        def run(source, job):
            if job["Operation"] == "setup-apply":
                code = job["Setup"]["SheetNumber"]
                jobs[code] = (source, job)
                return {"layout": code}
            self.assertEqual(["E2.1"] if source.name == "E2.1.dwg" else [source.stem], job["Layouts"])
        sources = {name: name for name in schwab_set.CODES + ["E_MEP1.1"]}
        schwab_set.generate(run, sources, Path("set"), schwab_set.CODES, (100, 200))
        self.assertEqual(15, len(jobs))
        self.assertNotIn("E2.1", jobs)
        self.assertEqual("E2.5", jobs["E2.4"][1]["Setup"]["TargetLayoutName"])
        self.assertEqual("E4.1", jobs["E4.2"][0])
        self.assertEqual("Xrefs/Branch-Demo.dwg", jobs["E1.0"][1]["Files"][1])
        for code in ("MEP1.1", "E1.1"):
            self.assertEqual("Xrefs/Branch-RCP.dwg", jobs[code][1]["Files"][1])

    def test_adaptive_scope_and_nested_branch_references(self):
        import cad_accounts as accounts
        import schwab_set
        with tempfile.TemporaryDirectory() as temp:
            x = Path(temp)
            profile = dict(sourceLabel="Novi 260944", sheets=[dict(fileName=accounts.POWER)])
            for name in ["X-111-20_BS (E).dwg","X-111-20_TB.dwg","111-20 A1.1 CL.dwg",
                         "111-20 A1.1 CL (E).dwg","111-20 1 D1.0 DE (E).dwg","999-11 A1.1 CL.dwg"]:
                _touch(x/name)
            pair = accounts.power_inputs(profile,x,"267890")
            for i in range(1,4):
                _touch(x/f"dual greeter desk{i}.png")
            refs = schwab_set.references(x,pair["base"])
            self.assertEqual("111-20 A1.1 CL (E).dwg",refs["Branch-RCP.dwg"])
            self.assertNotIn("E5.6",schwab_set.scope(refs))
            _touch(x/"dual greeter desk4.png")
            refs = schwab_set.references(x,pair["base"])
            codes = schwab_set.scope(refs)
            self.assertEqual(15,len(codes))
            self.assertEqual(["E5.6","E6.1"],codes[-2:])
            self.assertNotIn("E1.0",codes)
            self.assertNotIn("E2.4",codes)
            self.assertEqual(schwab_set.CODES,schwab_set.scope(refs,True,True,False))

    def test_existing_scope_requires_matching_architect_sheet_and_notes(self):
        import schwab_scope
        label = "A1.1 REFLECTED CEILING PLAN 212.034 NEW 24"
        existing = " THROUGHOUT EXISTING SUITE CEILING TILE AND GRID TO REMAIN"
        no_work = " NO NEW WORK IN THIS ROOM EXISTING GRID CEILING"
        self.assertEqual("remain", schwab_scope.classify(label+existing,"212-34"))
        self.assertEqual("no-work", schwab_scope.classify(label+no_work,"212-34"))
        self.assertIsNone(schwab_scope.classify(label+existing,"212-35"))
        self.assertIsNone(schwab_scope.classify(label,"212-34"))
        self.assertIsNone(schwab_scope.classify(label.replace("A1.1","A1.0")+existing,"212-34"))
        self.assertEqual({},schwab_scope.setup({}, "base", "rcp"))
        self.assertEqual({},schwab_scope.setup({"kind":"remain"}, "base", None))

    def test_branch_matching(self):
        import cad_accounts
        with patch.object(cad_accounts, "schwab_sources", return_value=[]):
            for name in ("Bank of America", "Tesla", "Schwab Street", "Charles Schwabish"):
                self.assertIsNone(cad_accounts.account_set("Local Projects", name, "tpl"))
            self.assertEqual([], cad_accounts.account_set("Local Projects", "Charles Schwab, Geneva", "tpl")["sheets"])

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

    def test_cad_failure_leaves_new_sheets_available_for_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tpl, panels = _make_templates(root)
            project = root / "261401 Test"
            existing = _touch(project / "Electrical" / "E-1 Power.dwg", "user work")
            api = self._api([])
            request = {"projectRoot": str(project), "style": "E-0", "templateFolder": str(tpl),
                       "panelsWorkbook": str(panels), "autoSetupBackgrounds": True}
            with patch("project_setup_cad.apply_backgrounds", side_effect=ValueError("RCP unavailable")):
                failed = api.run_project_setup(request)
            self.assertEqual("partial", failed["status"])
            self.assertIn("No new sheets saved", failed["message"])
            self.assertEqual([existing], list(existing.parent.glob("*.dwg")))

            def configure(*, pending_sheets, **kwargs):
                self.assertEqual(3, len(pending_sheets))
                self.assertNotIn(str(existing), pending_sheets)
                for target in pending_sheets:
                    self.assertFalse(Path(target).exists())
                    _touch(Path(target), "configured")
                return {"sheetsConfigured": [{"file": path} for path in pending_sheets]}

            with patch("project_setup_cad.apply_backgrounds", side_effect=configure):
                retry = api.run_project_setup(request)
            self.assertEqual("success", retry["status"], retry)
            self.assertEqual(3, len(retry["copied"]))
            self.assertEqual("user work", existing.read_text())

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
