"""Opt-in live AutoCAD Core Console test for guided_copilot + scripts/SheetSetup.

Run with:
  $env:ACIES_TEST_CORE = 'C:/Program Files/Autodesk/AutoCAD 2025/accoreconsole.exe'
  python -m unittest tests/test_sheet_setup_core.py
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import guided_copilot

os.environ["ACIES_NONINTERACTIVE"] = "1"
ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get("ACIES_TEST_CORE"), "Core Console integration is opt-in")
class SheetSetupCoreTests(unittest.TestCase):
    def core(self, folder: Path, commands: str, drawing: Path = None) -> str:
        script = folder / "probe.scr"
        script.write_text(commands + "\n_.QUIT\n_N\n", encoding="utf-8")
        args = [os.environ["ACIES_TEST_CORE"]]
        if drawing:
            args += ["/i", str(drawing)]
        result = subprocess.run(
            args + ["/s", str(script), "/l", "en-US"],
            cwd=folder,
            capture_output=True,
            timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.stdout.decode("utf-16-le", errors="replace")

    def make_arch_dwg(self, folder: Path, name: str, width_in: float = 720.0, height_in: float = 480.0) -> Path:
        """Create a real 60'x40' (720"x480") architectural floor plan DWG."""
        drawing = folder / name
        cmds = (
            '(setvar "FILEDIA" 0)\n'
            '(setvar "OSMODE" 0)\n'
            '(setvar "INSUNITS" 1)\n'
            f'(command "_.RECTANG" "100,100" "{100 + width_in},{100 + height_in}")\n'
            f'(command "_.LINE" "{100 + width_in / 2},100" "{100 + width_in / 2},{100 + height_in}" "")\n'
            f'(command "_.QSAVE" "{drawing.as_posix()}")'
        )
        out = self.core(folder, cmds)
        self.assertTrue(drawing.is_file(), out)
        return drawing

    def test_end_to_end_template_copy_xref_viewport_titleblock_and_titlebar(self):
        tpl_root = Path(guided_copilot.DEFAULT_CAD_TEMPLATE_DIR)
        if not (tpl_root / "E-1 Power.dwg").is_file():
            self.skipTest(f"ACIES CAD template folder not available at {tpl_root}")

        with tempfile.TemporaryDirectory(prefix="acies-sheetsetup-core-", ignore_cleanup_errors=True) as tmp:
            tmp_path = Path(tmp)
            # Use a lightweight copy of just E-1, E-2, and x-TB as our template directory
            tpl_copy = tmp_path / "Templates"
            tpl_copy.mkdir()
            for fname in ("E-1 Power.dwg", "E-2 Lighting.dwg", "x-TB.dwg"):
                shutil.copy2(tpl_root / fname, tpl_copy / fname)

            proj = tmp_path / "260418 Demo TI"
            arch_dir = proj / "Arch" / "2026-12-08 50% DD"
            arch_dir.mkdir(parents=True)

            # Create real Arch Floor Plan & RCP DWGs
            self.make_arch_dwg(arch_dir, "A-1 Floor Plan.dwg", 720.0, 480.0)
            self.make_arch_dwg(arch_dir, "A-2 Reflected Ceiling Plan.dwg", 720.0, 480.0)

            project = {"id": "260418", "name": "Demo TI", "path": str(proj)}
            settings = {"cadTemplatePath": str(tpl_copy)}

            # 1. Plan Step 2 (should auto-detect E-0 numbering from A-1 / A-2)
            plan = guided_copilot.plan_sheet_setup(project, settings)
            self.assertEqual("ok", plan["status"])
            self.assertEqual("E-0", plan["detectedNumberingStyle"])

            # 2. Execute Step 2 via real Core Console SheetSetup.dll
            run_res = guided_copilot.run_sheet_setup(
                project,
                plan,
                settings,
                ROOT,
                acad_core=os.environ["ACIES_TEST_CORE"],
            )
            self.assertEqual("ok", run_res["status"], json.dumps(run_res, indent=2))
            self.assertEqual(2, len(run_res["results"]))

            for sheet_res in run_res["results"]:
                self.assertTrue(sheet_res["success"], json.dumps(sheet_res, indent=2))
                self.assertEqual(1, len(sheet_res["attachedXrefs"]))
                self.assertIn(sheet_res["scaleLabel"], ('1/4"=1\'-0"', '3/16"=1\'-0"', '1/8"=1\'-0"'))
                self.assertGreaterEqual(len(sheet_res["placedTitleBars"]), 1)
                self.assertTrue(Path(sheet_res["targetDwg"]).is_file())

            # 3. Read-only Core Console verification on generated E-1 Power.dwg
            power_dwg = proj / "Electrical" / "E-1 Power.dwg"
            self.assertTrue(power_dwg.is_file())
            probe_out = tmp_path / "verify_power.txt"
            lisp = f'''
(setq f (open "{probe_out.as_posix()}" "w"))
(setq s (ssget "_X" '((410 . "Model") (0 . "INSERT") (8 . "X-ARCH"))))
(write-line (strcat "XREF_COUNT=" (itoa (if s (sslength s) 0))) f)
(setq vps (ssget "_X" '((410 . "E-1") (0 . "VIEWPORT") (8 . "DEFPOINTS"))))
(write-line (strcat "VP_COUNT=" (itoa (if vps (sslength vps) 0))) f)
(if (and vps (> (sslength vps) 0))
  (progn
    (setq ed (entget (ssname vps 0)))
    (write-line (strcat "VP_LOCKED=" (if (= (logand (cdr (assoc 90 ed)) 16384) 16384) "YES" "NO")) f)
  )
)
(setq bars (ssget "_X" '((410 . "E-1") (0 . "INSERT") (2 . "Anno-Title-R"))))
(write-line (strcat "BAR_COUNT=" (itoa (if bars (sslength bars) 0))) f)
(if bars
  (progn
    (setq i 0)
    (while (< i (sslength bars))
      (setq ed (entget (ssname bars i)))
      (setq pt (cdr (assoc 10 ed)))
      (write-line (strcat "BAR_Y=" (rtos (cadr pt) 2 2)) f)
      (setq i (1+ i))
    )
  )
)
(close f)
'''
            self.core(tmp_path, lisp, power_dwg)
            report = probe_out.read_text(encoding="utf-8")
            self.assertIn("XREF_COUNT=1", report, report)
            self.assertIn("VP_COUNT=1", report, report)
            self.assertIn("VP_LOCKED=YES", report, report)
            # Confirm at least one Anno-Title-R was moved inside the sheet (y > 0)
            bar_ys = [float(line.split("=")[1]) for line in report.splitlines() if line.startswith("BAR_Y=")]
            self.assertTrue(any(y > 0.0 for y in bar_ys), report)


if __name__ == "__main__":
    unittest.main()
