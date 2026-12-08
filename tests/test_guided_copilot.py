"""Unit tests for guided_copilot.py (numbering detection, PDF/DWG matching, scope brief, state)."""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import guided_copilot


ROOT = Path(__file__).resolve().parents[1]


class GuidedCopilotUnitTests(unittest.TestCase):
    def test_format_and_detect_sheet_numbering_styles(self):
        self.assertEqual("E01.00", guided_copilot.format_sheet_number(1, 0, "E00.00"))
        self.assertEqual("E1.0", guided_copilot.format_sheet_number(1, 0, "E0.0"))
        self.assertEqual("E-1", guided_copilot.format_sheet_number(1, 0, "E-0"))
        self.assertEqual("E-1.1", guided_copilot.format_sheet_number(1, 1, "E-0"))
        self.assertEqual("E-1.0", guided_copilot.format_sheet_number(1, 0, "E-0.0"))

        self.assertEqual("E00.00", guided_copilot.detect_sheet_numbering_style(["A01.00", "A02.00", "A03.01"]))
        self.assertEqual("E-0", guided_copilot.detect_sheet_numbering_style(["A-1", "A-2", "A-3"]))
        self.assertEqual("E0.0", guided_copilot.detect_sheet_numbering_style(["A1.0", "A2.0", "A3.0"]))
        self.assertEqual("E-0.0", guided_copilot.detect_sheet_numbering_style(["A-1.0", "A-2.0"]))

    def test_plan_sheet_setup_matches_zip_and_flags_missing_cad(self):
        with tempfile.TemporaryDirectory(prefix="acies-guided-unit-") as tmp:
            root = Path(tmp)
            tpl_dir = root / "Templates"
            tpl_dir.mkdir()
            for name in ("E-0 Cover sheet.dwg", "E-1 Power.dwg", "E-2 Lighting.dwg", "x-TB.dwg"):
                (tpl_dir / name).write_bytes(b"AC1032")

            proj = root / "260999 Bistro TI"
            arch_pkg = proj / "Arch" / "2026-12-05 50% DD"
            arch_pkg.mkdir(parents=True)

            # Create loose Floor Plan + Architect Title Block DWG, and zipped RCP DWG
            (arch_pkg / "A01.01 Floor Plan.dwg").write_bytes(b"AC1032")
            (arch_pkg / "x-TB_Arch.dwg").write_bytes(b"AC1032")
            with zipfile.ZipFile(arch_pkg / "RCP_Bundle.zip", "w") as zf:
                zf.writestr("CAD/A01.02 Reflected Ceiling Plan.dwg", b"AC1032")

            # Create a real lightweight PDF with a sheet index mentioning A01.01, A01.02, and A01.03 Roof Plan (missing CAD)
            if guided_copilot.fitz is not None:
                doc = guided_copilot.fitz.open()
                page = doc.new_page(width=612, height=792)
                page.insert_text((72, 100), "SHEET INDEX\nA01.01 FIRST FLOOR PLAN\nA01.02 REFLECTED CEILING PLAN\nA01.03 ROOF PLAN\n")
                doc.save(str(arch_pkg / "Arch_Set.pdf"))
                doc.close()

            project = {"id": "260999", "name": "Bistro TI", "path": str(proj)}
            settings = {"cadTemplatePath": str(tpl_dir)}

            plan = guided_copilot.plan_sheet_setup(project, settings)
            self.assertEqual("ok", plan["status"])
            self.assertEqual("E00.00", plan["detectedNumberingStyle"])
            self.assertEqual("architect", plan["titleBlockSource"]["mode"])
            self.assertEqual("x-TB_Arch.dwg", plan["titleBlockSource"]["candidate"]["name"])

            by_role = {t["role"]: t for t in plan["sheetTasks"]}
            self.assertEqual("E01.00", by_role["power"]["sheetNumber"])
            self.assertEqual("A01.01 Floor Plan.dwg", by_role["power"]["matchedCad"]["name"])
            self.assertEqual("E02.00", by_role["lighting"]["sheetNumber"])
            self.assertEqual("A01.02 Reflected Ceiling Plan.dwg", by_role["lighting"]["matchedCad"]["name"])
            self.assertEqual("zipEntry", by_role["lighting"]["matchedCad"]["kind"])

            if guided_copilot.fitz is not None:
                self.assertIn("roof", by_role)
                self.assertEqual("missing_cad", by_role["roof"]["status"])
                self.assertEqual(1, len(plan["missingCadSheets"]))

            # Test numbering style override
            plan_dash = guided_copilot.plan_sheet_setup(project, settings, options={"numberingStyle": "E-0"})
            by_role_dash = {t["role"]: t for t in plan_dash["sheetTasks"]}
            self.assertEqual("E-1", by_role_dash["power"]["sheetNumber"])
            self.assertEqual("E-2", by_role_dash["lighting"]["sheetNumber"])

    def test_generate_initial_scope_and_state_persistence(self):
        with tempfile.TemporaryDirectory(prefix="acies-guided-scope-") as tmp:
            root = Path(tmp)
            proj = root / "260418 Harbor Bistro TI"
            (proj / "Arch" / "2026-12-04 DD").mkdir(parents=True)
            (proj / "Survey").mkdir(parents=True)
            (proj / "Survey" / "2019 Electrical As-Builts.pdf").write_bytes(b"%PDF-1.4")

            project = {"id": "260418", "name": "Harbor Bistro TI", "path": str(proj)}
            all_projects = [
                project,
                {"id": "250914", "name": "Seaside Bistro TI", "path": str(root / "250914")},
            ]
            res = guided_copilot.generate_initial_scope(project, all_projects, {}, ROOT)
            self.assertEqual("ok", res["status"])
            self.assertTrue(Path(res["scopeFile"]).is_file())
            self.assertIn("As-Builts Available", res["scopeMarkdown"])
            self.assertIn("250914", res["scopeMarkdown"])

            saved = guided_copilot.load_copilot_state(str(proj))
            self.assertIn("intake", saved["completedSteps"])
            self.assertEqual("setup", saved["activeStepId"])


if __name__ == "__main__":
    unittest.main()
