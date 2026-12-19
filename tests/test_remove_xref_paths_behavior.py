import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import json
import zipfile
from pathlib import Path

# The CAD scripts skip their file pickers when this is set, so no dialog can open during tests.
os.environ["ACIES_NONINTERACTIVE"] = "1"


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "removeXREFPaths.ps1"


@unittest.skipUnless(sys.platform == "win32", "removeXREFPaths.ps1 behavior tests are Windows-only")
class RemoveXrefPathsBehaviorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.powershell = shutil.which("powershell.exe") or shutil.which("powershell")
        if cls.powershell is None:
            raise unittest.SkipTest("powershell.exe is required to validate removeXREFPaths.ps1")

    def _write_file(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def _run_script(self, selected_paths, discipline_short="E"):
        files_list_path = selected_paths[0].parent / "__selected_files.txt"
        files_list_path.write_text(
            "\n".join(str(path) for path in selected_paths),
            encoding="utf-8",
        )

        result = subprocess.run(
            [
                self.powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(SCRIPT_PATH),
                "-AcadCore",
                self.powershell,
                "-DisciplineShort",
                discipline_short,
                "-FilesListPath",
                str(files_list_path),
                "-SkipAcad",
                "1",
                "-StripXrefs",
                "0",
                "-SetByLayer",
                "0",
                "-Purge",
                "0",
                "-Audit",
                "0",
                "-HatchColor",
                "0",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        output = (result.stdout or "") + (result.stderr or "")
        return result, output

    def _run_script_with_manifest(self, manifest_path, discipline_short="E", env=None):
        result = subprocess.run(
            [
                self.powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(SCRIPT_PATH),
                "-AcadCore",
                self.powershell,
                "-DisciplineShort",
                discipline_short,
                "-SourceManifestPath",
                str(manifest_path),
                "-SkipAcad",
                "1",
                "-StripXrefs",
                "0",
                "-SetByLayer",
                "0",
                "-Purge",
                "0",
                "-Audit",
                "0",
                "-HatchColor",
                "0",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            env=env,
        )
        output = (result.stdout or "") + (result.stderr or "")
        return result, output

    def _same_path(self, expected, actual):
        # The script reports long paths; %TEMP% may be an 8.3 alias (C:\Users\RUNNER~1).
        self.assertEqual(Path(expected).resolve(), Path(actual).resolve())

    def _short_path(self, path):
        import ctypes

        buffer = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
        return buffer.value if 0 < length < len(buffer) else str(path)

    def _read_compare_pairs(self, output):
        marker = "PROGRESS: DWG_COMPARE_PAIR:"
        return [
            json.loads(line.split(marker, 1)[1].strip())
            for line in output.splitlines()
            if marker in line
        ]

    def test_arch_source_stages_into_xrefs_and_archives_existing_target(self):
        with tempfile.TemporaryDirectory(prefix="acies-remove-xrefs-arch-") as temp_dir:
            project_root = Path(temp_dir) / "260243 Example"
            arch_source = project_root / "Arch" / "A01-01 plan.dwg"
            canonical_target = project_root / "Xrefs" / "A01-01 (E).dwg"
            self._write_file(arch_source, "arch-source")
            self._write_file(canonical_target, "existing-target")

            result, output = self._run_script([arch_source])

            self.assertEqual(0, result.returncode, msg=output)
            self.assertTrue(arch_source.exists())
            self.assertEqual("arch-source", canonical_target.read_text(encoding="utf-8"))
            self.assertFalse(list((project_root / "Xrefs").glob("__incoming__*.dwg")))
            archived_targets = list((project_root / "Xrefs" / "Archive").glob("A01-01 (E)_*.dwg"))
            self.assertEqual(1, len(archived_targets), msg=output)
            self.assertEqual("existing-target", archived_targets[0].read_text(encoding="utf-8"))
            self.assertIn("Staged Arch source in Xrefs as __incoming__", output)
            self.assertIn("Archived existing file to A01-01 (E)_", output)
            compare_pairs = self._read_compare_pairs(output)
            self.assertEqual(1, len(compare_pairs), msg=output)
            self._same_path(canonical_target, compare_pairs[0]["newPath"])
            self._same_path(archived_targets[0], compare_pairs[0]["oldPath"])
            self.assertEqual("A01-01", compare_pairs[0]["label"])

    def test_add_only_creates_once_and_never_archives_existing_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "260247 Example"
            source = root / "Arch" / "Plan.dwg"
            target = root / "Xrefs" / "New (E).dwg"
            self._write_file(source, "first")
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps([{
                "kind": "file", "path": str(source), "targetDir": str(target.parent),
                "targetName": target.stem, "addOnly": True,
            }]), encoding="utf-8")
            result, output = self._run_script_with_manifest(manifest)
            self.assertEqual(0, result.returncode, output)
            self.assertEqual("first", target.read_text())
            source.write_text("second")
            result, output = self._run_script_with_manifest(manifest)
            self.assertIn("Cannot add", output)
            self.assertEqual("first", target.read_text())
            self.assertEqual("second", source.read_text())
            self.assertFalse(list(target.parent.glob("Archive/**/*.dwg")))

    def test_manifest_file_source_stages_into_xrefs(self):
        with tempfile.TemporaryDirectory(prefix="acies-remove-xrefs-manifest-file-") as temp_dir:
            project_root = Path(temp_dir) / "260247 Example"
            arch_source = project_root / "Arch" / "A05-05 plan.dwg"
            canonical_target = project_root / "Xrefs" / "A05-05 (E).dwg"
            self._write_file(arch_source, "manifest-arch-source")
            manifest_path = project_root / "manifest.json"
            manifest_path.write_text(
                json.dumps([{"kind": "file", "path": str(arch_source)}]),
                encoding="utf-8",
            )

            result, output = self._run_script_with_manifest(manifest_path)

            self.assertEqual(0, result.returncode, msg=output)
            self.assertEqual("manifest-arch-source", canonical_target.read_text(encoding="utf-8"))
            self.assertIn("Using 1 selected DWG source(s).", output)
            self.assertIn("Staged Arch source in Xrefs as __incoming__", output)

    def test_multiple_replacements_report_one_compare_pair_per_drawing(self):
        with tempfile.TemporaryDirectory(prefix="acies-remove-xrefs-compare-many-") as temp_dir:
            project_root = Path(temp_dir) / "260249 Example"
            sources = [
                project_root / "Arch" / "A01-01 plan.dwg",
                project_root / "Arch" / "A02-02 plan.dwg",
            ]
            targets = [
                project_root / "Xrefs" / "A01-01 (E).dwg",
                project_root / "Xrefs" / "A02-02 (E).dwg",
            ]
            for index, source in enumerate(sources, start=1):
                self._write_file(source, f"new-{index}")
            for index, target in enumerate(targets, start=1):
                self._write_file(target, f"old-{index}")

            result, output = self._run_script(sources)

            self.assertEqual(0, result.returncode, msg=output)
            compare_pairs = self._read_compare_pairs(output)
            self.assertEqual(2, len(compare_pairs), msg=output)
            self.assertEqual({"A01-01", "A02-02"}, {pair["label"] for pair in compare_pairs})
            self.assertEqual(
                {target.resolve() for target in targets},
                {Path(pair["newPath"]).resolve() for pair in compare_pairs},
            )

    def test_manifest_zip_entry_extracts_and_stages_into_project_xrefs(self):
        with tempfile.TemporaryDirectory(prefix="acies-remove-xrefs-manifest-zip-") as temp_dir:
            project_root = Path(temp_dir) / "260248 Example"
            arch_folder = project_root / "Arch" / "Latest"
            arch_folder.mkdir(parents=True, exist_ok=True)
            zip_path = arch_folder / "CAD.zip"
            with zipfile.ZipFile(zip_path, "w") as archive:
                archive.writestr("Backgrounds/A06-06 plan.dwg", "zip-arch-source")
            canonical_target = project_root / "Xrefs" / "A06-06 (E).dwg"
            manifest_path = project_root / "manifest.json"
            manifest_path.write_text(
                json.dumps([
                    {
                        "kind": "zipEntry",
                        "zipPath": str(zip_path),
                        "entryName": "Backgrounds/A06-06 plan.dwg",
                        "projectRoot": str(project_root),
                        "displayPath": f"{zip_path}::Backgrounds/A06-06 plan.dwg",
                    }
                ]),
                encoding="utf-8",
            )

            result, output = self._run_script_with_manifest(manifest_path)

            self.assertEqual(0, result.returncode, msg=output)
            self.assertEqual("zip-arch-source", canonical_target.read_text(encoding="utf-8"))
            self.assertFalse(list((project_root / "Xrefs").glob("__incoming__*.dwg")))
            self.assertIn("Preparing Arch ZIP source for Xrefs transfer: A06-06 plan.dwg", output)
            self.assertIn("Staged Arch ZIP source in Xrefs as __incoming__", output)

    def test_manifest_zip_entry_stages_when_temp_is_a_short_path(self):
        # Windows gives long profile names an 8.3 %TEMP% and .NET expands those
        # names, so ZIP staging has to compare paths in the same long form.
        with tempfile.TemporaryDirectory(prefix="acies-remove-xrefs-short-temp-") as temp_dir:
            short_temp = self._short_path(temp_dir)
            if short_temp.casefold() == str(temp_dir).casefold():
                self.skipTest("This volume does not create 8.3 names")
            project_root = Path(temp_dir) / "260250 Example"
            arch_folder = project_root / "Arch"
            arch_folder.mkdir(parents=True)
            zip_path = arch_folder / "CAD.zip"
            with zipfile.ZipFile(zip_path, "w") as archive:
                archive.writestr("A07-07 plan.dwg", "short-temp-source")
            manifest_path = project_root / "manifest.json"
            manifest_path.write_text(
                json.dumps([{
                    "kind": "zipEntry",
                    "zipPath": str(zip_path),
                    "entryName": "A07-07 plan.dwg",
                    "projectRoot": str(project_root),
                }]),
                encoding="utf-8",
            )

            result, output = self._run_script_with_manifest(
                manifest_path, env={**os.environ, "TEMP": short_temp, "TMP": short_temp}
            )

            self.assertEqual(0, result.returncode, msg=output)
            self.assertNotIn("escapes staging folder", output)
            canonical_target = project_root / "Xrefs" / "A07-07 (E).dwg"
            self.assertEqual("short-temp-source", canonical_target.read_text(encoding="utf-8"))

    def test_xrefs_source_is_archived_before_canonical_target_is_created(self):
        with tempfile.TemporaryDirectory(prefix="acies-remove-xrefs-source-") as temp_dir:
            project_root = Path(temp_dir) / "260244 Example"
            xrefs_source = project_root / "Xrefs" / "A02-02 background.dwg"
            canonical_target = project_root / "Xrefs" / "A02-02 (E).dwg"
            self._write_file(xrefs_source, "xrefs-source")

            result, output = self._run_script([xrefs_source])

            self.assertEqual(0, result.returncode, msg=output)
            self.assertFalse(xrefs_source.exists())
            self.assertTrue(canonical_target.exists())
            self.assertEqual("xrefs-source", canonical_target.read_text(encoding="utf-8"))
            self.assertFalse(list((project_root / "Xrefs").glob("__incoming__*.dwg")))
            archived_sources = list((project_root / "Xrefs" / "Archive").glob("A02-02 background_*.dwg"))
            self.assertEqual(1, len(archived_sources), msg=output)
            self.assertEqual("xrefs-source", archived_sources[0].read_text(encoding="utf-8"))
            self.assertIn("Staged Xrefs source in Xrefs as __incoming__", output)
            self.assertIn("Archived selected Xrefs source to A02-02 background_", output)

    def test_xrefs_source_already_named_as_canonical_target_is_recreated_after_backup(self):
        with tempfile.TemporaryDirectory(prefix="acies-remove-xrefs-canonical-") as temp_dir:
            project_root = Path(temp_dir) / "260245 Example"
            canonical_target = project_root / "Xrefs" / "A03-03 (E).dwg"
            self._write_file(canonical_target, "current-canonical")

            result, output = self._run_script([canonical_target])

            self.assertEqual(0, result.returncode, msg=output)
            self.assertTrue(canonical_target.exists())
            self.assertEqual("current-canonical", canonical_target.read_text(encoding="utf-8"))
            self.assertFalse(list((project_root / "Xrefs").glob("__incoming__*.dwg")))
            archived_sources = list((project_root / "Xrefs" / "Archive").glob("A03-03 (E)_*.dwg"))
            self.assertEqual(1, len(archived_sources), msg=output)
            self.assertEqual("current-canonical", archived_sources[0].read_text(encoding="utf-8"))
            self.assertIn("Archived selected Xrefs source to A03-03 (E)_", output)

    def test_xrefs_archive_selection_is_rejected_without_creating_a_new_target(self):
        with tempfile.TemporaryDirectory(prefix="acies-remove-xrefs-archive-") as temp_dir:
            project_root = Path(temp_dir) / "260246 Example"
            archived_source = project_root / "Xrefs" / "Archive" / "A04-04 old.dwg"
            canonical_target = project_root / "Xrefs" / "A04-04 (E).dwg"
            self._write_file(archived_source, "archived-copy")

            result, output = self._run_script([archived_source])

            self.assertEqual(1, result.returncode, msg=output)
            self.assertTrue(archived_source.exists())
            self.assertEqual("archived-copy", archived_source.read_text(encoding="utf-8"))
            self.assertFalse(canonical_target.exists())
            self.assertIn(
                "Selected DWG is already inside the Xrefs\\Archive folder.",
                output,
            )
            self.assertIn("ERROR: 1 of 1 file(s) failed to process.", output)

    def test_collision_archiver_ignores_non_dwg_siblings_like_dwl_and_pdf(self):
        with tempfile.TemporaryDirectory(prefix="acies-remove-xrefs-siblings-") as temp_dir:
            project_root = Path(temp_dir) / "260247 Example"
            arch_source = project_root / "Arch" / "2026-04-01" / "A01-01 Floor Plan.dwg"
            existing_target = project_root / "Xrefs" / "A01-01 (E).dwg"
            sibling_pdf = project_root / "Xrefs" / "A01-01 (E).pdf"
            sibling_dwl = project_root / "Xrefs" / "A01-01 (E).dwl"
            self._write_file(arch_source, "new-arch")
            self._write_file(existing_target, "old-xref")
            self._write_file(sibling_pdf, "pdf-keep")
            self._write_file(sibling_dwl, "dwl-keep")

            result, output = self._run_script([arch_source])

            self.assertEqual(0, result.returncode, msg=output)
            self.assertEqual("new-arch", existing_target.read_text(encoding="utf-8"))
            self.assertTrue(sibling_pdf.exists(), "Sibling .pdf must not be archived")
            self.assertTrue(sibling_dwl.exists(), "Sibling .dwl lock file must not be archived")
            archived = list((project_root / "Xrefs" / "Archive").glob("A01-01 (E)_*"))
            self.assertEqual(1, len(archived), msg=output)
            self.assertEqual(".dwg", archived[0].suffix.lower())

    def test_cleanup_lisp_recolors_hatches_via_chprop_not_entmod(self):
        text = SCRIPT_PATH.read_text(encoding="utf-8")

        # Hatch recolor must go through CHPROP; hand-editing HATCH entity data
        # with entmod produced malformed entities that triggered AutoCAD
        # recovery prompts when the saved drawings were reopened.
        self.assertIn('(command "_.CHPROP" target "" "_Color" "9" "")', text)
        self.assertNotIn("(entmod entData)", text)
        self.assertNotIn("(cons 62 9)", text)
        # Space switching uses setvar instead of layout-switch commands.
        self.assertIn('(setvar "CTAB" "Model")', text)
        self.assertNotIn('(command "_.MODEL")', text)

    def test_cleanup_lisp_answers_only_the_setbylayer_prompts_asked(self):
        text = SCRIPT_PATH.read_text(encoding="utf-8")

        # An empty modelspace selects nothing, so SETBYLAYER ends before its
        # Yes/No prompts. Fixed "Y" "Y" answers then ran as "Unknown command"
        # and flagged a correctly cleaned drawing as failed.
        self.assertIn('(command "_.-SETBYLAYER" "All" "")', text)
        self.assertIn('(while (and (= 1 (logand 1 (getvar "CMDACTIVE"))) (< i 4))', text)
        self.assertNotIn('"_.-SETBYLAYER" "All" "" "Y" "Y"', text)

    def test_script_verifies_processed_drawings_reopen_cleanly(self):
        text = SCRIPT_PATH.read_text(encoding="utf-8")

        self.assertIn("function Invoke-AcadCoreScript {", text)
        self.assertIn("function Get-AuditErrorCount {", text)
        self.assertIn("function Get-AcadOutputFailureSignal {", text)
        self.assertIn("verify_AUDIT.scr", text)
        self.assertIn("Verified clean on reopen:", text)
        self.assertIn("AUDIT error(s) on reopen.", text)

    def test_script_offers_zip_entries_in_manual_selection(self):
        text = SCRIPT_PATH.read_text(encoding="utf-8")

        self.assertIn('function Show-DwgFileDialog {', text)
        self.assertIn('[string]$SourceManifestPath = ""', text)
        self.assertIn('function Read-SourceManifest {', text)
        self.assertIn('function Resolve-SourceItemToWorkingSource {', text)
        self.assertIn('Write-Host "PROGRESS: Opening DWG file picker..."', text)
        self.assertIn('DWG files and ZIP archives (*.dwg;*.zip)|*.dwg;*.zip', text)
        self.assertIn('Show-ZipDwgDialog -ZipPath $_', text)
        self.assertIn('$list.CheckedItems', text)
        self.assertIn("Kind = 'zipEntry'", text)
        self.assertNotIn("ZIP source selected. Extracting archive", text)
        self.assertNotIn('"{0}_Prepared" -f $zipBaseName', text)

    def test_zip_picker_is_visible_and_returns_only_checked_drawings(self):
        # Exercise the real modal dialog in the same hidden STA process used by
        # the app. A timer answers it; opacity keeps this test off the desktop.
        with tempfile.TemporaryDirectory(prefix="acies-xref-picker-") as temporary:
            root = Path(temporary)
            archive = root / 'Arch' / 'CAD.zip'
            archive.parent.mkdir()
            with zipfile.ZipFile(archive, 'w') as bundle:
                bundle.writestr('CAD/', '')
                bundle.writestr('CAD/A02-01.dwg', 'first')
                bundle.writestr('CAD/A03-01.dwg', 'second')
                bundle.writestr('CAD/logo.png', 'image')
            harness = root / 'picker.ps1'
            harness.write_text(r'''
param([string]$ScriptPath, [string]$ZipPath, [string]$Mode)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($ScriptPath, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw $errors[0] }
foreach ($definition in $ast.FindAll({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst]
  }, $false)) {
  # Hide the test window without replacing any dialog behavior.
  $body = $definition.Extent.Text.Replace("`$form.StartPosition = 'CenterScreen'",
    "`$form.StartPosition = 'CenterScreen'; `$form.Opacity = 0")
  . ([scriptblock]::Create($body))
}
$script:pickerError = ''
$script:seen = $false
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 100
$timer.add_Tick({
  $picker = @([System.Windows.Forms.Application]::OpenForms |
    Where-Object { $_.Text -like 'Select DWGs from *' }) | Select-Object -First 1
  if (-not $picker) { return }
  $timer.Stop()
  try {
    if (-not $picker.TopMost -or -not $picker.ShowInTaskbar -or -not $picker.Visible) {
      throw 'ZIP picker is not visible above the hidden app process'
    }
    $drawings = @($picker.Controls | Where-Object { $_ -is [System.Windows.Forms.CheckedListBox] })[0]
    if ($drawings.Items.Count -ne 2) { throw 'DWG entries were not filtered correctly' }
    $script:seen = $true
    if ($Mode -eq 'cancel') {
      $picker.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
    } else {
      $drawings.SetItemChecked(1, $true)
      $picker.DialogResult = [System.Windows.Forms.DialogResult]::OK
    }
  } catch {
    $script:pickerError = $_.ToString()
    $picker.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
  } finally { $picker.Close() }
})
$timer.Start()
try { $items = @(Show-ZipDwgDialog -ZipPath $ZipPath) }
finally { $timer.Stop(); $timer.Dispose() }
if ($script:pickerError) { throw $script:pickerError }
if (-not $script:seen) { throw 'ZIP picker was never shown' }
Write-Output ('RESULT:' + (ConvertTo-Json -InputObject $items -Compress))
''', encoding='utf-8')
            for mode in ('select', 'cancel'):
                with self.subTest(mode=mode):
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    startupinfo.wShowWindow = subprocess.SW_HIDE
                    result = subprocess.run(
                        [self.powershell, '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass',
                         '-File', str(harness), '-ScriptPath', str(SCRIPT_PATH),
                         '-ZipPath', str(archive), '-Mode', mode],
                        capture_output=True, text=True, timeout=20,
                        startupinfo=startupinfo,
                        env={**os.environ, 'ACIES_NONINTERACTIVE': '0'},
                    )
                    output = result.stdout + result.stderr
                    self.assertEqual(0, result.returncode, output)
                    self.assertIn('Waiting for DWG selection from ZIP (2 drawing(s))', output)
                    items = json.loads(next(line[len('RESULT:'):] for line in output.splitlines()
                                            if line.startswith('RESULT:')))
                    if mode == 'cancel':
                        self.assertEqual([], items)
                        self.assertIn('ZIP drawing selection cancelled.', output)
                    else:
                        self.assertEqual(1, len(items))
                        self.assertEqual('CAD/A03-01.dwg', items[0]['EntryName'])
                        self.assertEqual('zipEntry', items[0]['Kind'])
                        self._same_path(root, items[0]['ProjectRoot'])
            self.assertFalse((root / 'Xrefs').exists())

    def test_selection_mode_only_records_the_answer(self):
        # ACIES_NONINTERACTIVE skips the picker, which the script treats as a cancel.
        with tempfile.TemporaryDirectory(prefix="acies-xref-select-only-") as temporary:
            root = Path(temporary)
            (root / "Arch").mkdir()
            (root / "Arch" / "A01-01.dwg").write_text("arch", encoding="utf-8")
            output_path = root / "selection.json"
            result = subprocess.run(
                [self.powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(SCRIPT_PATH), "-AcadCore", self.powershell,
                 "-SelectionOutputPath", str(output_path),
                 "-DefaultDirectory", str(root / "Arch")],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            )
            output = result.stdout + result.stderr

            self.assertEqual(0, result.returncode, output)
            self.assertIn("Opening DWG file picker...", output)
            self.assertIn("Cancelled. No DWG files selected.", output)
            self.assertEqual([], json.loads(output_path.read_text(encoding="utf-8")))
            self.assertNotIn("Processing", output)
            self.assertFalse((root / "Xrefs").exists())

    def test_written_selection_reads_back_as_the_same_sources(self):
        with tempfile.TemporaryDirectory(prefix="acies-xref-manifest-roundtrip-") as temporary:
            root = Path(temporary)
            dwg = root / "Arch" / "A01-01.dwg"
            dwg.parent.mkdir()
            dwg.write_text("arch", encoding="utf-8")
            archive = root / "Arch" / "CAD.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("CAD/A02-01.dwg", "zip")
            harness = root / "roundtrip.ps1"
            harness.write_text(r'''
param([string]$ScriptPath, [string]$DwgPath, [string]$ZipPath, [string]$Root)
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($ScriptPath, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw $errors[0] }
foreach ($definition in $ast.FindAll({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst]
  }, $false)) {
  . ([scriptblock]::Create($definition.Extent.Text))
}
$zipItem = [pscustomobject]@{ Kind = 'zipEntry'; Path = ''; ZipPath = $ZipPath
  EntryName = 'CAD/A02-01.dwg'; ProjectRoot = $Root; DisplayPath = "${ZipPath}::CAD/A02-01.dwg" }
$single = Join-Path $Root 'single.json'
$both = Join-Path $Root 'both.json'
Write-SourceManifest -SourceItems @(New-FileSourceItem -Path $DwgPath) -ManifestPath $single
Write-SourceManifest -SourceItems @((New-FileSourceItem -Path $DwgPath), $zipItem) -ManifestPath $both
Write-Output ('SINGLE:' + (Get-Content -LiteralPath $single -Raw))
$read = @(Read-SourceManifest -ManifestPath $both)
Write-Output ('READ:' + (ConvertTo-Json -InputObject $read -Compress))
''', encoding="utf-8")
            result = subprocess.run(
                [self.powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness),
                 "-ScriptPath", str(SCRIPT_PATH), "-DwgPath", str(dwg), "-ZipPath", str(archive),
                 "-Root", str(root)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            )
            output = result.stdout + result.stderr
            self.assertEqual(0, result.returncode, output)

            # One drawing is still written as a list.
            single_text = output.split("SINGLE:", 1)[1].split("READ:", 1)[0]
            single = json.loads(single_text)
            self.assertEqual(1, len(single))
            self.assertEqual("file", single[0]["kind"])
            self._same_path(dwg, single[0]["path"])

            read = json.loads(next(line[len("READ:"):] for line in output.splitlines()
                                   if line.startswith("READ:")))
            self.assertEqual(["file", "zipEntry"], [item["Kind"] for item in read])
            self._same_path(dwg, read[0]["Path"])
            self._same_path(archive, read[1]["ZipPath"])
            self.assertEqual("CAD/A02-01.dwg", read[1]["EntryName"])
            self._same_path(root, read[1]["ProjectRoot"])

    def test_zip_traversal_does_not_replace_existing_background(self):
        with tempfile.TemporaryDirectory(prefix="acies-xref-unsafe-zip-") as temporary:
            root = Path(temporary)
            archive = root / 'bad.zip'
            with zipfile.ZipFile(archive, 'w') as bundle:
                bundle.writestr('A01-01.dwg', 'selected')
                bundle.writestr('../escape.dwg', 'unsafe')
            target = root / 'Xrefs/A01-01 (E).dwg'
            target.parent.mkdir()
            target.write_text('existing')
            manifest = root / 'manifest.json'
            manifest.write_text(json.dumps([{'kind': 'zipEntry', 'zipPath': str(archive),
                'entryName': 'A01-01.dwg', 'projectRoot': str(root)}]))
            result, output = self._run_script_with_manifest(manifest)
            self.assertIn('Unsafe ZIP entry', output)
            self.assertEqual('existing', target.read_text())
            self.assertFalse((root / 'escape.dwg').exists())

    def test_script_sanitizes_degenerate_ole_and_detects_recovery_on_reopen(self):
        text = SCRIPT_PATH.read_text(encoding="utf-8")

        self.assertIn("PURGEDEGENERATEOLE", text)
        self.assertIn("function Get-AcadRecoverySignal {", text)
        self.assertIn("required drawing recovery on reopen", text)

    def test_recovery_signal_and_audit_count_catch_salvaged_reopen(self):
        with tempfile.TemporaryDirectory(prefix="acies-xref-recovery-check-") as temporary:
            root = Path(temporary)
            harness = root / "check_recovery.ps1"
            harness.write_text(r'''
param([string]$ScriptPath)
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($ScriptPath, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw $errors[0] }
foreach ($definition in $ast.FindAll({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst]
  }, $false)) {
  . ([scriptblock]::Create($definition.Extent.Text))
}

$salvaged = @(
  'Validating objects in the handle table.',
  'Valid objects 23981  Invalid objects 0',
  '    Salvaged database from drawing.',
  'Reading handle E36A4 object type AcDbOle2Frame',
  '          Error 151 (eOutOfRange)                       Object discarded',
  'Total errors found 3 fixed 3',
  'Erased 4 objects',
  'Command: _.AUDIT',
  'Fix any errors detected? [Yes/No] <N>: N',
  'Total errors found 0 fixed 0',
  'Erased 0 objects'
)
$clean = @(
  'Command: _.AUDIT',
  'Fix any errors detected? [Yes/No] <N>: N',
  'Total errors found 0 fixed 0',
  'Erased 0 objects'
)
$result = [ordered]@{
  salvagedSignal = Get-AcadRecoverySignal -OutputLines $salvaged
  salvagedErrors = Get-AuditErrorCount -OutputLines $salvaged
  cleanSignal    = Get-AcadRecoverySignal -OutputLines $clean
  cleanErrors    = Get-AuditErrorCount -OutputLines $clean
}
Write-Output ('RESULT:' + (ConvertTo-Json -InputObject $result -Compress))
''', encoding="utf-8")
            result = subprocess.run(
                [self.powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(harness), "-ScriptPath", str(SCRIPT_PATH)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
            output = result.stdout + result.stderr
            self.assertEqual(0, result.returncode, output)
            data = json.loads(next(
                line[len("RESULT:"):] for line in output.splitlines() if line.startswith("RESULT:")
            ))
            self.assertEqual("Salvaged database from drawing.", data["salvagedSignal"])
            self.assertEqual(3, data["salvagedErrors"])
            self.assertIsNone(data["cleanSignal"])
            self.assertEqual(0, data["cleanErrors"])

    def test_duplicate_resolved_target_names_are_rejected_and_archives_never_overwrite(self):
        with tempfile.TemporaryDirectory(prefix="acies-xref-dup-") as temporary:
            root = Path(temporary) / "260300 DupTarget"
            arch_1 = root / "Arch" / "Pkg1" / "A01-01 Rev1.dwg"
            arch_2 = root / "Arch" / "Pkg2" / "A01-01 Rev2.dwg"
            target = root / "Xrefs" / "A01-01 (E).dwg"
            self._write_file(arch_1, "rev1")
            self._write_file(arch_2, "rev2")
            self._write_file(target, "original")

            manifest = root / "manifest.json"
            manifest.write_text(
                json.dumps([
                    {"kind": "file", "path": str(arch_1), "projectRoot": str(root)},
                    {"kind": "file", "path": str(arch_2), "projectRoot": str(root)},
                ]),
                encoding="utf-8",
            )
            result, output = self._run_script_with_manifest(manifest)
            self.assertEqual(1, result.returncode, output)
            self.assertIn("Duplicate output filename", output)
            self.assertEqual("rev1", target.read_text(encoding="utf-8"))
            archived = list((root / "Xrefs" / "Archive").glob("A01-01 (E)_*.dwg"))
            self.assertEqual(1, len(archived), output)
            self.assertEqual("original", archived[0].read_text(encoding="utf-8"))

            # Archiving twice in the same second must create _2 instead of overwriting.
            harness = Path(temporary) / "archive_collision.ps1"
            f1 = Path(temporary) / "Sample.dwg"
            f1.write_text("first", encoding="utf-8")
            archive_root = Path(temporary) / "Dest"
            archive_root.mkdir()
            harness.write_text(r'''
param([string]$ScriptPath, [string]$FilePath, [string]$ArchiveRoot)
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($ScriptPath, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw $errors[0] }
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $false)) {
  . ([scriptblock]::Create($definition.Extent.Text))
}
[void](Move-FileToArchive -FilePath $FilePath -ArchiveRoot $ArchiveRoot)
Set-Content -LiteralPath $FilePath -Value 'second' -NoNewline
[void](Move-FileToArchive -FilePath $FilePath -ArchiveRoot $ArchiveRoot)
''', encoding="utf-8")
            res2 = subprocess.run(
                [self.powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(harness), "-ScriptPath", str(SCRIPT_PATH),
                 "-FilePath", str(f1), "-ArchiveRoot", str(archive_root)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
            self.assertEqual(0, res2.returncode, res2.stdout + res2.stderr)
            copies = sorted((archive_root / "Archive").glob("Sample_*.dwg"))
            self.assertEqual(2, len(copies))
            self.assertEqual({"first", "second"}, {p.read_text(encoding="utf-8") for p in copies})

    def test_script_uses_run_scoped_temp_files_and_promotes_after_verify(self):
        text = SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn('Join-Path $sourceTempRoot "cleanup_tmp.lsp"', text)
        self.assertIn('Join-Path $sourceTempRoot "run_STRIP.scr"', text)
        self.assertIn('Join-Path $sourceTempRoot "verify_AUDIT.scr"', text)
        self.assertNotIn('Join-Path $env:TEMP "cleanup_tmp.lsp"', text)
        self.assertNotIn('Join-Path $env:TEMP "run_STRIP.scr"', text)
        self.assertNotIn('Join-Path $env:TEMP "verify_AUDIT.scr"', text)
        self.assertIn('Could not read AUDIT results while verifying', text)
        self.assertIn('ConvertFrom-AcadStreamBytes', text)
        self.assertLess(text.index("# Phase 4:"), text.index("# Phase 5:"))


if __name__ == "__main__":
    unittest.main()
