import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["ACIES_NONINTERACTIVE"] = "1"

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import main as main_module
from main import Api


PLOT_SCRIPT_PATH = REPO_ROOT / "scripts" / "PlotDWGs.ps1"
INDEX_HTML_PATH = REPO_ROOT / "index.html"
SCRIPT_JS_PATH = REPO_ROOT / "script.js"


class PublishPaperSizeTests(unittest.TestCase):
    def setUp(self):
        self.api = Api.__new__(Api)
        self.api.test_mode = False
        self.api._notify_tool_status = lambda *args, **kwargs: None
        self.api._trace_cad_auto_select = lambda *args, **kwargs: None
        self.api._plot_style_problem = lambda *args, **kwargs: ""

    def test_default_and_sanitized_settings_include_paper_size(self):
        defaults = main_module.build_default_user_settings()
        self.assertEqual("", defaults["publishDwgOptions"]["paperSize"])

        payload = main_module.build_default_user_settings()
        payload["publishDwgOptions"].pop("paperSize")
        sanitized, changed = main_module._sanitize_user_settings_payload(payload)
        self.assertTrue(changed)
        self.assertEqual("", sanitized["publishDwgOptions"]["paperSize"])

        payload["publishDwgOptions"]["paperSize"] = "  ARCH full bleed D (24.00 x 36.00 Inches)  "
        sanitized, changed = main_module._sanitize_user_settings_payload(payload)
        self.assertTrue(changed)
        self.assertEqual(
            "ARCH full bleed D (24.00 x 36.00 Inches)",
            sanitized["publishDwgOptions"]["paperSize"],
        )

    def test_workflow_descriptor_exposes_publish_paper_size_select(self):
        descriptors = {
            d["toolId"]: d for d in main_module.get_workflow_tool_descriptors()
        }
        publish_params = {
            param["key"]: param for param in descriptors["publishDwgs"]["params"]
        }
        self.assertIn("paperSize", publish_params)
        paper_param = publish_params["paperSize"]
        self.assertEqual("select", paper_param["type"])
        self.assertEqual("", paper_param["default"])
        option_values = [opt["value"] for opt in paper_param["options"]]
        self.assertEqual("", option_values[0])
        self.assertIn("ARCH full bleed D (24.00 x 36.00 Inches)", option_values)
        self.assertIn("ARCH full bleed E1 (30.00 x 42.00 Inches)", option_values)
        self.assertIn("ANSI full bleed B (11.00 x 17.00 Inches)", option_values)

    def test_run_publish_script_forwards_and_overrides_paper_size(self):
        with tempfile.TemporaryDirectory(prefix="acies-publish-paper-size-") as temp_dir:
            sheet = Path(temp_dir) / "E01.dwg"
            sheet.write_text("", encoding="utf-8")
            base_settings = main_module.build_default_user_settings()
            base_settings["autocadPath"] = r"C:\Program Files\Autodesk\AutoCAD 2025\accoreconsole.exe"
            launch_context = {
                "source": "workroom",
                "projectPath": temp_dir,
                "cadFilePaths": [str(sheet)],
                "workflowPreselectedDwgFiles": True,
                "publishPrintList": True,
            }

            def run_with(saved_paper_size, override=None):
                settings = {
                    **base_settings,
                    "publishDwgOptions": {
                        **base_settings["publishDwgOptions"],
                        "paperSize": saved_paper_size,
                    },
                }
                captured = []
                with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                    self.api,
                    "_run_script_with_progress",
                    side_effect=lambda cmd, tool_id, **kwargs: captured.append(cmd),
                ):
                    result = self.api.run_publish_script(launch_context, params_override=override)
                self.assertEqual("success", result["status"])
                cmd = captured[0]
                files_list = Path(cmd[cmd.index("-FilesListPath") + 1])
                files_list.unlink(missing_ok=True)
                return cmd

            cmd_auto = run_with("")
            self.assertNotIn("-PaperSize", cmd_auto)

            cmd_saved = run_with("ARCH full bleed D (24.00 x 36.00 Inches)")
            self.assertIn("-PaperSize", cmd_saved)
            self.assertEqual(
                "ARCH full bleed D (24.00 x 36.00 Inches)",
                cmd_saved[cmd_saved.index("-PaperSize") + 1],
            )

            cmd_override = run_with(
                "ARCH full bleed D (24.00 x 36.00 Inches)",
                {"paperSize": "ANSI full bleed B (11.00 x 17.00 Inches)"},
            )
            self.assertEqual(
                "ANSI full bleed B (11.00 x 17.00 Inches)",
                cmd_override[cmd_override.index("-PaperSize") + 1],
            )

            # Explicitly switching back to Auto-detect for one run clears the saved default.
            cmd_back_to_auto = run_with(
                "ARCH full bleed D (24.00 x 36.00 Inches)",
                {"paperSize": ""},
            )
            self.assertNotIn("-PaperSize", cmd_back_to_auto)

    def test_run_publish_script_honors_auto_accept_detected_paper_size_override(self):
        with tempfile.TemporaryDirectory(prefix="acies-publish-auto-accept-") as temp_dir:
            sheet = Path(temp_dir) / "E01.dwg"
            sheet.write_text("", encoding="utf-8")
            base_settings = main_module.build_default_user_settings()
            base_settings["autocadPath"] = r"C:\Program Files\Autodesk\AutoCAD 2025\accoreconsole.exe"
            # Partial print / manually added DWGs do not set publishPrintList.
            launch_context = {
                "source": "workroom",
                "projectPath": temp_dir,
                "cadFilePaths": [str(sheet)],
                "workflowPreselectedDwgFiles": True,
                "publishPrintList": False,
            }

            def run_with(override=None):
                captured = []
                with patch.object(self.api, "get_user_settings", return_value=base_settings), patch.object(
                    self.api,
                    "_run_script_with_progress",
                    side_effect=lambda cmd, tool_id, **kwargs: captured.append(cmd),
                ):
                    result = self.api.run_publish_script(launch_context, params_override=override)
                self.assertEqual("success", result["status"])
                cmd = captured[0]
                files_list = Path(cmd[cmd.index("-FilesListPath") + 1])
                files_list.unlink(missing_ok=True)
                return cmd

            cmd_default = run_with()
            self.assertEqual("0", cmd_default[cmd_default.index("-AutoAcceptDetectedPaperSize") + 1])

            cmd_auto_accept = run_with({"autoAcceptDetectedPaperSize": True})
            self.assertEqual("1", cmd_auto_accept[cmd_auto_accept.index("-AutoAcceptDetectedPaperSize") + 1])

    @unittest.skipUnless(sys.platform == "win32", "Publish runs in Windows PowerShell")
    def test_plot_script_skips_combining_when_only_one_sheet_pdf_is_generated(self):
        powershell = shutil.which("powershell.exe") or shutil.which("powershell")
        self.assertIsNotNone(powershell)
        script = PLOT_SCRIPT_PATH.read_text(encoding="utf-8")
        final_merge_block = script.split(
            "# --- FINAL MERGE (After the loop) ---", 1
        )[1].split("# --- CLEANUP & NOTIFICATION ---", 1)[0]

        def run_finalize(pdf_names, strip_layers=True, shrink_percent=100):
            with tempfile.TemporaryDirectory(prefix="acies-plot-finalize-") as temp_dir:
                batch_dir = Path(temp_dir) / "out"
                batch_dir.mkdir()
                pdf_paths = []
                for name in pdf_names:
                    pdf_file = batch_dir / name
                    pdf_file.write_bytes(b"%PDF-1.4\nfixture")
                    pdf_paths.append(str(pdf_file))
                log_file = batch_dir / "_BatchPlotLog.txt"
                log_file.write_text("", encoding="utf-8")
                shrink_stub = Path(temp_dir) / "shrink_pdf.py"
                shrink_stub.write_text("# stub", encoding="utf-8")
                harness = Path(temp_dir) / "FinalizeHarness.ps1"
                pdfs_literal = ", ".join(f'"{p}"' for p in pdf_paths)
                harness.write_text(
                    textwrap.dedent(f'''
                        $script:mergeCalls = 0
                        $script:stripCalls = 0
                        $script:shrinkCalls = 0
                        $script:stripTargets = @()
                        function Invoke-TestPython {{
                          param([string]$ScriptPath, [Parameter(ValueFromRemainingArguments=$true)]$Rest)
                          $global:LASTEXITCODE = 0
                          if ($ScriptPath -like "*merge_pdfs.py") {{
                            $script:mergeCalls++
                            $outPdf = [string]$Rest[0]
                            Set-Content -LiteralPath $outPdf -Value "merged"
                            Write-Output "MERGED:$outPdf"
                          }}
                          elseif ($ScriptPath -like "*strip_pdf_layers.py") {{
                            $script:stripCalls++
                            $script:stripTargets += [string]$Rest[0]
                            Write-Output "STRIPPED:$($Rest[0])"
                          }}
                          elseif ($ScriptPath -like "*shrink_pdf.py") {{
                            $script:shrinkCalls++
                            $shrunkOut = [string]$Rest[1]
                            Set-Content -LiteralPath $shrunkOut -Value "shrunk"
                            Write-Output "SHRUNK:$($Rest[0])"
                          }}
                        }}
                        function Get-ToolOutputSummary {{ param($Output) return "err" }}
                        $pythonExecutable = "Invoke-TestPython"
                        $pythonScriptPath = "merge_pdfs.py"
                        $stripPdfLayersScriptPath = "strip_pdf_layers.py"
                        $shrinkScriptPath = "{shrink_stub}"
                        $batchOutputDir = "{batch_dir}"
                        $combinedPdfName = "Project - Electrical.pdf"
                        $logFile = "{log_file}"
                        $StripPdfLayers = ${str(strip_layers).lower()}
                        $ShrinkPercent = {shrink_percent}
                        $pdfMergeFailed = $false
                        $pdfLayerCleanupFailed = $false
                        $allGeneratedPdfs = [System.Collections.ArrayList]::new()
                        foreach ($p in @({pdfs_literal})) {{ [void]$allGeneratedPdfs.Add($p) }}
                    ''')
                    + final_merge_block
                    + textwrap.dedent('''
                        Write-Output "SUMMARY:$script:mergeCalls|$script:stripCalls|$script:shrinkCalls|$finalCombinedPdfPath|$($script:stripTargets -join ',')"
                    '''),
                    encoding="utf-8",
                )
                result = subprocess.run(
                    [
                        powershell,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(harness),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                output = result.stdout + result.stderr
                self.assertEqual(0, result.returncode, output)
                combined_exists = (batch_dir / "Project - Electrical.pdf").exists()
                return output, pdf_paths, combined_exists

        # Single sheet: must NOT invoke merge_pdfs.py or create a duplicate combined PDF,
        # while still stripping layers and shrinking the single PDF.
        out1, paths1, combined1 = run_finalize(["E01-Layout1.pdf"], strip_layers=True, shrink_percent=75)
        self.assertFalse(combined1)
        self.assertNotIn("Combining 1 generated PDFs", out1)
        self.assertIn("Single sheet published (E01-Layout1.pdf); skipping PDF combine.", out1)
        self.assertIn(f"SUMMARY:0|1|1|{paths1[0]}|{paths1[0]}", out1)

        # Multiple sheets: MUST combine via merge_pdfs.py and post-process the combined PDF.
        out2, paths2, combined2 = run_finalize(["E01-Layout1.pdf", "E02-Layout1.pdf"], strip_layers=True, shrink_percent=100)
        self.assertTrue(combined2)
        self.assertIn("Combining 2 generated PDFs...", out2)
        expected_combined = str(Path(paths2[0]).parent / "Project - Electrical.pdf")
        self.assertIn(f"SUMMARY:1|1|0|{expected_combined}|{expected_combined}", out2)

    def test_detect_publish_paper_size_reads_project_pdf(self):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz

        with tempfile.TemporaryDirectory(prefix="acies-detect-paper-") as temp_dir:
            project_root = Path(temp_dir) / "250999 Demo Project"
            electrical = project_root / "Electrical"
            pdf_dir = project_root / "PDF"
            electrical.mkdir(parents=True)
            pdf_dir.mkdir(parents=True)
            dwg = electrical / "E01.00 Power.dwg"
            dwg.write_text("", encoding="utf-8")

            # No PDFs yet -> no_match
            empty_result = self.api.detect_publish_paper_size(
                {"projectPath": str(project_root)}, str(dwg)
            )
            self.assertEqual("no_match", empty_result["status"])
            self.assertEqual("", empty_result["paperSize"])

            # Create a real 24x36 PDF (ARCH D) in PDF/
            doc = fitz.open()
            doc.new_page(width=36 * 72, height=24 * 72)
            doc.save(str(pdf_dir / "E-Set.pdf"))
            doc.close()

            detected = self.api.detect_publish_paper_size(
                {"projectPath": str(project_root)}, str(dwg)
            )
            self.assertEqual("detected", detected["status"])
            self.assertEqual(
                "ARCH full bleed D (24.00 x 36.00 Inches)",
                detected["paperSize"],
            )

    @unittest.skipUnless(sys.platform == "win32", "Publish runs in Windows PowerShell")
    def test_plot_script_uses_explicit_paper_size_without_detecting_or_prompting(self):
        powershell = shutil.which("powershell.exe") or shutil.which("powershell")
        self.assertIsNotNone(powershell)
        script = PLOT_SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn('[string]$PaperSize = ""', script)
        self.assertIn('@("-PaperSize", $PaperSize)', script)

        header = script.split("function Ensure-WinFormsAssemblies", 1)[0]
        detection_and_select = script.split(
            "# --- Detect paper size from existing project PDFs ---", 1
        )[1].split("# --- Let the user select/confirm a paper size ---", 1)[0]
        fixture = textwrap.dedent('''
            $script:detectorCalls = 0
            function Invoke-TestDetector {
              $script:detectorCalls++
              return "ARCH full bleed E (36.00 x 48.00 Inches)"
            }
            $pythonExecutable = "Invoke-TestDetector"
            $detectSizeScriptPath = $PSCommandPath
            $files = @("fixture.dwg")
            $paperSizes = @(
              "ARCH full bleed E (36.00 x 48.00 Inches)",
              "ARCH full bleed D (24.00 x 36.00 Inches)"
            )
        ''')
        tail = textwrap.dedent('''
            throw "Unexpectedly fell through to WinForms paper size dialog"
            }
            Write-Output "RESULT:$detectionStatus|$script:detectorCalls|$selectedPaperSize"
        ''')

        with tempfile.TemporaryDirectory(prefix="acies-plot-paper-") as temp_dir:
            harness = Path(temp_dir) / "PaperSizeHarness.ps1"
            harness.write_text(
                header + fixture + detection_and_select + tail,
                encoding="utf-8",
            )
            chosen = "ANSI full bleed B (11.00 x 17.00 Inches)"
            result = subprocess.run(
                [
                    powershell,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(harness),
                    "-AutoDetectPaperSize",
                    "1",
                    "-AutoAcceptDetectedPaperSize",
                    "0",
                    "-PaperSize",
                    chosen,
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            output = result.stdout + result.stderr
            self.assertEqual(0, result.returncode, output)
            self.assertIn(f"RESULT:selected|0|{chosen}", output)
            self.assertIn("TRACE branch=paper_size_preselected", output)

    def test_ui_controls_and_wiring_present_for_page_size_selection(self):
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        script = SCRIPT_JS_PATH.read_text(encoding="utf-8")

        for control_id in (
            "publishPrintPaperSize",
            "publishPrintCustomPaperSize",
            "publishPrintPaperSizeNote",
            "settings_publish_paperSize",
            "settings_publish_customPaperSize",
            "publish_modal_paperSize",
            "publish_modal_customPaperSize",
        ):
            self.assertIn(f'id="{control_id}"', html)
            self.assertIn(control_id, script)

        for expected in (
            "paperSize: \"\",",
            "api.detect_publish_paper_size(launchContext, samplePath || \"\")",
            "const resolvedPaperSize = paperState.value || detectedPaperSize;",
            "autoAcceptDetectedPaperSize: !resolvedPaperSize && autoDetectEnabled,",
            "publishParams.paperSize = excelChoice.paperSize;",
            "publishParams.autoAcceptDetectedPaperSize = true;",
            "else if (spec.type === \"select\") {",
            "const defaultToNew = !folders.length || (Boolean(suggestedFolder) && !todaysFolderExists);",
            "(status !== ACTIVITY_STATUS.SUCCESS && status !== ACTIVITY_STATUS.WARNING)",
            'rawMessage.startsWith("SINGLE_SHEET_PDF:")',
            'rawMessage.startsWith("CANCELLED:")',
        ):
            self.assertIn(expected, script)

    def test_merge_pdfs_fails_when_any_input_sheet_is_missing_or_corrupt(self):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz

        with tempfile.TemporaryDirectory(prefix="acies-merge-strict-") as temp_dir:
            good = Path(temp_dir) / "E01.pdf"
            doc = fitz.open()
            doc.new_page(width=2592, height=1728)
            doc.save(str(good))
            doc.close()

            bad = Path(temp_dir) / "E02.pdf"
            bad.write_bytes(b"not a valid pdf")
            out = Path(temp_dir) / "combined.pdf"

            res = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "merge_pdfs.py"), str(out), str(good), str(bad)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(0, res.returncode)
            self.assertFalse(out.exists(), "Incomplete combined PDF must not be created when a sheet fails")

    def test_detect_pdf_size_supports_c_and_b_and_other_disciplines_and_ignores_letter(self):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz

        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        try:
            import detect_pdf_size

            with tempfile.TemporaryDirectory(prefix="acies-detect-sizes-") as temp_dir:
                project = Path(temp_dir) / "260500 Mech Job"
                mech = project / "Mechanical"
                mech_pdf = mech / "PDF"
                mech_pdf.mkdir(parents=True)
                dwg = mech / "M-1.dwg"
                dwg.write_text("", encoding="utf-8")

                # 8.5x11 Letter permit application must NOT be mistaken for a drawing sheet size.
                letter = mech_pdf / "PermitForm.pdf"
                doc = fitz.open()
                doc.new_page(width=8.5 * 72, height=11 * 72)
                doc.save(str(letter))
                doc.close()
                self.assertEqual("", detect_pdf_size.detect_paper_size(str(dwg)))

                # 11x17 ANSI B drawing IS detected.
                b_pdf = mech_pdf / "M-Set-11x17.pdf"
                doc = fitz.open()
                doc.new_page(width=17 * 72, height=11 * 72)
                doc.save(str(b_pdf))
                doc.close()
                self.assertEqual(
                    "ANSI full bleed B (11.00 x 17.00 Inches)",
                    detect_pdf_size.detect_paper_size(str(dwg)),
                )

                # 18x24 ARCH C drawing IS detected.
                self.assertEqual(
                    "ARCH full bleed C (18.00 x 24.00 Inches)",
                    detect_pdf_size.match_paper_size((24 * 72, 18 * 72)),
                )
        finally:
            sys.path.pop(0)

    def test_plot_script_uses_literal_path_and_emits_single_sheet_and_cancel_codes(self):
        script = PLOT_SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn("Test-Path -LiteralPath $finalCombinedPdfPath -PathType Leaf", script)
        self.assertIn('Write-Host "PROGRESS: SINGLE_SHEET_PDF: 1"', script)
        self.assertIn('Write-Host "PROGRESS: CANCELLED: No files selected."; exit 2', script)
        self.assertIn('Write-Host "PROGRESS: CANCELLED: Operation cancelled by user."; exit 2', script)
        self.assertIn("$pdfShrinkFailed = $true", script)
        self.assertIn("if ($pdfShrinkFailed) {", script)

    def test_remove_xref_paths_exits_nonzero_on_failure_and_filters_dwg_collisions(self):
        script = (REPO_ROOT / "scripts" / "removeXREFPaths.ps1").read_text(encoding="utf-8")
        self.assertIn('Write-Host "PROGRESS: CANCELLED: No DWG files selected."', script)
        self.assertIn("Where-Object { $_.Extension -ieq \".dwg\" -and $_.BaseName -ieq $entry.TargetName }", script)
        self.assertIn("Remove-Item -LiteralPath $stagedIncomingPath -Force -ErrorAction SilentlyContinue", script)
        self.assertIn("if ($failed.Count) {\n  exit 1\n}", script.replace("\r\n", "\n"))

    def test_ole_fast_preflight_filters_for_excel_user_type(self):
        worker_cs = (
            REPO_ROOT / "scripts" / "XrefsAndLayersWorker" / "XrefsAndLayersWorker.cs"
        ).read_text(encoding="utf-8")
        self.assertIn("tr.GetObject(entId, OpenMode.ForRead) as Ole2Frame", worker_cs)
        self.assertIn('ole.UserType.IndexOf("EXCEL", StringComparison.OrdinalIgnoreCase) >= 0', worker_cs)

    @unittest.skipUnless(sys.platform == "win32", "CAD scripts run in Windows PowerShell")
    def test_run_script_with_progress_treats_script_cancelled_as_cancelled_not_success(self):
        powershell = shutil.which("powershell.exe") or shutil.which("powershell")
        self.assertIsNotNone(powershell)
        api = Api.__new__(Api)
        api._script_shutdown_event = main_module.threading.Event()
        api._script_processes = set()
        api._script_processes_by_activity = {}
        api._script_processes_lock = main_module.threading.Lock()
        api._cancelled_activity_ids = set()
        api._trace_cad_auto_select = lambda *args, **kwargs: None
        notified = []
        api._notify_tool_status = lambda tool_id, message, activity_id=None: notified.append((tool_id, message))

        cmd = [
            powershell,
            "-NoProfile",
            "-Command",
            'Write-Host "PROGRESS: CANCELLED: Operation cancelled by user."; exit 2',
        ]
        result = api._run_script_with_progress(cmd, "toolPublishDwgs", activity_id="act-cancel-1", wait=True)
        self.assertEqual("cancelled", result["status"])
        self.assertEqual(2, result["returnCode"])
        self.assertFalse(any(msg == "DONE" for _tool, msg in notified))
        self.assertTrue(any(msg.startswith("CANCELLED:") for _tool, msg in notified))


if __name__ == "__main__":
    unittest.main()
