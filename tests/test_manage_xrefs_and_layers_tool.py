import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main as main_module

os.environ["ACIES_NONINTERACTIVE"] = "1"

REPO_ROOT = Path(__file__).resolve().parents[1]
UNIFIED_SCRIPT = REPO_ROOT / "scripts" / "ManageXrefsAndLayersDWGs.ps1"
LAYERS_SCRIPT = REPO_ROOT / "scripts" / "ManageLayersDWGs.ps1"
AUTOCAD_DISCOVERY = REPO_ROOT / "scripts" / "AutoCadDiscovery.ps1"
SPEC_PATH = REPO_ROOT / "ACIES Scheduler.spec"
BUILD_SPEC_PATH = REPO_ROOT / "build-config" / "ACIES Scheduler.spec"


def _find_installed_accoreconsole():
    if sys.platform != "win32" or not shutil.which("powershell.exe"):
        return None
    cmd = (
        f". '{AUTOCAD_DISCOVERY}'; "
        "$i = @(Find-AcadCoreConsole); "
        "if ($i.Count -gt 0) { Write-Output $i[0].Path }"
    )
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", cmd],
        capture_output=True,
        text=True,
        check=False,
    )
    path = res.stdout.strip()
    return path if path and os.path.isfile(path) else None


class ManageXrefsAndLayersToolTests(unittest.TestCase):
    def _run_ps_functions(self, script_path, function_names, body):
        names = ",".join(f"'{name}'" for name in function_names)
        command = (
            "$tokens=$null; $errors=$null; "
            "$ast=[System.Management.Automation.Language.Parser]::ParseFile("
            f"'{script_path}', [ref]$tokens, [ref]$errors); "
            f"$names=@({names}); "
            "$ast.FindAll({ param($node) $node -is "
            "[System.Management.Automation.Language.FunctionDefinitionAst] -and "
            "$names -contains $node.Name }, $false) | "
            "ForEach-Object { . ([scriptblock]::Create($_.Extent.Text)) }; "
            + body
        )
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return result.stdout.splitlines()

    def test_backend_merged_tool_passes_patterns_and_files(self):
        api = main_module.Api.__new__(main_module.Api)
        api.test_mode = False
        dwg_path = r"C:\Projects\260001 Example\Electrical\E01.00 Power.dwg"
        files_list_path = r"C:\Temp\selected-dwgs.txt"
        captured = []
        with patch.object(
            api,
            "get_user_settings",
            return_value={
                "autocadPath": r"C:\AutoCAD\accoreconsole.exe",
                "manageLayersOptions": {
                    "autoSelectProjectDisciplineDwgs": False,
                    "scanAllLayers": True,
                    "freezePatterns": ["*stamp*"],
                    "thawPatterns": ["*keep*"],
                    "deletePatterns": ["*rev*", "*delta*"],
                },
            },
        ), patch.object(
            api, "_get_launch_context_cad_file_paths", return_value=[dwg_path]
        ), patch.object(
            api,
            "_resolve_workroom_auto_file_selection",
            return_value={
                "files_list_path": files_list_path,
                "count": 1,
                "resolution_mode": "explicit_launch_context",
            },
        ), patch.object(
            api,
            "_run_script_with_progress",
            side_effect=lambda command, tool_id, **kwargs: captured.append(
                (command, tool_id, kwargs)
            )
            or {"status": "started"},
        ), patch.object(api, "_trace_cad_auto_select"), patch.object(
            api, "_notify_tool_status"
        ):
            result = api.run_manage_xrefs_and_layers_script(
                {"source": "manual", "cadFilePaths": [dwg_path]},
                "merged-activity",
            )

        self.assertEqual("success", result["status"])
        self.assertEqual(1, len(captured))
        command, tool_id, kwargs = captured[0]
        self.assertEqual("toolManageLayers", tool_id)
        self.assertEqual({"activity_id": "merged-activity"}, kwargs)
        self.assertTrue(
            command[command.index("-File") + 1].endswith("ManageXrefsAndLayersDWGs.ps1")
        )
        self.assertEqual("*stamp*", command[command.index("-FreezePatterns") + 1])
        self.assertEqual("*keep*", command[command.index("-ThawPatterns") + 1])
        self.assertEqual("*rev*;*delta*", command[command.index("-DeletePatterns") + 1])
        self.assertEqual(files_list_path, command[command.index("-FilesListPath") + 1])

    def test_workflow_manage_layers_supports_delete_patterns(self):
        entry = main_module.WORKFLOW_TOOL_REGISTRY["manageLayers"]
        param_keys = [p["key"] for p in entry["params"]]
        self.assertIn("freezePatterns", param_keys)
        self.assertIn("thawPatterns", param_keys)
        self.assertIn("deletePatterns", param_keys)

        defaults = main_module.build_default_user_settings()
        self.assertEqual([], defaults["manageLayersOptions"]["deletePatterns"])

        api = main_module.Api.__new__(main_module.Api)
        api.test_mode = False
        captured = []
        with patch.object(
            api,
            "get_user_settings",
            return_value={
                "autocadPath": r"C:\AutoCAD\accoreconsole.exe",
                "manageLayersOptions": {
                    "autoSelectProjectDisciplineDwgs": False,
                    "scanAllLayers": True,
                    "freezePatterns": [],
                    "thawPatterns": [],
                    "deletePatterns": [],
                },
            },
        ), patch.object(
            api,
            "_resolve_workroom_auto_file_selection",
            return_value={
                "files_list_path": r"C:\Temp\wf-dwgs.txt",
                "count": 1,
                "resolution_mode": "explicit_launch_context",
            },
        ), patch.object(
            api,
            "_run_script_with_progress",
            side_effect=lambda command, tool_id, **kwargs: captured.append(command)
            or {"status": "started"},
        ), patch.object(api, "_trace_cad_auto_select"), patch.object(
            api, "_notify_tool_status"
        ):
            res = api.run_manage_layers_script(
                {"source": "workflow", "cadFilePaths": [r"C:\Temp\E01.dwg"]},
                "wf-act",
                params_override={"deletePatterns": ["*cloud*", "*delta*"]},
            )

        self.assertEqual("success", res["status"])
        cmd = captured[0]
        self.assertIn("-DeletePatterns", cmd)
        self.assertEqual("*cloud*;*delta*", cmd[cmd.index("-DeletePatterns") + 1])

    def test_packaged_in_both_specs(self):
        spec_text = SPEC_PATH.read_text(encoding="utf-8")
        build_spec_text = BUILD_SPEC_PATH.read_text(encoding="utf-8")
        self.assertIn(r"scripts\\ManageXrefsAndLayersDWGs.ps1", spec_text)
        self.assertIn("scripts/XrefsAndLayersWorker-bin", spec_text)
        self.assertIn("ManageXrefsAndLayersDWGs.ps1", build_spec_text)
        self.assertIn("XrefsAndLayersWorker-bin", build_spec_text)
        self.assertTrue(
            (REPO_ROOT / "scripts" / "XrefsAndLayersWorker-bin" / "net48" / "XrefsAndLayersWorker.dll").is_file()
        )
        self.assertTrue(
            (REPO_ROOT / "scripts" / "XrefsAndLayersWorker-bin" / "net8.0-windows" / "XrefsAndLayersWorker.dll").is_file()
        )

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests are Windows-only")
    def test_fast_worker_dll_resolution_by_autocad_version(self):
        scripts_dir = REPO_ROOT / "scripts"
        body = (
            f"Write-Output (Resolve-XrefsAndLayersWorkerDll -AcadCorePath 'C:\\Program Files\\Autodesk\\AutoCAD 2025\\accoreconsole.exe' -ScriptsDir '{scripts_dir}'); "
            f"Write-Output (Resolve-XrefsAndLayersWorkerDll -AcadCorePath 'C:\\Program Files\\Autodesk\\AutoCAD 2022\\accoreconsole.exe' -ScriptsDir '{scripts_dir}')"
        )
        output = self._run_ps_functions(
            UNIFIED_SCRIPT, ["Resolve-XrefsAndLayersWorkerDll"], body
        )
        self.assertEqual(2, len(output))
        self.assertTrue(output[0].endswith(r"net8.0-windows\XrefsAndLayersWorker.dll"))
        self.assertTrue(output[1].endswith(r"net48\XrefsAndLayersWorker.dll"))

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests are Windows-only")
    def test_powershell_scripts_parse_and_protect_layers(self):
        for script in (UNIFIED_SCRIPT, LAYERS_SCRIPT):
            cmd = (
                "$tokens=$null; $errors=$null; "
                f"[System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$tokens, [ref]$errors) | Out-Null; "
                "$errors | ForEach-Object { Write-Error $_.ToString() }; "
                "if ($errors.Count -gt 0) { exit 1 }"
            )
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", cmd],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, res.returncode, res.stdout + res.stderr)

        body = (
            "foreach ($n in @('0', 'Defpoints', 'DEFPOINTS', 'x-TB|E-REV-CLOUD', 'E-REV-CLOUD', 'E-DELTA', 'E-REV 1')) { "
            "Write-Output ($n + '=' + (Test-IsProtectedDeleteLayer $n)) }"
        )
        output = self._run_ps_functions(
            UNIFIED_SCRIPT, ["Test-IsProtectedDeleteLayer"], body
        )
        self.assertEqual(
            [
                "0=True",
                "Defpoints=True",
                "DEFPOINTS=True",
                "x-TB|E-REV-CLOUD=True",
                "E-REV-CLOUD=False",
                "E-DELTA=False",
                "E-REV 1=False",
            ],
            output,
        )

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests are Windows-only")
    def test_unified_verification_checks_xrefs_deletes_freezes_thaws_and_save(self):
        body = r"""
$okRows = @(
  [pscustomobject]@{ OpType='XREF';   Name='A01';         Exists='T'; Action='PATH';          Result='UPDATED'; Detail='..\Xrefs\A01.dwg' },
  [pscustomobject]@{ OpType='DELETE'; Name='E-REV-CLOUD'; Exists='T'; Action='LAYDEL_OK;';    Result='T';       Detail='' },
  [pscustomobject]@{ OpType='FREEZE'; Name='E-STAMP';     Exists='T'; Action='FREEZE_DXF;';   Result='T';       Detail='' },
  [pscustomobject]@{ OpType='THAW';   Name='E-NOTE';      Exists='T'; Action='THAW_DXF;';     Result='F';       Detail='' },
  [pscustomobject]@{ OpType='SAVE';   Name='<DWG_SAVE>';  Exists='T'; Action='QSAVE';         Result='SAVE_OK'; Detail='' }
)
$expectedXrefs = @([pscustomobject]@{ Name='A01'; NewPath='..\Xrefs\A01.dwg' })
$v1 = Test-UnifiedUpdateAttempt -Rows $okRows -ExpectedXrefUpdates $expectedXrefs -FreezeLayers @('E-STAMP') -ThawLayers @('E-NOTE') -DeleteLayers @('E-REV-CLOUD')
Write-Output ("OK=" + $v1.Success)

$badDelRows = @(
  [pscustomobject]@{ OpType='DELETE'; Name='E-REV-CLOUD'; Exists='T'; Action='LAYDEL_FAILED;'; Result='F';       Detail='' },
  [pscustomobject]@{ OpType='SAVE';   Name='<DWG_SAVE>';  Exists='T'; Action='QSAVE';          Result='SAVE_OK'; Detail='' }
)
$v2 = Test-UnifiedUpdateAttempt -Rows $badDelRows -DeleteLayers @('E-REV-CLOUD')
Write-Output ("BADDEL=" + $v2.Success)
"""
        output = self._run_ps_functions(
            UNIFIED_SCRIPT, ["Join-ShortList", "Test-UnifiedUpdateAttempt"], body
        )
        self.assertEqual(["OK=True", "BADDEL=False"], output)

    def test_unified_script_scoping_and_safety_invariants(self):
        text = UNIFIED_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("Confirm Layer Deletion", text)
        self.assertIn("Referenced XREF DWGs will NOT have layers deleted.", text)
        self.assertIn("$planFreeze = if ($plan.IsSelected) { $layersToFreeze } else { @() }", text)
        self.assertIn("$planThaw = if ($plan.IsSelected) { $layersToThaw } else { @() }", text)
        self.assertIn("$planDelete = if ($plan.IsSelected) { $layersToDelete } else { @() }", text)
        self.assertNotIn("vlax-get-acad-object", text)
        self.assertNotIn("param([int]$Pid)", text)
        self.assertNotRegex(text, r"Split-Path\s+-LiteralPath[^\r\n]*-Parent")

    def test_end_to_end_core_console_delete_freeze_thaw_and_xref_isolation(self):
        acad = _find_installed_accoreconsole()
        if not acad:
            self.skipTest("AutoCAD Core Console is not installed on this machine")

        with tempfile.TemporaryDirectory(prefix="acies-unified-e2e-") as tmp:
            root = Path(tmp)
            elec_dir = root / "Electrical"
            xrefs_dir = root / "Xrefs"
            elec_dir.mkdir()
            xrefs_dir.mkdir()
            host_dwg = elec_dir / "E01.00 Power.dwg"
            xref_old = xrefs_dir / "x-TB-old.dwg"
            xref_new = xrefs_dir / "x-TB-new.dwg"

            # 1) Create x-TB-old.dwg and x-TB-new.dwg, both containing E-REV-CLOUD
            #    so we can verify referenced XREF DWGs do NOT lose their layers.
            make_xref_lsp = root / "make_xref.lsp"
            make_xref_lsp.write_text(
                f'(defun c:MAKEXREF ()\n'
                f'  (command "_.-LAYER" "_New" "E-REV-CLOUD,A-BORDER" "")\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-REV-CLOUD") (10 0.0 0.0 0.0) (11 5.0 0.0 0.0)))\n'
                f'  (entmake \'((0 . "LINE") (8 . "A-BORDER") (10 0.0 0.0 0.0) (11 10.0 0.0 0.0)))\n'
                f'  (command "_.SAVEAS" "" "{str(xref_old).replace(chr(92), "/")}")\n'
                f'  (command "_.SAVEAS" "" "{str(xref_new).replace(chr(92), "/")}")\n'
                f'  (princ)\n)\n',
                encoding="mbcs",
            )
            make_host_lsp = root / "make_host.lsp"
            make_host_lsp.write_text(
                f'(defun c:MAKEHOST ()\n'
                f'  (command "_.-LAYER" "_New" "E-POWER,E-REV-CLOUD,E-DELTA,E-FREEZE-ME,E-THAW-ME" "")\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-POWER") (10 0.0 0.0 0.0) (11 10.0 0.0 0.0)))\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-REV-CLOUD") (10 0.0 1.0 0.0) (11 10.0 1.0 0.0)))\n'
                f'  (entmake \'((0 . "CIRCLE") (67 . 1) (8 . "E-REV-CLOUD") (10 2.0 2.0 0.0) (40 . 1.0)))\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-DELTA") (10 0.0 2.0 0.0) (11 10.0 2.0 0.0)))\n'
                f'  (entmake \'((0 . "BLOCK") (2 . "REV_BLK") (70 . 0) (10 0.0 0.0 0.0)))\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-DELTA") (10 0.0 0.0 0.0) (11 1.0 1.0 0.0)))\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-POWER") (10 0.0 0.0 0.0) (11 0.0 1.0 0.0)))\n'
                f'  (entmake \'((0 . "ENDBLK")))\n'
                f'  (entmake \'((0 . "INSERT") (2 . "REV_BLK") (8 . "E-POWER") (10 3.0 3.0 0.0)))\n'
                f'  (command "_.-XREF" "_Attach" "{str(xref_old).replace(chr(92), "/")}" "0,0,0" "1" "1" "0")\n'
                f'  (while (= 1 (logand 1 (getvar "CMDACTIVE"))) (command ""))\n'
                f'  (command "_.-LAYER" "_Freeze" "E-THAW-ME" "_Set" "E-DELTA" "_Lock" "E-DELTA" "")\n'
                f'  (command "_.SAVEAS" "" "{str(host_dwg).replace(chr(92), "/")}")\n'
                f'  (princ)\n)\n',
                encoding="mbcs",
            )

            # Extract the real $updateLisp from ManageXrefsAndLayersDWGs.ps1 and run it via Core Console
            ps_text = UNIFIED_SCRIPT.read_text(encoding="utf-8")
            start_marker = "$updateLisp = @'\n"
            if start_marker not in ps_text:
                start_marker = "$updateLisp = @'\r\n"
            s = ps_text.index(start_marker) + len(start_marker)
            e = ps_text.index("\n'@", s)
            update_lisp = ps_text[s:e].replace("\r\n", "\n")
            update_lsp = root / "update_unified.lsp"
            update_lsp.write_text(update_lisp, encoding="mbcs")

            plan_tsv = root / "plan.tsv"
            plan_tsv.write_text(
                f"XREF\tx-TB-old\t..\\Xrefs\\x-TB-new.dwg\n"
                f"DELETE\tE-REV-CLOUD\t\n"
                f"DELETE\tE-DELTA\t\n"
                f"FREEZE\tE-FREEZE-ME\t\n"
                f"THAW\tE-THAW-ME\t\n",
                encoding="mbcs",
            )
            report_tsv = root / "report.tsv"

            verify_lsp = root / "verify.lsp"
            verify_out = root / "verify.txt"
            verify_lsp.write_text(
                f'(defun c:VERIFYDWG (/ f rec blk)\n'
                f'  (setq f (open "{str(verify_out).replace(chr(92), "/")}" "w"))\n'
                f'  (setq blk (tblsearch "BLOCK" "x-TB-old"))\n'
                f'  (write-line (strcat "XREF_PATH=" (if (and blk (assoc 1 blk)) (cdr (assoc 1 blk)) "")) f)\n'
                f'  (foreach lay \'("E-POWER" "E-REV-CLOUD" "E-DELTA" "E-FREEZE-ME" "E-THAW-ME")\n'
                f'    (setq rec (tblsearch "LAYER" lay))\n'
                f'    (write-line (strcat lay "=" (if rec (if (/= 0 (logand (cdr (assoc 70 rec)) 1)) "FROZEN" "THAWED") "GONE")) f)\n'
                f'  )\n'
                f'  (close f)\n'
                f'  (princ)\n)\n',
                encoding="mbcs",
            )

            runner_ps = root / "run_e2e.ps1"
            runner_ps.write_text(
                f". '{AUTOCAD_DISCOVERY}'\n"
                f"$acad = '{acad}'\n"
                f"$s1 = '{root / 's1.scr'}'\n"
                f"(@(Get-AcadTrustedLoadScriptLines -LoadLines @('(load \"{str(make_xref_lsp).replace(chr(92), '/')}\")')) + @('MAKEXREF','_.QUIT','_Y')) -join \"`r`n\" | Set-Content -LiteralPath $s1 -Encoding Default\n"
                f"& $acad /s $s1 | Out-Null\n"
                f"$s2 = '{root / 's2.scr'}'\n"
                f"(@(Get-AcadTrustedLoadScriptLines -LoadLines @('(load \"{str(make_host_lsp).replace(chr(92), '/')}\")')) + @('MAKEHOST','_.QUIT','_Y')) -join \"`r`n\" | Set-Content -LiteralPath $s2 -Encoding Default\n"
                f"& $acad /s $s2 | Out-Null\n"
                f"$s3 = '{root / 's3.scr'}'\n"
                f"(@(Get-AcadTrustedLoadScriptLines -LoadLines @('(load \"{str(update_lsp).replace(chr(92), '/')}\")')) + @('ACIESUNIFIEDUPDATE','(if (/= 0 (getvar \"DBMOD\")) (command \"_.QUIT\" \"_Y\") (command \"_.QUIT\"))')) -join \"`r`n\" | Set-Content -LiteralPath $s3 -Encoding Default\n"
                f"$env:ACIES_UNIFIED_UPDATE_PLAN = '{plan_tsv}'\n"
                f"$env:ACIES_UNIFIED_UPDATE_OUT = '{report_tsv}'\n"
                f"& $acad /i '{host_dwg}' /s $s3 | Out-Null\n"
                f"Remove-Item Env:\\ACIES_UNIFIED_UPDATE_PLAN -ErrorAction SilentlyContinue\n"
                f"Remove-Item Env:\\ACIES_UNIFIED_UPDATE_OUT -ErrorAction SilentlyContinue\n"
                f"$s4 = '{root / 's4.scr'}'\n"
                f"(@(Get-AcadTrustedLoadScriptLines -LoadLines @('(load \"{str(verify_lsp).replace(chr(92), '/')}\")')) + @('VERIFYDWG','_.QUIT','_Y')) -join \"`r`n\" | Set-Content -LiteralPath $s4 -Encoding Default\n"
                f"& $acad /i '{host_dwg}' /s $s4 | Out-Null\n",
                encoding="utf-8",
            )

            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner_ps)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, res.returncode, res.stdout + res.stderr)
            self.assertTrue(report_tsv.is_file(), "Unified update report TSV was not created")
            report_text = report_tsv.read_text(encoding="mbcs")
            self.assertIn("SAVE\t<DWG_SAVE>\tT\tQSAVE\tSAVE_OK", report_text)

            self.assertTrue(verify_out.is_file(), "Verification output was not created")
            state = dict(
                line.split("=", 1)
                for line in verify_out.read_text(encoding="mbcs").splitlines()
                if "=" in line
            )
            self.assertEqual(r"..\Xrefs\x-TB-new.dwg", state["XREF_PATH"])
            self.assertEqual("THAWED", state["E-POWER"])
            self.assertEqual("GONE", state["E-REV-CLOUD"])
            self.assertEqual("GONE", state["E-DELTA"])
            self.assertEqual("FROZEN", state["E-FREEZE-ME"])
            self.assertEqual("THAWED", state["E-THAW-ME"])

            # Verify referenced XREF DWG (x-TB-new.dwg) still has E-REV-CLOUD untouched
            verify_xref = root / "verify_xref.txt"
            verify_lsp.write_text(
                f'(defun c:VERIFYDWG (/ f)\n'
                f'  (setq f (open "{str(verify_xref).replace(chr(92), "/")}" "w"))\n'
                f'  (write-line (if (tblsearch "LAYER" "E-REV-CLOUD") "EXISTS" "GONE") f)\n'
                f'  (close f)\n'
                f'  (princ)\n)\n',
                encoding="mbcs",
            )
            res2 = subprocess.run(
                [acad, "/i", str(xref_new), "/s", str(root / "s4.scr")],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, res2.returncode, res2.stdout + res2.stderr)
            self.assertEqual("EXISTS", verify_xref.read_text(encoding="mbcs").strip())

    def test_end_to_end_fast_dotnet_scan_and_update_in_single_session(self):
        acad = _find_installed_accoreconsole()
        if not acad:
            self.skipTest("AutoCAD Core Console is not installed on this machine")

        tfm = "net8.0-windows" if "2025" in acad or "2026" in acad else "net48"
        worker_dll = REPO_ROOT / "scripts" / "XrefsAndLayersWorker-bin" / tfm / "XrefsAndLayersWorker.dll"
        self.assertTrue(worker_dll.is_file(), f"Missing worker DLL at {worker_dll}")

        with tempfile.TemporaryDirectory(prefix="acies-fast-e2e-") as tmp:
            root = Path(tmp)
            elec_dir = root / "Electrical"
            xrefs_dir = root / "Xrefs"
            elec_dir.mkdir()
            xrefs_dir.mkdir()
            staged_dll = root / "XrefsAndLayersWorker.dll"
            shutil.copy2(worker_dll, staged_dll)
            xref_old = xrefs_dir / "x-TB-old.dwg"
            xref_new = xrefs_dir / "x-TB-new.dwg"
            host1 = elec_dir / "E01.00 Power.dwg"
            host2 = elec_dir / "E02.00 Lighting.dwg"

            make_xref_lsp = root / "make_xref.lsp"
            make_xref_lsp.write_text(
                f'(defun c:MAKEXREF ()\n'
                f'  (command "_.-LAYER" "_New" "E-REV-CLOUD,A-BORDER" "")\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-REV-CLOUD") (10 0.0 0.0 0.0) (11 5.0 0.0 0.0)))\n'
                f'  (command "_.SAVEAS" "" "{str(xref_old).replace(chr(92), "/")}")\n'
                f'  (command "_.SAVEAS" "" "{str(xref_new).replace(chr(92), "/")}")\n'
                f'  (princ)\n)\n',
                encoding="mbcs",
            )
            make_host_lsp = root / "make_host.lsp"
            make_host_lsp.write_text(
                f'(defun c:MAKEHOST ()\n'
                f'  (command "_.-LAYER" "_New" "E-POWER,E-REV-CLOUD,E-DELTA,E-FREEZE-ME,E-THAW-ME" "")\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-POWER") (10 0.0 0.0 0.0) (11 10.0 0.0 0.0)))\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-REV-CLOUD") (10 0.0 1.0 0.0) (11 10.0 1.0 0.0)))\n'
                f'  (entmake \'((0 . "CIRCLE") (67 . 1) (8 . "E-REV-CLOUD") (10 2.0 2.0 0.0) (40 . 1.0)))\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-DELTA") (10 0.0 2.0 0.0) (11 10.0 2.0 0.0)))\n'
                f'  (entmake \'((0 . "BLOCK") (2 . "REV_BLK") (70 . 0) (10 0.0 0.0 0.0)))\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-DELTA") (10 0.0 0.0 0.0) (11 1.0 1.0 0.0)))\n'
                f'  (entmake \'((0 . "LINE") (8 . "E-POWER") (10 0.0 0.0 0.0) (11 0.0 1.0 0.0)))\n'
                f'  (entmake \'((0 . "ENDBLK")))\n'
                f'  (entmake \'((0 . "INSERT") (2 . "REV_BLK") (8 . "E-POWER") (10 3.0 3.0 0.0)))\n'
                f'  (command "_.-XREF" "_Attach" "{str(xref_old).replace(chr(92), "/")}" "0,0,0" "1" "1" "0")\n'
                f'  (while (= 1 (logand 1 (getvar "CMDACTIVE"))) (command ""))\n'
                f'  (command "_.-LAYER" "_Freeze" "E-THAW-ME" "_Set" "E-DELTA" "_Lock" "E-DELTA" "")\n'
                f'  (command "_.SAVEAS" "" "{str(host1).replace(chr(92), "/")}")\n'
                f'  (command "_.SAVEAS" "" "{str(host2).replace(chr(92), "/")}")\n'
                f'  (princ)\n)\n',
                encoding="mbcs",
            )

            scan_list = root / "scan_list.txt"
            scan_list.write_text(f"{host1}\n{host2}\n", encoding="utf-8")
            scan_out = root / "scan_out.tsv"

            manifest = root / "manifest.tsv"
            manifest.write_text(
                f"DWG\t{host1}\n"
                f"XREF\t{host1}\tx-TB-old\t..\\Xrefs\\x-TB-new.dwg\n"
                f"DELETE\t{host1}\tE-REV-CLOUD\n"
                f"DELETE\t{host1}\tE-DELTA\n"
                f"FREEZE\t{host1}\tE-FREEZE-ME\n"
                f"THAW\t{host1}\tE-THAW-ME\n"
                f"DWG\t{host2}\n"
                f"XREF\t{host2}\tx-TB-old\t..\\Xrefs\\x-TB-new.dwg\n"
                f"DELETE\t{host2}\tE-REV-CLOUD\n"
                f"DELETE\t{host2}\tE-DELTA\n"
                f"FREEZE\t{host2}\tE-FREEZE-ME\n"
                f"THAW\t{host2}\tE-THAW-ME\n",
                encoding="utf-8",
            )
            upd_out = root / "upd_out.tsv"
            rescan_out = root / "rescan_out.tsv"

            dll_esc = str(staged_dll).replace("\\", "/")
            runner_ps = root / "run_fast.ps1"
            runner_ps.write_text(
                f". '{AUTOCAD_DISCOVERY}'\n"
                f"$acad = '{acad}'\n"
                f"$s1 = '{root / 's1.scr'}'\n"
                f"(@(Get-AcadTrustedLoadScriptLines -LoadLines @('(load \"{str(make_xref_lsp).replace(chr(92), '/')}\")')) + @('MAKEXREF','_.QUIT','_Y')) -join \"`r`n\" | Set-Content -LiteralPath $s1 -Encoding Default\n"
                f"& $acad /s $s1 | Out-Null\n"
                f"$s2 = '{root / 's2.scr'}'\n"
                f"(@(Get-AcadTrustedLoadScriptLines -LoadLines @('(load \"{str(make_host_lsp).replace(chr(92), '/')}\")')) + @('MAKEHOST','_.QUIT','_Y')) -join \"`r`n\" | Set-Content -LiteralPath $s2 -Encoding Default\n"
                f"& $acad /s $s2 | Out-Null\n"
                f"$sScan = '{root / 's_scan.scr'}'\n"
                f"(@(Get-AcadTrustedLoadScriptLines -LoadLines @('(command \"_.NETLOAD\" \"{dll_esc}\")')) + @('ACIESXLSFASTSCAN','_.QUIT','_Y')) -join \"`r`n\" | Set-Content -LiteralPath $sScan -Encoding ASCII\n"
                f"$env:ACIES_XLS_SCAN_LIST = '{scan_list}'\n"
                f"$env:ACIES_XLS_SCAN_OUT = '{scan_out}'\n"
                f"$env:ACIES_XLS_SCAN_ALL_LAYERS = '1'\n"
                f"& $acad /s $sScan | Out-Null\n"
                f"$sUpd = '{root / 's_upd.scr'}'\n"
                f"(@(Get-AcadTrustedLoadScriptLines -LoadLines @('(command \"_.NETLOAD\" \"{dll_esc}\")')) + @('ACIESXLSFASTUPDATE','_.QUIT','_Y')) -join \"`r`n\" | Set-Content -LiteralPath $sUpd -Encoding ASCII\n"
                f"$env:ACIES_XLS_UPDATE_MANIFEST = '{manifest}'\n"
                f"$env:ACIES_XLS_UPDATE_OUT = '{upd_out}'\n"
                f"& $acad /s $sUpd | Out-Null\n"
                f"$env:ACIES_XLS_SCAN_OUT = '{rescan_out}'\n"
                f"& $acad /s $sScan | Out-Null\n",
                encoding="utf-8",
            )

            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner_ps)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, res.returncode, res.stdout + res.stderr)

            # Verify initial fast scan discovered both hosts, referenced x-TB-old, and layers
            self.assertTrue((root / "scan_out.tsv.ready").is_file())
            scan_text = scan_out.read_text(encoding="utf-8")
            self.assertIn("LAYER\tE-REV-CLOUD", scan_text)
            self.assertIn("LAYER\tE-DELTA", scan_text)
            self.assertIn("x-TB-old.dwg\t0\tE01.00 Power.dwg", scan_text)

            # Verify fast update succeeded on both host DWGs
            self.assertTrue((root / "upd_out.tsv.ready").is_file())
            upd_text = upd_out.read_text(encoding="utf-8")
            self.assertEqual(2, upd_text.count("SAVE\t<DWG_SAVE>\tT\tSAVEAS\tSAVE_OK"))
            self.assertEqual(2, upd_text.count("DELETE\tE-REV-CLOUD\tT\tFAST_DEL_OK;\tT"))
            self.assertEqual(2, upd_text.count("DELETE\tE-DELTA\tT\tSWITCH_CLAYER;UNLOCK;FAST_DEL_OK;\tT"))
            self.assertEqual(2, upd_text.count("FREEZE\tE-FREEZE-ME\tT\tFREEZE_FAST;\tT"))
            self.assertEqual(2, upd_text.count("THAW\tE-THAW-ME\tT\tTHAW_FAST;\tF"))

            # Verify post-update rescan shows new XREF path and deleted layers are gone
            rescan_text = rescan_out.read_text(encoding="utf-8")
            self.assertIn("..\\Xrefs\\x-TB-new.dwg", rescan_text)
            self.assertNotIn("\nLAYER\tE-REV-CLOUD\n", "\n" + rescan_text + "\n")
            self.assertNotIn("\nLAYER\tE-DELTA\n", "\n" + rescan_text + "\n")
            self.assertIn("LAYER\tE-POWER", rescan_text)

            # Verify referenced XREF (x-TB-new.dwg) still has E-REV-CLOUD untouched
            xref_only_list = root / "xref_only.txt"
            xref_only_list.write_text(f"{xref_new}\n", encoding="utf-8")
            xref_only_out = root / "xref_only_out.tsv"
            env = dict(os.environ)
            env["ACIES_XLS_SCAN_LIST"] = str(xref_only_list)
            env["ACIES_XLS_SCAN_OUT"] = str(xref_only_out)
            env["ACIES_XLS_SCAN_ALL_LAYERS"] = "1"
            res3 = subprocess.run(
                [acad, "/s", str(root / "s_scan.scr")],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, res3.returncode, res3.stdout + res3.stderr)
            self.assertIn("LAYER\tE-REV-CLOUD", xref_only_out.read_text(encoding="utf-8"))

            # Verify ListDwgXrefs.ps1 fast single-session listing (ACIESXLSFASTLIST)
            list_script = REPO_ROOT / "scripts" / "ListDwgXrefs.ps1"
            res_list = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(list_script),
                    "-AcadCore",
                    acad,
                    "-FilesListPath",
                    str(scan_list),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, res_list.returncode, res_list.stdout + res_list.stderr)
            self.assertIn("Fast-reading XREFs from 2 drawing(s)", res_list.stdout)
            json_lines = [
                line.split("XREF_JSON:", 1)[1]
                for line in res_list.stdout.splitlines()
                if line.startswith("XREF_JSON:")
            ]
            self.assertEqual(1, len(json_lines))
            import json as _json
            listed_data = _json.loads(json_lines[0])
            self.assertEqual(2, len(listed_data))
            self.assertEqual("x-TB-new.dwg", listed_data[0]["references"][0]["fileName"])
            self.assertEqual("model", listed_data[0]["references"][0]["space"])

            # Verify fast plot preflight (ACIESXLSFASTPLOTPREFLIGHT) reports 0 OLE2FRAMEs cleanly
            preflight_out = root / "preflight_out.tsv"
            preflight_scr = root / "s_preflight.scr"
            preflight_scr.write_text(
                f'(setq aciesSavedSecureLoad (getvar "SECURELOAD"))\n'
                f'(setvar "SECURELOAD" 0)\n'
                f'(command "_.NETLOAD" "{dll_esc}")\n'
                f'(setvar "SECURELOAD" aciesSavedSecureLoad)\n'
                f'ACIESXLSFASTPLOTPREFLIGHT\n_.QUIT\n_Y\n',
                encoding="ascii",
            )
            pf_env = dict(os.environ)
            pf_env["ACIES_XLS_PREFLIGHT_FILES"] = str(scan_list)
            pf_env["ACIES_XLS_PREFLIGHT_OUT"] = str(preflight_out)
            res_pf = subprocess.run(
                [acad, "/s", str(preflight_scr)],
                env=pf_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, res_pf.returncode, res_pf.stdout + res_pf.stderr)
            self.assertTrue((root / "preflight_out.tsv.ready").is_file())
            pf_text = preflight_out.read_text(encoding="utf-8")
            self.assertIn(f"PREFLIGHT\t{host1}\t0", pf_text)
            self.assertIn(f"PREFLIGHT\t{host2}\t0", pf_text)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests are Windows-only")
    def test_review_fixes_scoping_encoding_relaunch_clear_button_and_patterns(self):
        ps_text = UNIFIED_SCRIPT.read_text(encoding="utf-8")
        # Fast worker .scr files must preserve non-ASCII TEMP/LOCALAPPDATA paths.
        self.assertNotIn("-Encoding ASCII", ps_text)
        self.assertIn("Set-Content -LiteralPath $fastScanScrPath -Value ($fastScanScript -join \"`r`n\") -Encoding Default", ps_text)
        self.assertIn("Set-Content -LiteralPath $fastUpdateScrPath -Value ($fastUpdateScript -join \"`r`n\") -Encoding Default", ps_text)
        # STA relaunch uses native invocation so paths with spaces and PROGRESS stdout stay intact.
        self.assertIn("& $ps @argsList", ps_text)
        self.assertIn("exit $LASTEXITCODE", ps_text)
        self.assertNotIn("Start-Process -FilePath $ps -ArgumentList $argsList", ps_text)
        # Clear button only affects visible editable selected rows.
        self.assertIn(
            "foreach ($row in @($grid.SelectedRows | Where-Object { $_.Visible -and $null -ne $_.Tag -and $_.Tag.Editable }))",
            ps_text,
        )
        # LOCKED_IN_AUTOCAD during FastUpdate fails directly instead of falling back to LISP.
        self.assertIn('$_.Action -eq "LOCKED_IN_AUTOCAD"', ps_text)
        # Scan failures are also surfaced on the Layers tab default notice.
        self.assertIn("so this layer list may be incomplete.", ps_text)
        self.assertIn("$lblLayerNotice.ForeColor = $layerNoticeDefaultColor", ps_text)

        # Verify Python pattern normalization handles mixed delimiters matching script.js.
        self.assertEqual(
            ["*cloud*", "*rev*", "*delta*", "*stamp*"],
            main_module._normalize_layer_pattern_list("*cloud*, *rev*; *delta*\n*stamp*, *CLOUD*"),
        )
        # Verify _build_powershell_script_command launches PowerShell in STA mode.
        api = main_module.Api.__new__(main_module.Api)
        cmd = api._build_powershell_script_command(str(UNIFIED_SCRIPT), "-ScanAllLayers", "1")
        self.assertIn("-STA", cmd)

        # Runtime check of the extracted $onEditTextChanged / EditingControlShowing block in PS 5.1.
        start = ps_text.index("  $script:activeEditTextBox = $null")
        end = ps_text.index("  $grid.add_CellEndEdit({", start)
        block = ps_text[start:end]
        ps_check = (
            "$ErrorActionPreference = 'Stop'\n"
            "Add-Type -AssemblyName System.Windows.Forms\n"
            "$grid = New-Object System.Windows.Forms.DataGridView\n"
            "$col = New-Object System.Windows.Forms.DataGridViewTextBoxColumn\n"
            "$col.Name = 'NewPath'\n"
            "[void]$grid.Columns.Add($col)\n"
            "[void]$grid.Rows.Add('')\n"
            "$grid.CurrentCell = $grid.Rows[0].Cells[0]\n"
            "$applyButton = New-Object System.Windows.Forms.Button\n"
            "$applyButton.Enabled = $false\n"
            "$layersToDeleteSet = New-Object 'System.Collections.Generic.HashSet[string]'\n"
            "$accentColor = [System.Drawing.Color]::Blue\n"
            "$dangerColor = [System.Drawing.Color]::Red\n"
            "$script:refreshCalls = 0\n"
            "$refreshApplyState = { $script:refreshCalls++; $applyButton.Enabled = $false }\n"
            + block
            + "\n"
            "$tb = New-Object System.Windows.Forms.TextBox\n"
            "$ev = New-Object System.Windows.Forms.DataGridViewEditingControlShowingEventArgs($tb, (New-Object System.Windows.Forms.DataGridViewCellStyle))\n"
            "$onShow = $grid.GetType().GetMethod('OnEditingControlShowing', [System.Reflection.BindingFlags]'Instance,NonPublic')\n"
            "$onShow.Invoke($grid, [object[]]@($ev.PSObject.BaseObject))\n"
            "$onShow.Invoke($grid, [object[]]@($ev.PSObject.BaseObject))\n"
            "$tb.Text = '..\\Xrefs\\new.dwg'\n"
            "$afterType = $applyButton.Enabled\n"
            "$tb.Text = ''\n"
            "$afterClear = $applyButton.Enabled\n"
            "Write-Output \"AFTER_TYPE=$afterType\"\n"
            "Write-Output \"AFTER_CLEAR=$afterClear\"\n"
            "Write-Output \"REFRESH_CALLS=$script:refreshCalls\"\n"
        )
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-Command", ps_check],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, res.returncode, res.stdout + res.stderr)
        lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
        self.assertEqual(
            ["AFTER_TYPE=True", "AFTER_CLEAR=False", "REFRESH_CALLS=1"],
            lines,
        )

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests are Windows-only")
    def test_verifier_accepts_skip_cannot_freeze_current(self):
        body = r"""
$rows = @(
  [pscustomobject]@{ OpType='FREEZE'; Name='0';          Exists='T'; Action='SKIP_CANNOT_FREEZE_CURRENT'; Result='F';       Detail='' },
  [pscustomobject]@{ OpType='SAVE';   Name='<DWG_SAVE>'; Exists='T'; Action='SAVEAS';                     Result='SAVE_OK'; Detail='' }
)
$v = Test-UnifiedUpdateAttempt -Rows $rows -FreezeLayers @('0')
Write-Output ("OK=" + $v.Success)
"""
        output = self._run_ps_functions(
            UNIFIED_SCRIPT, ["Join-ShortList", "Test-UnifiedUpdateAttempt"], body
        )
        self.assertEqual(["OK=True"], output)

    def test_freeze_current_layer_zero_is_skipped_in_fast_and_lisp_paths(self):
        acad = _find_installed_accoreconsole()
        if not acad:
            self.skipTest("AutoCAD Core Console is not installed on this machine")

        tfm = "net8.0-windows" if "2025" in acad or "2026" in acad else "net48"
        worker_dll = REPO_ROOT / "scripts" / "XrefsAndLayersWorker-bin" / tfm / "XrefsAndLayersWorker.dll"
        with tempfile.TemporaryDirectory(prefix="acies-freeze0-") as tmp:
            root = Path(tmp)
            dwg_fast = root / "fast0.dwg"
            dwg_lisp = root / "lisp0.dwg"
            staged_dll = root / "XrefsAndLayersWorker.dll"
            shutil.copy2(worker_dll, staged_dll)
            dll_esc = str(staged_dll).replace("\\", "/")

            make_lsp = root / "make0.lsp"
            make_lsp.write_text(
                f'(defun c:MAKE0 ()\n'
                f'  (command "_.-LAYER" "_New" "E-POWER" "")\n'
                f'  (setvar "CLAYER" "E-POWER")\n'
                f'  (command "_.SAVEAS" "" "{str(dwg_fast).replace(chr(92), "/")}")\n'
                f'  (command "_.SAVEAS" "" "{str(dwg_lisp).replace(chr(92), "/")}")\n'
                f'  (princ)\n)\n',
                encoding="mbcs",
            )
            s_make = root / "make.scr"
            s_make.write_text(
                f'(setvar "SECURELOAD" 0)\n(load "{str(make_lsp).replace(chr(92), "/")}")\nMAKE0\n_.QUIT\n_Y\n',
                encoding="mbcs",
            )
            subprocess.run([acad, "/s", str(s_make)], capture_output=True, check=True)

            # Freeze E-POWER (current) BEFORE 0: E-POWER switches CLAYER to 0 and freezes,
            # then 0 must be skipped instead of freezing the active layer.
            manifest = root / "manifest.tsv"
            manifest.write_text(
                f"DWG\t{dwg_fast}\nFREEZE\t{dwg_fast}\tE-POWER\nFREEZE\t{dwg_fast}\t0\n",
                encoding="utf-8",
            )
            fast_out = root / "fast_out.tsv"
            s_fast = root / "fast.scr"
            s_fast.write_text(
                f'(setvar "SECURELOAD" 0)\n(command "_.NETLOAD" "{dll_esc}")\nACIESXLSFASTUPDATE\n_.QUIT\n_Y\n',
                encoding="mbcs",
            )
            fast_env = dict(os.environ)
            fast_env["ACIES_XLS_UPDATE_MANIFEST"] = str(manifest)
            fast_env["ACIES_XLS_UPDATE_OUT"] = str(fast_out)
            subprocess.run([acad, "/s", str(s_fast)], env=fast_env, capture_output=True, check=True)
            fast_report = fast_out.read_text(encoding="utf-8")
            self.assertIn("FREEZE\tE-POWER\tT\tSWITCH_CLAYER;FREEZE_FAST;\tT", fast_report)
            self.assertIn("FREEZE\t0\tT\tSKIP_CANNOT_FREEZE_CURRENT\tF", fast_report)
            self.assertIn("SAVE\t<DWG_SAVE>\tT\tSAVEAS\tSAVE_OK", fast_report)

            ps_text = UNIFIED_SCRIPT.read_text(encoding="utf-8")
            sm = "$updateLisp = @'\n"
            if sm not in ps_text:
                sm = "$updateLisp = @'\r\n"
            s = ps_text.index(sm) + len(sm)
            e = ps_text.index("\n'@", s)
            update_lsp = root / "update_unified.lsp"
            update_lsp.write_text(ps_text[s:e].replace("\r\n", "\n"), encoding="mbcs")
            plan_tsv = root / "plan.tsv"
            plan_tsv.write_text("FREEZE\tE-POWER\t\nFREEZE\t0\t\n", encoding="mbcs")
            lisp_out = root / "lisp_out.tsv"
            s_lisp = root / "lisp.scr"
            s_lisp.write_text(
                f'(setvar "SECURELOAD" 0)\n(load "{str(update_lsp).replace(chr(92), "/")}")\nACIESUNIFIEDUPDATE\n_.QUIT\n_Y\n',
                encoding="mbcs",
            )
            lisp_env = dict(os.environ)
            lisp_env["ACIES_UNIFIED_UPDATE_PLAN"] = str(plan_tsv)
            lisp_env["ACIES_UNIFIED_UPDATE_OUT"] = str(lisp_out)
            subprocess.run([acad, "/i", str(dwg_lisp), "/s", str(s_lisp)], env=lisp_env, capture_output=True, check=True)
            lisp_report = lisp_out.read_text(encoding="mbcs")
            self.assertIn("FREEZE\tE-POWER\tT\tSWITCH_CLAYER;FREEZE_DXF;\tT", lisp_report)
            self.assertIn("FREEZE\t0\tT\tSKIP_CANNOT_FREEZE_CURRENT\tF", lisp_report)
            self.assertIn("SAVE\t<DWG_SAVE>\tT\tQSAVE\tSAVE_OK", lisp_report)

            chk_lsp = root / "chk.lsp"
            s_chk = root / "chk.scr"
            s_chk.write_text(
                f'(setvar "SECURELOAD" 0)\n(load "{str(chk_lsp).replace(chr(92), "/")}")\nCHK\n_.QUIT\n_Y\n',
                encoding="mbcs",
            )
            for label, dwg_path in (("fast", dwg_fast), ("lisp", dwg_lisp)):
                chk_out = root / f"chk_{label}.txt"
                chk_lsp.write_text(
                    f'(defun c:CHK (/ f rec0 recp)\n'
                    f'  (setq f (open "{str(chk_out).replace(chr(92), "/")}" "w"))\n'
                    f'  (setq rec0 (tblsearch "LAYER" "0"))\n'
                    f'  (setq recp (tblsearch "LAYER" "E-POWER"))\n'
                    f'  (write-line (strcat (getvar "CLAYER") "," (itoa (logand (cdr (assoc 70 rec0)) 1)) "," (itoa (logand (cdr (assoc 70 recp)) 1))) f)\n'
                    f'  (close f)\n'
                    f'  (princ)\n)\n',
                    encoding="mbcs",
                )
                subprocess.run([acad, "/i", str(dwg_path), "/s", str(s_chk)], capture_output=True, check=True)
                self.assertEqual("0,0,1", chk_out.read_text(encoding="mbcs").strip(), label)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests are Windows-only")
    def test_extensionless_xref_paths_and_non_premature_error_progress(self):
        ps_text = UNIFIED_SCRIPT.read_text(encoding="utf-8")
        # Per-file open-in-AutoCAD skips must not emit terminal PROGRESS: ERROR: lines mid-run.
        self.assertNotIn('Write-Host "PROGRESS: ERROR: $openName - $openReason"', ps_text)
        self.assertIn('Write-Host "PROGRESS: Skipping $openName - $openReason"', ps_text)
        self.assertIn("An XREF path has to end in .dwg (or have no extension).", ps_text)
        cs_text = (REPO_ROOT / "scripts" / "XrefsAndLayersWorker" / "XrefsAndLayersWorker.cs").read_text(encoding="utf-8")
        self.assertIn('string.IsNullOrEmpty(Path.GetExtension(candidate)) && File.Exists(candidate + ".dwg")', cs_text)

        # Parse check after edits.
        parse_cmd = (
            "$tokens=$null; $errors=$null; "
            f"[System.Management.Automation.Language.Parser]::ParseFile('{UNIFIED_SCRIPT}', [ref]$tokens, [ref]$errors) | Out-Null; "
            "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_.ToString() }; exit 1 }"
        )
        parse_res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", parse_cmd],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, parse_res.returncode, parse_res.stdout + parse_res.stderr)

        # Runtime check of Test-XrefSavedPathFound, Resolve-XrefFilePath, and Get-XrefIdentityKey.
        with tempfile.TemporaryDirectory(prefix="acies-extless-") as tmp:
            root = Path(tmp)
            elec = root / "Electrical"
            xrefs = root / "v1.2"
            elec.mkdir()
            xrefs.mkdir()
            host = elec / "E01.00.dwg"
            host.write_bytes(b"")
            target = xrefs / "A01-00.dwg"
            target.write_bytes(b"")
            body = (
                f"$hostDwg = '{host}'; "
                "$foundExtless = Test-XrefSavedPathFound -SourceDwg $hostDwg -SavedPath '..\\v1.2\\A01-00' -AutoCadResolved $false; "
                "$missingTxt = Test-XrefSavedPathFound -SourceDwg $hostDwg -SavedPath '..\\v1.2\\A01-00.txt' -AutoCadResolved $false; "
                "$resolvedExtless = Resolve-XrefFilePath -SourceDwg $hostDwg -SavedPath '..\\v1.2\\A01-00'; "
                "$k1 = Get-XrefIdentityKey ([pscustomobject]@{ Name='A01-00'; SavedPath='..\\v1.2\\A01-00' }); "
                "$k2 = Get-XrefIdentityKey ([pscustomobject]@{ Name='A01-00'; SavedPath='..\\v1.2\\A01-00.dwg' }); "
                "Write-Output \"FOUND=$foundExtless\"; "
                "Write-Output \"TXT=$missingTxt\"; "
                "Write-Output \"RESOLVED=$resolvedExtless\"; "
                "Write-Output \"KEY_MATCH=$($k1 -eq $k2)\""
            )
            output = self._run_ps_functions(
                UNIFIED_SCRIPT,
                ["Get-ParentDirectory", "Test-XrefSavedPathFound", "Resolve-XrefFilePath", "Get-XrefIdentityKey"],
                body,
            )
            self.assertEqual(
                [
                    "FOUND=True",
                    "TXT=False",
                    f"RESOLVED={target}",
                    "KEY_MATCH=True",
                ],
                output,
            )


if __name__ == "__main__":
    unittest.main()
