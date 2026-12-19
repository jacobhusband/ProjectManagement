import tempfile
import threading
import unittest
from pathlib import Path

import pypdf
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject
import pdf_engine
from clean_review import ComparisonCancelledError, compare_sets


def _write_test_pdf(path, width=300, height=200, text='', rects=(), rotation=0):
    writer = pypdf.PdfWriter()
    page = pypdf.PageObject.create_blank_page(width=width, height=height)
    ops = ['q']
    for (x0, y0, x1, y1), (r, g, b) in rects:
        # Convert top-left coords to PDF bottom-left coords.
        ops.append(f'{r} {g} {b} rg {x0} {height - y1} {x1 - x0} {y1 - y0} re f')
    if text:
        font = writer._add_object(DictionaryObject({
            NameObject('/Type'): NameObject('/Font'),
            NameObject('/Subtype'): NameObject('/Type1'),
            NameObject('/BaseFont'): NameObject('/Helvetica'),
        }))
        page[NameObject('/Resources')] = DictionaryObject({
            NameObject('/Font'): DictionaryObject({NameObject('/F1'): font}),
        })
        safe = text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
        ops.append(f'0 0 0 rg BT /F1 11 Tf 20 {height - 30} Td ({safe}) Tj ET')
    ops.append('Q')
    stream = DecodedStreamObject()
    stream.set_data('\n'.join(ops).encode('latin-1'))
    page[NameObject('/Contents')] = writer._add_object(stream)
    if rotation:
        page[NameObject('/Rotate')] = NumberObject(rotation)
    writer.add_page(page)
    with open(path, 'wb') as fh:
        writer.write(fh)


class PdfComparisonTests(unittest.TestCase):
    def test_intentional_removal_allowed_but_other_changes_highlighted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            def fixture(name, stamp, extra=False):
                path = root / name
                rects = []
                if stamp:
                    rects.append(((200, 130, 260, 180), (0, 0, 1)))
                if extra:
                    rects.append(((30, 70, 80, 100), (1, 0, 0)))
                _write_test_pdf(path, width=300, height=200, text='KEEP THIS TEXT', rects=rects, rotation=270)
                return [{'drawing': 'E01.dwg', 'layout': 'E01', 'file': str(path)}]
            original = fixture('original.pdf', True)
            reference = fixture('reference.pdf', False)
            cleaned = fixture('clean.pdf', False)
            report = compare_sets(original, reference, cleaned, root / 'match')
            self.assertEqual('match_within_tolerance', report['status'])
            self.assertGreater(report['pages'][0]['intentionalRemovalPixels'], 0)
            altered = fixture('changed.pdf', False, True)
            report = compare_sets(original, reference, altered, root / 'review')
            self.assertEqual('review_required', report['status'])
            self.assertGreater(report['pages'][0]['unexpectedPixels'], 0)
            reader = pypdf.PdfReader(str(root / 'review/Comparison.pdf'))
            self.assertEqual(1, len(reader.pages))
            self.assertIn('review_required', pdf_engine.extract_page_text(root / 'review/Comparison.pdf', 0))
            self.assertTrue(reader.pages[0].images)
            with self.assertRaisesRegex(RuntimeError, 'layout lists'):
                compare_sets(original, reference, [], root / 'missing')

    def test_two_way_fast_comparison_without_originals(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            def fixture(name, extra=False):
                path = root / name
                rects = [((30, 70, 80, 100), (1, 0, 0))] if extra else []
                _write_test_pdf(path, width=300, height=200, text='KEEP THIS TEXT', rects=rects)
                return [{'drawing': 'E01.dwg', 'layout': 'E01', 'file': str(path)}]
            reference = fixture('ref.pdf', False)
            cleaned = fixture('clean.pdf', False)
            report = compare_sets(None, reference, cleaned, root / 'match')
            self.assertEqual('match_within_tolerance', report['status'])
            self.assertIsNone(report['pages'][0]['intentionalRemovalPixels'])
            self.assertFalse((root / 'match' / 'Original Set.pdf').exists())
            self.assertTrue((root / 'match' / 'Reference - stamps removed.pdf').exists())
            self.assertTrue((root / 'match' / 'Cleaned Set.pdf').exists())
            self.assertTrue((root / 'match' / 'Comparison.pdf').exists())
            altered = fixture('changed.pdf', True)
            report2 = compare_sets(None, reference, altered, root / 'review')
            self.assertEqual('review_required', report2['status'])
            self.assertGreater(report2['pages'][0]['unexpectedPixels'], 0)

    def test_parallel_comparison_honors_cancel_event(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            reference, cleaned = [], []
            for idx in range(2):
                for label, target in (('ref', reference), ('clean', cleaned)):
                    path = root / f'{label}_{idx}.pdf'
                    _write_test_pdf(path, width=300, height=200, text=f'SHEET {idx}')
                    target.append({'drawing': f'E0{idx + 1}.dwg', 'layout': f'E0{idx + 1}', 'file': str(path)})
            cancel_event = threading.Event()
            cancel_event.set()
            with self.assertRaises(ComparisonCancelledError):
                compare_sets(None, reference, cleaned, root / 'cancelled', max_workers=2, cancel_event=cancel_event)


if __name__ == '__main__':
    unittest.main()
