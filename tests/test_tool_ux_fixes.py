"""Regression tests for tool UX & reliability fixes (#6-#10)."""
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

import main as main_module
from main import Api
import project_setup_cad


SCRIPT_JS_PATH = REPO_ROOT / "script.js"
PROJECT_SETUP_UI_PATH = REPO_ROOT / "project_setup_ui.js"
MANAGE_XREFS_SCRIPT_PATH = REPO_ROOT / "scripts" / "ManageXrefsAndLayersDWGs.ps1"
AUTOCAD_DISCOVERY_PS1 = REPO_ROOT / "scripts" / "AutoCadDiscovery.ps1"
RUN_SHEET_SETUP_PS1 = REPO_ROOT / "scripts" / "RunSheetSetup.ps1"
WORKER_CS_PATH = REPO_ROOT / "scripts" / "XrefsAndLayersWorker" / "XrefsAndLayersWorker.cs"


class CleanDrawingsUxFixTests(unittest.TestCase):
    def test_clean_drawings_activity_sets_and_card_status_cleanup(self):
        script = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        self.assertIn('["toolCleanDrawings", "toolCleanDrawings"]', script)
        rerun_block = script.split("const ACTIVITY_RERUN_TOOL_IDS = new Set([", 1)[1].split("]);", 1)[0]
        cancel_block = script.split("const ACTIVITY_CANCELLABLE_TOOL_IDS = new Set([", 1)[1].split("]);", 1)[0]
        self.assertIn('"toolCleanDrawings"', rerun_block)
        self.assertIn('"toolCleanDrawings"', cancel_block)
        self.assertIn('toolCleanDrawings: "folder",', script)
        clean_handler = script.split('getElementById("toolCleanDrawings")?.addEventListener', 1)[1].split(
            'getElementById("toolCleanDrawings")?.addEventListener("keydown"', 1
        )[0]
        self.assertIn("if (!hasLaunchContextProjectPath(launchContext))", clean_handler)
        self.assertIn("window.pywebview.api.select_folder", clean_handler)
        self.assertNotIn("if (!activityId && status) status.textContent = \"\";", clean_handler)
        self.assertIn('if (status) status.textContent = "";', clean_handler)

    def test_plot_style_problem_customizes_tool_name_for_clean_drawings(self):
        api = Api.__new__(Api)
        with patch.object(
            main_module,
            "find_plot_style_table",
            return_value={"status": "missing", "year": 2025, "searched": [r"C:\Plot Styles"]},
        ):
            msg = api._plot_style_problem(
                r"C:\Program Files\Autodesk\AutoCAD 2025\accoreconsole.exe",
                tool_name="Clean Drawings PDF comparison",
                retry_hint="then run Clean Drawings again (or choose 'Skip PDF comparison').",
            )
        self.assertIn("Clean Drawings PDF comparison", msg)
        self.assertIn("Skip PDF comparison", msg)
        self.assertNotIn("Publish DWGs", msg)
        self.assertNotIn("publish again", msg)

    def test_preview_clean_drawings_missing_project_does_not_mention_workroom(self):
        api = Api.__new__(Api)
        with patch.object(api, "get_user_settings", return_value=main_module.build_default_user_settings()), patch.object(
            api, "_resolve_workroom_context", return_value={"project_path": ""}
        ):
            res = api.preview_clean_drawings(None)
        self.assertEqual("error", res["status"])
        self.assertNotIn("Workroom", res["message"])


