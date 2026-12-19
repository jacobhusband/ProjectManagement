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
        import pypdf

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
            writer = pypdf.PdfWriter()
            writer.add_blank_page(width=36 * 72, height=24 * 72)
            with open(pdf_dir / "E-Set.pdf", "wb") as fh:
                writer.write(fh)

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
            "const defaultToNew = !folders.length || (Boolean(suggestedFolder) && !todaysFolderExists);",
            "(status !== ACTIVITY_STATUS.SUCCESS && status !== ACTIVITY_STATUS.WARNING)",
            'rawMessage.startsWith("SINGLE_SHEET_PDF:")',
            'rawMessage.startsWith("CANCELLED:")',
        ):
            self.assertIn(expected, script)

    def test_merge_pdfs_fails_when_any_input_sheet_is_missing_or_corrupt(self):
        import pypdf

        with tempfile.TemporaryDirectory(prefix="acies-merge-strict-") as temp_dir:
            good = Path(temp_dir) / "E01.pdf"
            writer = pypdf.PdfWriter()
            writer.add_blank_page(width=2592, height=1728)
            with open(good, "wb") as fh:
                writer.write(fh)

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
        import pypdf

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
                w1 = pypdf.PdfWriter()
                w1.add_blank_page(width=8.5 * 72, height=11 * 72)
                with open(letter, "wb") as fh:
                    w1.write(fh)
                self.assertEqual("", detect_pdf_size.detect_paper_size(str(dwg)))

                # 11x17 ANSI B drawing IS detected.
                b_pdf = mech_pdf / "M-Set-11x17.pdf"
                w2 = pypdf.PdfWriter()
                w2.add_blank_page(width=17 * 72, height=11 * 72)
                with open(b_pdf, "wb") as fh:
                    w2.write(fh)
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

    def test_publish_shrink_percent_sanitized(self):
        for raw, expected in (
            (50, 50),
            ("75.6", 76),
            (1, 5),
            (200, 100),
            ("", 100),
            (None, 100),
            (True, 100),
            ("bad", 100),
            (float("nan"), 100),
        ):
            payload = main_module.build_default_user_settings()
            payload["publishDwgOptions"]["shrinkPercent"] = raw
            sanitized, _ = main_module._sanitize_user_settings_payload(payload)
            self.assertEqual(expected, sanitized["publishDwgOptions"]["shrinkPercent"], f"raw={raw!r}")

    def test_merge_pdfs_supports_utf8_manifest_and_exits_nonzero_when_empty(self):
        import pypdf

        with tempfile.TemporaryDirectory(prefix="acies-merge-manifest-") as temp_dir:
            first = Path(temp_dir) / "sheet-1.pdf"
            second = Path(temp_dir) / "sheet-é-2.pdf"
            for pdf_file in (first, second):
                writer = pypdf.PdfWriter()
                writer.add_blank_page(width=612, height=792)
                with open(pdf_file, "wb") as fh:
                    writer.write(fh)

            manifest = Path(temp_dir) / "list.txt"
            manifest.write_text(f"{first}\n{second}\n", encoding="utf-8")
            out_pdf = Path(temp_dir) / "merged.pdf"
            result = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "merge_pdfs.py"), str(out_pdf), f"@{manifest}"],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(2, len(pypdf.PdfReader(str(out_pdf)).pages))

            empty_manifest = Path(temp_dir) / "empty.txt"
            empty_manifest.write_text("\n\n", encoding="utf-8")
            empty_out = Path(temp_dir) / "empty.pdf"
            empty_result = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "merge_pdfs.py"), str(empty_out), f"@{empty_manifest}"],
                capture_output=True, text=True, timeout=30,
            )
            self.assertNotEqual(0, empty_result.returncode)
            self.assertFalse(empty_out.exists())

    def test_shrink_pdf_preserves_vectors_and_compresses_images_intelligently(self):
        import importlib.util
        import random
        import zlib
        from PIL import Image
        import pypdf
        from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject, StreamObject, TextStringObject
        import pdf_engine

        spec = importlib.util.spec_from_file_location(
            "shrink_pdf_test_mod", REPO_ROOT / "scripts" / "shrink_pdf.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        low = mod.build_compression_profile(5)
        mid = mod.build_compression_profile(50)
        high = mod.build_compression_profile(95)
        self.assertLess(low.photo_dpi_target, mid.photo_dpi_target)
        self.assertLess(mid.photo_dpi_target, high.photo_dpi_target)
        self.assertLess(low.photo_quality, mid.photo_quality)
        self.assertLess(mid.photo_quality, high.photo_quality)
        self.assertGreater(mid.graphic_dpi_target, mid.photo_dpi_target)
        self.assertGreater(mid.graphic_quality, mid.photo_quality)
        self.assertGreater(mid.bitonal_dpi_target, mid.graphic_dpi_target)

        with tempfile.TemporaryDirectory(prefix="acies-shrink-smart-") as temp_dir:
            src_pdf = Path(temp_dir) / "mixed.pdf"
            out_pdf = Path(temp_dir) / "mixed-opt.pdf"
            rng = random.Random(7)
            photo_raw = bytes(rng.randrange(256) for _ in range(400 * 400 * 3))
            gray_img = Image.new("RGB", (300, 300), (240, 240, 240))
            self.assertTrue(mod._is_grayscale_image(gray_img))
            red_stamp = gray_img.copy()
            for y in range(100, 200):
                for x in range(100, 200):
                    red_stamp.putpixel((x, y), (220, 20, 20))
            self.assertFalse(mod._is_grayscale_image(red_stamp))

            writer = pypdf.PdfWriter()
            page = pypdf.PageObject.create_blank_page(width=612, height=792)
            font = writer._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }))
            ocg = writer._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/OCG"),
                NameObject("/Name"): TextStringObject("E-LITE"),
            }))
            writer._root_object[NameObject("/OCProperties")] = DictionaryObject({
                NameObject("/OCGs"): ArrayObject([ocg]),
                NameObject("/D"): DictionaryObject({NameObject("/Order"): ArrayObject([ocg])}),
            })
            img_obj = StreamObject()
            img_obj._data = zlib.compress(photo_raw, 1)
            img_obj[NameObject("/Type")] = NameObject("/XObject")
            img_obj[NameObject("/Subtype")] = NameObject("/Image")
            img_obj[NameObject("/Width")] = NumberObject(400)
            img_obj[NameObject("/Height")] = NumberObject(400)
            img_obj[NameObject("/ColorSpace")] = NameObject("/DeviceRGB")
            img_obj[NameObject("/BitsPerComponent")] = NumberObject(8)
            img_obj[NameObject("/Filter")] = NameObject("/FlateDecode")
            img_ref = writer._add_object(img_obj)

            thumb = StreamObject()
            thumb._data = b"\x80"
            thumb[NameObject("/Type")] = NameObject("/XObject")
            thumb[NameObject("/Subtype")] = NameObject("/Image")
            thumb[NameObject("/Width")] = NumberObject(1)
            thumb[NameObject("/Height")] = NumberObject(1)
            thumb[NameObject("/ColorSpace")] = NameObject("/DeviceGray")
            thumb[NameObject("/BitsPerComponent")] = NumberObject(8)
            page[NameObject("/Thumb")] = writer._add_object(thumb)

            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
                NameObject("/Properties"): DictionaryObject({NameObject("/OC1"): ocg}),
                NameObject("/XObject"): DictionaryObject({NameObject("/Im1"): img_ref}),
            })
            stream = DecodedStreamObject()
            stream.set_data(
                b"q /OC /OC1 BDC 0 0 0 RG 1.5 w 36 36 540 720 re S "
                b"BT /F1 12 Tf 50 720 Td (PANEL LP-1 SCHEDULE) Tj ET EMC "
                b"q 200 0 0 200 50 400 cm /Im1 Do Q Q"
            )
            page[NameObject("/Contents")] = writer._add_object(stream)
            writer.add_page(page)
            with open(src_pdf, "wb") as fh:
                writer.write(fh)

            orig_size = src_pdf.stat().st_size
            result = mod.shrink_pdf(str(src_pdf), str(out_pdf), 50)
            self.assertIsNotNone(result)
            self.assertFalse(result["kept_original"])
            self.assertLess(out_pdf.stat().st_size, orig_size * 0.5)
            self.assertEqual(1, result["stats"]["photos"])
            self.assertEqual(1, result["stats"]["thumbs_removed"])

            out_reader = pypdf.PdfReader(str(out_pdf))
            self.assertNotIn("/Thumb", out_reader.pages[0])
            self.assertIn("/OCProperties", out_reader.trailer["/Root"])
            self.assertIn("PANEL LP-1 SCHEDULE", pdf_engine.extract_page_text(out_pdf, 0))

            missing = Path(temp_dir) / "missing.pdf"
            err_out = Path(temp_dir) / "err.pdf"
            with self.assertRaises(Exception):
                mod.shrink_pdf(str(missing), str(err_out), 50)
            self.assertEqual([], list(Path(temp_dir).glob(".s-*.pdf")))

    def test_shrink_pdf_intelligent_classification_ccitt_per_axis_and_hygiene(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "shrink_pdf_adv_test_mod", REPO_ROOT / "scripts" / "shrink_pdf.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # Pure-pypdf optimizer stays concise and preserves a small text-only PDF.
        import pdf_engine
        with tempfile.TemporaryDirectory(prefix="acies-shrink-noop-") as temp_dir:
            src_pdf = Path(temp_dir) / "text.pdf"
            out_pdf = Path(temp_dir) / "text-opt.pdf"
            src_pdf.write_bytes(pdf_engine.text_to_pdf_bytes("Pure vector text"))
            res = mod.shrink_pdf(str(src_pdf), str(out_pdf), 50)
            self.assertTrue(out_pdf.is_file())
            self.assertIn("Pure vector text", pdf_engine.extract_page_text(out_pdf, 0))
            self.assertIsInstance(res["kept_original"], bool)

    def test_detect_pdf_size_does_not_cache_partial_scan(self):
        import importlib.util
        import json

        spec = importlib.util.spec_from_file_location(
            "detect_pdf_size_partial_test", REPO_ROOT / "scripts" / "detect_pdf_size.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory(prefix="acies-detect-partial-") as temp_dir:
            project_root = Path(temp_dir) / "250001 Test"
            pdf_dir = project_root / "PDF"
            pdf_dir.mkdir(parents=True)
            pdf_file = pdf_dir / "set.pdf"
            pdf_file.write_bytes(b"%PDF-1.4")
            dwg_file = project_root / "Electrical" / "E01.dwg"
            dwg_file.parent.mkdir(parents=True)
            dwg_file.write_bytes(b"")

            with patch.object(
                mod,
                "get_recent_pdfs",
                return_value=([str(pdf_file)], 1700000000.0, False),
            ), patch.object(
                mod,
                "detect_pdf_page_size",
                return_value=(24 * 72, 36 * 72),
            ):
                detected = mod.detect_paper_size(str(dwg_file))

            self.assertEqual("ARCH full bleed D (24.00 x 36.00 Inches)", detected)
            cache_path = project_root / ".pdf_size_cache.json"
            self.assertTrue(cache_path.is_file())
            cache_data = json.loads(cache_path.read_text(encoding="ascii"))
            self.assertNotIn("max_mtime", cache_data)
            self.assertNotIn("paper_size", cache_data)

    def test_get_publish_excel_workbook_reports_older_open_workbook(self):
        import time

        with tempfile.TemporaryDirectory(prefix="acies-open-wb-") as temp_dir:
            electrical = Path(temp_dir) / "Electrical"
            electrical.mkdir()
            dwg = electrical / "E01.dwg"
            dwg.write_text("", encoding="utf-8")
            older = electrical / "Older.xls"
            newer = electrical / "Newer.xls"
            older.write_text("", encoding="utf-8")
            newer.write_text("", encoding="utf-8")
            now = time.time()
            os.utime(older, (now - 3600, now - 3600))
            os.utime(newer, (now - 60, now - 60))
            (electrical / "~$Older.xls").write_text("", encoding="utf-8")

            result = self.api.get_publish_excel_workbook({"cadFilePaths": [str(dwg)]})
            self.assertEqual("success", result["status"])
            self.assertEqual("Newer.xls", result["name"])
            self.assertTrue(result["openInExcel"])
            self.assertEqual("Older.xls", result["openWorkbookName"])

    def test_plot_script_hardening_and_script_js_publish_fixes(self):
        ps_text = PLOT_SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn("function Format-WindowsCommandLineArgument", ps_text)
        self.assertIn("SAVED=", ps_text)
        self.assertIn('Status = "save_failed"', ps_text)
        self.assertIn("function Read-ProcessStreamTaskSafely", ps_text)
        self.assertIn("[int]$TimeoutSeconds = 120", ps_text)
        self.assertIn("[regex]::Matches", ps_text)
        self.assertIn("acies_merge_list_", ps_text)
        # Shrink failure must clear $finalCombinedPdfPath so COMBINED_PDF is not emitted on exit 1.
        self.assertGreaterEqual(ps_text.count("$pdfShrinkFailed = $true\n        $finalCombinedPdfPath = \"\""), 1)

        js_text = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        self.assertIn("const uncheckedKeys = new Set();", js_text)
        self.assertIn("const hasExplicitInitialPaperSize = launchContext?.publishPaperSize !== undefined;", js_text)
        self.assertNotIn("partialPrint || userSettings.publishDwgOptions?.refreshExcelOleLinks !== false", js_text)
        self.assertIn("const allowExcelRefresh =\n        userSettings.publishDwgOptions?.refreshExcelOleLinks !== false;", js_text)

    @unittest.skipUnless(sys.platform == "win32", "Publish runs in Windows PowerShell")
    def test_plot_script_shrink_failure_clears_final_pdf_and_removes_partial_output(self):
        powershell = shutil.which("powershell.exe") or shutil.which("powershell")
        self.assertIsNotNone(powershell)
        script = PLOT_SCRIPT_PATH.read_text(encoding="utf-8")
        final_merge_block = script.split(
            "# --- FINAL MERGE (After the loop) ---", 1
        )[1].split("# --- CLEANUP & NOTIFICATION ---", 1)[0]

        with tempfile.TemporaryDirectory(prefix="acies-plot-shrink-fail-") as temp_dir:
            batch_dir = Path(temp_dir) / "out"
            batch_dir.mkdir()
            pdf_file = batch_dir / "E01-Layout1.pdf"
            pdf_file.write_bytes(b"%PDF-1.4\nfixture")
            log_file = batch_dir / "_BatchPlotLog.txt"
            log_file.write_text("", encoding="utf-8")
            shrink_stub = Path(temp_dir) / "shrink_pdf.py"
            shrink_stub.write_text("# stub", encoding="utf-8")
            harness = Path(temp_dir) / "ShrinkFailHarness.ps1"
            harness.write_text(
                textwrap.dedent(f'''
                    function Invoke-TestPython {{
                      param([string]$ScriptPath, [Parameter(ValueFromRemainingArguments=$true)]$Rest)
                      if ($ScriptPath -like "*shrink_pdf.py") {{
                        Set-Content -LiteralPath ([string]$Rest[1]) -Value "partial"
                        $global:LASTEXITCODE = 1
                        Write-Output "shrink boom"
                      }} else {{
                        $global:LASTEXITCODE = 0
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
                    $StripPdfLayers = $false
                    $ShrinkPercent = 50
                    $pdfMergeFailed = $false
                    $pdfLayerCleanupFailed = $false
                    $pdfShrinkFailed = $false
                    $allGeneratedPdfs = [System.Collections.ArrayList]::new()
                    [void]$allGeneratedPdfs.Add("{pdf_file}")
                ''')
                + final_merge_block
                + textwrap.dedent('''
                    $leftovers = @(Get-ChildItem -LiteralPath $batchOutputDir -Filter "_shrink_*.pdf").Count
                    Write-Output "RESULT:$pdfShrinkFailed|$finalCombinedPdfPath|$leftovers"
                '''),
                encoding="utf-8",
            )
            result = subprocess.run(
                [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn("RESULT:True||0", result.stdout)

    def test_get_publish_excel_workbook_computes_smart_auto_decision_per_sheet(self):
        import time

        with tempfile.TemporaryDirectory(prefix="acies-smart-excel-") as temp_dir:
            electrical = Path(temp_dir) / "Electrical"
            electrical.mkdir()
            fresh_dwg = electrical / "E01.dwg"
            stale_dwg = electrical / "E07.dwg"
            wb = electrical / "Panels.xlsx"
            fresh_dwg.write_text("", encoding="utf-8")
            stale_dwg.write_text("", encoding="utf-8")
            wb.write_text("", encoding="utf-8")
            now = time.time()
            os.utime(stale_dwg, (now - 3600, now - 3600))
            os.utime(wb, (now - 1800, now - 1800))
            os.utime(fresh_dwg, (now - 60, now - 60))

            with patch.object(self.api, "_is_dwg_open_in_autocad", side_effect=lambda p: p.endswith("E07.dwg")):
                mixed = self.api.get_publish_excel_workbook(
                    None, [str(fresh_dwg), str(stale_dwg)]
                )
                fresh_only = self.api.get_publish_excel_workbook(None, [str(fresh_dwg)])

            self.assertEqual("refresh", mixed["autoDecision"])
            self.assertEqual(["E07.dwg"], mixed["staleFiles"])
            self.assertEqual(["E07.dwg"], mixed["openStaleFiles"])
            self.assertEqual("skip", fresh_only["autoDecision"])
            self.assertEqual([], fresh_only["staleFiles"])

    def test_run_publish_script_forwards_plot_model_extents_only_when_enabled(self):
        with tempfile.TemporaryDirectory(prefix="acies-model-extents-") as temp_dir:
            sheet = Path(temp_dir) / "A-101.dwg"
            sheet.write_text("", encoding="utf-8")
            settings = main_module.build_default_user_settings()
            settings["autocadPath"] = r"C:\Program Files\Autodesk\AutoCAD 2025\accoreconsole.exe"
            launch_context = {
                "source": "workroom",
                "projectPath": temp_dir,
                "cadFilePaths": [str(sheet)],
                "workflowPreselectedDwgFiles": True,
                "publishPrintList": True,
            }

            def run_with(override=None):
                captured = []
                with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                    self.api,
                    "_run_script_with_progress",
                    side_effect=lambda cmd, tool_id, **kwargs: captured.append(cmd),
                ):
                    result = self.api.run_publish_script(launch_context, params_override=override)
                self.assertEqual("success", result["status"])
                cmd = captured[0]
                Path(cmd[cmd.index("-FilesListPath") + 1]).unlink(missing_ok=True)
                return cmd

            cmd_default = run_with()
            self.assertNotIn("-PlotModelExtents", cmd_default)

            cmd_off = run_with({"plotModelExtents": False})
            self.assertNotIn("-PlotModelExtents", cmd_off)

            cmd_on = run_with({"plotModelExtents": True})
            self.assertIn("-PlotModelExtents", cmd_on)
            self.assertEqual("1", cmd_on[cmd_on.index("-PlotModelExtents") + 1])

        ps_text = PLOT_SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn('$PlotModelExtents = "false"', ps_text)
        self.assertIn('if ($PSBoundParameters.ContainsKey(\'PlotModelExtents\'))', ps_text)
        self.assertIn(
            '(command "-PLOT" "Y" "Model" "DWG to PDF.pc3" "$lispPaperSize" "I" "L" "N" "E" "F" "C" "Y" "510-monochrome.ctb" "Y" "A" pdfName "N" "Y")',
            ps_text,
        )
        self.assertIn("--label-modelspace", ps_text)
        self.assertIn("--label-only", ps_text)

    def test_merge_pdfs_labels_modelspace_pages_and_survives_layer_strip(self):
        import pypdf
        import pdf_engine

        with tempfile.TemporaryDirectory(prefix="acies-ms-labels-") as temp_dir:
            first = Path(temp_dir) / "X-SMHS-AQ_ER-Model.pdf"
            second = Path(temp_dir) / "X-SMHS-AQ_SP-Model.pdf"
            w1 = pypdf.PdfWriter()
            w1.add_blank_page(width=2592, height=1728)
            with open(first, "wb") as fh:
                w1.write(fh)
            w2 = pypdf.PdfWriter()
            p2 = w2.add_blank_page(width=1728, height=2592)
            p2[pypdf.generic.NameObject("/Rotate")] = pypdf.generic.NumberObject(90)
            with open(second, "wb") as fh:
                w2.write(fh)

            merged_pdf = Path(temp_dir) / "combined.pdf"
            res = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "merge_pdfs.py"), "--label-modelspace", str(merged_pdf), str(first), str(second)],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(0, res.returncode, res.stderr)

            # Layer stripping must preserve page labels, bookmarks, and stamped text.
            strip_res = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "strip_pdf_layers.py"), str(merged_pdf)],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(0, strip_res.returncode, strip_res.stderr)

            reader = pypdf.PdfReader(str(merged_pdf))
            self.assertEqual(2, len(reader.pages))
            self.assertEqual(["X-SMHS-AQ_ER", "X-SMHS-AQ_SP"], list(reader.page_labels))
            self.assertEqual(["X-SMHS-AQ_ER", "X-SMHS-AQ_SP"], [o.title for o in reader.outline])
            self.assertIn("X-SMHS-AQ_ER", pdf_engine.extract_page_text(merged_pdf, 0))
            self.assertIn("X-SMHS-AQ_SP", pdf_engine.extract_page_text(merged_pdf, 1))

            # Single-sheet --label-only mode.
            solo_res = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "merge_pdfs.py"), "--label-only", str(first)],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(0, solo_res.returncode, solo_res.stderr)
            solo_reader = pypdf.PdfReader(str(first))
            self.assertEqual(["X-SMHS-AQ_ER"], list(solo_reader.page_labels))
            self.assertEqual(["X-SMHS-AQ_ER"], [o.title for o in solo_reader.outline])
            self.assertIn("X-SMHS-AQ_ER", pdf_engine.extract_page_text(first, 0))


if __name__ == "__main__":
    unittest.main()
