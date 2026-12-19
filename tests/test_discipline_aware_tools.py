"""Tools follow the active discipline (Electrical, Mechanical, Plumbing)."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["ACIES_NONINTERACTIVE"] = "1"

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import main as main_module
from main import Api


def settings(**overrides):
    value = main_module.build_default_user_settings()
    value.update(overrides)
    return value


class ActiveDisciplineFallbackTests(unittest.TestCase):
    def setUp(self):
        self.api = Api.__new__(Api)

    def test_fallback_prefers_header_active_discipline(self):
        self.assertEqual("Mechanical", self.api._primary_discipline_from_settings(
            settings(discipline=["Electrical", "Mechanical"], activeDiscipline="Mechanical")))
        self.assertEqual("Plumbing", self.api._primary_discipline_from_settings(
            settings(discipline=["Plumbing"], activeDiscipline="")))
        self.assertEqual("Electrical", self.api._primary_discipline_from_settings({}))
        self.assertEqual("Electrical", self.api._primary_discipline_from_settings(None))

    def test_context_without_project_uses_active_discipline(self):
        result = self.api._resolve_workroom_context(
            settings(discipline=["Electrical"], activeDiscipline="Plumbing"), None)
        self.assertEqual("Plumbing", result["discipline"])

    def test_manual_launch_honors_explicit_discipline(self):
        result = self.api._resolve_workroom_context(
            settings(discipline=["Electrical"], activeDiscipline="Electrical"),
            {"source": "manual", "projectPath": r"C:\Proj", "discipline": "Mechanical"})
        self.assertEqual("Mechanical", result["discipline"])
        self.assertEqual("launch_context", result["discipline_source"])


class CleanDrawingsDisciplineTests(unittest.TestCase):
    def test_preview_passes_discipline_and_resolved_folder(self):
        api = Api.__new__(Api)
        with patch.object(api, "get_user_settings", return_value=settings(activeDiscipline="Mechanical")), \
                patch.object(api, "_resolve_workroom_discipline_folder",
                             return_value={"resolved_folder": r"C:\Proj\Mechanical"}) as resolve, \
                patch("clean_drawings.preview", return_value={"drawings": []}) as preview:
            result = api.preview_clean_drawings({"source": "projects-tab", "projectPath": r"C:\Proj",
                                                 "discipline": "Mechanical"})
        self.assertEqual("success", result["status"])
        resolve.assert_called_once_with(os.path.normpath(r"C:\Proj"), "Mechanical")
        self.assertEqual("Mechanical", preview.call_args.kwargs["discipline"])
        self.assertEqual(r"C:\Proj\Mechanical", preview.call_args.kwargs["discipline_folder"])


class StartProjectDisciplineTests(unittest.TestCase):
    def test_start_project_is_blocked_for_mechanical_and_plumbing(self):
        api = Api.__new__(Api)
        for discipline in ("Mechanical", "Plumbing"):
            with self.subTest(discipline=discipline), \
                    patch.object(api, "get_user_settings", return_value=settings(activeDiscipline=discipline)), \
                    patch.object(api, "_resolve_copy_project_source_path",
                                 side_effect=AssertionError("should not inspect the project")):
                preview = api.preview_project_setup(r"C:\Proj")
                run = api.run_project_setup({"projectRoot": r"C:\Proj"})
            for result in (preview, run):
                self.assertEqual("error", result["status"])
                self.assertEqual("discipline_unsupported", result["code"])
                self.assertIn("Electrical", result["message"])

    def test_start_project_allowed_for_electrical(self):
        api = Api.__new__(Api)
        with patch.object(api, "get_user_settings", return_value=settings(activeDiscipline="Electrical")):
            self.assertIsNone(api._start_project_discipline_error(api.get_user_settings()))

    def test_start_project_ui_guards_and_caption(self):
        ui = (REPO_ROOT / "project_setup_ui.js").read_text(encoding="utf-8")
        open_fn = ui.split("function openStartProject(", 1)[1].split("const context =", 1)[0]
        self.assertIn("getStartProjectBlockedMessage()", open_fn)
        shell = (REPO_ROOT / "industry-shell.js").read_text(encoding="utf-8")
        self.assertIn("Electrical only. Switch to E in the header", shell)
        self.assertNotIn("Copies the ${discLower} CAD templates", shell)


class ReviewReferenceDisciplineTests(unittest.TestCase):
    def test_review_reference_calls_pass_active_discipline(self):
        api = Api.__new__(Api)
        with patch.object(api, "get_user_settings", return_value=settings(activeDiscipline="Plumbing")), \
                patch("main.review_context.select", return_value={"files": []}) as select, \
                patch("main.review_context.suggest_submittals", return_value={"files": []}) as suggest, \
                patch("main.submittal_reviews.review_sources", return_value=[]):
            api.test_mode = True
            api.suggest_review_references("x.pdf", r"C:\Proj", "", "Submittal")
            api.template_references(r"C:\Proj", "Narrative", "")
            api.suggest_submittal_files(r"C:\Proj", "Pump")
        self.assertEqual(["Plumbing", "Plumbing"], [c.kwargs["discipline"] for c in select.call_args_list])
        self.assertEqual("Plumbing", suggest.call_args.kwargs["discipline"])


class AiAssistantDisciplineTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory(prefix="acies-discipline-ai-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_submittal_finder_prefers_active_discipline_folder(self):
        import local_agent_service as las
        project = self.tmp / "Project"
        for folder in ("Electrical", "Plumbing"):
            path = project / "Submittals" / folder
            path.mkdir(parents=True)
            (path / f"{folder} Pump.pdf").write_bytes(b"%PDF")
        names = lambda found: [item["name"] for item in found]
        self.assertEqual(["Plumbing Pump.pdf"], names(las.find_project_submittal_pdfs(str(project), discipline="Plumbing")))
        self.assertEqual(["Electrical Pump.pdf"], names(las.find_project_submittal_pdfs(str(project))))
        # No Mechanical folder: every submittal is listed, as before.
        self.assertEqual({"Electrical Pump.pdf", "Plumbing Pump.pdf"},
                         set(names(las.find_project_submittal_pdfs(str(project), discipline="Mechanical"))))

    def test_folder_snapshot_peeks_into_every_discipline_folder(self):
        import local_agent_service as las
        (self.tmp / "Mechanical" / "M1.dwg").parent.mkdir(parents=True)
        (self.tmp / "Mechanical" / "M1.dwg").write_bytes(b"x")
        self.assertIn("  - Mechanical/M1.dwg", las._list_project_folder_shallow(str(self.tmp)))

    def test_prompt_names_active_discipline_and_mep_engineers(self):
        import local_agent_service as las
        svc = las.LocalAgentService(str(self.tmp))
        info = svc.prepare_context_workspace(include_workspace_context=False, session_id="chat_disc")
        info["discipline"] = "Mechanical"
        prompt = svc.build_prompt("Hi", info, is_resuming=False)
        self.assertIn("MEP (mechanical, electrical, and plumbing) engineers", prompt)
        self.assertIn("works in **Mechanical**", prompt)
        self.assertNotIn("electrical engineers", prompt)
        info["discipline"] = ""
        self.assertNotIn("works in **", svc.build_prompt("Hi", info, is_resuming=False))
        # A discipline switch must start a fresh session so the new intro is sent.
        electrical = svc._cli_resume_key("codex", dict(info, discipline="Electrical"))
        mechanical = svc._cli_resume_key("codex", dict(info, discipline="Mechanical"))
        self.assertNotEqual(electrical, mechanical)

    def test_daily_automation_prompt_uses_discipline(self):
        import local_agent_service as las
        self.assertIn("new plumbing engineering projects",
                      las.build_codex_daily_automation_prompt(str(self.tmp), discipline="Plumbing"))
        self.assertIn("new MEP engineering projects", las.build_codex_daily_automation_prompt(str(self.tmp)))

    def test_main_passes_active_discipline_to_assistant(self):
        source = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
        start_run = source.split("result = svc.start_run(", 1)[1].split("\n            )", 1)[0]
        self.assertIn("discipline=self._active_discipline()", start_run)
        self.assertNotIn("find_project_submittal_pdfs(proj_folder)", source)
        self.assertIn("build_codex_daily_automation_prompt(\n                        app_dir, discipline=self._active_discipline())",
                      source.replace("\r\n", "\n"))


class NarrativeDialogDisciplineTests(unittest.TestCase):
    def test_scope_and_new_rows_default_to_active_discipline(self):
        script = (REPO_ROOT / "script.js").read_text(encoding="utf-8")
        scope = script.split('const discipline = el("select", { "aria-label": "Discipline scope" });', 1)[1][:600]
        self.assertIn('discipline.value = getActiveDiscipline() || "Electrical";', scope)
        self.assertIn('? { discipline: getActiveDiscipline() || "Electrical", sheet: "", change: "" }', script)
        self.assertIn('discSel.value = item.discipline || getActiveDiscipline() || "Electrical";', script)


if __name__ == "__main__":
    unittest.main()