class StartProjectUxFixTests(unittest.TestCase):
    def test_project_setup_options_derives_panels_workbook_from_custom_template_folder(self):
        api = Api.__new__(Api)
        with tempfile.TemporaryDirectory(prefix="acies-tpl-derive-") as temp_dir:
            elec = Path(temp_dir) / "Electrical"
            tpl = elec / "CAD Template"
            tpl.mkdir(parents=True)
            panels = elec / "Panels.xls"
            panels.write_bytes(b"xls")

            opts = api._project_setup_options({"templateFolder": str(tpl)})
            self.assertEqual(os.path.normpath(str(tpl)), opts["templateFolder"])
            self.assertEqual(os.path.normpath(str(panels)), opts["panelsWorkbook"])

    def test_project_setup_ui_persists_custom_template_folder_and_skips_missing_panels(self):
        ui = PROJECT_SETUP_UI_PATH.read_text(encoding="utf-8")
        self.assertIn("await savePrefs({ templateFolder: path });", ui)
        self.assertIn("await savePrefs({ templateFolder: picked });", ui)
        self.assertIn("lower(preview.defaultTemplateFolder) === lower(state.templateFolder)", ui)
        self.assertNotIn("const defaultFolder = preview.templateFolder === state.templateFolder;", ui)
        self.assertIn('state.panelsWorkbook = preview.panelsWorkbookExists ? (preview.panelsWorkbook || "") : "";', ui)

    def test_discover_arch_backgrounds_prefers_existing_xref_when_identical_and_avoids_crash_when_different(self):
        with tempfile.TemporaryDirectory(prefix="acies-bg-rerun-") as temp_dir:
            root = Path(temp_dir) / "260123 Demo"
            arch = root / "Arch" / "2026-04-01"
            xrefs = root / "Xrefs"
            arch.mkdir(parents=True)
            xrefs.mkdir(parents=True)
            (arch / "A101 Floor Plan.dwg").write_bytes(b"same-plan-bytes")
            (xrefs / "A101 Floor Plan.dwg").write_bytes(b"same-plan-bytes")

            discovered = project_setup_cad.discover_arch_backgrounds(
                str(arch.parent), str(xrefs), project_root=str(root)
            )
            rec_fp = discovered["recommended"]["floorPlanId"]
            chosen = next(item for item in discovered["candidates"] if item["id"] == rec_fp)
            self.assertEqual("xrefs", chosen["origin"])

            # When Arch has a different revision, keep Arch selected and ensure prepare_plan_source
            # allocates a non-colliding ACIES-BG filename instead of crashing on existing Xref.
            (arch / "A101 Floor Plan.dwg").write_bytes(b"newer-arch-revision")
            discovered_new = project_setup_cad.discover_arch_backgrounds(
                str(arch.parent), str(xrefs), project_root=str(root)
            )
            rec_fp_new = discovered_new["recommended"]["floorPlanId"]
            chosen_new = next(item for item in discovered_new["candidates"] if item["id"] == rec_fp_new)
            self.assertEqual("arch", chosen_new["origin"])
            cad_text = (REPO_ROOT / "project_setup_cad.py").read_text(encoding="utf-8")
            self.assertNotIn("Existing plan Xref preserved.", cad_text)
            self.assertIn('ACIES-BG-{number:02d}-', cad_text)


class ModifyXrefsAndLayersUxFixTests(unittest.TestCase):
    def test_dialog_is_minimizable_non_sticky_topmost_and_enables_apply_while_typing(self):
        ps1 = MANAGE_XREFS_SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn("$form.MinimizeBox = $true", ps1)
        self.assertIn("$form.TopMost = $false", ps1)
        self.assertIn("$grid.add_EditingControlShowing(", ps1)
        self.assertIn("$script:activeEditTextBox.add_TextChanged($onEditTextChanged)", ps1)
        self.assertIn("[void]$grid.EndEdit()", ps1)
        self.assertIn("function Test-DwgOpenInAutoCad {", ps1)
        self.assertIn("if (Test-DwgOpenInAutoCad -DwgPath $candidatePath)", ps1)

    def test_worker_checks_autocad_lock_files_before_overwriting_dwg(self):
        cs = WORKER_CS_PATH.read_text(encoding="utf-8")
        self.assertIn("private static bool IsDwgOpenInAutoCad(string dwgPath)", cs)
        self.assertIn("if (IsDwgOpenInAutoCad(dwgPath))", cs)
        self.assertIn("File.Replace(tempSavePath, dwgPath, backupPath", cs)


