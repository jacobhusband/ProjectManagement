"""Three-way (or two-way fast) plotted comparison: originals, approved mark removal, cleaned output."""
from concurrent.futures import ProcessPoolExecutor, as_completed
import io
import json
import os
from pathlib import Path
import sys

import pymupdf as fitz
from PIL import Image, ImageChops

try:
    import numpy as np
except ImportError:  # pragma: no cover - numpy is in requirements.txt, fallback kept for safety
    np = None


class ComparisonCancelledError(RuntimeError):
    """Raised when a plotted PDF comparison is cancelled."""


def _render_rgb(page, dpi):
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
    if np is not None:
        # Copy out of pixmap buffer so the pixmap can be freed immediately.
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape((pix.height, pix.width, 3)).copy()
        return arr, (pix.width, pix.height)
    image = Image.frombytes('RGB', (pix.width, pix.height), pix.samples)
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
    documents = [fitz.open(path) for path in file_paths]
    try:
        if any(len(doc) != 1 for doc in documents):
            raise RuntimeError('Each layout plot must contain exactly one PDF page.')
        # AutoCAD encodes landscape via /Rotate. Normalize the page contents
        # before measuring/rendering, otherwise vector pages and pixel overlays turn differently.
        for document in documents:
            document[0].remove_rotation()
        sizes = [(round(doc[0].rect.width, 3), round(doc[0].rect.height, 3)) for doc in documents]
        if len(set(sizes)) != 1:
            raise RuntimeError(f'PDF page size changed: {key}')
        if sizes[0][0] * sizes[0][1] * (dpi / 72) ** 2 > 40000000:
            raise RuntimeError('Review page exceeds the 40-million-pixel comparison limit.')
        rendered = []
        dims = []
        for doc in documents:
            if cancel_event is not None and cancel_event.is_set():
                raise ComparisonCancelledError('Clean Drawings cancelled.')
            img, dim = _render_rgb(doc[0], dpi)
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
    finally:
        for document in documents:
            document.close()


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
                    for future in as_completed(futures):
                        if cancel_event is not None and cancel_event.is_set():
                            for pending in futures:
                                pending.cancel()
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

    merged = [fitz.open() for _ in names]
    comparison = fitz.open()
    records = []
    try:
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
            documents = [fitz.open(group[key]['file']) for group in groups]
            try:
                for document in documents:
                    document[0].remove_rotation()
                for target, source in zip(merged, documents):
                    target.insert_pdf(source)
                comparison.insert_pdf(documents[cleaned_group_idx])
                page = comparison[-1]
                mediabox = page.mediabox
                page.set_mediabox(fitz.Rect(mediabox.x0, mediabox.y0, mediabox.x1, mediabox.y1 + 40))
                page.set_cropbox(page.mediabox)
                page.insert_text((12, 15), f'{index}: {key[0]} / {key[1]}', fontsize=9)
                page.insert_text(
                    (12, 29),
                    f'{record["status"]}: {changed:,} unexpected pixels. Red = changes beyond stamp/signature and revision cloud/delta removal.',
                    fontsize=9,
                )
                rectangle = fitz.Rect(0, 40, width, height + 40)
                if item['overlayPng'] is not None:
                    page.insert_image(rectangle, stream=item['overlayPng'])
            finally:
                for document in documents:
                    document.close()

        toc = [[1, f'{key[0]} / {key[1]}', i] for i, key in enumerate(keys, 1)]
        for name, document in zip(names, merged):
            document.set_toc(toc)
            document.save(output / name, garbage=2, deflate=True)
        comparison.save(output / 'Comparison.pdf', garbage=2, deflate=True)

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
    finally:
        for document in merged:
            document.close()
        comparison.close()
