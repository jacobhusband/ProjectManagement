"""Three-way (or two-way fast) plotted comparison: originals, approved mark removal, cleaned output."""
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
import io
import json
import os
from pathlib import Path
import sys

from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject
from PIL import Image, ImageChops

import pdf_engine

try:
    import numpy as np
except ImportError:  # pragma: no cover - numpy is in requirements.txt, fallback kept for safety
    np = None


class ComparisonCancelledError(RuntimeError):
    """Raised when a plotted PDF comparison is cancelled."""


def _render_rgb(pdf_path, dpi):
    image = pdf_engine.render_page_pil(pdf_path, page_index=0, dpi=dpi, grayscale=False)
    if np is not None:
        arr = np.asarray(image, dtype=np.uint8).copy()
        return arr, (image.width, image.height)
    return image, image.size


def _is_blank_white(rendered):
    if np is not None and isinstance(rendered, np.ndarray):
        return bool(np.all(rendered == 255))
    return ImageChops.invert(rendered).getbbox() is None


def _difference(left, right, tolerance, need_mask=False):
    if np is not None and isinstance(left, np.ndarray):
        diff = np.maximum(left, right) - np.minimum(left, right)
        mask = diff.max(axis=2) > tolerance
        changed = int(np.count_nonzero(mask))
        return (mask if need_mask else None), changed
    channels = ImageChops.difference(left, right).split()
    maximum = ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])
    mask = maximum.point(lambda value: 255 if value > tolerance else 0)
    return (mask if need_mask else None), mask.histogram()[255]


def _encode_overlay_png(mask):
    if np is not None and isinstance(mask, np.ndarray):
        height, width = mask.shape
        overlay_arr = np.zeros((height, width, 4), dtype=np.uint8)
        overlay_arr[..., 0] = 255
        overlay_arr[mask, 3] = 150
        overlay = Image.fromarray(overlay_arr, mode='RGBA')
    else:
        overlay = Image.new('RGBA', mask.size, (255, 0, 0, 0))
        overlay.putalpha(mask.point(lambda value: 150 if value else 0))
    stream = io.BytesIO()
    overlay.save(stream, format='PNG', compress_level=1)
    return stream.getvalue()


def _compare_single_sheet_worker(args):
    """Picklable top-level entry point for ProcessPoolExecutor (bypasses MuPDF's global render lock)."""
    index, key, file_paths, has_originals, dpi, tolerance = args
    return _compare_single_sheet(index, key, file_paths, has_originals, dpi, tolerance, None)