class AutocadModalAndVerticalDiscoveryTests(unittest.TestCase):
    def test_autocad_select_modal_resolves_promise_and_cad_tools_continue(self):
        script = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        modal_fn = script.split("async function showAutocadSelectModal() {", 1)[1].split(
            "async function saveUserSettings()", 1
        )[0]
        self.assertIn("return new Promise((resolve) => {", modal_fn)
        self.assertIn('dlg.dataset.saved === "true"', modal_fn)
        self.assertIn('if (selectDlg) selectDlg.dataset.saved = "true";', script)
        # All 5 CAD tool handlers should continue after saving AutoCAD rather than returning unconditionally.
        self.assertEqual(5, script.count("if (!(await showAutocadSelectModal())) return;"))

    def test_discover_autocad_installs_recognizes_verticals(self):
        with tempfile.TemporaryDirectory(prefix="acies-acad-vert-") as temp_dir:
            autodesk = Path(temp_dir) / "Autodesk"
            for name in ("AutoCAD MEP 2025", "AutoCAD Electrical 2024", "AutoCAD LT 2026"):
                folder = autodesk / name
                folder.mkdir(parents=True)
                (folder / "accoreconsole.exe").write_bytes(b"")

            with patch.object(main_module, "_autocad_registry_installs", return_value=[]), patch.dict(
                os.environ, {"ProgramW6432": temp_dir, "ProgramFiles": ""}, clear=False
            ):
                installs = main_module.discover_autocad_installs()

            years = [item["year"] for item in installs]
            self.assertEqual([2026, 2025, 2024], years)

    def test_powershell_discovery_and_sheet_setup_support_verticals_and_pe_version(self):
        disc = AUTOCAD_DISCOVERY_PS1.read_text(encoding="utf-8")
        self.assertIn("-Filter 'AutoCAD*20*'", disc)
        self.assertIn(r"AutoCAD(?:\s+[A-Za-z]+)*\s+(\d{4})(?!\d)", disc)
        setup = RUN_SHEET_SETUP_PS1.read_text(encoding="utf-8")
        self.assertIn("FileVersionInfo]::GetVersionInfo($corePath)", setup)
        self.assertIn(r"AutoCAD(?:\s+[A-Za-z]+)*\s+(20\d{2})(?!\d)", setup)


class SaveBackupUxFixTests(unittest.TestCase):
    def _make_api(self):
        api = Api.__new__(Api)
        api._cancelled_activity_ids = set()
        api._script_worker_lock = main_module.threading.Lock()
        api._is_activity_cancel_requested = lambda aid: False
        return api

    def test_backup_skips_lock_and_junk_files_and_supports_singular_xref_folder(self):
        api = self._make_api()
        settings = {
            **main_module.build_default_user_settings(),
            "discipline": ["Electrical"],
            "activeDiscipline": "Electrical",
        }
        with tempfile.TemporaryDirectory(prefix="acies-backup-ux-") as temp_dir:
            project = Path(temp_dir) / "260999 Backup Demo"
            elec = project / "Electrical"
            xref_singular = project / "Xref"
            elec.mkdir(parents=True)
            xref_singular.mkdir(parents=True)
            (elec / "E01.dwg").write_bytes(b"dwg")
            (elec / "E01.dwl").write_bytes(b"lock")
            (elec / "E01.dwl2").write_bytes(b"lock2")
            (elec / "~$Panels.xls").write_bytes(b"excel-lock")
            (elec / "E01.bak").write_bytes(b"bak")
            (xref_singular / "A01.dwg").write_bytes(b"xref")

            with patch.object(api, "get_user_settings", return_value=settings):
                res = api.backup_project_drawings(str(project))

            self.assertEqual("success", res["status"])
            self.assertEqual(["Electrical", "Xref"], res["copiedFolders"])
            self.assertEqual([], res["missingSourceFolders"])
            archive = Path(res["archivePath"])
            self.assertTrue((archive / "Electrical" / "E01.dwg").is_file())
            self.assertTrue((archive / "Xref" / "A01.dwg").is_file())
            for skipped in ("E01.dwl", "E01.dwl2", "~$Panels.xls", "E01.bak"):
                self.assertFalse((archive / "Electrical" / skipped).exists(), f"{skipped} should be skipped")

    def test_backup_removes_newly_created_empty_archive_folder_when_nothing_to_backup(self):
        api = self._make_api()
        settings = {
            **main_module.build_default_user_settings(),
            "discipline": ["Electrical"],
            "activeDiscipline": "Electrical",
        }
        with tempfile.TemporaryDirectory(prefix="acies-backup-empty-") as temp_dir:
            project = Path(temp_dir) / "260998 Empty Demo"
            project.mkdir()

            with patch.object(api, "get_user_settings", return_value=settings):
                res = api.backup_project_drawings(str(project))

            self.assertEqual("error", res["status"])
            self.assertEqual("nothing_to_backup", res["code"])
            self.assertFalse((project / "Archive").exists())

    def test_backup_warning_ui_includes_folder_and_file_names(self):
        script = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        self.assertIn("const folderList = missingFolders.slice(0, 3).join", script)
        self.assertIn("const failedNames = failedFiles", script)


