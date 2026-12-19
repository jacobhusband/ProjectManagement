"""Headless cleanup orchestration. Originals are read/copied, never opened for saving."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime
import hashlib
import heapq
import json
import math
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid

import pdf_engine
from clean_cache import (
    StageCache,
    build_dependency_hashes,
    compute_environment_signature,
    default_cache_dir,
    make_key,
)
from clean_review import ComparisonCancelledError, compare_sets

_run_lock = threading.Lock()
WORKER_DLL = 'AutoCADCommands.CleanCADCommands.dll'
BUNDLED_WORKER_DIR = Path(__file__).resolve().parent / 'scripts' / 'CleanCAD-bin'
DEFAULT_MAX_WORKERS = min(6, max(2, (os.cpu_count() or 4) // 2))


class CancelledError(RuntimeError):
    """Raised when a Clean Drawings preview or run is cancelled by the user."""


def _check_cancelled(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError('Clean Drawings cancelled.')


def _resolve_max_workers(max_workers=None):
    if max_workers is not None:
        return max(1, int(max_workers))
    env_value = os.environ.get('ACIES_CLEAN_WORKERS', '').strip()
    if env_value.isdigit() and int(env_value) >= 1:
        return int(env_value)
    return DEFAULT_MAX_WORKERS


def _run_parallel(items, fn, max_workers, cancel_event=None, abort_event=None):
    """Run fn(index, item) across items in parallel while preserving input order.

    If any item fails or cancel_event is triggered, abort_event (when provided) is
    set so sibling workers exit promptly instead of grinding through remaining work.
    """
    items = list(items)
    if not items:
        return []
    if max_workers <= 1 or len(items) == 1:
        results = []
        for idx, item in enumerate(items):
            _check_cancelled(cancel_event)
            results.append(fn(idx, item))
        return results

    results = [None] * len(items)
    first_error = None
    with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as executor:
        futures = {}
        for idx, item in enumerate(items):
            if cancel_event is not None and cancel_event.is_set():
                first_error = CancelledError('Clean Drawings cancelled.')
                if abort_event is not None:
                    abort_event.set()
                break
            futures[executor.submit(fn, idx, item)] = idx
        if first_error is not None:
            for fut in futures:
                fut.cancel()
        else:
            for fut in as_completed(futures):
                idx = futures[fut]
                try:
                    results[idx] = fut.result()
                except BaseException as exc:
                    if first_error is None:
                        first_error = exc
                        if abort_event is not None:
                            abort_event.set()
                        for pending in futures:
                            pending.cancel()
    if first_error is not None:
        raise first_error
    return results


def _verify_sources_unchanged(fingerprints, source_stats=None, full_hash=False, max_workers=4, cancel_event=None):
    """Verify staged source files have not changed on disk.

    Mid-run checks (full_hash=False) use stat (mtime_ns, size) and only hash files
    whose metadata changed, catching edits in milliseconds instead of waiting until
    the end of the batch. Final delivery still runs full SHA-256 verification.
    """
    items = list(fingerprints.items())
    if not items:
        return

    def check_one(_, pair):
        _check_cancelled(cancel_event)
        source, digest = pair
        if not full_hash and source_stats is not None and source in source_stats:
            try:
                st = os.stat(source)
                if (st.st_mtime_ns, st.st_size) == source_stats[source]:
                    return
            except OSError:
                raise RuntimeError(f'Source changed during processing. Run again: {source}')
        try:
            current = _file_hash(source)
        except OSError:
            raise RuntimeError(f'Source changed during processing. Run again: {source}')
        if current != digest:
            raise RuntimeError(f'Source changed during processing. Run again: {source}')

    _run_parallel(items, check_one, max_workers=max_workers if len(items) > 1 else 1, cancel_event=cancel_event)


def _titleblock_name(path):
    return bool(re.search(r'(?:^|[^a-z0-9])(?:tb|tblk|tblock|titleblock|title|border)(?:$|[^a-z0-9])', Path(path).stem, re.IGNORECASE))


def _rank_titleblocks(result):
    detected = set(result.get('detectedTitleblocks', []))
    likely = [p for p in result['titleblocks'] if p in detected and _titleblock_name(p)]
    result['recommendedTitleblock'] = likely[0] if len(likely) == 1 else None
    result['titleblocks'].sort(key=lambda p: (not (p in detected and _titleblock_name(p)), p not in detected, not _titleblock_name(p), p.casefold()))


def _file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _inside(path, root, resolved_root=None):
    try:
        target_root = resolved_root if resolved_root is not None else Path(root).resolve()
        Path(path).resolve().relative_to(target_root)
        return True
    except ValueError:
        return False


def _find_titleblock_candidates(root):
    xrefs = [p for p in root.iterdir() if p.is_dir() and p.name.lower() in ('xref', 'xrefs')]
    candidates = sorted(
        p for folder in xrefs for p in folder.rglob('*')
        if p.is_file() and p.suffix.lower() == '.dwg' and _inside(p, root, resolved_root=root)
    )
    candidates.sort(key=lambda p: (not _titleblock_name(p), str(p)))
    return candidates


DISCIPLINES = ('Electrical', 'Mechanical', 'Plumbing')


def _normalize_discipline(discipline):
    lookup = {name.casefold(): name for name in DISCIPLINES}
    return lookup.get(str(discipline or '').strip().casefold(), 'Electrical')


def _discipline_folder(root, discipline, discipline_folder=None):
    """The discipline's drawing folder inside the project, or None.

    A folder resolved by the app (for example one confirmed in the AutoCAD ribbon)
    is used when it is inside the project; otherwise the child folder named for
    the discipline.
    """
    if discipline_folder:
        try:
            folder = Path(discipline_folder).resolve(strict=True)
        except OSError:
            folder = None
        if folder is not None and folder.is_dir() and folder != root and _inside(folder, root, resolved_root=root):
            return folder
    name = discipline.casefold()
    return next((p for p in root.iterdir() if p.is_dir() and p.name.casefold() == name), None)


_STANDARD_SHEET_SIZES = ((22, 34), (24, 36), (30, 42), (36, 48))
_MAX_PDF_SIZE_BYTES = 150 * 1024 * 1024
_MAX_PDF_PAGES_TO_SCAN = 100
_MAX_PDFS_TO_INSPECT = 5
_MAX_PDF_SCAN_DEPTH = 4
_MAX_SUBDIRS_TO_VISIT = 12
_ISSUE_DATE_RE = re.compile(r'(?<!\d)(\d{4})([.\-_ ])(\d{1,2})\2(\d{1,2})(?!\d)')
_SHEET_PREFIX_RE = re.compile(r'^[empgacs]-?\d{1,3}(?:[.\-_]\d+)?(?:$|[\s\-_])', re.IGNORECASE)
_DISCIPLINE_TOKENS = {
    'Electrical': frozenset({'electrical', 'elec'}),
    'Mechanical': frozenset({'mechanical', 'mech', 'hvac'}),
    'Plumbing': frozenset({'plumbing', 'plbg', 'plumb'}),
}
_COMBINED_DISCIPLINE_TOKENS = {
    'Electrical': frozenset({'mep', 'mepf'}),
    'Mechanical': frozenset({'mep', 'mepf', 'mp'}),
    'Plumbing': frozenset({'mep', 'mepf', 'mp'}),
}
_NON_DRAWING_DIR_NAMES = frozenset({
    'cad', 'archive', 'archived', 'old', 'superseded', 'forms',
    'calculations', 'calcs', 'specs', 'specifications', 'transmittals',
    'correspondence', 'energy forms', 'title 24', 'product literature',
    'cutsheets', 'cut sheets',
})
_NON_DRAWING_KEYWORDS = (
    'permit appl', 'application', 'transmittal', 'calculation', 'load calc',
    'title 24', 'title24', 't24', 'comcheck', 'energy form', 'energy compliance',
    'panel schedule', 'specification', 'narrative', 'invoice', 'proposal',
    'cutsheet', 'cut sheet', 'checklist', 'letter', 'memo',
)


def _parse_issue_date(name):
    match = _ISSUE_DATE_RE.search(str(name or '').strip())
    if not match:
        return None
    year, month, day = int(match.group(1)), int(match.group(3)), int(match.group(4))
    if not 1990 <= year <= 2100:
        return None
    try:
        return datetime(year, month, day).toordinal()
    except ValueError:
        return None


def _is_non_drawing_dir(name):
    low = str(name or '').strip().lower()
    return (
        low.startswith('_')
        or low in _NON_DRAWING_DIR_NAMES
        or 'permit appl' in low
        or 'application form' in low
    )


def _is_non_drawing_pdf(stem):
    normalized = re.sub(r'[_\-.]+', ' ', str(stem or '').lower())
    return any(kw in normalized for kw in _NON_DRAWING_KEYWORDS)


def _discipline_flags(name, discipline):
    tokens = set(re.findall(r'[a-z0-9]+', str(name or '').lower()))
    active_tokens = _DISCIPLINE_TOKENS.get(discipline, frozenset())
    combined_tokens = _COMBINED_DISCIPLINE_TOKENS.get(discipline, frozenset())
    other_tokens = frozenset().union(*(v for k, v in _DISCIPLINE_TOKENS.items() if k != discipline))
    return (
        bool(tokens & active_tokens),
        bool(tokens & combined_tokens),
        bool(tokens & other_tokens),
    )


def _is_single_sheet_pdf(stem):
    return bool(_SHEET_PREFIX_RE.match(str(stem or '').strip()))


def _read_pdf_sheet_sizes(pdf, root):
    dimensions = pdf_engine.get_pages_dimensions(pdf, max_pages=_MAX_PDF_PAGES_TO_SCAN)
    sizes = []
    seen = set()
    for index, (pw, ph) in enumerate(dimensions):
        width, height = round(pw / 72, 3), round(ph / 72, 3)
        short, long = sorted((width, height))
        if not any(abs(short - a) <= 0.5 and abs(long - b) <= 0.5
                   for a, b in _STANDARD_SHEET_SIZES):
            continue
        if (width, height) in seen:
            continue
        seen.add((width, height))
        sizes.append({'pdf': str(pdf.relative_to(root)), 'page': index + 1,
                      'width': width, 'height': height})
    return sizes


def _discover_pdf_sizes(root, folder, discipline, notify=lambda message: None, cancel_event=None):
    notify('Finding published PDFs and checksets…')
    heap = []
    visited_dirs = set()
    inspected_paths = set()

    def scan_dir(dir_path, depth, inherited_date, is_published,
                 parent_non_drawing, parent_active_disc, parent_other_disc):
        _check_cancelled(cancel_event)
        try:
            with os.scandir(dir_path) as it:
                for entry in it:
                    _check_cancelled(cancel_event)
                    try:
                        is_dir = entry.is_dir()
                        is_file = False if is_dir else entry.is_file()
                        if not is_dir and not is_file:
                            continue
                        st = entry.stat()
                    except OSError:
                        continue
                    entry_path = Path(entry.path)
                    mtime = st.st_mtime
                    if is_dir:
                        if depth >= _MAX_PDF_SCAN_DEPTH:
                            continue
                        own_date = _parse_issue_date(entry.name)
                        eff_date = own_date if own_date is not None else inherited_date
                        non_drawing = 1 if (parent_non_drawing or _is_non_drawing_dir(entry.name)) else 0
                        has_active, has_combined, has_other = _discipline_flags(entry.name, discipline)
                        other_disc = 1 if ((has_other or parent_other_disc) and not has_active and not has_combined) else 0
                        active_disc = 0 if (has_active or parent_active_disc) else 1
                        has_no_date = 0 if eff_date is not None else 1
                        day_key = eff_date if eff_date is not None else int(mtime // 86400)
                        key = (
                            non_drawing,
                            other_disc,
                            has_no_date,
                            -day_key,
                            0 if is_published else 1,
                            depth + 1,
                            active_disc,
                            0,
                            1,
                            -mtime,
                            0,
                            str(entry_path).casefold(),
                        )
                        payload = (
                            'dir',
                            entry_path,
                            depth + 1,
                            eff_date,
                            is_published,
                            bool(non_drawing),
                            active_disc == 0,
                            other_disc == 1,
                        )
                        heapq.heappush(heap, (key, payload))
                    elif entry.name.lower().endswith('.pdf'):
                        if not (0 < st.st_size <= _MAX_PDF_SIZE_BYTES):
                            continue
                        stem = entry_path.stem
                        own_date = _parse_issue_date(stem)
                        eff_date = own_date if own_date is not None else inherited_date
                        non_drawing = 1 if (parent_non_drawing or _is_non_drawing_pdf(stem)) else 0
                        has_active, has_combined, has_other = _discipline_flags(stem, discipline)
                        other_disc = 1 if ((has_other or parent_other_disc) and not has_active and not has_combined) else 0
                        active_disc = 0 if (has_active or parent_active_disc) else 1
                        single_sheet = 1 if _is_single_sheet_pdf(stem) else 0
                        has_no_date = 0 if eff_date is not None else 1
                        day_key = eff_date if eff_date is not None else int(mtime // 86400)
                        key = (
                            non_drawing,
                            other_disc,
                            has_no_date,
                            -day_key,
                            0 if is_published else 1,
                            depth,
                            active_disc,
                            single_sheet,
                            0,
                            -mtime,
                            -st.st_size,
                            str(entry_path).casefold(),
                        )
                        heapq.heappush(heap, (key, ('pdf', entry_path)))
        except OSError:
            return

    seeds = [
        (root / 'PDF', True),
        ((folder / 'Checkset') if folder else root / discipline / 'Checkset', False),
    ]
    for seed_dir, is_published in seeds:
        if not seed_dir.is_dir() or not _inside(seed_dir, root, resolved_root=root):
            continue
        try:
            resolved_dir = seed_dir.resolve()
        except OSError:
            continue
        dir_key = str(resolved_dir).casefold()
        if dir_key in visited_dirs:
            continue
        visited_dirs.add(dir_key)
        scan_dir(resolved_dir, 0, None, is_published, False, False, False)

    inspected = 0
    visited_subdirs = 0
    while heap and inspected < _MAX_PDFS_TO_INSPECT:
        _check_cancelled(cancel_event)
        _, payload = heapq.heappop(heap)
        kind = payload[0]
        if kind == 'dir':
            if visited_subdirs >= _MAX_SUBDIRS_TO_VISIT:
                continue
            _, dir_path, depth, eff_date, is_published, non_drawing, active_disc, other_disc = payload
            if not _inside(dir_path, root, resolved_root=root):
                continue
            try:
                resolved_dir = dir_path.resolve()
            except OSError:
                continue
            dir_key = str(resolved_dir).casefold()
            if dir_key in visited_dirs:
                continue
            visited_dirs.add(dir_key)
            visited_subdirs += 1
            scan_dir(resolved_dir, depth, eff_date, is_published, non_drawing, active_disc, other_disc)
        else:
            pdf_path = payload[1]
            if not _inside(pdf_path, root, resolved_root=root):
                continue
            try:
                resolved_pdf = pdf_path.resolve()
            except OSError:
                continue
            pdf_key = str(resolved_pdf).casefold()
            if pdf_key in inspected_paths:
                continue
            inspected_paths.add(pdf_key)
            inspected += 1
            notify(f'Reading PDF sheet sizes: {resolved_pdf.name}')
            try:
                sizes = _read_pdf_sheet_sizes(resolved_pdf, root)
            except Exception:
                continue
            if sizes:
                return sizes
    return []


def discover(project, notify=lambda message: None, discipline='Electrical', discipline_folder=None,
             cancel_event=None):
    _check_cancelled(cancel_event)
    discipline = _normalize_discipline(discipline)
    notify(f'Finding {discipline.lower()} drawings and titleblock candidates…')
    root = Path(project).resolve(strict=True)
    folder = _discipline_folder(root, discipline, discipline_folder)
    drawings = sorted(p for p in folder.glob('*') if p.is_file() and p.suffix.lower() == '.dwg') if folder else []
    candidates = _find_titleblock_candidates(root)
    sizes = _discover_pdf_sizes(root, folder, discipline, notify=notify, cancel_event=cancel_event)
    return {'project': str(root), 'drawings': [str(p.relative_to(root)) for p in drawings],
            'titleblocks': [str(p.relative_to(root)) for p in candidates], 'sizes': sizes,
            'discipline': discipline,
            'disciplineFolder': str(folder.relative_to(root)) if folder else ''}


def _pe_major_version(path):
    """Read the PE FileVersion major number (e.g. 25 for AutoCAD 2025) on Windows."""
    if os.name != 'nt':
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _VSFixedFileInfo(ctypes.Structure):
            _fields_ = [
                ('dwSignature', wintypes.DWORD),
                ('dwStrucVersion', wintypes.DWORD),
                ('dwFileVersionMS', wintypes.DWORD),
                ('dwFileVersionLS', wintypes.DWORD),
                ('dwProductVersionMS', wintypes.DWORD),
                ('dwProductVersionLS', wintypes.DWORD),
                ('dwFileFlagsMask', wintypes.DWORD),
                ('dwFileFlags', wintypes.DWORD),
                ('dwFileOS', wintypes.DWORD),
                ('dwFileType', wintypes.DWORD),
                ('dwFileSubtype', wintypes.DWORD),
                ('dwFileDateMS', wintypes.DWORD),
                ('dwFileDateLS', wintypes.DWORD),
            ]

        version = ctypes.windll.version
        file_str = str(path)
        size = version.GetFileVersionInfoSizeW(file_str, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(file_str, 0, size, buf):
            return None
        ptr = ctypes.c_void_p()
        length = wintypes.UINT()
        if not version.VerQueryValueW(buf, '\\', ctypes.byref(ptr), ctypes.byref(length)):
            return None
        if not ptr.value or length.value < ctypes.sizeof(_VSFixedFileInfo):
            return None
        info = _VSFixedFileInfo.from_address(ptr.value)
        if info.dwSignature != 0xFEEF04BD:
            return None
        return int(info.dwFileVersionMS >> 16)
    except Exception:
        return None


def plugin_for(acad, *, project_setup=False):
    acad = Path(acad)
    if acad.name.lower() != 'accoreconsole.exe' or not acad.is_file():
        raise ValueError('Select an installed AutoCAD Core Console in settings.')
    # AutoCAD 2025+ (file version 25.x) uses .NET 8; earlier supported releases use .NET Framework.
    major = _pe_major_version(acad)
    if major is not None and major > 0:
        framework = 'net8.0-windows' if major >= 25 else 'net48'
    else:
        match = re.search(r'20\d{2}', acad.parent.name) or re.search(r'20\d{2}', str(acad.parent))
        if not match:
            raise ValueError('Cannot determine the AutoCAD release from its installation path.')
        framework = 'net8.0-windows' if int(match.group()) >= 2025 else 'net48'
    # The app ships its own copy of the worker (build-config/fetch_clean_cad_worker.py),
    # so the AutoCAD plugin does not have to be installed. Source checkouts without that
    # copy fall back to an installed plugin.
    def compatible(path):
        if not path.is_file():
            return False
        if not project_setup:
            return True
        # The pinned release and newer local builds share a version number.
        # Check the operation names in the .NET user-string heap.
        data = path.read_bytes()
        return all(op.encode('utf-16-le') in data for op in ('setup-inspect', 'setup-apply'))

    bundled = BUNDLED_WORKER_DIR / framework / WORKER_DLL
    if compatible(bundled):
        return bundled
    plugins = Path(os.environ.get('APPDATA', '')) / 'Autodesk' / 'ApplicationPlugins'
    dll = plugins / 'AciesRibbon.bundle' / 'Contents' / framework / WORKER_DLL
    if compatible(dll):
        return dll
    if project_setup:
        raise FileNotFoundError('Start Project requires a CAD worker with setup-inspect and setup-apply support.')
    raise FileNotFoundError(
        'The Clean Drawings worker is missing from this installation. Reinstall the ACIES app, '
        'or run build-config/fetch_clean_cad_worker.py when running from source.')


def preview(project, acad, notify=lambda message: None, cancel_event=None,
            discipline='Electrical', discipline_folder=None):
    """Read actual paper-space references before asking the user to choose."""
    _check_cancelled(cancel_event)
    result = discover(project, notify=notify, discipline=discipline, discipline_folder=discipline_folder,
                      cancel_event=cancel_event)
    _check_cancelled(cancel_event)
    if not result['drawings'] or not result['titleblocks']:
        return result
    root = Path(result['project'])
    workspace = Path(tempfile.mkdtemp(prefix='acies-clean-preview-'))
    try:
        seed = workspace / 'seed.dwg'
        shutil.copy2(root / result['drawings'][0], seed)
        seed.chmod(stat.S_IREAD | stat.S_IWRITE)
        notify(f'Inspecting paper-space titleblock references in {len(result["drawings"])} drawing(s)…')
        scan = run_worker(acad, plugin_for(acad), seed,
                          {'Operation': 'scan', 'Files': [str(root / p) for p in result['drawings']],
                           'Catalog': [str(root / p) for p in result['titleblocks']]}, workspace,
                          notify=notify, cancel_event=cancel_event)
    except CancelledError:
        shutil.rmtree(workspace, ignore_errors=True)
        raise
    except Exception as exc:
        raise RuntimeError(f'{exc}\nInspection logs retained at: {workspace}') from exc
    else:
        try:
            shutil.rmtree(workspace)
        except OSError:
            result['inspectionWarning'] = f'Inspection files could not be removed: {workspace}'
    detected = {str(Path(p).resolve()).casefold() for p in scan.get('titleblocks', [])}
    result['detectedTitleblocks'] = [p for p in result['titleblocks'] if str((root / p).resolve()).casefold() in detected]
    _rank_titleblocks(result)
    result['media'] = scan.get('media', [])
    return result


def _remove_core_profile(name):
    if os.name != 'nt' or not re.fullmatch(r'AciesCore[0-9a-f]{32}', name):
        return
    import ctypes
    import winreg
    base = r'Software\AppDataLow\Software\Autodesk\AutoCAD'
    delete = ctypes.WinDLL('advapi32').RegDeleteTreeW
    delete.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as root:
        for index in range(winreg.QueryInfoKey(root)[0]):
            version = winreg.EnumKey(root, index)
            if not re.fullmatch(r'R\d+\.\d+', version):
                continue
            try:
                with winreg.OpenKey(root, version + '\\CoreUser\\' + name):
                    pass
                with winreg.OpenKey(root, version + '\\CoreUser', 0,
                                    winreg.KEY_READ | winreg.KEY_WRITE | 0x10000) as parent:  # DELETE
                    error = delete(int(parent), name)
                    if error and error != 2:
                        raise ctypes.WinError(error)
            except FileNotFoundError:
                continue


@contextmanager
def _worker_profile(name, notify, cleanup_threads=None):
    # /isolate stores a registry tree separately from its temporary files.
    # AutoCAD copies thousands of profile files into the temp folder; renaming
    # the folder atomically and deleting it on a background thread avoids
    # stalling the next Core Console launch for 5-6 seconds per invocation.
    profile = tempfile.mkdtemp(prefix='acies-core-')
    try:
        yield profile
    finally:
        try:
            _remove_core_profile(name)
        except FileNotFoundError:
            pass
        except OSError as exc:
            notify(f'Could not remove temporary AutoCAD profile {name}: {exc}')
        if os.path.exists(profile):
            try:
                with os.scandir(profile) as entries:
                    is_empty = next(entries, None) is None
            except OSError:
                is_empty = False
            if is_empty:
                try:
                    os.rmdir(profile)
                except OSError:
                    shutil.rmtree(profile, ignore_errors=True)
            else:
                trash = f'{profile}.cleanup-{uuid.uuid4().hex[:8]}'
                try:
                    os.rename(profile, trash)
                except OSError:
                    shutil.rmtree(profile, ignore_errors=True)
                else:
                    cleaner = threading.Thread(
                        target=shutil.rmtree,
                        args=(trash,),
                        kwargs={'ignore_errors': True},
                        daemon=True,
                    )
                    cleaner.start()
                    if cleanup_threads is not None:
                        cleanup_threads.append(cleaner)


def run_worker(acad, dll, drawing, job, workspace, timeout=300, notify=lambda message: None,
               cancel_event=None, cleanup_threads=None):
    _check_cancelled(cancel_event)
    token = uuid.uuid4().hex
    folder = Path(workspace) / 'jobs' / token
    folder.mkdir(parents=True)
    request, result = folder / 'request.json', folder / 'result.json'
    job = dict(job, ResultPath=str(result))
    align_guides = job.pop('AlignTitleblockGuides', False) and job['Operation'] == 'setup-apply'
    border = job.pop('ElectricalBorder', '') if job['Operation'] == 'setup-apply' else ''
    check_grid = align_guides or bool(border)
    request.write_text(json.dumps(job), encoding='utf-8')
    script = folder / 'run.scr'
    # Paths are SCR arguments, not shell code. Reject line/quote injection.
    plugins = [dll]
    if check_grid:
        plugins.append(BUNDLED_WORKER_DIR.parent / 'SheetSetup-bin' / Path(dll).parent.name / 'SheetSetup.dll')
    if any(c in str(path) for path in plugins for c in '\r\n"'):
        raise ValueError('Invalid plugin path.')
    script_encoding = 'mbcs' if os.name == 'nt' else 'utf-8'
    script.write_text('(setq aciesCleanSecure (getvar "SECURELOAD"))\n'
                      '(setvar "SECURELOAD" 0)\n' +
                      ''.join(f'_.NETLOAD\n"{path}"\n' for path in plugins) +
                      '(setvar "SECURELOAD" aciesCleanSecure)\n'
                      'ACIESCLEANJOB\n' + ('ACIESALIGNGUIDES\n' if check_grid else '') +
                      '_.QUIT\n_Y\n', encoding=script_encoding)
    env = dict(os.environ, ACIES_CLEAN_JOB=str(request))
    if check_grid:
        grid_result = folder / 'grid.json'
        env.update(ACIES_GRID_RESULT=str(grid_result), ACIES_GRID_LAYOUT=job['Setup']['TargetLayoutName'],
                   ACIES_GRID_PLAN='1' if align_guides else '0', ACIES_GRID_BORDER=border)
    profile_name = 'AciesCore' + token
    log_path = folder / 'worker.log'
    stage = {'scan': 'reference inspection', 'prepare': 'reference preparation',
             'validate-titleblock': 'titleblock boundary check',
             'plot-review': 'review PDF plotting', 'remove-titleblock-marks': 'titleblock stamp/signature removal',
             'embed-media': 'PDF and image conversion', 'verify-media': 'embedded content validation',
             'titleblock': 'titleblock cleanup', 'sheet': 'sheet cleanup',
             'verify': 'saved drawing validation', 'strip-proxies': 'proxy object removal',
             'verify-proxies': 'proxy removal validation'}.get(job['Operation'], job['Operation'])
    poll_interval = 0.5 if cancel_event is not None else 5.0
    with _worker_profile(profile_name, notify, cleanup_threads=cleanup_threads) as profile, log_path.open('wb') as log:
        process = subprocess.Popen([str(acad), '/i', str(drawing), '/s', str(script), '/l', 'en-US',
                                    '/isolate', profile_name, profile],
                                   cwd=str(folder), env=env, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            started = time.monotonic()
            last_notify = started
            while True:
                _check_cancelled(cancel_event)
                now = time.monotonic()
                remaining = timeout - (now - started)
                if remaining <= 0:
                    raise RuntimeError(f'AutoCAD worker timed out; log: {folder / "worker.log"}')
                try:
                    code = process.wait(timeout=min(poll_interval, remaining))
                    break
                except subprocess.TimeoutExpired:
                    _check_cancelled(cancel_event)
                    now = time.monotonic()
                    if cancel_event is None or (now - last_notify) >= 5.0:
                        elapsed = int(now - started)
                        notify(f'AutoCAD {stage}: running ({elapsed}s elapsed)…')
                        last_notify = now
        except BaseException:
            process.kill()
            process.wait()
            raise
    if not result.is_file():
        with log_path.open('rb') as log:
            output = log.read(32768).replace(b'\x00', b'').decode('ascii', errors='replace')
        if "Can't isolate Acad registry keys" in output or 'when using the /isolate switch' in output:
            reason = 'AutoCAD could not create its isolated profile'
            if 'result=1450' in output:
                reason += ' (Windows error 1450, insufficient resources). Check for accumulated temporary AutoCAD registry profiles'
            raise RuntimeError(f'{reason}. Log: {log_path}')
        raise RuntimeError(f'Worker returned no result (exit {code}). Log: {log_path}')
    response = json.loads(result.read_text(encoding='utf-8-sig'))
    if code != 0 or not response.get('success'):
        raise RuntimeError(response.get('error') or f'Worker exited with code {code}; log: {folder / "worker.log"}')
    details = response.get('details', {})
    if check_grid:
        if not grid_result.is_file():
            raise RuntimeError(f'Titleblock guide check did not run. Log: {log_path}')
        grid = json.loads(grid_result.read_text(encoding='utf-8-sig'))
        if grid.get('error'):
            raise RuntimeError(f"Titleblock guide alignment failed: {grid['error']}")
        if grid.get('bounds') or grid.get('lettering'):
            os.replace(grid_result.with_suffix('.dwg'), job['Output'])
        if grid.get('lettering'):
            details['electricalBorder'] = Path(border).name
            details['lettering'] = grid['lettering']
            if grid.get('templateScale'):
                details['templateScale'] = grid['templateScale']
        if grid.get('bounds'):
            details['titleblockGuides'] = grid['bounds']
        if grid.get('plan'):
            for bar in details.get('viewTitleBars', []):
                bar['x'], bar['y'] = grid['notes' if bar['title'].upper() == 'NOTES' else 'plan']
    return details


def _selected(root, relative):
    path = (root / relative).resolve(strict=True)
    if not _inside(path, root) or path.suffix.lower() != '.dwg':
        raise ValueError('Select a DWG inside the project.')
    return path


def _canonicalize_scan(scan):
    """Use one filesystem identity for mapped drives, UNC paths and case aliases.

    Keep Path fields verbatim: the CAD worker uses those to detect edits to the
    saved references. Only graph identities (Owner/Resolved/files) are normalized.
    PDF/image attachments whose files no longer exist display nothing in AutoCAD;
    they move to missingMedia so the worker removes the broken reference instead.
    """
    cache = {}
    identities = {}
    def canonical(value):
        key = os.path.normcase(value)
        if key not in cache:
            resolved = str(Path(value).resolve(strict=True))
            cache[key] = identities.setdefault(os.path.normcase(resolved), resolved)
        return cache[key]

    result = dict(scan)
    result['files'] = list(dict.fromkeys(canonical(p) for p in scan['files']))
    missing = []
    for field, identity in (('references', 'Name'), ('pdfs', 'Handle'), ('images', 'Handle')):
        records = {}
        for original in scan.get(field, []):
            try:
                resolved = canonical(original['Resolved'])
            except FileNotFoundError:
                # Missing XREFs already stop the scan; only attachments can be absent here.
                if field == 'references':
                    raise
                missing.append(dict(original, Owner=canonical(original['Owner']), Kind='PDF' if field == 'pdfs' else 'image'))
                continue
            record = dict(original, Owner=canonical(original['Owner']), Resolved=resolved)
            key = (record['Owner'], record[identity].casefold())
            if key in records and record != records[key]:
                raise RuntimeError(f'Conflicting {field} discovered through alternate paths: {record["Owner"]}')
            records[key] = record
        result[field] = list(records.values())
    result['missingMedia'] = missing
    result['titleblocks'] = list(dict.fromkeys(canonical(p) for p in scan.get('titleblocks', [])))
    result['proxies'] = [dict(record, File=canonical(record['File'])) for record in scan.get('proxies', [])]
    return result


def run(project, selection, acad, notify=lambda message: None, worker=run_worker, dll=None,
        max_workers=None, cancel_event=None, cache_dir=None):
    if not _run_lock.acquire(blocking=False):
        raise RuntimeError('A Clean Drawings job is already running.')
    workspace = None
    pending_delivery = None
    notify_lock = threading.Lock()
    cleanup_threads = []
    # Combine user cancellation with internal fail-fast abort so sibling parallel
    # workers exit immediately when any drawing fails.
    abort_event = threading.Event()

    class _EffectiveCancel:
        def is_set(self):
            return abort_event.is_set() or (cancel_event is not None and cancel_event.is_set())

    effective_cancel = _EffectiveCancel()

    def safe_notify(message):
        with notify_lock:
            notify(message)

    using_default_worker = worker is run_worker
    worker_pool_size = _resolve_max_workers(max_workers)
    if using_default_worker:
        def invoke_worker(acad_path, dll_path, drawing, job, ws):
            return run_worker(acad_path, dll_path, drawing, job, ws,
                              notify=safe_notify, cancel_event=effective_cancel,
                              cleanup_threads=cleanup_threads)
    else:
        invoke_worker = worker
    try:
        _check_cancelled(cancel_event)
        root = Path(project).resolve(strict=True)
        titleblock = _selected(root, selection['titleblock'])
        drawings = list(dict.fromkeys(_selected(root, p) for p in selection['drawings']))
        if not drawings or titleblock in drawings:
            raise ValueError('Select the drawings separately from the titleblock.')
        width, height = float(selection['width']), float(selection['height'])
        if not all(math.isfinite(v) and 0 < v <= 1000 for v in (width, height)):
            raise ValueError('Enter valid sheet dimensions in CAD units.')
        review_mode = str(selection.get('reviewMode') or 'full').strip().lower()
        if review_mode not in ('full', 'fast', 'none'):
            raise ValueError(f'Unsupported review mode: {review_mode}')
        use_stage_cache = bool(selection.get('useStageCache', True))
        dll = dll or plugin_for(acad)
        stage_cache = None
        if cache_dir is not None:
            stage_cache = StageCache(cache_dir, read_enabled=use_stage_cache)
        elif using_default_worker:
            stage_cache = StageCache(default_cache_dir(), read_enabled=use_stage_cache)
        if stage_cache is not None:
            threading.Thread(target=stage_cache.prune, daemon=True).start()
        workspace = Path(tempfile.mkdtemp(prefix='acies-clean-'))
        seed = workspace / 'seed.dwg'
        shutil.copy2(titleblock, seed)
        seed.chmod(stat.S_IREAD | stat.S_IWRITE)
        safe_notify(f'Checking titleblock geometry and boundary: {titleblock.name}')
        invoke_worker(acad, dll, seed, {'Operation': 'validate-titleblock', 'Width': width, 'Height': height}, workspace)
        _check_cancelled(cancel_event)
        safe_notify('Inspecting drawings and required XREFs…')
        catalog = [str(p) for p in _find_titleblock_candidates(root)]
        scan = invoke_worker(acad, dll, seed, {'Operation': 'scan', 'Files': [str(titleblock), *map(str, drawings)], 'Catalog': catalog}, workspace)
        _check_cancelled(cancel_event)
        if scan.get('media'):
            raise RuntimeError('Headless embedding is not supported for these attachment types. No drawings were cleaned.\n' + '\n'.join(scan['media'][:12]))
        scan = _canonicalize_scan(scan)
        missing_media = scan['missingMedia']
        # An underlay of a page its PDF no longer has (the PDF was replaced by a shorter
        # one) also displays nothing and PDFIMPORT cannot bind it: remove it the same way.
        page_counts = {}
        attached = []
        for record in scan.get('pdfs', []):
            source = record['Resolved']
            if source not in page_counts:
                page_counts[source] = None if pdf_engine.is_encrypted(source) else pdf_engine.page_count(source)
            page = str(record.get('Page') or '')
            if page_counts[source] is not None and page.isdecimal() and int(page) > page_counts[source]:
                missing_media.append(dict(record, Kind=f'PDF page {page}'))
            else:
                attached.append(record)
        scan['pdfs'] = attached
        # A 0-byte image file likewise displays nothing, and AutoCAD rejects redirecting
        # its definition to the staged copy (eInvalidInput): remove it the same way.
        readable = []
        for record in scan.get('images', []):
            if os.path.getsize(record['Resolved']) == 0:
                missing_media.append(dict(record, Kind='image (empty 0-byte file)'))
            else:
                readable.append(record)
        scan['images'] = readable
        for record in missing_media:
            safe_notify(f'Missing {record["Kind"]} will be removed: {record["Path"]} ({Path(record["Owner"]).name})')
        copies = {}
        fingerprints = {}
        source_stats = {}
        media_copies = {}
        for kind, records in (('PDF', scan.get('pdfs', [])), ('image', scan.get('images', []))):
            for record in records:
                _check_cancelled(cancel_event)
                source = Path(record['Resolved']).resolve(strict=True)
                if str(source) in media_copies:
                    continue
                safe_notify(f'Staging {kind}: {source.name}')
                target = workspace / 'media' / hashlib.sha256(str(source).encode()).hexdigest()[:12] / source.name
                target.parent.mkdir(parents=True, exist_ok=True)
                st_before = os.stat(source)
                shutil.copy2(source, target)
                target.chmod(stat.S_IREAD | stat.S_IWRITE)
                fingerprints[str(source)] = _file_hash(target)
                source_stats[str(source)] = (st_before.st_mtime_ns, st_before.st_size)
                if kind == 'PDF':
                    # PDFIMPORT omits annotations, so bake markups and form entries into the staged
                    # copy's page content. Layers and passwords have no faithful conversion: refuse.
                    baked = target.with_name(target.stem + '.baked.pdf')
                    if pdf_engine.is_encrypted(target) or pdf_engine.has_ocgs(target):
                        raise RuntimeError(f'PDF contains optional layers or requires a password. Flatten a working PDF before cleanup: {source}')
                    if pdf_engine.has_annots_or_widgets(target):
                        safe_notify(f'Flattening PDF markups and form fields in the working copy: {source.name}')
                        pdf_engine.bake_pdf(target, baked)
                    if baked.exists():
                        os.replace(baked, target)
                media_copies[str(source)] = str(target)
        def asset_map(records):
            return {record['Resolved']: media_copies[str(Path(record['Resolved']).resolve(strict=True))] for record in records}
        safe_notify(f'Copying {len(scan["files"])} drawing dependencies to local working storage…')
        def stage_dwg(_, source):
            _check_cancelled(cancel_event)
            path = Path(source).resolve(strict=True)
            relative = path.relative_to(root) if _inside(path, root) else Path('Dependencies') / hashlib.sha256(str(path).encode()).hexdigest()[:12] / path.name
            target = workspace / 'project' / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            st_before = os.stat(path)
            shutil.copy2(path, target)
            target.chmod(stat.S_IREAD | stat.S_IWRITE)
            digest = _file_hash(target)
            return str(path), str(target), digest, (st_before.st_mtime_ns, st_before.st_size)
        staged_entries = _run_parallel(scan['files'], stage_dwg, max_workers=min(8, max(2, worker_pool_size)),
                                       cancel_event=cancel_event, abort_event=abort_event)
        for src_key, dst_path, digest, stat_key in staged_entries:
            fingerprints[src_key] = digest
            source_stats[src_key] = stat_key
            copies[src_key] = dst_path

        # Build content-addressed dependency keys so completed stages can be
        # safely checkpointed and resumed across retries or single-sheet edits.
        env_sig = compute_environment_signature(acad, dll) if stage_cache is not None else None
        dep_hashes = build_dependency_hashes(scan, fingerprints) if stage_cache is not None else {}
        outgoing_xrefs = {}
        incoming_xrefs = {}
        for ref in scan.get('references', []):
            outgoing_xrefs.setdefault(ref['Owner'], []).append(ref['Resolved'])
            incoming_xrefs.setdefault(ref['Resolved'], set()).add(ref['Owner'])
        titleblock_key = str(titleblock)
        tb_dep_hash = dep_hashes.get(titleblock_key, '')
        tb_rel = str(titleblock.relative_to(root))
        selected = {str(d) for d in drawings}

        def stage_key(stage_name, payload):
            return make_key(stage_name, dict(payload, env=env_sig))

        def plot_cache_key(label, source_path, drawing, layouts):
            if stage_cache is None:
                return None
            d_key = str(drawing)
            if label == 'Original':
                return stage_key('plot-original', {'dep': dep_hashes[d_key], 'w': width, 'h': height})
            if label == 'Reference':
                return stage_key('plot-reference', {'dep': dep_hashes[d_key], 'tbDep': tb_dep_hash,
                                                    'w': width, 'h': height, 'layouts': layouts})
            if label == 'Cleaned':
                return stage_key('plot-cleaned', {'dwgSha': _file_hash(source_path),
                                                  'w': width, 'h': height, 'layouts': layouts})
            return None

        # Pre-check which self-contained stage outputs are already cached so we can
        # avoid unnecessary embed-media / mark-removal / proxy-strip work for drawings
        # whose downstream outputs are all verified cache hits.
        output_root = workspace / 'outputs'
        output_root.mkdir()
        tb_clean_key = stage_key('titleblock', {'dep': tb_dep_hash, 'w': width, 'h': height}) if stage_cache is not None else None
        tb_marks_key = stage_key('titleblock-marks', {'dep': tb_dep_hash}) if stage_cache is not None else None
        cleaned_titleblock = output_root / (uuid.uuid4().hex + '.dwg')
        cached_title_result = stage_cache.get_file('titleblock', tb_clean_key, cleaned_titleblock) if stage_cache is not None else None

        cached_sheet_outputs = {}
        for drawing in drawings:
            if stage_cache is None:
                break
            d_key = str(drawing)
            s_key = stage_key('sheet', {'dep': dep_hashes[d_key], 'tbDep': tb_dep_hash,
                                        'tbRel': tb_rel, 'w': width, 'h': height})
            candidate_out = output_root / (uuid.uuid4().hex + '.dwg')
            cached_val = stage_cache.get_file('sheet', s_key, candidate_out)
            if cached_val is not None:
                cached_sheet_outputs[d_key] = (candidate_out, cached_val)

        cached_orig_by_drawing = {}
        if stage_cache is not None and review_mode == 'full':
            for idx, drawing in enumerate(drawings, 1):
                d_key = str(drawing)
                relative = str(drawing.relative_to(root))
                o_key = plot_cache_key('Original', copies[d_key], drawing, None)
                restored = stage_cache.get_plot_pages('plot-original', o_key, workspace / f'Original-{idx}')
                if restored is not None:
                    for page in restored:
                        page['drawing'] = relative
                    cached_orig_by_drawing[d_key] = restored

        cached_ref_by_drawing = {}
        if stage_cache is not None and review_mode in ('full', 'fast'):
            for idx, drawing in enumerate(drawings, 1):
                d_key = str(drawing)
                relative = str(drawing.relative_to(root))
                if review_mode == 'full' and d_key not in cached_orig_by_drawing:
                    continue
                layouts = ([r['layout'] for r in cached_orig_by_drawing[d_key]]
                           if review_mode == 'full' else None)
                r_key = plot_cache_key('Reference', copies[d_key], drawing, layouts)
                restored = stage_cache.get_plot_pages('plot-reference', r_key, workspace / f'Reference-{idx}')
                if restored is not None:
                    for page in restored:
                        page['drawing'] = relative
                    cached_ref_by_drawing[d_key] = restored

        all_sheets_cached = len(cached_sheet_outputs) == len(drawings)
        all_orig_cached = review_mode != 'full' or len(cached_orig_by_drawing) == len(drawings)
        all_ref_cached = review_mode == 'none' or len(cached_ref_by_drawing) == len(drawings)
        base_all_cached = cached_title_result is not None and all_sheets_cached and all_orig_cached and all_ref_cached

        # Convert attachments before the Original plot: headless plotting omits raster
        # images, so plotting first would show converted logos as unexpected changes.
        owners = sorted({record['Owner'] for record in scan.get('pdfs', []) + scan.get('images', []) + missing_media})
        proxy_targets = [record for record in scan['proxies'] if record['File'] not in selected]

        # When every downstream output is cached, verify the separate metadata entries
        # upfront before deciding to skip `prepare`. That prevents a pruned `*-meta`
        # entry (or an XREF/titleblock media owner) from invoking a worker against
        # un-prepared staged copies whose paths still point at project originals.
        cached_media_meta = {}
        cached_mark_removal = None
        cached_proxy_meta = {}
        all_media_meta_cached = True
        all_marks_meta_cached = True
        all_proxy_meta_cached = True
        if stage_cache is not None and base_all_cached:
            for owner in owners:
                media_key = stage_key('embed-media', {'dep': dep_hashes[owner]})
                meta = stage_cache.get_json('embed-media-meta', media_key)
                if meta is not None:
                    cached_media_meta[owner] = meta
                else:
                    all_media_meta_cached = False
            cached_mark_removal = stage_cache.get_json('titleblock-marks-meta', tb_marks_key)
            all_marks_meta_cached = cached_mark_removal is not None
            for record in proxy_targets:
                file_key = record['File']
                px_key = stage_key('strip-proxies', {'dep': dep_hashes[file_key]})
                meta = stage_cache.get_json('strip-proxies-meta', px_key)
                if meta is not None:
                    cached_proxy_meta[file_key] = meta
                else:
                    all_proxy_meta_cached = False

        needs_staged_cad_work = not (
            base_all_cached and all_media_meta_cached and all_marks_meta_cached and all_proxy_meta_cached
        )

        if needs_staged_cad_work:
            safe_notify('Redirecting references to the local working copies…')
            invoke_worker(acad, dll, seed, {'Operation': 'prepare', 'Copies': copies, 'References': scan['references'],
                                  'Pdfs': scan.get('pdfs', []), 'PdfCopies': asset_map(scan.get('pdfs', [])),
                                  'Images': scan.get('images', []), 'ImageCopies': asset_map(scan.get('images', []))}, workspace)
        else:
            safe_notify('All drawing cleanup and reference plot stages matched local cache…')

        def plot_set(label, paths, layout_source=None, freeze_revision_layers=False, pre_cached=None):
            total = len(paths)
            progress_counter = {'done': 0}
            counter_lock = threading.Lock()
            pre_cached = pre_cached or {}

            def plot_one(idx, entry):
                source, drawing = entry
                index = idx + 1
                d_key = str(drawing)
                relative = str(drawing.relative_to(root))
                if d_key in pre_cached:
                    with counter_lock:
                        progress_counter['done'] += 1
                        completed = progress_counter['done']
                    safe_notify(f'Reused cached {label} {completed} of {total}: {drawing.name}')
                    return pre_cached[d_key]
                layouts = ([r['layout'] for r in layout_source if r['drawing'] == relative]
                           if layout_source is not None else None)
                cache_key = plot_cache_key(label, source, drawing, layouts)
                cache_stage = f'plot-{label.lower()}'
                if stage_cache is not None and cache_key is not None:
                    restored = stage_cache.get_plot_pages(cache_stage, cache_key, workspace / f'{label}-{index}')
                    if restored is not None:
                        for page in restored:
                            page['drawing'] = relative
                        with counter_lock:
                            progress_counter['done'] += 1
                            completed = progress_counter['done']
                        safe_notify(f'Reused cached {label} {completed} of {total}: {drawing.name}')
                        return restored
                    stage_cache.record_miss()
                safe_notify(f'Plotting {label} {index} of {total}: {drawing.name}')
                job = {'Operation': 'plot-review', 'Output': str(workspace / f'{label}-{index}'), 'Width': width, 'Height': height}
                if layouts is not None:
                    job['Layouts'] = layouts
                if freeze_revision_layers:
                    job['FreezeRevisionLayers'] = True
                plotted = invoke_worker(acad, dll, source, job, workspace)
                pages = [dict(page, drawing=relative, profile=plotted.get('profile')) for page in plotted['pages']]
                if stage_cache is not None and cache_key is not None:
                    stage_cache.put_plot_pages(cache_stage, cache_key, pages)
                with counter_lock:
                    progress_counter['done'] += 1
                    completed = progress_counter['done']
                if total > 1:
                    safe_notify(f'Plotted {label} {completed} of {total}: {drawing.name}')
                return pages

            per_drawing = _run_parallel(paths, plot_one, max_workers=worker_pool_size,
                                        cancel_event=cancel_event, abort_event=abort_event)
            return [record for page_list in per_drawing for record in page_list]

        def _owner_downstream_fully_cached(owner):
            if stage_cache is None:
                return False
            if base_all_cached:
                return True
            if incoming_xrefs.get(owner):
                return False
            if owner not in selected:
                return False
            if owner not in cached_sheet_outputs:
                return False
            if review_mode == 'full' and owner not in cached_orig_by_drawing:
                return False
            if review_mode in ('full', 'fast') and owner not in cached_ref_by_drawing:
                return False
            return True

        def convert_media_owner(idx, owner):
            index = idx + 1
            media_key = stage_key('embed-media', {'dep': dep_hashes[owner]}) if stage_cache is not None else None
            # Leaf sheet (or any owner when every downstream output is cached) only needs its audit metadata.
            if owner in cached_media_meta:
                safe_notify(f'Reused cached media conversion {index} of {len(owners)}: {Path(owner).name}')
                return {'drawing': owner, 'validation': cached_media_meta[owner]}
            if stage_cache is not None and not base_all_cached and _owner_downstream_fully_cached(owner):
                cached_meta = stage_cache.get_json('embed-media-meta', media_key)
                if cached_meta is not None:
                    safe_notify(f'Reused cached media conversion {index} of {len(owners)}: {Path(owner).name}')
                    return {'drawing': owner, 'validation': cached_meta}
            staged = Path(copies[owner])
            # XREF-free drawings carry no workspace-specific paths and can reuse the converted DWG directly.
            if stage_cache is not None and not outgoing_xrefs.get(owner):
                converted = workspace / (uuid.uuid4().hex + '.dwg')
                cached_counts = stage_cache.get_file('embed-media-dwg', media_key, converted)
                if cached_counts is not None:
                    shutil.copy2(converted, staged)
                    safe_notify(f'Reused cached media conversion {index} of {len(owners)}: {Path(owner).name}')
                    return {'drawing': owner, 'validation': cached_counts}
                stage_cache.record_miss()
            safe_notify(f'Converting PDF/image attachments {index} of {len(owners)}: {Path(owner).name}')
            converted = workspace / (uuid.uuid4().hex + '.dwg')
            counts = invoke_worker(acad, dll, staged, {'Operation': 'embed-media', 'Output': str(converted),
                                                'MissingMedia': [r for r in missing_media if r['Owner'] == owner],
                                                'VerifyReopen': True}, workspace)
            if isinstance(counts, dict) and counts.get('reopenVerified') is True and 'validation' in counts:
                counts = counts['validation']
            else:
                safe_notify(f'Validating embedded content: {Path(owner).name}')
                if invoke_worker(acad, dll, converted, {'Operation': 'verify-media'}, workspace) != counts:
                    raise RuntimeError(f'Embedded content changed after saving and reopening: {owner}')
            shutil.copy2(converted, staged)
            if stage_cache is not None and media_key is not None:
                stage_cache.put_json('embed-media-meta', media_key, counts)
                if not outgoing_xrefs.get(owner):
                    stage_cache.put_file('embed-media-dwg', media_key, converted, counts)
            return {'drawing': owner, 'validation': counts}

        media_results = _run_parallel(owners, convert_media_owner, max_workers=worker_pool_size,
                                      cancel_event=cancel_event, abort_event=abort_event)
        _verify_sources_unchanged(fingerprints, source_stats, full_hash=False, cancel_event=cancel_event)
        original_pdfs = None
        if review_mode == 'full':
            original_pdfs = plot_set('Original', [(Path(copies[str(d)]), d) for d in drawings],
                                     pre_cached=cached_orig_by_drawing)
        staged_titleblock = Path(copies[str(titleblock)])
        unmarked = workspace / 'titleblock-without-marks.dwg'
        mark_removal = cached_mark_removal
        if mark_removal is not None:
            safe_notify('Reused cached titleblock stamp/signature removal…')
        elif stage_cache is not None and not base_all_cached and all_ref_cached and cached_title_result is not None:
            mark_removal = stage_cache.get_json('titleblock-marks-meta', tb_marks_key)
            if mark_removal is not None:
                safe_notify('Reused cached titleblock stamp/signature removal…')
        if mark_removal is None and stage_cache is not None and not outgoing_xrefs.get(titleblock_key):
            cached_marks = stage_cache.get_file('titleblock-unmarked', tb_marks_key, unmarked)
            if cached_marks is not None:
                mark_removal = cached_marks
                shutil.copy2(unmarked, staged_titleblock)
                safe_notify('Reused cached titleblock stamp/signature removal…')
        if mark_removal is None:
            if stage_cache is not None:
                stage_cache.record_miss()
            safe_notify('Removing stamps and signatures from the staged titleblock…')
            mark_removal = invoke_worker(acad, dll, staged_titleblock, {'Operation': 'remove-titleblock-marks', 'Output': str(unmarked)}, workspace)
            shutil.copy2(unmarked, staged_titleblock)
            if stage_cache is not None and tb_marks_key is not None:
                stage_cache.put_json('titleblock-marks-meta', tb_marks_key, mark_removal)
                if not outgoing_xrefs.get(titleblock_key):
                    stage_cache.put_file('titleblock-unmarked', tb_marks_key, unmarked, mark_removal)
        _verify_sources_unchanged(fingerprints, source_stats, full_hash=False, cancel_event=cancel_event)
        # Sheet cleanup freezes revision cloud/delta layers on purpose; so does the reference.
        reference_pdfs = None
        if review_mode in ('full', 'fast'):
            reference_pdfs = plot_set('Reference', [(Path(copies[str(d)]), d) for d in drawings], original_pdfs,
                                      freeze_revision_layers=True, pre_cached=cached_ref_by_drawing)
        # Core Console cannot bind an XREF holding add-on objects it has no enabler for
        # (Express Tools ARCTEXT, Civil 3D settings). Strip them from the staged XREF copies
        # after the reference plots, so the comparison checks that nothing visible changed.
        def strip_proxy_xref(_, record):
            file_key = record['File']
            staged = Path(copies[file_key])
            px_key = stage_key('strip-proxies', {'dep': dep_hashes[file_key]}) if stage_cache is not None else None
            if file_key in cached_proxy_meta:
                safe_notify(f'Reused cached proxy removal: {staged.name}')
                return dict(cached_proxy_meta[file_key], drawing=file_key)
            if stage_cache is not None and not base_all_cached and all_sheets_cached and cached_title_result is not None:
                cached_removed = stage_cache.get_json('strip-proxies-meta', px_key)
                if cached_removed is not None:
                    safe_notify(f'Reused cached proxy removal: {staged.name}')
                    return dict(cached_removed, drawing=file_key)
            if stage_cache is not None and not outgoing_xrefs.get(file_key):
                stripped = workspace / (uuid.uuid4().hex + '.dwg')
                cached_removed = stage_cache.get_file('strip-proxies-dwg', px_key, stripped)
                if cached_removed is not None:
                    shutil.copy2(stripped, staged)
                    safe_notify(f'Reused cached proxy removal: {staged.name}')
                    return dict(cached_removed, drawing=file_key)
                stage_cache.record_miss()
            safe_notify(f'Removing add-on proxy objects that block binding: {staged.name}')
            stripped = workspace / (uuid.uuid4().hex + '.dwg')
            removed = invoke_worker(acad, dll, staged, {'Operation': 'strip-proxies', 'Output': str(stripped),
                                                        'VerifyReopen': True}, workspace)
            if isinstance(removed, dict) and removed.get('reopenVerified') is True and 'removed' in removed:
                removed = removed['removed']
            else:
                if invoke_worker(acad, dll, stripped, {'Operation': 'verify-proxies'}, workspace) != {'proxyEntities': 0, 'proxyObjects': 0}:
                    raise RuntimeError(f'Proxy objects remained after saving and reopening: {file_key}')
            shutil.copy2(stripped, staged)
            if stage_cache is not None and px_key is not None:
                stage_cache.put_json('strip-proxies-meta', px_key, removed)
                if not outgoing_xrefs.get(file_key):
                    stage_cache.put_file('strip-proxies-dwg', px_key, stripped, removed)
            return dict(removed, drawing=file_key)

        proxy_removal = _run_parallel(proxy_targets, strip_proxy_xref, max_workers=worker_pool_size,
                                      cancel_event=cancel_event, abort_event=abort_event)
        _verify_sources_unchanged(fingerprints, source_stats, full_hash=False, cancel_event=cancel_event)
        if cached_title_result is not None:
            safe_notify(f'Reused cached cleaned titleblock: {titleblock.name}')
            title_result = cached_title_result
        else:
            if stage_cache is not None:
                stage_cache.record_miss()
            safe_notify('Cleaning the titleblock…')
            title_result = invoke_worker(acad, dll, staged_titleblock, {'Operation': 'titleblock', 'Width': width, 'Height': height,
                                                                        'Output': str(cleaned_titleblock), 'VerifyReopen': True}, workspace)
            if isinstance(title_result, dict) and title_result.get('reopenVerified') is True and 'validation' in title_result:
                title_result = title_result['validation']
            else:
                safe_notify('Validating the saved titleblock…')
                reopened = invoke_worker(acad, dll, cleaned_titleblock, {'Operation': 'verify'}, workspace)
                if reopened != title_result:
                    raise RuntimeError('Titleblock entity counts changed after saving and reopening.')
            if stage_cache is not None and tb_clean_key is not None:
                stage_cache.put_file('titleblock', tb_clean_key, cleaned_titleblock, title_result)
        shutil.copy2(cleaned_titleblock, staged_titleblock)
        sheet_counter = {'done': 0}
        sheet_counter_lock = threading.Lock()
        total_drawings = len(drawings)

        def clean_one_sheet(idx, drawing):
            index = idx + 1
            d_key = str(drawing)
            if d_key in cached_sheet_outputs:
                output, reopened_sheet = cached_sheet_outputs[d_key]
                with sheet_counter_lock:
                    sheet_counter['done'] += 1
                    completed = sheet_counter['done']
                safe_notify(f'Reused cached cleaned drawing {completed} of {total_drawings}: {drawing.name}')
                return (output, drawing.relative_to(root)), {'drawing': str(drawing.relative_to(root)), 'validation': reopened_sheet}
            if stage_cache is not None:
                stage_cache.record_miss()
            safe_notify(f'Cleaning drawing {index} of {total_drawings}: {drawing.name}')
            staged = Path(copies[d_key])
            output = output_root / (uuid.uuid4().hex + '.dwg')
            counts = invoke_worker(acad, dll, staged, {'Operation': 'sheet', 'Titleblock': str(staged_titleblock),
                                              'Width': width, 'Height': height, 'Output': str(output),
                                              'VerifyReopen': True}, workspace)
            if isinstance(counts, dict) and counts.get('reopenVerified') is True and 'validation' in counts:
                reopened_sheet = counts['validation']
            else:
                safe_notify(f'Validating drawing {index} of {total_drawings}: {drawing.name}')
                reopened_sheet = invoke_worker(acad, dll, output, {'Operation': 'verify'}, workspace)
                if reopened_sheet != counts:
                    raise RuntimeError(f'Entity counts changed after saving and reopening {drawing.name}.')
            if stage_cache is not None:
                s_key = stage_key('sheet', {'dep': dep_hashes[d_key], 'tbDep': tb_dep_hash,
                                            'tbRel': tb_rel, 'w': width, 'h': height})
                stage_cache.put_file('sheet', s_key, output, reopened_sheet)
            with sheet_counter_lock:
                sheet_counter['done'] += 1
                completed = sheet_counter['done']
            if total_drawings > 1:
                safe_notify(f'Validated drawing {completed} of {total_drawings}: {drawing.name}')
            return (output, drawing.relative_to(root)), {'drawing': str(drawing.relative_to(root)), 'validation': reopened_sheet}
        sheet_entries = _run_parallel(drawings, clean_one_sheet, max_workers=worker_pool_size,
                                      cancel_event=cancel_event, abort_event=abort_event)
        outputs = [(staged_titleblock, titleblock.relative_to(root))]
        results = []
        for out_pair, result_entry in sheet_entries:
            outputs.append(out_pair)
            results.append(result_entry)
        _verify_sources_unchanged(fingerprints, source_stats, full_hash=False, cancel_event=cancel_event)
        needs_review = False
        if review_mode in ('full', 'fast'):
            layout_baseline = original_pdfs if original_pdfs is not None else reference_pdfs
            cleaned_pdfs = plot_set('Cleaned', [(path, root / relative) for path, relative in outputs[1:]], layout_baseline)
            _verify_sources_unchanged(fingerprints, source_stats, full_hash=False, cancel_event=cancel_event)
            safe_notify('Comparing original and cleaned PDFs, accounting for stamp/signature and revision cloud/delta removal…')
            review_directory = workspace / 'Review'
            compare_kwargs = {'notify': safe_notify}
            if cancel_event is not None:
                compare_kwargs['cancel_event'] = cancel_event
            if review_mode == 'full':
                comparison = compare_sets(original_pdfs, reference_pdfs, cleaned_pdfs, review_directory, **compare_kwargs)
            else:
                comparison = compare_sets(None, reference_pdfs, cleaned_pdfs, review_directory, **compare_kwargs)
            needs_review = comparison['status'] == 'review_required'
            outputs.extend((file, Path('Review') / file.name) for file in sorted(review_directory.iterdir()) if file.is_file())
        else:
            comparison = {'status': 'skipped', 'pages': [],
                          'method': 'Visual PDF comparison was skipped (structural and reopen validation only).'}
        safe_notify('Checking source versions and delivering validated drawings…')
        _verify_sources_unchanged(fingerprints, source_stats, full_hash=True,
                                  max_workers=min(8, max(2, worker_pool_size)), cancel_event=cancel_event)
        report = {'status': 'review_required' if needs_review else 'success', 'reviewMode': review_mode,
                  'stageCache': stage_cache.stats() if stage_cache is not None else None,
                  'selection': selection, 'drawings': results, 'mediaConversions': media_results,
                  'missingMediaRemoved': [{'drawing': r['Owner'], 'kind': r['Kind'], 'path': r['Path'], 'handle': r['Handle']} for r in missing_media],
                  'titleblockMarkRemoval': mark_removal, 'proxyRemoval': proxy_removal, 'comparison': comparison,
                  'titleblockValidation': title_result, 'sourceHashes': fingerprints,
                  'limitations': ['PDF pages import as native CAD objects; supported raster pixels become native solids.',
                                  'PDF markups and form fields are flattened into the imported page content.',
                                  'Clipped PDF underlays keep their clip on the imported block; page content wholly outside the clip is dropped.',
                                  'PDF display adjustments, PDF layers, complex images, other underlays and linked OLE remain unsupported.',
                                  'Boundary intersection uses conservative entity bounds.',
                                  'Image colors are snapped to within 16/255 per channel; partly transparent image edges are blended over white paper.',
                                  'PDF comparison uses Layout at 1:1 inches, zero offset, 510-monochrome.ctb, 144 DPI and a 24/255 channel tolerance; it is not proof of engineering equivalence.',
                                  'Original plots are made after PDF/image conversion (headless plotting omits raster images), so the comparison checks cleanup, not the conversion itself.',
                                  'Add-on proxy objects in XREFs (e.g. Express Tools ARCTEXT, Civil 3D settings) are removed before binding: unused blocks holding them are purged, others become their stored proxy graphics.']}
        destination_root = root / 'Cleaned CAD'
        if not _inside(destination_root, root):
            raise RuntimeError('Cleaned CAD resolves outside the project directory.')
        destination_root.mkdir(exist_ok=True)
        stamp = datetime.now().strftime('%Y-%m-%d_%H%M%S') + '_' + uuid.uuid4().hex[:6]
        if needs_review:
            stamp += '_REVIEW_REQUIRED'
        pending = destination_root / ('.incomplete-' + stamp)
        pending.mkdir()
        pending_delivery = pending
        def deliver_one(_, item):
            _check_cancelled(cancel_event)
            source, relative = item
            destination = pending / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            if _file_hash(source) != _file_hash(destination):
                raise RuntimeError(f'Output copy verification failed: {destination}')
        _run_parallel(outputs, deliver_one, max_workers=min(8, max(2, worker_pool_size)),
                      cancel_event=cancel_event, abort_event=abort_event)
        _check_cancelled(cancel_event)
        (pending / 'cleanup-report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        _check_cancelled(cancel_event)
        destination = destination_root / stamp
        pending.rename(destination)
        pending_delivery = None
        # Remove only the unique local directory created by this invocation.
        cleanup_warning = ''
        media_warning = ''
        if missing_media:
            names = sorted({f'{Path(r["Owner"]).name}: {Path(r["Path"]).name}'
                            + (r['Kind'][3:] if r['Kind'].startswith('PDF page') else '') for r in missing_media})
            media_warning = (f'Removed {len(missing_media)} broken PDF/image attachment(s) whose files or PDF pages are missing or empty '
                             '(AutoCAD shows nothing for them in the originals): ' + '; '.join(names[:6])
                             + (f'; and {len(names) - 6} more' if len(names) > 6 else '') + '.')
        try:
            shutil.rmtree(workspace)
            workspace = None
        except OSError:
            cleanup_warning = f'Drawings delivered successfully. Temporary files could not be removed: {workspace}'
        return {'status': 'success', 'output': str(destination), 'count': len(drawings), 'cleanupWarning': cleanup_warning, 'mediaWarning': media_warning,
                'comparisonWarning': 'Review required: plotted differences remain beyond stamp/signature and revision cloud/delta removal. Open Review/Comparison.pdf before sharing these drawings.' if needs_review else '',
                'comparisonStatus': comparison['status'], 'reviewMode': review_mode,
                'stageCache': stage_cache.stats() if stage_cache is not None else None}
    except (CancelledError, ComparisonCancelledError):
        if pending_delivery is not None:
            shutil.rmtree(pending_delivery, ignore_errors=True)
        if workspace is not None:
            shutil.rmtree(workspace, ignore_errors=True)
        raise CancelledError('Clean Drawings cancelled.')
    except Exception as exc:
        raise RuntimeError(str(exc) + (f'\nWorking files and logs retained at: {workspace}' if workspace else '')) from exc
    finally:
        join_deadline = time.monotonic() + 15.0
        for thread in cleanup_threads:
            remaining = join_deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)
        _run_lock.release()
