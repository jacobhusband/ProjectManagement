"""Opt-in real DWG tests: set ACIES_TEST_CORE to an installed accoreconsole.exe."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from cad_core_fixture import run_core
import zipfile

# The CAD scripts skip their file pickers when this is set, so no dialog can open during tests.
os.environ["ACIES_NONINTERACTIVE"] = "1"

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get('ACIES_TEST_CORE'), 'Core Console integration is opt-in')
class PrepareXrefsCoreTests(unittest.TestCase):
    def core(self, folder, text, drawing=None):
        script = folder / 'test.scr'
        script.write_text(text + '\n_.QUIT\n_Y\n', encoding='utf-8')
        args = [os.environ['ACIES_TEST_CORE']]
        if drawing:
            args += ['/i', str(drawing)]
        result = run_core(args + ['/s', str(script)], cwd=folder, capture_output=True,
                                timeout=90, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(0, result.returncode, result.stdout[-4000:])
        return result.stdout.decode('utf-16-le', errors='replace')

    def fixture(self, folder, name, commands):
        drawing = folder / name
        output = self.core(folder, '(setvar "FILEDIA" 0)\n(setvar "OSMODE" 0)\n' + commands +
                  f'\n(command "_.QSAVE" "{drawing.as_posix()}")')
        self.assertTrue(drawing.is_file(), output)
        return drawing

    def run_tool(self, source, manifest=False, set_by_layer=False):
        args = ['powershell.exe', '-NoProfile', '-File', str(ROOT / 'scripts/removeXREFPaths.ps1'),
                '-AcadCore', os.environ['ACIES_TEST_CORE'], '-DisciplineShort', 'E',
                '-StripXrefs', '0', '-SetByLayer', '1' if set_by_layer else '0',
                '-HatchColor', '0', '-Audit', '1', '-Purge', '1']
        if manifest:
            args += ['-SourceManifestPath', str(source)]
        else:
            listing = source.parent / 'files.txt'
            listing.write_text(str(source), encoding='utf-8')
            args += ['-FilesListPath', str(listing)]
        result = subprocess.run(args, capture_output=True, text=True, timeout=180)
        return result.stdout + result.stderr

    def test_zip_nested_refs_explode_but_local_blocks_and_originals_survive(self):
        with tempfile.TemporaryDirectory(prefix='acies-xref-core-') as temporary:
            project = Path(temporary)
            arch = project / 'Arch'
            arch.mkdir()
            leaf = self.fixture(arch, 'leaf.dwg', '(command "_.LINE" "0,0" "1,0" "")')
            child = self.fixture(arch, 'child.dwg',
                '(command "_.-XREF" "_Attach" "leaf.dwg" "10,0" 1 1 0)')
            source = self.fixture(arch, 'A01-01.dwg',
                '(command "_.-XREF" "_Attach" "child.dwg" "100,0" 1 1 0)\n'
                '(command "_.CIRCLE" "0,0" 2)\n'
                '(command "_.-BLOCK" "LOCAL" "0,0" "_L" "")\n'
                '(command "_.-INSERT" "LOCAL" "0,0" 1 1 0)')
            archive = arch / 'received.zip'
            with zipfile.ZipFile(archive, 'w') as bundle:
                for drawing in (leaf, child, source):
                    bundle.write(drawing, 'Package/' + drawing.name)
            # The archive alone must supply the dependency tree.
            leaf.unlink()
            child.unlink()
            before = hashlib.sha256(archive.read_bytes()).hexdigest()
            manifest = project / 'manifest.json'
            manifest.write_text(json.dumps([{'kind': 'zipEntry', 'zipPath': str(archive),
                'entryName': 'Package/A01-01.dwg', 'projectRoot': str(project)}]))
            output = self.run_tool(manifest, manifest=True)
            self.assertIn('ACIES_XREF_PREPARED: 2 bound; 2 modelspace references exploded.', output)
            self.assertIn('Verified clean on reopen', output)
            target = project / 'Xrefs/A01-01 (E).dwg'
            self.assertTrue(target.is_file(), output)
            report = project / 'probe.txt'
            self.core(project, f'''(setq f (open "{report.as_posix()}" "w"))
(setq s (ssget "_X" '((0 . "LINE") (410 . "Model"))))
(prin1 (if s (sslength s) 0) f)
(write-line "" f)
(prin1 (cdr (assoc 10 (entget (ssname s 0)))) f)
(write-line "" f)
(setq s (ssget "_X" '((0 . "INSERT") (2 . "LOCAL") (410 . "Model"))))
(prin1 (if s (sslength s) 0) f)
(close f)''', target)
            self.assertEqual(['1', '(110.0 0.0 0.0)', '1'], report.read_text().splitlines())
            self.assertEqual(before, hashlib.sha256(archive.read_bytes()).hexdigest())
            self.assertEqual([target], list((project / 'Xrefs').glob('*.dwg')))

    def test_missing_reference_is_detached_and_source_is_preserved(self):
        with tempfile.TemporaryDirectory(prefix='acies-xref-missing-') as temporary:
            project = Path(temporary)
            arch = project / 'Arch'
            arch.mkdir()
            leaf = self.fixture(arch, 'missing.dwg', '(command "_.LINE" "0,0" "1,0" "")')
            source = self.fixture(arch, 'A02-02.dwg',
                '(command "_.-XREF" "_Attach" "missing.dwg" "0,0" 1 1 0)')
            leaf.unlink()
            target = project / 'Xrefs/A02-02 (E).dwg'
            target.parent.mkdir()
            target.write_bytes(b'existing background')
            before = source.read_bytes()
            output = self.run_tool(source)
            self.assertIn('Detached missing XREF', output)
            self.assertIn('Verified clean on reopen', output)
            self.assertNotEqual(b'existing background', target.read_bytes())
            self.assertEqual(before, source.read_bytes())
            archived = list((target.parent / 'Archive').glob('*.dwg'))
            self.assertEqual(1, len(archived))
            self.assertEqual(b'existing background', archived[0].read_bytes())
            report = project / 'missing.txt'
            self.core(project, f'''(setq f (open "{report.as_posix()}" "w"))
(prin1 (tblsearch "BLOCK" "missing") f)
(close f)''', target)
            self.assertEqual('nil', report.read_text().strip())

    def test_paperspace_reference_is_bound_but_not_exploded(self):
        with tempfile.TemporaryDirectory(prefix='acies-xref-paper-') as temporary:
            project = Path(temporary)
            arch = project / 'Arch'
            arch.mkdir()
            self.fixture(arch, 'leaf.dwg', '(command "_.LINE" "0,0" "1,0" "")')
            source = self.fixture(arch, 'A03-03.dwg',
                '(command "_.-XREF" "_Attach" "leaf.dwg" "10,0" 2 2 90)\n'
                '(setvar "TILEMODE" 0)\n'
                '(setvar "CTAB" "Layout1")\n'
                '(entmakex \'((0 . "INSERT") (2 . "leaf") (10 0.0 0.0 0.0) (410 . "Layout1")))')
            output = self.run_tool(source)
            self.assertIn('ACIES_XREF_PREPARED: 1 bound; 1 modelspace references exploded.', output)
            target = project / 'Xrefs/A03-03 (E).dwg'
            report = project / 'paper.txt'
            self.core(project, f'''(setq f (open "{report.as_posix()}" "w"))
(setq s (ssget "_X" '((0 . "INSERT") (410 . "Layout1"))))
(prin1 (if s (sslength s) 0) f)
(write-line "" f)
(setq s (ssget "_X" '((0 . "LINE") (410 . "Model"))))
(prin1 (cdr (assoc 11 (entget (ssname s 0)))) f)
(close f)''', target)
            self.assertEqual(['1', '(10.0 2.0 0.0)'], report.read_text().splitlines())

    def test_reference_with_external_image_stays_attached_and_sheet_still_processes(self):
        # Title blocks carry the ACIES logo as an external image. Such a reference cannot be
        # bound safely, but it must not fail every sheet that uses it.
        png = bytes.fromhex(
            '89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489'
            '0000000d49444154789c6360f8cfc000000301010018dd8db00000000049454e44ae426082')
        with tempfile.TemporaryDirectory(prefix='acies-xref-image-') as temporary:
            project = Path(temporary)
            arch = project / 'Arch'
            arch.mkdir()
            (arch / 'logo.png').write_bytes(png)
            self.fixture(arch, 'title.dwg',
                '(command "_.LINE" "0,0" "1,0" "")\n'
                '(command "_.-IMAGE" "_Attach" "logo.png" "0,0" 1 0)')
            self.fixture(arch, 'leaf.dwg', '(command "_.LINE" "0,0" "1,0" "")')
            source = self.fixture(arch, 'A04-04.dwg',
                '(command "_.-XREF" "_Attach" "leaf.dwg" "10,0" 1 1 0)\n'
                '(command "_.-XREF" "_Attach" "title.dwg" "0,0" 1 1 0)')
            output = self.run_tool(source)
            self.assertIn("Left XREF 'title.dwg' attached", output)
            self.assertIn('ACIES_XREF_PREPARED: 1 bound; 1 modelspace references exploded.', output)
            self.assertIn('Copied attached XREF to Xrefs: title.dwg', output)
            self.assertNotIn('failed to process', output)
            target = project / 'Xrefs/A04-04 (E).dwg'
            self.assertTrue(target.is_file(), output)
            self.assertTrue((project / 'Xrefs/title.dwg').is_file())
            report = project / 'kept.txt'
            self.core(project, f'''(setq f (open "{report.as_posix()}" "w"))
(prin1 (cdr (assoc 70 (tblsearch "BLOCK" "title"))) f)
(write-line "" f)
(prin1 (if (tblsearch "BLOCK" "leaf") (logand 4 (cdr (assoc 70 (tblsearch "BLOCK" "leaf")))) -1) f)
(close f)''', target)
            flags = report.read_text().splitlines()
            # title stays an XREF (flag 4 set); leaf was bound into an ordinary block (flag 4 clear).
            self.assertEqual(4, int(flags[0]) & 4)
            self.assertIn(int(flags[1]), (0, -1))

    def test_selected_drawing_with_image_keeps_it_by_file_name(self):
        # Revit sheet exports carry title block logos as images. The sheet is still delivered,
        # with each image's saved folder dropped so it resolves beside the DWG in Xrefs.
        png = bytes.fromhex(
            '89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489'
            '0000000d49444154789c6360f8cfc000000301010018dd8db00000000049454e44ae426082')
        with tempfile.TemporaryDirectory(prefix='acies-xref-logo-') as temporary:
            project = Path(temporary)
            arch = project / 'Arch'
            arch.mkdir()
            logo = arch / 'logo.png'
            logo.write_bytes(png)
            source = self.fixture(arch, 'A07-07.dwg',
                '(command "_.LINE" "0,0" "1,0" "")\n'
                f'(command "_.-IMAGE" "_Attach" "{logo.as_posix()}" "0,0" 1 0)')
            output = self.run_tool(source)
            self.assertNotIn('failed to process', output)
            self.assertIn('Verified clean on reopen', output)
            target = project / 'Xrefs/A07-07 (E).dwg'
            self.assertTrue(target.is_file(), output)
            report = project / 'logo.txt'
            self.core(project, f'''(setq f (open "{report.as_posix()}" "w"))
(setq d (dictsearch (namedobjdict) "ACAD_IMAGE_DICT"))
(prin1 (cdr (assoc 1 (entget (cdr (assoc 350 d))))) f)
(close f)''', target)
            saved = report.read_text().strip().strip('"')
            self.assertEqual('logo.png', saved.removeprefix('.\\\\').removeprefix('.\\'))

    def test_setbylayer_skips_empty_modelspace_without_failing(self):
        # Cover and notes sheets can have nothing in modelspace. SETBYLAYER then
        # asks no questions, and the drawing must not be reported as failed.
        with tempfile.TemporaryDirectory(prefix='acies-xref-empty-') as temporary:
            project = Path(temporary)
            arch = project / 'Arch'
            arch.mkdir()
            source = self.fixture(arch, 'A05-05.dwg', '(setvar "USERI1" 1)')
            output = self.run_tool(source, set_by_layer=True)
            self.assertNotIn('Unknown command', output)
            self.assertNotIn('failed to process', output)
            self.assertIn('Verified clean on reopen', output)

    def test_setbylayer_still_resets_modelspace_colors(self):
        with tempfile.TemporaryDirectory(prefix='acies-xref-bylayer-') as temporary:
            project = Path(temporary)
            arch = project / 'Arch'
            arch.mkdir()
            # A block reference with a ByBlock line makes SETBYLAYER ask both questions.
            source = self.fixture(arch, 'A06-06.dwg',
                '(command "_.LINE" "0,0" "1,0" "")\n'
                '(command "_.CHPROP" (entlast) "" "_Color" "1" "")\n'
                '(command "_.LINE" "5,0" "6,0" "")\n'
                '(command "_.CHPROP" (entlast) "" "_Color" "_ByBlock" "")\n'
                '(command "_.-BLOCK" "BB" "5,0" (entlast) "")\n'
                '(command "_.-INSERT" "BB" "5,0" 1 1 0)')
            output = self.run_tool(source, set_by_layer=True)
            self.assertNotIn('Unknown command', output)
            self.assertNotIn('failed to process', output)
            target = project / 'Xrefs/A06-06 (E).dwg'
            report = project / 'color.txt'
            self.core(project, f'''(setq f (open "{report.as_posix()}" "w"))
(prin1 (cdr (assoc 62 (entget (ssname (ssget "_X" '((0 . "LINE"))) 0)))) f)
(write-line "" f)
(prin1 (cdr (assoc 62 (entget (cdr (assoc -2 (tblsearch "BLOCK" "BB")))))) f)
(close f)''', target)
            # Group 62 is absent (nil) or 256 when the color is ByLayer.
            for color in report.read_text().splitlines():
                self.assertIn(color.strip(), ('nil', '256'))

    def test_match_layer_state_preserves_existing_layers_and_colors_new_layers_green(self):
        with tempfile.TemporaryDirectory(prefix='acies-xref-laymatch-') as temporary:
            project = Path(temporary)
            arch = project / 'Arch'
            xrefs = project / 'Xrefs'
            arch.mkdir()
            xrefs.mkdir()
            # Existing background: A-LIGHT is red (1) & frozen/off; A-WALL is color 8.
            self.fixture(
                xrefs,
                'A08-08 (E).dwg',
                '(command "_.-LAYER" "_New" "A-LIGHT,A-WALL" "_Color" "1" "A-LIGHT" "_Color" "8" "A-WALL" "_Off" "A-LIGHT" "_Freeze" "A-LIGHT" "")\n'
                '(command "_.LINE" "0,0" "1,0" "")',
            )
            # Incoming background: A-LIGHT (yellow), A-WALL (white), plus brand-new A-NEW (magenta).
            source = self.fixture(
                arch,
                'A08-08.dwg',
                '(command "_.-LAYER" "_Make" "A-LIGHT" "_Color" "2" "A-LIGHT" "")\n'
                '(command "_.LINE" "0,0" "1,0" "")\n'
                '(command "_.-LAYER" "_Make" "A-WALL" "_Color" "7" "A-WALL" "")\n'
                '(command "_.LINE" "1,0" "2,0" "")\n'
                '(command "_.-LAYER" "_Make" "A-NEW" "_Color" "6" "A-NEW" "")\n'
                '(command "_.LINE" "2,0" "3,0" "")',
            )
            output = self.run_tool(source, set_by_layer=True)
            self.assertNotIn('failed to process', output, output)
            self.assertIn('Verified clean on reopen', output, output)
            self.assertIn('colored 1 new layer(s) green (ACI 3)', output, output)
            target = xrefs / 'A08-08 (E).dwg'
            report = project / 'layers.txt'
            self.core(
                project,
                f'''(setq f (open "{report.as_posix()}" "w"))
(foreach nm '("A-LIGHT" "A-WALL" "A-NEW")
  (setq l (tblsearch "LAYER" nm))
  (write-line (strcat nm "|" (itoa (cdr (assoc 62 l))) "|" (itoa (cdr (assoc 70 l)))) f))
(close f)''',
                target,
            )
            rows = {
                parts[0]: (int(parts[1]), int(parts[2]))
                for parts in (line.split('|') for line in report.read_text().splitlines())
            }
            # Negative DXF 62 means layer is OFF; bit 1 in DXF 70 means FROZEN.
            self.assertEqual(-1, rows['A-LIGHT'][0])
            self.assertEqual(1, rows['A-LIGHT'][1] & 1)
            self.assertEqual(8, rows['A-WALL'][0])
            self.assertEqual(3, rows['A-NEW'][0])
            self.assertEqual(0, rows['A-NEW'][1] & 1)


if __name__ == '__main__':
    unittest.main()