class WireSizerRfiWordAndStudioUxFixTests(unittest.TestCase):
    def test_wire_sizer_does_not_wipe_iframe_on_close(self):
        script = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        wire_close = script.split('const wireSizerDlg = document.getElementById("wireSizerDlg");', 1)[1].split(
            "// Project Panel Schedule Manager event listeners", 1
        )[0]
        self.assertNotIn('frame.src = "about:blank"', wire_close)

    def test_rfi_manual_pick_auto_confirms_and_review_history_and_cancel_status_work(self):
        script = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        rfi_fn = script.split("function createRfiPicker(", 1)[1].split("function createReviewReferences(", 1)[0]
        self.assertIn("if (source.value && !confirm.disabled)", rfi_fn)
        self.assertIn("confirm.checked = true;", rfi_fn)
        self.assertIn("Confirm the RFI folder above to continue.", rfi_fn)

        sync_fn = script.split("function syncReviewActivity(", 1)[1].split("async function refreshSubmittalReviews(", 1)[0]
        self.assertIn('else if (row.status === "cancelled")', sync_fn)
        self.assertIn("status: ACTIVITY_STATUS.CANCELLED", sync_fn)

        self.assertIn('addAction("open-review", "Open review"', script)
        self.assertIn('if (action === "open-review") {', script)

    def test_word_review_cancels_active_job_on_close_and_keeps_project_root_on_rerun(self):
        script = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        self.assertIn("void api.cancel_word_review?.(activeJobId)", script)
        self.assertIn("const projectRootForRerun = getLaunchContextProjectRoot(launchContext);", script)
        self.assertIn('rerunDefaultPath: projectRootForRerun || String(selection.path || "").trim()', script)

    def test_panel_schedule_studio_is_in_active_electrical_section_with_project_context_and_clickable_pill(self):
        html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
        electrical_section = html.split('<h4 class="tools-section-title">Electrical</h4>', 1)[1].split(
            '<h4 class="tools-section-title">AutoCAD Plugins</h4>', 1
        )[0]
        under_construction = html.split('<h4 class="tools-section-title">Under Construction</h4>', 1)[1].split(
            "<!-- End Tools Tab -->", 1
        )[0] if "<!-- End Tools Tab -->" in html else html.split('<h4 class="tools-section-title">Under Construction</h4>', 1)[1][:6000]
        self.assertIn('id="toolPanelScheduleStudio"', electrical_section)
        self.assertNotIn('id="toolPanelScheduleStudio"', under_construction)

        studio_js = (REPO_ROOT / "panel_schedule_ai_ui.js").read_text(encoding="utf-8")
        self.assertIn("openPanelScheduleStudio(ctx, { clearContextIfMissing: true })", studio_js)
        self.assertIn('pill.title = "Open Settings to add your Gemini API key"', studio_js)
        self.assertIn('modelPill.addEventListener("click", openApiKeySettings)', studio_js)


