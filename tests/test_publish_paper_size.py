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
            "publishParams.paperSize = excelChoice.paperSize;",
            "else if (spec.type === \"select\") {",
        ):
            self.assertIn(expected, script)


if __name__ == "__main__":
    unittest.main()