def _compare_single_sheet(index, key, file_paths, has_originals, dpi, tolerance, cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise ComparisonCancelledError('Clean Drawings cancelled.')
    readers = [PdfReader(str(path)) for path in file_paths]
    if any(len(r.pages) != 1 for r in readers):
        raise RuntimeError('Each layout plot must contain exactly one PDF page.')
    sizes = []
    for path in file_paths:
        w, h = pdf_engine.get_page_dimensions(path, 0)
        sizes.append((round(w, 3), round(h, 3)))
    if len(set(sizes)) != 1:
        raise RuntimeError(f'PDF page size changed: {key}')
    if sizes[0][0] * sizes[0][1] * (dpi / 72) ** 2 > 40000000:
        raise RuntimeError('Review page exceeds the 40-million-pixel comparison limit.')
    rendered = []
    dims = []
    for path in file_paths:
        if cancel_event is not None and cancel_event.is_set():
            raise ComparisonCancelledError('Clean Drawings cancelled.')
        img, dim = _render_rgb(path, dpi)
        rendered.append(img)
        dims.append(dim)
    if len(set(dims)) != 1:
        raise RuntimeError(f'PDF raster dimensions changed: {key}')
    if _is_blank_white(rendered[0]):
        label = 'Original' if has_originals else 'Reference'
        raise RuntimeError(f'{label} layout plotted blank; refusing to certify a blank comparison: {key}')
    if has_originals:
        orig_img, ref_img, clean_img = rendered
        mask, changed = _difference(ref_img, clean_img, tolerance, need_mask=True)
        _, total_changed = _difference(orig_img, clean_img, tolerance, need_mask=False)
        _, intentional = _difference(orig_img, ref_img, tolerance, need_mask=False)
    else:
        ref_img, clean_img = rendered
        mask, changed = _difference(ref_img, clean_img, tolerance, need_mask=True)
        total_changed = None
        intentional = None
    pixels = dims[0][0] * dims[0][1]
    overlay_png = _encode_overlay_png(mask) if changed else None
    record = {
        'drawing': key[0],
        'layout': key[1],
        'page': index,
        'status': 'review_required' if changed else 'match_within_tolerance',
        'unexpectedPixels': changed,
        'unexpectedPercent': round(100 * changed / pixels, 6),
        'originalToCleanedPixels': total_changed,
        'intentionalRemovalPixels': intentional,
        }
    return {'index': index, 'key': key, 'size': sizes[0], 'record': record, 'overlayPng': overlay_png}


def compare_sets(originals, reference, cleaned, output, notify=lambda message: None, dpi=144, tolerance=24,
                 max_workers=None, cancel_event=None):
    """Pair by DWG/layout identity, never by coincidental PDF page order.

    No area is masked out. Expected removals have their own independently plotted
    reference. Any other pixel difference above the color tolerance needs review.
    Pass ``originals=None`` for fast two-way (Reference vs. Cleaned) comparison.
    """
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    has_originals = originals is not None

    def indexed(records):
        values = {(r['drawing'], r['layout']): r for r in records}
        if len(values) != len(records):
            raise RuntimeError('Duplicate drawing/layout in PDF comparison.')
        return values

    input_sets = (originals, reference, cleaned) if has_originals else (reference, cleaned)
    groups = [indexed(records) for records in input_sets]
    if not groups[0] or any(set(group) != set(groups[0]) for group in groups[1:]):
        raise RuntimeError('Original/reference/cleaned PDF layout lists do not match.')

    keys = list(groups[0])
    names = (
        ('Original Set.pdf', 'Reference - stamps removed.pdf', 'Cleaned Set.pdf')
        if has_originals
        else ('Reference - stamps removed.pdf', 'Cleaned Set.pdf')
    )
    # PyMuPDF holds a global mutex during get_pixmap() across Python threads, so
    # multiple sheets render serially in a ThreadPoolExecutor. ProcessPoolExecutor
    # gives each worker its own MuPDF context (~6-10x faster on multi-sheet sets).
    # Cap workers at 6 to keep peak uncompressed RGB memory bounded on 36x48 sheets.
    if max_workers is None:
        worker_count = min(6, max(1, os.cpu_count() or 2), len(keys))
    else:
        worker_count = max(1, min(int(max_workers), len(keys)))

    sheet_results = [None] * len(keys)
    if worker_count <= 1:
        for idx, key in enumerate(keys):
            notify(f'Comparing plotted sheet {idx + 1} of {len(keys)}: {key[0]} / {key[1]}')
            file_paths = [group[key]['file'] for group in groups]
            sheet_results[idx] = _compare_single_sheet(
                idx + 1, key, file_paths, has_originals, dpi, tolerance, cancel_event
            )
    else:
        completed = 0
        tasks = [
            (idx + 1, key, [group[key]['file'] for group in groups], has_originals, dpi, tolerance)
            for idx, key in enumerate(keys)
        ]
        use_processes = not getattr(sys, 'frozen', False) or getattr(sys, '_MEIPASS', None) is not None
        ran_in_processes = False
        if use_processes:
            try:
                executor = ProcessPoolExecutor(max_workers=worker_count)
            except Exception:
                executor = None
            if executor is not None:
                ran_in_processes = True
                try:
                    futures = {
                        executor.submit(_compare_single_sheet_worker, task): (task[0] - 1, task[1])
                        for task in tasks
                    }
                    pending = set(futures)
                    while pending:
                        if cancel_event is not None and cancel_event.is_set():
                            for rem in pending:
                                rem.cancel()
                            raise ComparisonCancelledError('Clean Drawings cancelled.')
                        done, pending = wait(
                            pending,
                            timeout=0.25 if cancel_event is not None else None,
                            return_when=FIRST_COMPLETED,
                        )
                        for future in done:
                            if cancel_event is not None and cancel_event.is_set():
                                for rem in pending:
                                    rem.cancel()
                                raise ComparisonCancelledError('Clean Drawings cancelled.')
                            idx, key = futures[future]
                            sheet_results[idx] = future.result()
                            completed += 1
                            notify(f'Comparing plotted sheet {completed} of {len(keys)}: {key[0]} / {key[1]}')
                except BaseException:
                    for proc in list(getattr(executor, '_processes', {}).values()):
                        try:
                            proc.terminate()
                        except Exception:
                            pass
                    executor.shutdown(wait=False, cancel_futures=True)
                    raise
                else:
                    executor.shutdown(wait=True)
        if not ran_in_processes:
            for task in tasks:
                idx = task[0] - 1
                key = task[1]
                sheet_results[idx] = _compare_single_sheet(
                    task[0], task[1], task[2], task[3], task[4], task[5], cancel_event,
                )
                completed += 1
                notify(f'Comparing plotted sheet {completed} of {len(keys)}: {key[0]} / {key[1]}')

    merged = [PdfWriter() for _ in names]
    comparison = PdfWriter()
    records = []
    cleaned_group_idx = len(groups) - 1
    for item in sheet_results:
        if cancel_event is not None and cancel_event.is_set():
            raise ComparisonCancelledError('Clean Drawings cancelled.')
        index = item['index']
        key = item['key']
        width, height = item['size']
        record = item['record']
        changed = record['unexpectedPixels']
        records.append(record)
        for target, group in zip(merged, groups):
            reader = PdfReader(str(group[key]['file']))
            target.add_page(reader.pages[0])
            pdf_engine.normalize_page_rotation(target.pages[-1])

        clean_reader = PdfReader(str(groups[cleaned_group_idx][key]['file']))
        comparison.add_page(clean_reader.pages[0])
        comp_page = comparison.pages[-1]
        pdf_engine.normalize_page_rotation(comp_page)
        box = comp_page.mediabox
        x0, y0, x1, y1 = float(box.left), float(box.bottom), float(box.right), float(box.top)
        new_h = (y1 - y0) + 40.0
        comp_page.mediabox = RectangleObject((x0, y0, x1, y0 + new_h))
        comp_page.cropbox = comp_page.mediabox
        comp_w = x1 - x0
        header1 = pdf_engine.make_label_overlay_page(
            comp_w, new_h, (6, 2, comp_w - 6, 18),
            f'{index}: {key[0]} / {key[1]}', font_size=9,
            bg_rgb=(1, 1, 1), border_rgb=None, text_rgb=(0.08, 0.08, 0.08),
            pad_x=6, baseline_offset_from_bottom=4,
        )
        comp_page.merge_page(header1)
        header2 = pdf_engine.make_label_overlay_page(
            comp_w, new_h, (6, 18, comp_w - 6, 36),
            f'{record["status"]}: {changed:,} unexpected pixels. Red = changes beyond stamp/signature and revision cloud/delta removal.',
            font_size=9, bg_rgb=(1, 1, 1), border_rgb=None, text_rgb=(0.08, 0.08, 0.08),
            pad_x=6, baseline_offset_from_bottom=5,
        )
        comp_page.merge_page(header2)
        if item['overlayPng'] is not None:
            ov = pdf_engine.make_rgba_png_overlay_page(
                comp_w, new_h, item['overlayPng'], (0, 40, width, height + 40),
            )
            comp_page.merge_page(ov)

    for p_idx, key in enumerate(keys):
        title = f'{key[0]} / {key[1]}'
        for writer in merged:
            writer.add_outline_item(title, p_idx)
    for name, writer in zip(names, merged):
        with open(output / name, 'wb') as fh:
            writer.write(fh)
    with open(output / 'Comparison.pdf', 'wb') as fh:
        comparison.write(fh)

    method = (
        'Original-to-cleaned differences and reference-to-cleaned differences. Reference has only named titleblock stamps/signatures removed and revision cloud/delta layers frozen, as sheet cleanup does. No excluded regions.'
        if has_originals
        else 'Two-way reference-to-cleaned differences (Original plot pass skipped). Reference has only named titleblock stamps/signatures removed and revision cloud/delta layers frozen, as sheet cleanup does. No excluded regions.'
    )
    report = {
        'status': 'review_required' if any(r['unexpectedPixels'] for r in records) else 'match_within_tolerance',
        'dpi': dpi,
        'channelTolerance': tolerance,
        'pages': records,
        'method': method,
        'limitation': 'A rendered comparison at finite resolution/tolerance is not proof of CAD or engineering equivalence. Review highlighted differences; fonts and native PDF import can affect rendering.',
    }
    (output / 'comparison.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    return report
