import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import clean_drawings as clean
from clean_cache import StageCache, _find_plot_style_files


class CleanStageCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.root = base / 'Project'
        (self.root / 'Electrical').mkdir(parents=True)
        (self.root / 'Xrefs').mkdir()
        self.tb = self.root / 'Xrefs' / 'x-TB.dwg'
        self.e1 = self.root / 'Electrical' / 'E01.dwg'
        self.e2 = self.root / 'Electrical' / 'E02.dwg'
        self.tb.write_bytes(b'titleblock v1')
        self.e1.write_bytes(b'sheet E01 v1')
        self.e2.write_bytes(b'sheet E02 v1')
        self.cache_dir = base / 'cache'
        self.selection = {
            'titleblock': 'Xrefs/x-TB.dwg',
            'drawings': ['Electrical/E01.dwg', 'Electrical/E02.dwg'],
            'width': 36,
            'height': 24,
        }

        def fake_compare(orig, ref, cleaned, output, **kwargs):
            Path(output).mkdir(parents=True, exist_ok=True)
            (Path(output) / 'Comparison.pdf').write_bytes(b'comparison')
            return {'status': 'match_within_tolerance', 'pages': []}

        self.cmp_patch = patch.object(clean, 'compare_sets', side_effect=fake_compare)
        self.cmp_patch.start()
        self.addCleanup(self.cmp_patch.stop)

    def _make_worker(self, calls, fail_predicate=None):
        def worker(acad, dll, drawing, job, workspace):
            op = job['Operation']
            out = job.get('Output', '')
            calls.append((op, Path(out).name if out else '', Path(drawing).name))
            if fail_predicate and fail_predicate(op, out, drawing):
                raise RuntimeError(f'simulated crash at {op} {Path(out).name}')
            if op == 'scan':
                return {
                    'files': [str(self.tb), str(self.e1), str(self.e2)],
                    'references': [
                        {'Owner': str(self.e1), 'Name': 'x-TB', 'Path': '..\\Xrefs\\x-TB.dwg', 'Resolved': str(self.tb)},
                        {'Owner': str(self.e2), 'Name': 'x-TB', 'Path': '..\\Xrefs\\x-TB.dwg', 'Resolved': str(self.tb)},
                    ],
                    'media': [], 'pdfs': [], 'images': [], 'proxies': [],
                }
            if op == 'plot-review':
                out_dir = Path(out)
                out_dir.mkdir(parents=True, exist_ok=True)
                pdf = out_dir / '0000.pdf'
                pdf.write_bytes(b'%PDF-' + Path(drawing).read_bytes() + out_dir.name.encode())
                layout = 'E01' if out_dir.name.endswith('-1') else 'E02'
                return {'pages': [{'layout': layout, 'file': str(pdf)}], 'profile': 'test'}
            if op == 'remove-titleblock-marks':
                Path(out).write_bytes(Path(drawing).read_bytes() + b' unmarked')
                return {'removed': []}
            if op in ('titleblock', 'sheet'):
                Path(out).write_bytes(Path(drawing).read_bytes() + b' cleaned')
                return {'reopenVerified': True, 'validation': {'modelEntities': 1, 'paperEntities': 1, 'externalReferences': 0}}
            return {}
        return worker

    def test_failed_run_resumes_from_completed_stages_on_retry(self):
        calls_run1 = []
        worker1 = self._make_worker(
            calls_run1,
            fail_predicate=lambda op, out, _d: op == 'plot-review' and Path(out).name == 'Reference-2',
        )
        with self.assertRaisesRegex(RuntimeError, 'simulated crash at plot-review Reference-2'):
            clean.run(self.root, self.selection, 'acad.exe', worker=worker1, dll='test.dll',
                      max_workers=1, cache_dir=self.cache_dir)

        # Retry without failure: Original-1, Original-2, remove-titleblock-marks, and Reference-1
        # must all be reused from the checkpoint cache; only Reference-2 and downstream stages run.
        calls_run2 = []
        worker2 = self._make_worker(calls_run2)
        result = clean.run(self.root, self.selection, 'acad.exe', worker=worker2, dll='test.dll',
                           max_workers=1, cache_dir=self.cache_dir)
        self.assertEqual('success', result['status'])
        plotted_run2 = [out for op, out, _ in calls_run2 if op == 'plot-review']
        self.assertNotIn('Original-1', plotted_run2)
        self.assertNotIn('Original-2', plotted_run2)
        self.assertNotIn('Reference-1', plotted_run2)
        self.assertIn('Reference-2', plotted_run2)
        self.assertIn('Cleaned-1', plotted_run2)
        self.assertIn('Cleaned-2', plotted_run2)
        self.assertGreaterEqual(result['stageCache']['hits'], 4)

    def test_single_sheet_edit_reprocesses_only_changed_drawing(self):
        calls_run1 = []
        clean.run(self.root, self.selection, 'acad.exe', worker=self._make_worker(calls_run1),
                  dll='test.dll', max_workers=1, cache_dir=self.cache_dir)

        # Edit only E01.dwg; E02.dwg and x-TB.dwg remain unchanged.
        self.e1.write_bytes(b'sheet E01 v2 edited')
        calls_run2 = []
        result = clean.run(self.root, self.selection, 'acad.exe', worker=self._make_worker(calls_run2),
                           dll='test.dll', max_workers=1, cache_dir=self.cache_dir)
        self.assertEqual('success', result['status'])
        plotted = [out for op, out, _ in calls_run2 if op == 'plot-review']
        self.assertEqual(['Original-1', 'Reference-1', 'Cleaned-1'], plotted)
        sheet_calls = [dwg for op, _, dwg in calls_run2 if op == 'sheet']
        self.assertEqual(['E01.dwg'], sheet_calls)
        self.assertNotIn('titleblock', [op for op, _, _ in calls_run2])
        output = Path(result['output'])
        self.assertEqual(b'sheet E01 v2 edited cleaned', (output / 'Electrical' / 'E01.dwg').read_bytes())
        self.assertEqual(b'sheet E02 v1 cleaned', (output / 'Electrical' / 'E02.dwg').read_bytes())

    def test_unchanged_rerun_hits_cache_for_all_heavy_stages(self):
        clean.run(self.root, self.selection, 'acad.exe', worker=self._make_worker([]),
                  dll='test.dll', max_workers=1, cache_dir=self.cache_dir)

        calls_run2 = []
        result = clean.run(self.root, self.selection, 'acad.exe', worker=self._make_worker(calls_run2),
                           dll='test.dll', max_workers=1, cache_dir=self.cache_dir)
        self.assertEqual('success', result['status'])
        ops = [op for op, _, _ in calls_run2]
        self.assertEqual(['validate-titleblock', 'scan'], ops)
        self.assertEqual(0, result['stageCache']['misses'])
        self.assertGreater(result['stageCache']['hits'], 0)

    def test_disable_stage_cache_forces_full_recompute(self):
        clean.run(self.root, self.selection, 'acad.exe', worker=self._make_worker([]),
                  dll='test.dll', max_workers=1, cache_dir=self.cache_dir)

        fresh_selection = dict(self.selection, useStageCache=False)
        calls_run2 = []
        result = clean.run(self.root, fresh_selection, 'acad.exe', worker=self._make_worker(calls_run2),
                           dll='test.dll', max_workers=1, cache_dir=self.cache_dir)
        self.assertEqual('success', result['status'])
        ops = [op for op, _, _ in calls_run2]
        self.assertEqual(2, ops.count('sheet'))
        self.assertEqual(6, ops.count('plot-review'))
        self.assertEqual(0, result['stageCache']['hits'])

    def test_corrupted_cached_file_is_discarded_and_recomputed(self):
        clean.run(self.root, self.selection, 'acad.exe', worker=self._make_worker([]),
                  dll='test.dll', max_workers=1, cache_dir=self.cache_dir)

        # Corrupt every cached sheet DWG in the cache directory.
        sheet_artifacts = list((self.cache_dir / 'sheet').rglob('artifact.dwg'))
        self.assertEqual(2, len(sheet_artifacts))
        for path in sheet_artifacts:
            path.write_bytes(b'CORRUPTED BYTES')

        calls_run2 = []
        result = clean.run(self.root, self.selection, 'acad.exe', worker=self._make_worker(calls_run2),
                           dll='test.dll', max_workers=1, cache_dir=self.cache_dir)
        self.assertEqual('success', result['status'])
        self.assertEqual(2, [op for op, _, _ in calls_run2].count('sheet'))
        output = Path(result['output'])
        self.assertEqual(b'sheet E01 v1 cleaned', (output / 'Electrical' / 'E01.dwg').read_bytes())

    def test_prune_removes_expired_and_oversized_entries(self):
        cache = StageCache(self.cache_dir, max_age_seconds=60, max_bytes=350)
        f1 = self.root / 'a.dwg'
        f2 = self.root / 'b.dwg'
        f3 = self.root / 'c.dwg'
        f1.write_bytes(b'0' * 100)
        f2.write_bytes(b'1' * 100)
        f3.write_bytes(b'2' * 100)
        cache.put_file('sheet', 'a' * 64, f1, {'id': 1})
        cache.put_file('sheet', 'b' * 64, f2, {'id': 2})
        cache.put_file('sheet', 'c' * 64, f3, {'id': 3})

        # Expire 'a', make 'b' older than 'c'.
        now = time.time()
        os.utime(self.cache_dir / 'sheet' / 'aa' / ('a' * 64) / 'meta.json', (now - 120, now - 120))
        os.utime(self.cache_dir / 'sheet' / 'bb' / ('b' * 64) / 'meta.json', (now - 10, now - 10))
        os.utime(self.cache_dir / 'sheet' / 'cc' / ('c' * 64) / 'meta.json', (now, now))
        cache.prune()

        self.assertFalse((self.cache_dir / 'sheet' / 'aa' / ('a' * 64)).exists())
        self.assertFalse((self.cache_dir / 'sheet' / 'bb' / ('b' * 64)).exists())
        self.assertTrue((self.cache_dir / 'sheet' / 'cc' / ('c' * 64)).exists())

    def test_evicted_meta_cache_runs_prepare_before_worker(self):
        xref = self.root / 'Xrefs' / 'logo.dwg'
        xref.write_bytes(b'nested xref v1')
        img = self.root / 'Xrefs' / 'logo.png'
        img.write_bytes(b'png v1')

        def make_media_worker(calls):
            def worker(acad, dll, drawing, job, workspace):
                op = job['Operation']
                out = job.get('Output', '')
                calls.append((op, Path(drawing).name))
                if op == 'scan':
                    return {
                        'files': [str(self.tb), str(self.e1), str(self.e2), str(xref)],
                        'references': [
                            {'Owner': str(self.e1), 'Name': 'x-TB', 'Path': '..\\Xrefs\\x-TB.dwg', 'Resolved': str(self.tb)},
                            {'Owner': str(self.e2), 'Name': 'x-TB', 'Path': '..\\Xrefs\\x-TB.dwg', 'Resolved': str(self.tb)},
                            {'Owner': str(self.tb), 'Name': 'logo', 'Path': 'logo.dwg', 'Resolved': str(xref)},
                        ],
                        'media': [],
                        'pdfs': [],
                        'images': [{'Owner': str(self.tb), 'Handle': '1A', 'Path': 'logo.png', 'Resolved': str(img)}],
                        'proxies': [],
                    }
                if op == 'embed-media':
                    Path(out).write_bytes(Path(drawing).read_bytes() + b' embedded')
                    return {'reopenVerified': True, 'validation': {'entities': 1, 'solids': 1, 'externalMedia': 0}}
                if op == 'plot-review':
                    out_dir = Path(out)
                    out_dir.mkdir(parents=True, exist_ok=True)
                    pdf = out_dir / '0000.pdf'
                    pdf.write_bytes(b'%PDF-' + Path(drawing).read_bytes() + out_dir.name.encode())
                    layout = 'E01' if out_dir.name.endswith('-1') else 'E02'
                    return {'pages': [{'layout': layout, 'file': str(pdf)}], 'profile': 'test'}
                if op == 'remove-titleblock-marks':
                    Path(out).write_bytes(Path(drawing).read_bytes() + b' unmarked')
                    return {'removed': []}
                if op in ('titleblock', 'sheet'):
                    Path(out).write_bytes(Path(drawing).read_bytes() + b' cleaned')
                    return {'reopenVerified': True, 'validation': {'modelEntities': 1, 'paperEntities': 1, 'externalReferences': 0}}
                return {}
            return worker

        # Populate all caches, including titleblock media + mark-removal metadata.
        clean.run(self.root, self.selection, 'acad.exe', worker=make_media_worker([]),
                  dll='test.dll', max_workers=1, cache_dir=self.cache_dir)

        # Normal rerun with all caches warm skips prepare and embed-media completely,
        # even though the titleblock owns an image and has an outgoing XREF.
        warm_calls = []
        clean.run(self.root, self.selection, 'acad.exe', worker=make_media_worker(warm_calls),
                  dll='test.dll', max_workers=1, cache_dir=self.cache_dir)
        self.assertEqual(['validate-titleblock', 'scan'], [op for op, _ in warm_calls])

        # Evict only titleblock-marks-meta and embed-media-meta while leaving all DWG/plot
        # caches intact. `prepare` must run before either worker touches a staged copy.
        import shutil
        shutil.rmtree(self.cache_dir / 'embed-media-meta')
        evicted_calls = []
        clean.run(self.root, self.selection, 'acad.exe', worker=make_media_worker(evicted_calls),
                  dll='test.dll', max_workers=1, cache_dir=self.cache_dir)
        ops = [op for op, _ in evicted_calls]
        self.assertIn('prepare', ops)
        self.assertIn('embed-media', ops)
        self.assertLess(ops.index('prepare'), ops.index('embed-media'))

        shutil.rmtree(self.cache_dir / 'titleblock-marks-meta')
        evicted_marks_calls = []
        clean.run(self.root, self.selection, 'acad.exe', worker=make_media_worker(evicted_marks_calls),
                  dll='test.dll', max_workers=1, cache_dir=self.cache_dir)
        ops2 = [op for op, _ in evicted_marks_calls]
        self.assertIn('prepare', ops2)
        self.assertIn('remove-titleblock-marks', ops2)
        self.assertLess(ops2.index('prepare'), ops2.index('remove-titleblock-marks'))

    def test_find_plot_style_files_covers_non_enu_and_profile_dirs(self):
        base = Path(self.temp.name) / 'appdata'
        non_enu = base / 'Autodesk' / 'AutoCAD 2025' / 'R25.0' / 'fra' / 'Plotters' / 'Plot Styles' / '510-monochrome.ctb'
        roamed = base / 'Autodesk' / 'AutoCAD 2025' / 'R25.0' / 'fra' / 'CustomStyles' / '510-monochrome.ctb'
        shared = Path(self.temp.name) / 'shared_styles' / '510-monochrome.ctb'
        for path in (non_enu, roamed, shared):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'ctb')
        entries = [('2025', 'R25.0', [rf'%RoamableRootFolder%\CustomStyles;{shared.parent}'])]
        _, found = _find_plot_style_files(Path(r'C:\AutoCAD 2025\accoreconsole.exe'), appdata=str(base), profile_entries=entries)
        resolved = {p.resolve() for p in found}
        self.assertEqual({non_enu.resolve(), roamed.resolve(), shared.resolve()}, resolved)


if __name__ == '__main__':
    unittest.main()