class EnvironmentReadinessTests(unittest.TestCase):
    def test_get_environment_readiness_returns_all_checks(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            acad = tmp / "AutoCAD 2025" / "accoreconsole.exe"
            acad.parent.mkdir(parents=True)
            acad.write_text("exe", encoding="utf-8")
            tpl_dir = tmp / "CAD Templates"
            tpl_dir.mkdir()
            plot_dir = tmp / "Plot Styles"
            plot_dir.mkdir()

            api = Api()
            settings = {
                "autocadPath": str(acad),
                "apiKey": "test-gemini-key",
                "projectSetup": {"templateFolder": str(tpl_dir)},
            }
            with (
                patch.object(api, "get_user_settings", return_value=settings),
                patch.object(main_module, "discover_autocad_installs", return_value=[]),
                patch.object(
                    main_module,
                    "find_plot_style_table",
                    return_value={
                        "status": "missing",
                        "year": 2025,
                        "searched": [str(plot_dir)],
                    },
                ),
                patch.object(api, "_resolve_panel_schedule_api_key", return_value="test-gemini-key"),
            ):
                res = api.get_environment_readiness()

            self.assertEqual(res["status"], "success")
            by_id = {item["id"]: item for item in res["items"]}
            self.assertEqual(
                set(by_id.keys()),
                {"autocad", "plotStyle", "plugins", "cadTemplate", "geminiApiKey", "pdfEditor",
                 "dotnet8", "outlook", "excel"},
            )
            self.assertEqual(by_id["autocad"]["status"], "ok")
            self.assertEqual(by_id["plotStyle"]["status"], "missing")
            self.assertEqual(by_id["plotStyle"]["action"], "import-ctb")
            self.assertEqual(by_id["cadTemplate"]["status"], "ok")
            self.assertEqual(by_id["geminiApiKey"]["status"], "ok")

    def test_onboarding_checks_pdf_runtime_separately_and_excludes_private_settings(self):
        api = Api()
        with (
            tempfile.TemporaryDirectory() as root,
            patch.dict(os.environ, {"ProgramFiles": root}),
            patch.object(api, "get_user_settings", return_value={"apiKey": "private"}),
            patch.object(main_module, "discover_autocad_installs", return_value=[]),
            patch.object(main_module.local_agent_service_module, "find_acies_pdf_editor_exe", return_value="pdf.exe"),
            patch.object(api, "_find_office_app", return_value=""),
        ):
            res = api.get_environment_readiness(True)
            rows = {item["id"]: item for item in res["items"]}
            self.assertEqual(rows["dotnet8"]["action"], "install")
            self.assertEqual(rows["pdfEditor"]["status"], "ok")
            self.assertNotIn("private", str(res))
            self.assertNotIn("geminiApiKey", rows)
            dll = Path(root, "dotnet/shared/Microsoft.WindowsDesktop.App/8.0.4/PresentationFramework.dll")
            dll.parent.mkdir(parents=True)
            dll.touch()
            rows = {item["id"]: item for item in api.get_environment_readiness(True)["items"]}
            self.assertEqual(rows["dotnet8"]["status"], "ok")

    def test_setup_opens_official_installation_pages_without_winget(self):
        api = Api()
        with patch.object(main_module.shutil, "which", return_value=None), patch.object(main_module.webbrowser, "open") as opened:
            for kind, domain in [("antigravity", "antigravity.google"), ("node", "nodejs.org"),
                                 ("claude", "code.claude.com"), ("dotnet8", "dotnet.microsoft.com")]:
                result = api.ai_agent_run_integration_action("install_agent", {"agentKind": kind})
                self.assertEqual(result["status"], "ok")
                self.assertTrue(opened.call_args.args[0].startswith("https://" + domain + "/"))

    def test_import_plot_style_table_copies_ctb_into_plot_styles(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            acad = tmp / "AutoCAD 2025" / "accoreconsole.exe"
            acad.parent.mkdir(parents=True)
            acad.write_text("exe", encoding="utf-8")
            plot_dir = tmp / "Plot Styles"
            src_ctb = tmp / "shared_510.ctb"
            src_ctb.write_bytes(b"CTB-DATA")

            api = Api()
            with (
                patch.object(api, "get_user_settings", return_value={"autocadPath": str(acad)}),
                patch.object(
                    main_module,
                    "find_plot_style_table",
                    return_value={
                        "status": "missing",
                        "year": 2025,
                        "searched": [str(plot_dir)],
                    },
                ),
            ):
                res = api.import_plot_style_table(str(src_ctb))

            self.assertEqual(res["status"], "success")
            dest = plot_dir / main_module.PUBLISH_PLOT_STYLE_NAME
            self.assertTrue(dest.is_file())
            self.assertEqual(dest.read_bytes(), b"CTB-DATA")

    def test_settings_readiness_panel_and_actions_wired(self):
        html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="envReadinessPanel"', html)
        self.assertIn('id="btnRefreshEnvReadiness"', html)
        self.assertIn('id="envReadinessList"', html)

        script = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        self.assertIn("async function refreshEnvironmentReadiness()", script)
        for action in ("focus-autocad", "import-ctb", "open-tools-plugins", "pick-cad-template", "focus-api-key"):
            self.assertIn(f'"{action}"', script)


class PublishDialogUxTests(unittest.TestCase):
    def test_publish_paper_size_memory_preserves_sheet_order(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            order_file = tmp / "publish_print_order.json"
            elec = tmp / "Electrical"
            elec.mkdir()
            dwg_a = elec / "E01.00.dwg"
            dwg_b = elec / "E02.00.dwg"
            dwg_a.write_bytes(b"dwg")
            dwg_b.write_bytes(b"dwg")

            api = Api()
            with (
                patch.object(main_module, "PUBLISH_PRINT_ORDER_FILE", str(order_file)),
                patch.object(api, "get_user_settings", return_value={"discipline": "Electrical"}),
            ):
                r1 = api.save_publish_print_order(str(elec), ["E02.00.dwg", "E01.00.dwg"])
                self.assertEqual(r1["status"], "success")
                r2 = api.save_publish_paper_size(str(elec), "ARCH full bleed D (24.00 x 36.00 Inches)")
                self.assertEqual(r2["status"], "success")
                # Re-saving order must preserve remembered paperSize
                r3 = api.save_publish_print_order(str(elec), ["E01.00.dwg", "E02.00.dwg"])
                self.assertEqual(r3["status"], "success")

                listing = api.get_publish_print_list({"projectPath": str(tmp), "discipline": "Electrical"})

            self.assertEqual(listing["status"], "success")
            self.assertEqual(listing["rememberedPaperSize"], "ARCH full bleed D (24.00 x 36.00 Inches)")
            self.assertEqual([f["name"] for f in listing["files"]], ["E01.00.dwg", "E02.00.dwg"])
            self.assertFalse(listing["files"][0]["openInAutocad"])

    def test_publish_modal_open_dwg_warning_and_quick_chips_wired(self):
        html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="publishPrintOpenDwgWarn"', html)
        self.assertIn('id="publishPrintPaperBox"', html)
        self.assertIn('id="publishPrintPaperChips"', html)

        script = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        self.assertIn("publish-print-open-badge", script)
        self.assertIn("rememberedPaperSize", script)
        self.assertIn("save_publish_paper_size", script)
        self.assertIn("is-needs-size", script)


class PlotDwgsHardeningTests(unittest.TestCase):
    def test_plot_dwgs_emits_log_file_and_hardens_timeout_collisions_and_dialog(self):
        ps1 = (REPO_ROOT / "scripts" / "PlotDWGs.ps1").read_text(encoding="utf-8")
        self.assertIn('Write-Host "PROGRESS: LOG_FILE: $logFile"', ps1)
        self.assertIn("[int]$TimeoutSeconds = 300", ps1)
        self.assertIn("$proc.WaitForExit($timeoutMs)", ps1)
        self.assertIn("Timed out after ${TimeoutSeconds}s waiting for accoreconsole.exe.", ps1)
        self.assertIn('"{0} ({1}){2}" -f $pdfStem, $collisionIdx, $pdfExt', ps1)
        self.assertIn("$env:ACIES_NONINTERACTIVE -eq '1'", ps1)
        self.assertIn("$form.CancelButton = $cancelButton", ps1)
        self.assertIn("if ($comboBox.Items.Count -gt 0) {", ps1)


class ActivityLogRetryAndReviewPickerTests(unittest.TestCase):
    def test_activity_tray_supports_open_log_and_retry_file_preservation(self):
        script = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        self.assertIn('rawMessage.startsWith("LOG_FILE:")', script)
        self.assertIn("async function handleActivityTrayOpenLog(activityId)", script)
        self.assertIn('"data-activity-action": "open-log"', script)
        self.assertIn('textContent: "Open Log"', script)
        self.assertIn("preserveFiles = false", script)
        self.assertIn('context.publishMode === "partial" || context.publishPrintList === false', script)
        self.assertIn("cadFilePaths: shouldKeepFiles ? existingFiles : []", script)

    def test_review_tools_open_deliverable_picker_instead_of_dead_end_toast(self):
        script = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        self.assertIn("function pickDeliverableForReview(", script)
        self.assertIn('typeof pickDeliverableForReview === "function"', script)
        self.assertIn("showSubmittalReviews(picked.project, picked.deliverable, entry.label)", script)


if __name__ == "__main__":
    unittest.main()
