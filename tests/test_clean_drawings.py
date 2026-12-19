import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import pypdf
from pypdf.generic import (
    ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject, NameObject, TextStringObject,
)
import pdf_engine
import clean_drawings as clean


class CleanDrawingTests(unittest.TestCase):
    @patch.object(clean, '_remove_core_profile')
    @patch.object(clean.subprocess, 'Popen')
    def test_isolation_failure_reports_registry_error_and_cleans_own_profile(self, launch, remove):
        def start(args, **kwargs):
            kwargs['stdout'].write(("ERROR: RegSetValueEx fails (result=1450).\r\n"
                                    "ERROR: Can't isolate Acad registry keys.").encode('utf-16-le'))
            return Mock(wait=Mock(return_value=1))

        launch.side_effect = start
        with self.assertRaisesRegex(RuntimeError, 'isolated profile.*1450.*worker.log'):
            clean.run_worker('acad', 'worker.dll', self.sheet, {'Operation': 'verify-media'}, self.work)
        args = launch.call_args.args[0]
        self.assertEqual('/isolate', args[-3])
        self.assertRegex(args[-2], r'^AciesCore[0-9a-f]{32}$')
        remove.assert_called_once_with(args[-2])
        self.assertFalse(Path(args[-1]).exists())

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # clean_drawings compares resolved paths. Resolve the fixture too, since
        # %TEMP% can be an 8.3 alias such as C:\Users\RUNNER~1 on build machines.
        base = Path(self.temp.name).resolve()
        self.root = base / 'Project'
        (self.root / 'Electrical').mkdir(parents=True)
        (self.root / 'Xrefs').mkdir()
        self.tb = self.root / 'Xrefs' / 'x-TB.dwg'
        self.sheet = self.root / 'Electrical' / 'E01.dwg'
        self.tb.write_bytes(b'titleblock original')
        self.sheet.write_bytes(b'sheet original')
        self.selection = {'titleblock': 'Xrefs/x-TB.dwg', 'drawings': ['Electrical/E01.dwg'], 'width': 36, 'height': 24}
        self.calls = []
        self.media = []
        self.pdfs = []
        self.images = []
        self.fail_operation = ''
        self.work = base / 'worker'
        self.work.mkdir()
        def comparison(original, reference, cleaned, output, **kwargs):
            Path(output).mkdir()
            (Path(output) / 'Comparison.pdf').write_bytes(b'review fixture')
            return {'status': 'match_within_tolerance'}
        self.comparison = patch.object(clean, 'compare_sets', side_effect=comparison)
        self.compare_mock = self.comparison.start()
        self.addCleanup(self.comparison.stop)

    def worker(self, acad, dll, drawing, job, workspace):
        op = job['Operation']
        self.calls.append(op)
        if op == self.fail_operation:
            raise RuntimeError('simulated failure')
        if op == 'scan':
            return {'files': [str(self.tb), str(self.sheet)], 'references': [], 'media': self.media, 'pdfs': self.pdfs, 'images': self.images}
        if op == 'plot-review':
            return {'pages': [{'layout': 'E01', 'file': str(Path(job['Output']) / '0000.pdf')}]}
        if op in ('titleblock', 'sheet', 'embed-media', 'remove-titleblock-marks'):
            self.assertTrue(clean._inside(drawing, workspace))
            self.assertTrue(clean._inside(job['Output'], workspace))
            Path(job['Output']).write_bytes(b'cleaned')
        return {'modelEntities': 1, 'paperEntities': 1, 'externalReferences': 0}

    def test_pdf_assets_are_staged_converted_and_reopened_before_cleanup(self):
        source = self.root / 'form.pdf'
        source.write_bytes(pdf_engine.text_to_pdf_bytes('Energy form'))
        original = source.read_bytes()
        self.pdfs = [{'Owner': str(self.sheet), 'Resolved': str(source), 'Path': str(source), 'Handle': '1', 'Page': '1'}]
        def worker(*args):
            job, workspace = args[3], args[4]
            if job['Operation'] == 'prepare':
                target = Path(job['PdfCopies'][str(source)])
                self.assertTrue(clean._inside(target, workspace))
                self.assertEqual(original, target.read_bytes())
            return self.worker(*args)
        result = self.run_job(worker)
        self.assertEqual(original, source.read_bytes())
        self.assertLess(self.calls.index('embed-media'), self.calls.index('titleblock'))
        self.assertLess(self.calls.index('verify-media'), self.calls.index('titleblock'))
        # Headless plots omit raster images; convert first so all three plot sets match.
        self.assertLess(self.calls.index('verify-media'), self.calls.index('plot-review'))
        self.assertTrue((Path(result['output']) / 'Review/Comparison.pdf').exists())
        self.assertFalse((Path(result['output']) / 'form.pdf').exists())

    def test_pdf_markups_are_flattened_into_the_staged_copy_only(self):
        source = self.root / 'form.pdf'
        writer = pypdf.PdfWriter()
        page = pypdf.PageObject.create_blank_page(width=612, height=792)
        font = writer._add_object(DictionaryObject({
            NameObject('/Type'): NameObject('/Font'),
            NameObject('/Subtype'): NameObject('/Type1'),
            NameObject('/BaseFont'): NameObject('/Helvetica'),
        }))
        page[NameObject('/Resources')] = DictionaryObject({
            NameObject('/Font'): DictionaryObject({NameObject('/F1'): font}),
        })
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 11 Tf 72 720 Td (Energy form) Tj ET')
        page[NameObject('/Contents')] = writer._add_object(stream)
        ap_stream = DecodedStreamObject()
        ap_stream.set_data(b'BT /F1 12 Tf 0 4 Td (Wilson Lee, PE) Tj ET')
        ap_stream.update({
            NameObject('/Type'): NameObject('/XObject'),
            NameObject('/Subtype'): NameObject('/Form'),
            NameObject('/BBox'): ArrayObject([FloatObject(0), FloatObject(0), FloatObject(228), FloatObject(20)]),
            NameObject('/Resources'): DictionaryObject({
                NameObject('/Font'): DictionaryObject({NameObject('/F1'): font}),
            }),
        })
        annot = DictionaryObject({
            NameObject('/Type'): NameObject('/Annot'),
            NameObject('/Subtype'): NameObject('/FreeText'),
            NameObject('/Rect'): ArrayObject([FloatObject(72), FloatObject(672), FloatObject(300), FloatObject(692)]),
            NameObject('/Contents'): TextStringObject('Wilson Lee, PE'),
            NameObject('/DA'): TextStringObject('0 0 0 rg /Helv 12 Tf'),
            NameObject('/F'): pypdf.generic.NumberObject(4),
            NameObject('/AP'): DictionaryObject({
                NameObject('/N'): writer._add_object(ap_stream),
            }),
        })
        page[NameObject('/Annots')] = ArrayObject([writer._add_object(annot)])
        writer.add_page(page)
        with open(source, 'wb') as fh:
            writer.write(fh)
        original = source.read_bytes()
        self.pdfs = [{'Owner': str(self.sheet), 'Resolved': str(source), 'Path': str(source), 'Handle': '1', 'Page': '1'}]
        def worker(*args):
            job = args[3]
            if job['Operation'] == 'prepare':
                # PDFIMPORT drops annotations, so the markup must already be page content.
                staged_path = job['PdfCopies'][str(source)]
                staged_reader = pypdf.PdfReader(staged_path)
                self.assertFalse(staged_reader.pages[0].get('/Annots'))
                self.assertIn('Wilson Lee, PE', pdf_engine.extract_page_text(staged_path, 0))
            return self.worker(*args)
        result = self.run_job(worker)
        self.assertEqual(original, source.read_bytes())
        self.assertEqual('success', result['status'])

    def test_only_reference_plot_freezes_revision_layers_like_sheet_cleanup(self):
        plots = []
        def worker(*args):
            if args[3]['Operation'] == 'plot-review':
                plots.append((Path(args[3]['Output']).name, args[3].get('FreezeRevisionLayers', False)))
            return self.worker(*args)
        self.run_job(worker)
        self.assertEqual([('Original-1', False), ('Reference-1', True), ('Cleaned-1', False)], plots)

    def test_proxies_are_stripped_from_staged_xrefs_after_reference_plots(self):
        jobs = []
        def worker(*args):
            drawing, job = args[2], args[3]
            jobs.append((job['Operation'], Path(drawing).name))
            if job['Operation'] == 'scan':
                scan = self.worker(*args)
                # Only XREF copies are stripped; the selected sheet's own proxies cannot block a bind.
                scan['proxies'] = [{'File': str(self.tb), 'Entities': 2, 'Objects': 5},
                                   {'File': str(self.sheet), 'Entities': 0, 'Objects': 1}]
                return scan
            if job['Operation'] == 'strip-proxies':
                self.assertTrue(clean._inside(drawing, args[4]))
                Path(job['Output']).write_bytes(b'stripped')
                return {'proxyEntities': 2, 'removedObjects': 5}
            if job['Operation'] == 'verify-proxies':
                return {'proxyEntities': 0, 'proxyObjects': 0}
            return self.worker(*args)
        result = self.run_job(worker)
        operations = [op for op, _ in jobs]
        self.assertEqual([('strip-proxies', 'x-TB.dwg')], [j for j in jobs if j[0] == 'strip-proxies'])
        reference_plots = [i for i, (op, _) in enumerate(jobs) if op == 'plot-review'][:2]
        self.assertLess(reference_plots[-1], operations.index('strip-proxies'))
        self.assertLess(operations.index('verify-proxies'), operations.index('titleblock'))
        report = json.loads((Path(result['output']) / 'cleanup-report.json').read_text())
        self.assertEqual(str(self.tb), report['proxyRemoval'][0]['drawing'])
        self.assertEqual(b'titleblock original', self.tb.read_bytes())

    def test_proxy_removal_that_does_not_reopen_clean_blocks_delivery(self):
        def worker(*args):
            job = args[3]
            if job['Operation'] == 'scan':
                return dict(self.worker(*args), proxies=[{'File': str(self.tb), 'Entities': 1, 'Objects': 0}])
            if job['Operation'] == 'strip-proxies':
                Path(job['Output']).write_bytes(b'stripped')
                return {}
            if job['Operation'] == 'verify-proxies':
                return {'proxyEntities': 1, 'proxyObjects': 0}
            return self.worker(*args)
        with self.assertRaisesRegex(RuntimeError, 'Proxy objects remained'):
            self.run_job(worker)
        self.assertFalse((self.root / 'Cleaned CAD').exists())

    def test_unexpected_visual_changes_are_delivered_for_review_not_marked_match(self):
        def comparison(*args, **kwargs):
            Path(args[3]).mkdir()
            return {'status': 'review_required'}
        self.compare_mock.side_effect = comparison
        result = self.run_job()
        self.assertTrue(result['output'].endswith('_REVIEW_REQUIRED'))
        self.assertIn('Review required', result['comparisonWarning'])
        report = json.loads((Path(result['output']) / 'cleanup-report.json').read_text())
        self.assertEqual('review_required', report['status'])

    def test_failed_media_conversion_does_not_deliver(self):
        source = self.root / 'logo.png'
        source.write_bytes(b'fixture')
        self.images = [{'Owner': str(self.sheet), 'Resolved': str(source), 'Path': str(source), 'Handle': '1'}]
        self.fail_operation = 'embed-media'
        with self.assertRaisesRegex(RuntimeError, 'simulated failure'):
            self.run_job()
        self.assertNotIn('titleblock', self.calls)
        self.assertFalse((self.root / 'Cleaned CAD').exists())

    def test_missing_attachment_is_removed_by_worker_not_staged(self):
        present = self.root / 'logo.png'
        present.write_bytes(b'fixture')
        missing = self.root / 'Xrefs' / 'architect-logo.jpg'
        self.images = [{'Owner': str(self.sheet), 'Resolved': str(present), 'Path': str(present), 'Handle': '1'},
                       {'Owner': str(self.tb), 'Resolved': str(missing), 'Path': 'architect-logo.jpg', 'Handle': '2'}]
        jobs = []
        def worker(*args):
            jobs.append(args[3])
            if args[3]['Operation'] == 'prepare':
                self.assertEqual([str(present)], list(args[3]['ImageCopies']))
            return self.worker(*args)
        result = self.run_job(worker)
        embeds = [[r['Path'] for r in job['MissingMedia']] for job in jobs if job['Operation'] == 'embed-media']
        self.assertEqual([[], ['architect-logo.jpg']], sorted(embeds))
        self.assertIn('x-TB.dwg: architect-logo.jpg', result['mediaWarning'])
        report = json.loads((Path(result['output']) / 'cleanup-report.json').read_text())
        self.assertEqual('architect-logo.jpg', report['missingMediaRemoved'][0]['path'])

    def test_empty_image_file_is_removed_by_worker_not_staged(self):
        present = self.root / 'logo.png'
        present.write_bytes(b'fixture')
        empty = self.root / 'Xrefs' / 'architect-logo.jpg'
        empty.write_bytes(b'')
        self.images = [{'Owner': str(self.sheet), 'Resolved': str(present), 'Path': str(present), 'Handle': '1'},
                       {'Owner': str(self.tb), 'Resolved': str(empty), 'Path': 'architect-logo.jpg', 'Handle': '2'}]
        jobs = []
        def worker(*args):
            jobs.append(args[3])
            return self.worker(*args)
        result = self.run_job(worker)
        prepare = next(job for job in jobs if job['Operation'] == 'prepare')
        self.assertEqual([str(present)], list(prepare['ImageCopies']))
        self.assertEqual(['1'], [r['Handle'] for r in prepare['Images']])
        embeds = [[r['Path'] for r in job['MissingMedia']] for job in jobs if job['Operation'] == 'embed-media']
        self.assertEqual([[], ['architect-logo.jpg']], sorted(embeds))
        self.assertIn('x-TB.dwg: architect-logo.jpg', result['mediaWarning'])

    def test_underlay_of_a_page_the_pdf_no_longer_has_is_removed_not_converted(self):
        source = self.root / 'form.pdf'
        writer = pypdf.PdfWriter()
        writer.add_blank_page(width=612, height=792)
        with open(source, 'wb') as fh:
            writer.write(fh)
        self.pdfs = [{'Owner': str(self.sheet), 'Resolved': str(source), 'Path': str(source), 'Handle': str(page), 'Page': str(page)}
                     for page in (1, 2)]
        jobs = []
        def worker(*args):
            jobs.append(args[3])
            return self.worker(*args)
        result = self.run_job(worker)
        prepare = next(job for job in jobs if job['Operation'] == 'prepare')
        self.assertEqual(['1'], [r['Page'] for r in prepare['Pdfs']])
        embed = next(job for job in jobs if job['Operation'] == 'embed-media')
        # Path stays verbatim: the worker matches it against the unredirected definition.
        self.assertEqual([('2', str(source))], [(r['Handle'], r['Path']) for r in embed['MissingMedia']])
        self.assertIn('E01.dwg: form.pdf page 2', result['mediaWarning'])

    def test_mapped_drive_aliases_normalize_the_entire_graph(self):
        stamp = self.root / 'stamp.dwg'
        stamp.write_bytes(b'stamp')
        asset = self.root / 'logo.png'
        asset.write_bytes(b'asset')
        aliases = {'P:/stamp.dwg': stamp, 'P:/sheet.dwg': self.sheet, 'P:/logo.png': asset}
        resolve = Path.resolve
        def resolve_alias(path, *args, **kwargs):
            if path.as_posix() in aliases:
                return aliases[path.as_posix()]
            return resolve(path, *args, **kwargs)
        reference = {'Owner': 'P:/sheet.dwg', 'Name': 'Stamp', 'Path': 'P:/stamp.dwg', 'Resolved': 'P:/stamp.dwg'}
        scan = {'files': [str(self.sheet), 'P:/sheet.dwg', 'P:/stamp.dwg', str(stamp)],
                'references': [reference, dict(reference, Owner=str(self.sheet), Resolved=str(stamp))],
                'images': [{'Owner': 'P:/sheet.dwg', 'Handle': 'AB', 'Path': 'P:/logo.png', 'Resolved': 'P:/logo.png'}],
                'titleblocks': ['P:/stamp.dwg']}
        with patch.object(Path, 'resolve', resolve_alias):
            normalized = clean._canonicalize_scan(scan)
        self.assertEqual([str(self.sheet), str(stamp)], normalized['files'])
        self.assertEqual([dict(reference, Owner=str(self.sheet), Resolved=str(stamp))], normalized['references'])
        self.assertEqual(str(self.sheet), normalized['images'][0]['Owner'])
        self.assertEqual(str(asset), normalized['images'][0]['Resolved'])
        self.assertEqual('P:/logo.png', normalized['images'][0]['Path'])
        self.assertEqual([str(stamp)], normalized['titleblocks'])

    def run_job(self, worker=None):
        with patch.object(clean.tempfile, 'mkdtemp', return_value=str(self.work)):
            return clean.run(self.root, self.selection, 'unused', worker=worker or self.worker, dll='test.dll')

    def test_delivery_preserves_originals_and_relative_structure(self):
        result = self.run_job()
        output = Path(result['output'])
        self.assertEqual(b'titleblock original', self.tb.read_bytes())
        self.assertEqual(b'sheet original', self.sheet.read_bytes())
        self.assertEqual(b'cleaned', (output / 'Xrefs' / 'x-TB.dwg').read_bytes())
        self.assertEqual(b'cleaned', (output / 'Electrical' / 'E01.dwg').read_bytes())
        self.assertTrue((output / 'cleanup-report.json').is_file())
        self.assertEqual(2, self.calls.count('verify'))
        self.assertFalse(self.work.exists())

    def test_media_stops_before_prepare_and_delivery(self):
        self.media = ['logo RasterImage']
        with self.assertRaisesRegex(RuntimeError, 'embedding is not supported'):
            self.run_job()
        self.assertEqual(['validate-titleblock', 'scan'], self.calls)
        self.assertFalse((self.root / 'Cleaned CAD').exists())
        self.assertTrue(self.work.exists())

    def test_temp_cleanup_failure_does_not_mark_delivered_drawings_failed(self):
        with patch.object(clean.shutil, 'rmtree', side_effect=PermissionError('locked temp file')):
            result = self.run_job()
        self.assertEqual('success', result['status'])
        self.assertTrue(Path(result['output']).is_dir())
        self.assertIn('could not be removed', result['cleanupWarning'])

    def test_wrong_titleblock_stops_before_scan_or_media_work(self):
        self.fail_operation = 'validate-titleblock'
        with self.assertRaisesRegex(RuntimeError, 'simulated failure'):
            self.run_job()
        self.assertEqual(['validate-titleblock'], self.calls)
        self.assertFalse((self.root / 'Cleaned CAD').exists())

    def test_titleblock_recommendation_requires_unique_name_and_paper_reference(self):
        site = 'Xrefs/San Mateo HS Site Xref (E).dwg'
        border = 'Xrefs/X-SMHS-AQ_TB-30x42-DSA.dwg'
        unused = 'Xrefs/Danny_Stringer_X-SMHS-AQ_TB-30x42-DSA.dwg'
        preview = {'titleblocks': [site, unused, border], 'detectedTitleblocks': [site, border]}
        clean._rank_titleblocks(preview)
        self.assertEqual(border, preview['recommendedTitleblock'])
        self.assertEqual(border, preview['titleblocks'][0])
        preview['detectedTitleblocks'].append(unused)
        clean._rank_titleblocks(preview)
        self.assertIsNone(preview['recommendedTitleblock'])

    def test_sheet_failure_never_delivers_partial_titleblock(self):
        self.fail_operation = 'sheet'
        with self.assertRaisesRegex(RuntimeError, 'simulated failure'):
            self.run_job()
        self.assertFalse((self.root / 'Cleaned CAD').exists())
        self.assertEqual(b'titleblock original', self.tb.read_bytes())

    def test_reopen_count_mismatch_blocks_delivery(self):
        def worker(*args):
            result = self.worker(*args)
            if args[3]['Operation'] == 'verify':
                result['modelEntities'] = 0
            return result
        with self.assertRaisesRegex(RuntimeError, 'counts changed'):
            self.run_job(worker)
        self.assertFalse((self.root / 'Cleaned CAD').exists())

    def test_source_edit_during_processing_blocks_delivery(self):
        def worker(*args):
            result = self.worker(*args)
            if args[3]['Operation'] == 'sheet':
                self.sheet.write_bytes(b'user edit')
            return result
        with self.assertRaisesRegex(RuntimeError, 'Source changed'):
            self.run_job(worker)
        self.assertEqual(b'user edit', self.sheet.read_bytes())
        self.assertFalse((self.root / 'Cleaned CAD').exists())

    def test_path_escape_and_nonfinite_dimensions_rejected(self):
        outside = self.root.parent / 'outside.dwg'
        outside.write_bytes(b'outside')
        self.selection['titleblock'] = '../outside.dwg'
        with self.assertRaisesRegex(RuntimeError, 'inside the project'):
            self.run_job()
        self.selection['titleblock'] = 'Xrefs/x-TB.dwg'
        self.selection['width'] = float('nan')
        with self.assertRaisesRegex(RuntimeError, 'valid sheet dimensions'):
            self.run_job()
        self.assertEqual([], self.calls)

    def test_pdf_orientation_and_mixed_page_sizes(self):
        folder = self.root / 'Electrical' / 'Checkset'
        folder.mkdir()
        writer = pypdf.PdfWriter()
        writer.add_blank_page(width=612, height=792)  # Ignore administrative cover.
        writer.add_blank_page(width=36 * 72, height=24 * 72)
        writer.add_blank_page(width=24 * 72, height=36 * 72)
        with open(folder / 'set.pdf', 'wb') as fh:
            writer.write(fh)
        result = clean.discover(self.root)
        self.assertEqual([(36, 24, 2), (24, 36, 3)],
                         [(s['width'], s['height'], s['page']) for s in result['sizes']])
        self.assertEqual([str(Path('Electrical/E01.dwg'))], result['drawings'])

    @staticmethod
    def _write_pdf_with_pages(path, pages):
        path.parent.mkdir(parents=True, exist_ok=True)
        writer = pypdf.PdfWriter()
        for entry in pages:
            if len(entry) == 3:
                w, h, rotate = entry
            else:
                w, h = entry
                rotate = 0
            page = writer.add_blank_page(width=w * 72, height=h * 72)
            if rotate:
                page.rotate(rotate)
        with open(path, 'wb') as fh:
            writer.write(fh)
        return path

    def test_discover_stops_after_latest_pdf_set_instead_of_reading_every_pdf(self):
        import os
        old_elec = self._write_pdf_with_pages(
            self.root / 'PDF' / '2026.05.02 MEP DD90' / '260243 Electrical.pdf', [(36, 24)])
        latest_elec = self._write_pdf_with_pages(
            self.root / 'PDF' / '2026.08.16 MEP IFP' / '260243 Electrical.pdf', [(42, 30)])
        latest_mech = self._write_pdf_with_pages(
            self.root / 'PDF' / '2026.08.16 MEP IFP' / '260243 Mechanical.pdf', [(36, 24)])
        permit_form = self._write_pdf_with_pages(
            self.root / 'PDF' / '_Permit Appln forms' / 'Form.pdf', [(8.5, 11)])
        checkset = self._write_pdf_with_pages(
            self.root / 'Electrical' / 'Checkset' / 'old_set.pdf', [(30, 42)])
        os.utime(old_elec, (1_700_000_000, 1_700_000_000))
        os.utime(latest_elec, (1_700_000_100, 1_700_000_100))
        os.utime(latest_mech, (1_700_000_200, 1_700_000_200))
        os.utime(permit_form, (1_700_000_300, 1_700_000_300))
        os.utime(checkset, (1_700_000_400, 1_700_000_400))

        opened = []
        real_get_pages = pdf_engine.get_pages_dimensions

        def spy(path, max_pages=None):
            opened.append(Path(path).resolve())
            return real_get_pages(path, max_pages=max_pages)

        with patch.object(pdf_engine, 'get_pages_dimensions', side_effect=spy):
            result = clean.discover(self.root, discipline='Electrical')

        self.assertEqual([latest_elec.resolve()], opened)
        self.assertEqual([(42, 30, 1)], [(s['width'], s['height'], s['page']) for s in result['sizes']])

    def test_discover_prefers_active_discipline_and_full_set_over_single_sheet(self):
        import os
        folder = self.root / 'PDF' / '2026.08.16 MEP Permit'
        transmittal = self._write_pdf_with_pages(folder / 'Transmittal.pdf', [(8.5, 11)])
        single = self._write_pdf_with_pages(folder / 'E01.00 Power.pdf', [(24, 36)])
        elec = self._write_pdf_with_pages(folder / '260243 Electrical.pdf', [(42, 30)])
        mech = self._write_pdf_with_pages(folder / '260243 Mechanical.pdf', [(36, 24)])
        os.utime(transmittal, (1_700_000_400, 1_700_000_400))
        os.utime(single, (1_700_000_300, 1_700_000_300))
        os.utime(elec, (1_700_000_100, 1_700_000_100))
        os.utime(mech, (1_700_000_200, 1_700_000_200))

        opened = []
        real_get_pages = pdf_engine.get_pages_dimensions

        def spy(path, max_pages=None):
            opened.append(Path(path).resolve())
            return real_get_pages(path, max_pages=max_pages)

        with patch.object(pdf_engine, 'get_pages_dimensions', side_effect=spy):
            elec_res = clean.discover(self.root, discipline='Electrical')
        self.assertEqual([elec.resolve()], opened)
        self.assertEqual([(42, 30)], [(s['width'], s['height']) for s in elec_res['sizes']])

        opened.clear()
        (self.root / 'Mechanical').mkdir()
        with patch.object(pdf_engine, 'get_pages_dimensions', side_effect=spy):
            mech_res = clean.discover(self.root, discipline='Mechanical')
        self.assertEqual([mech.resolve()], opened)
        self.assertEqual([(36, 24)], [(s['width'], s['height']) for s in mech_res['sizes']])

    def test_discover_skips_non_drawing_pdfs_and_caps_inspected_count(self):
        import os
        folder = self.root / 'PDF' / '2026.08.16 MEP IFP'
        for i in range(10):
            self._write_pdf_with_pages(folder / f'Sheet {i:02d}.pdf', [(8.5, 11)])

        opened = []
        real_get_pages = pdf_engine.get_pages_dimensions

        def spy(path, max_pages=None):
            opened.append(Path(path).resolve())
            return real_get_pages(path, max_pages=max_pages)

        with patch.object(pdf_engine, 'get_pages_dimensions', side_effect=spy):
            result = clean.discover(self.root, discipline='Electrical')
        self.assertEqual([], result['sizes'])
        self.assertEqual(clean._MAX_PDFS_TO_INSPECT, len(opened))

        newer = self.root / 'PDF' / '2026.09.01 MEP IFC'
        p1 = self._write_pdf_with_pages(newer / '260243 Electrical Part 1.pdf', [(8.5, 11)])
        p2 = self._write_pdf_with_pages(newer / '260243 Electrical Part 2.pdf', [(8.5, 11)])
        drawings = self._write_pdf_with_pages(newer / '260243 Electrical Set.pdf', [(24, 36)])
        os.utime(p1, (1_700_000_300, 1_700_000_300))
        os.utime(p2, (1_700_000_200, 1_700_000_200))
        os.utime(drawings, (1_700_000_100, 1_700_000_100))

        opened.clear()
        with patch.object(pdf_engine, 'get_pages_dimensions', side_effect=spy):
            result2 = clean.discover(self.root, discipline='Electrical')
        self.assertEqual([p1.resolve(), p2.resolve(), drawings.resolve()], opened)
        self.assertEqual([(24, 36, 1)], [(s['width'], s['height'], s['page']) for s in result2['sizes']])

    def test_discover_reads_multipage_pdf_in_single_open_and_respects_cancel(self):
        pdf = self._write_pdf_with_pages(
            self.root / 'Electrical' / 'Checkset' / 'multi.pdf',
            [(8.5, 11), (30, 42, 90), (24, 36)],
        )
        real_reader = pypdf.PdfReader
        with patch.object(pdf_engine, 'PdfReader', side_effect=lambda *args, **kwargs: real_reader(*args, **kwargs)) as reader_spy:
            result = clean.discover(self.root)
            self.assertEqual(1, reader_spy.call_count)
            self.assertEqual([(42, 30, 2), (24, 36, 3)],
                             [(s['width'], s['height'], s['page']) for s in result['sizes']])

            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(clean.CancelledError):
                clean.discover(self.root, cancel_event=cancel)
            self.assertEqual(1, reader_spy.call_count)
        self.assertTrue(pdf.exists())

    def test_discover_uses_the_requested_discipline_folder(self):
        mech = self.root / 'Mechanical'
        mech.mkdir()
        (mech / 'M01.dwg').write_bytes(b'mech')
        result = clean.discover(self.root, discipline='Mechanical')
        self.assertEqual([str(Path('Mechanical/M01.dwg'))], result['drawings'])
        self.assertEqual('Mechanical', result['discipline'])
        self.assertEqual('Mechanical', result['disciplineFolder'])
        # Default stays Electrical; a missing discipline folder finds nothing.
        self.assertEqual([str(Path('Electrical/E01.dwg'))], clean.discover(self.root)['drawings'])
        self.assertEqual([], clean.discover(self.root, discipline='Plumbing')['drawings'])

    def test_discover_ignores_a_resolved_folder_outside_the_project(self):
        mech = self.root / 'Mechanical'
        mech.mkdir()
        (mech / 'M01.dwg').write_bytes(b'mech')
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / 'X.dwg').write_bytes(b'x')
        result = clean.discover(self.root, discipline='Mechanical', discipline_folder=str(outside))
        self.assertEqual([str(Path('Mechanical/M01.dwg'))], result['drawings'])

    def test_worker_reports_progress_while_waiting(self):
        process = Mock()
        process.wait.side_effect = [clean.subprocess.TimeoutExpired('acad', 5), 0]
        def launch(*args, **kwargs):
            request = json.loads(Path(kwargs['env']['ACIES_CLEAN_JOB']).read_text())
            Path(request['ResultPath']).write_text(json.dumps({'success': True, 'details': {}}))
            return process
        messages = []
        with patch.object(clean.subprocess, 'Popen', side_effect=launch):
            clean.run_worker('acad', 'test.dll', self.tb, {'Operation': 'scan'}, self.work, notify=messages.append)
        self.assertTrue(any('reference inspection: running' in message for message in messages))
        process.kill.assert_not_called()

    @patch.object(clean, '_remove_core_profile')
    def test_worker_timeout_still_terminates_process(self, remove):
        process = Mock()
        remove.side_effect = lambda name: process.wait.assert_called_once_with()
        with patch.object(clean.subprocess, 'Popen', return_value=process) as launch, \
                patch.object(clean.time, 'monotonic', side_effect=[0, 301]):
            with self.assertRaisesRegex(RuntimeError, 'timed out'):
                clean.run_worker('acad', 'test.dll', self.tb, {'Operation': 'scan'}, self.work)
        process.kill.assert_called_once()
        remove.assert_called_once_with(launch.call_args.args[0][-2])

    def test_parallel_sheet_and_plot_execution_preserves_order(self):
        import threading
        import time
        sheet2 = self.root / 'Electrical' / 'E02.dwg'
        sheet3 = self.root / 'Electrical' / 'E03.dwg'
        sheet2.write_bytes(b'sheet 2 original')
        sheet3.write_bytes(b'sheet 3 original')
        self.selection['drawings'] = ['Electrical/E01.dwg', 'Electrical/E02.dwg', 'Electrical/E03.dwg']
        active = {'sheet': 0, 'peak': 0}
        lock = threading.Lock()

        def worker(acad, dll, drawing, job, workspace):
            op = job['Operation']
            if op == 'scan':
                return {'files': [str(self.tb), str(self.sheet), str(sheet2), str(sheet3)],
                        'references': [], 'media': [], 'pdfs': [], 'images': []}
            if op == 'sheet':
                with lock:
                    active['sheet'] += 1
                    active['peak'] = max(active['peak'], active['sheet'])
                time.sleep(0.05)
                with lock:
                    active['sheet'] -= 1
                Path(job['Output']).write_bytes(Path(drawing).read_bytes() + b' cleaned')
                return {'modelEntities': 1, 'paperEntities': 1, 'externalReferences': 0}
            if op == 'plot-review':
                return {'pages': [{'layout': Path(drawing).stem, 'file': str(Path(job['Output']) / '0000.pdf')}]}
            return self.worker(acad, dll, drawing, job, workspace)

        with patch.object(clean.tempfile, 'mkdtemp', return_value=str(self.work)):
            result = clean.run(self.root, self.selection, 'unused', worker=worker, dll='test.dll', max_workers=3)
        self.assertGreaterEqual(active['peak'], 2, 'sheet cleanup should execute concurrently across workers')
        output = Path(result['output'])
        report = json.loads((output / 'cleanup-report.json').read_text())
        self.assertEqual([str(Path(p)) for p in self.selection['drawings']],
                         [entry['drawing'] for entry in report['drawings']])
        self.assertEqual(b'sheet 2 original cleaned', (output / 'Electrical' / 'E02.dwg').read_bytes())
        self.assertEqual(b'sheet 3 original cleaned', (output / 'Electrical' / 'E03.dwg').read_bytes())

    def test_early_source_change_aborts_before_sheet_cleanup(self):
        ops = []

        def worker(*args):
            op = args[3]['Operation']
            ops.append(op)
            result = self.worker(*args)
            if op == 'remove-titleblock-marks':
                self.sheet.write_bytes(b'edited mid run')
            return result

        with self.assertRaisesRegex(RuntimeError, 'Source changed'):
            self.run_job(worker)
        self.assertNotIn('sheet', ops)
        self.assertNotIn('titleblock', ops)
        self.assertFalse((self.root / 'Cleaned CAD').exists())

    def test_fast_and_none_review_modes(self):
        # Fast 2-way mode skips Original plots and passes originals=None to compare_sets.
        self.selection['reviewMode'] = 'fast'
        plots = []

        def worker(*args):
            if args[3]['Operation'] == 'plot-review':
                plots.append((Path(args[3]['Output']).name, args[3].get('FreezeRevisionLayers', False)))
            return self.worker(*args)

        result = self.run_job(worker)
        self.assertEqual([('Reference-1', True), ('Cleaned-1', False)], plots)
        self.assertIsNone(self.compare_mock.call_args.args[0])
        self.assertEqual('fast', result['reviewMode'])

        # None mode skips all plot-review calls and compare_sets while still running verify.
        self.compare_mock.reset_mock()
        self.calls.clear()
        self.work.mkdir(exist_ok=True)
        self.selection['reviewMode'] = 'none'
        result_none = self.run_job()
        self.assertNotIn('plot-review', self.calls)
        self.compare_mock.assert_not_called()
        self.assertEqual(2, self.calls.count('verify'))
        self.assertEqual('skipped', result_none['comparisonStatus'])
        self.assertEqual('none', result_none['reviewMode'])

    @patch.object(clean, '_remove_core_profile')
    def test_cancellation_stops_worker_and_cleans_workspace(self, remove):
        import threading
        cancel_event = threading.Event()
        process = Mock()

        def wait_side_effect(timeout=None):
            cancel_event.set()
            raise clean.subprocess.TimeoutExpired('acad', timeout)

        process.wait.side_effect = [wait_side_effect, 0]
        # Replace wait with a callable that cancels on first call, returns 0 on final wait() after kill.
        calls = {'n': 0}

        def wait_fn(timeout=None):
            calls['n'] += 1
            if calls['n'] == 1:
                cancel_event.set()
                raise clean.subprocess.TimeoutExpired('acad', timeout)
            return 0

        process.wait.side_effect = wait_fn
        with patch.object(clean.subprocess, 'Popen', return_value=process):
            with self.assertRaises(clean.CancelledError):
                clean.run_worker('acad', 'test.dll', self.tb, {'Operation': 'scan'}, self.work,
                                 cancel_event=cancel_event)
        process.kill.assert_called_once()
        remove.assert_called_once()

    def test_background_profile_cleanup_removes_nonempty_folder_without_blocking(self):
        created = []
        with patch.object(clean, '_remove_core_profile'):
            threads = []
            with clean._worker_profile('AciesCore' + '0' * 32, lambda m: None, cleanup_threads=threads) as profile:
                created.append(Path(profile))
                (Path(profile) / 'nested.txt').write_text('data', encoding='utf-8')
            # Original path is immediately gone once the context exits.
            self.assertFalse(created[0].exists())
            self.assertEqual(1, len(threads))
            threads[0].join(timeout=5)
            self.assertFalse(threads[0].is_alive())

    def test_in_process_reopen_verified_skips_separate_verify_processes(self):
        source = self.root / 'logo.png'
        source.write_bytes(b'fixture')
        self.images = [{'Owner': str(self.sheet), 'Resolved': str(source), 'Path': str(source), 'Handle': '1'}]

        def worker(acad, dll, drawing, job, workspace):
            op = job['Operation']
            self.calls.append(op)
            if op == 'scan':
                return {'files': [str(self.tb), str(self.sheet)], 'references': [], 'media': [],
                        'pdfs': [], 'images': self.images,
                        'proxies': [{'File': str(self.tb), 'Entities': 1, 'Objects': 0}]}
            if op == 'plot-review':
                return {'pages': [{'layout': 'E01', 'file': str(Path(job['Output']) / '0000.pdf')}]}
            if op == 'embed-media':
                self.assertTrue(job.get('VerifyReopen'))
                Path(job['Output']).write_bytes(b'embedded')
                return {'reopenVerified': True, 'validation': {'entities': 5, 'solids': 2, 'externalMedia': 0}}
            if op == 'strip-proxies':
                self.assertTrue(job.get('VerifyReopen'))
                Path(job['Output']).write_bytes(b'stripped')
                return {'reopenVerified': True, 'removed': {'proxyEntities': 1, 'removedObjects': 0}}
            if op in ('titleblock', 'sheet'):
                self.assertTrue(job.get('VerifyReopen'))
                Path(job['Output']).write_bytes(b'cleaned')
                return {'reopenVerified': True, 'validation': {'modelEntities': 1, 'paperEntities': 1, 'externalReferences': 0}}
            if op == 'remove-titleblock-marks':
                Path(job['Output']).write_bytes(b'unmarked')
                return {'removed': []}
            return {}

        result = self.run_job(worker)
        self.assertEqual('success', result['status'])
        self.assertNotIn('verify', self.calls)
        self.assertNotIn('verify-media', self.calls)
        self.assertNotIn('verify-proxies', self.calls)

    def test_cancellation_during_delivery_removes_incomplete_folder(self):
        cancel_event = threading.Event()
        original_copy2 = shutil.copy2
        delivered_copy_seen = False

        def cancel_during_delivery(src, dst, *args, **kwargs):
            nonlocal delivered_copy_seen
            if '.incomplete-' in str(dst) and not delivered_copy_seen:
                delivered_copy_seen = True
                cancel_event.set()
            return original_copy2(src, dst, *args, **kwargs)

        def worker(acad, dll, drawing, job, workspace):
            op = job['Operation']
            if op == 'scan':
                return {'files': [str(self.tb), str(self.sheet)], 'references': [], 'media': [],
                        'pdfs': [], 'images': [], 'proxies': []}
            if op == 'plot-review':
                return {'pages': [{'layout': 'E01', 'file': str(Path(job['Output']) / '0000.pdf')}]}
            if op in ('titleblock', 'sheet'):
                Path(job['Output']).write_bytes(b'cleaned')
                return {'reopenVerified': True, 'validation': {'modelEntities': 1, 'paperEntities': 1, 'externalReferences': 0}}
            if op == 'remove-titleblock-marks':
                Path(job['Output']).write_bytes(b'unmarked')
                return {'removed': []}
            return {}

        with patch.object(clean.shutil, 'copy2', side_effect=cancel_during_delivery):
            with self.assertRaises(clean.CancelledError):
                clean.run(self.root, self.selection, 'acad.exe', worker=worker, dll='test.dll',
                          max_workers=1, cancel_event=cancel_event)
        self.assertTrue(delivered_copy_seen)
        cleaned_root = self.root / 'Cleaned CAD'
        leftovers = list(cleaned_root.glob('.incomplete-*')) if cleaned_root.exists() else []
        self.assertEqual([], leftovers)


if __name__ == '__main__':
    unittest.main()
