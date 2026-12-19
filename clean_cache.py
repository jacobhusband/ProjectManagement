"""Content-addressed, SHA-256 verified stage checkpoint cache for Clean Drawings.

Each completed stage artifact (plotted review PDFs, cleaned titleblock, cleaned
sheets, and stage metadata) is stored under a key derived from the SHA-256 hashes
of every input that can affect it (source DWGs, transitive XREFs, attached media,
confirmed sheet dimensions, AutoCAD binary, worker DLL, and plot style CTB).

Because keys are input-addressed and every restored file's own SHA-256 is checked
before reuse:
- A failed or cancelled run resumes automatically on the next run from the exact
  stages that already completed.
- Editing one drawing invalidates only that drawing's downstream stages while
  unchanged sheets reuse their cached outputs and plots.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import time
import uuid

CACHE_SCHEMA_VERSION = 1
DEFAULT_MAX_AGE_SECONDS = 72 * 3600  # 3 days
DEFAULT_MAX_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB


def default_cache_dir() -> Path:
    base = os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()
    return Path(base) / 'ACIES' / 'CleanDrawingsCache'


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def make_key(stage: str, inputs: dict) -> str:
    payload = {'schema': CACHE_SCHEMA_VERSION, 'stage': stage, 'inputs': inputs}
    encoded = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _registry_subkey_names(winreg_mod, key) -> list[str]:
    names = []
    index = 0
    while True:
        try:
            names.append(winreg_mod.EnumKey(key, index))
            index += 1
        except OSError:
            return names


def _profile_plot_style_dirs(acad_path: Path) -> list[tuple[str, str, list[str]]]:
    """Return (year, release, PrinterStyleSheetDir values) for the matching AutoCAD install."""
    if os.name != 'nt':
        return []
    import winreg
    install_folder = os.path.normcase(os.path.dirname(os.path.abspath(str(acad_path))))
    results: list[tuple[str, str, list[str]]] = []
    base = r'Software\Autodesk\AutoCAD'
    try:
        root_key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, base)
    except OSError:
        return []
    with root_key:
        for release in _registry_subkey_names(winreg, root_key):
            try:
                rel_key = winreg.OpenKey(root_key, release)
            except OSError:
                continue
            with rel_key:
                for product in _registry_subkey_names(winreg, rel_key):
                    try:
                        with winreg.OpenKey(rel_key, product) as prod_key:
                            acad_location = winreg.QueryValueEx(prod_key, 'AcadLocation')[0]
                    except OSError:
                        continue
                    if not isinstance(acad_location, str):
                        continue
                    if os.path.normcase(os.path.abspath(acad_location)) != install_folder:
                        continue
                    year_match = re.search(r'20\d{2}', install_folder)
                    year = year_match.group(0) if year_match else ''
                    dirs: list[str] = []
                    try:
                        profiles_key = winreg.OpenKey(rel_key, rf'{product}\Profiles')
                    except OSError:
                        profiles_key = None
                    if profiles_key is not None:
                        with profiles_key:
                            for profile in _registry_subkey_names(winreg, profiles_key):
                                try:
                                    with winreg.OpenKey(profiles_key, rf'{profile}\General') as gen_key:
                                        value = winreg.QueryValueEx(gen_key, 'PrinterStyleSheetDir')[0]
                                except OSError:
                                    continue
                                if isinstance(value, str):
                                    dirs.append(value)
                    results.append((year, release, dirs))
    return results


def _find_plot_style_files(acad_path: Path, style_name: str = '510-monochrome.ctb',
                           appdata: str | None = None,
                           profile_entries: list[tuple[str, str, list[str]]] | None = None) -> tuple[Path | None, list[Path]]:
    """Locate 510-monochrome.ctb across all language folders and profile PrinterStyleSheetDir paths."""
    appdata_val = os.environ.get('APPDATA') if appdata is None else appdata
    autodesk_dir = Path(appdata_val) / 'Autodesk' if appdata_val else None
    candidates: list[Path] = []
    if autodesk_dir is not None and autodesk_dir.is_dir():
        for match in sorted(autodesk_dir.glob(f'AutoCAD */*/*/Plotters/Plot Styles/{style_name}')):
            candidates.append(match)
    entries = _profile_plot_style_dirs(acad_path) if profile_entries is None else profile_entries
    for year, release, configured_list in entries:
        roots: list[str] = []
        if appdata_val and year and release:
            roots = glob.glob(os.path.join(glob.escape(appdata_val), 'Autodesk', f'AutoCAD {year}', glob.escape(release), '*'))
        for configured in configured_list:
            for part in configured.split(';'):
                part = part.strip()
                if not part:
                    continue
                if re.search(r'%RoamableRootFolder%', part, re.IGNORECASE):
                    expansions = [
                        re.sub(r'%RoamableRootFolder%', lambda _m, r=root: os.path.join(r, ''), part, flags=re.IGNORECASE)
                        for root in roots
                    ]
                else:
                    expansions = [part]
                for expanded in expansions:
                    candidates.append(Path(os.path.expandvars(expanded)) / style_name)
    unique: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate.is_file():
            continue
        key = os.path.normcase(os.path.normpath(str(candidate)))
        if key in seen:
            continue
        seen.add(key)
        unique.append(candidate)
    return autodesk_dir, unique


def compute_environment_signature(acad, dll) -> dict:
    """Capture AutoCAD, worker DLL, and CTB identities so upgrades invalidate cache."""
    acad_path = Path(acad)
    try:
        st = acad_path.stat()
        acad_sig = {'path': str(acad_path.resolve()).casefold(), 'size': st.st_size, 'mtimeNs': st.st_mtime_ns}
    except OSError:
        acad_sig = {'path': str(acad)}

    dll_path = Path(dll)
    try:
        dll_sig = file_sha256(dll_path)
    except OSError:
        dll_sig = str(dll)

    # Hash 510-monochrome.ctb across all installed language folders and custom profile paths.
    ctb_hashes = {}
    autodesk_dir, ctb_files = _find_plot_style_files(acad_path)
    for ctb in sorted(ctb_files, key=lambda p: str(p).casefold()):
        try:
            if autodesk_dir is not None:
                try:
                    label = str(ctb.relative_to(autodesk_dir)).casefold()
                except ValueError:
                    label = str(ctb.resolve()).casefold()
            else:
                label = str(ctb.resolve()).casefold()
            ctb_hashes[label] = file_sha256(ctb)
        except OSError:
            continue

    return {'acad': acad_sig, 'dllSha256': dll_sig, 'ctb': ctb_hashes}


def build_dependency_hashes(scan: dict, fingerprints: dict) -> dict[str, str]:
    """Compute a transitive input-content hash for every file in the scanned DWG graph."""
    refs_by_owner: dict[str, list[dict]] = {}
    for ref in scan.get('references', []):
        refs_by_owner.setdefault(ref['Owner'], []).append(ref)

    pdfs_by_owner: dict[str, list[dict]] = {}
    for pdf in scan.get('pdfs', []):
        pdfs_by_owner.setdefault(pdf['Owner'], []).append(pdf)

    images_by_owner: dict[str, list[dict]] = {}
    for img in scan.get('images', []):
        images_by_owner.setdefault(img['Owner'], []).append(img)

    missing_by_owner: dict[str, list[dict]] = {}
    for missing in scan.get('missingMedia', []):
        missing_by_owner.setdefault(missing['Owner'], []).append(missing)

    memo: dict[str, str] = {}

    def closure(file_key: str, visiting: set[str]) -> str:
        if file_key in memo:
            return memo[file_key]
        if file_key in visiting:
            return f'cycle:{fingerprints.get(file_key, file_key)}'
        visiting.add(file_key)
        try:
            child_refs = sorted(
                (
                    ref['Name'].casefold(),
                    ref['Path'],
                    closure(ref['Resolved'], visiting),
                )
                for ref in refs_by_owner.get(file_key, [])
            )
            pdfs = sorted(
                (
                    str(pdf.get('Handle') or ''),
                    str(pdf.get('Page') or ''),
                    str(pdf.get('Path') or ''),
                    fingerprints.get(pdf['Resolved'], ''),
                    bool(pdf.get('Clipped')),
                    int(pdf.get('Fade') or 0),
                    int(pdf.get('Contrast') or 0),
                )
                for pdf in pdfs_by_owner.get(file_key, [])
            )
            images = sorted(
                (
                    str(img.get('Handle') or ''),
                    str(img.get('Path') or ''),
                    fingerprints.get(img['Resolved'], ''),
                )
                for img in images_by_owner.get(file_key, [])
            )
            missing = sorted(
                (
                    str(item.get('Handle') or ''),
                    str(item.get('Path') or ''),
                    str(item.get('Kind') or ''),
                )
                for item in missing_by_owner.get(file_key, [])
            )
            payload = {
                'self': fingerprints.get(file_key, ''),
                'refs': child_refs,
                'pdfs': pdfs,
                'images': images,
                'missing': missing,
            }
            digest = hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')
            ).hexdigest()
            memo[file_key] = digest
            return digest
        finally:
            visiting.remove(file_key)

    for file_key in scan.get('files', []):
        closure(file_key, set())
    return memo


class StageCache:
    """Thread-safe, SHA-256 verified disk cache for Clean Drawings stage outputs."""

    def __init__(self, root: str | Path, read_enabled: bool = True,
                 max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
                 max_bytes: int = DEFAULT_MAX_BYTES):
        self.root = Path(root)
        self.read_enabled = bool(read_enabled)
        self.max_age_seconds = max_age_seconds
        self.max_bytes = max_bytes
        self._stats_lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        self.root.mkdir(parents=True, exist_ok=True)

    def _entry_dir(self, stage: str, key: str) -> Path:
        return self.root / stage / key[:2] / key

    def record_hit(self):
        with self._stats_lock:
            self.hits += 1

    def record_miss(self):
        with self._stats_lock:
            self.misses += 1

    def stats(self) -> dict:
        with self._stats_lock:
            return {'hits': self.hits, 'misses': self.misses, 'readEnabled': self.read_enabled}

    def get_file(self, stage: str, key: str, destination: str | Path):
        """Restore a cached single-file artifact to destination; returns metadata dict or None."""
        if not self.read_enabled:
            return None
        entry_dir = self._entry_dir(stage, key)
        meta_path = entry_dir / 'meta.json'
        if not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            if meta.get('schema') != CACHE_SCHEMA_VERSION or meta.get('stage') != stage:
                return None
            files = meta.get('files') or []
            if len(files) != 1:
                return None
            file_info = files[0]
            cached_file = entry_dir / file_info['name']
            if not cached_file.is_file() or file_sha256(cached_file) != file_info['sha256']:
                shutil.rmtree(entry_dir, ignore_errors=True)
                return None
            dst = Path(destination)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cached_file, dst)
            dst.chmod(stat.S_IREAD | stat.S_IWRITE)
            try:
                os.utime(meta_path, None)
            except OSError:
                pass
            self.record_hit()
            return meta.get('payload')
        except Exception:
            return None

    def put_file(self, stage: str, key: str, source: str | Path, payload):
        """Atomically save a single-file artifact and its metadata into the cache."""
        entry_dir = self._entry_dir(stage, key)
        entry_dir.parent.mkdir(parents=True, exist_ok=True)
        staging = entry_dir.parent / f'.tmp-{key[:12]}-{uuid.uuid4().hex[:8]}'
        try:
            staging.mkdir(parents=True, exist_ok=True)
            src = Path(source)
            stored_name = 'artifact' + (src.suffix or '.bin')
            stored_path = staging / stored_name
            shutil.copy2(src, stored_path)
            meta = {
                'schema': CACHE_SCHEMA_VERSION,
                'stage': stage,
                'createdAt': time.time(),
                'payload': payload,
                'files': [{'name': stored_name, 'sha256': file_sha256(stored_path)}],
            }
            (staging / 'meta.json').write_text(json.dumps(meta), encoding='utf-8')
            if entry_dir.exists():
                shutil.rmtree(staging, ignore_errors=True)
                return
            try:
                os.replace(staging, entry_dir)
            except OSError:
                # Another thread/process populated the same key concurrently.
                shutil.rmtree(staging, ignore_errors=True)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)

    def get_plot_pages(self, stage: str, key: str, destination_dir: str | Path):
        """Restore a cached plot-review PDF directory; returns page records or None."""
        if not self.read_enabled:
            return None
        entry_dir = self._entry_dir(stage, key)
        meta_path = entry_dir / 'meta.json'
        if not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            if meta.get('schema') != CACHE_SCHEMA_VERSION or meta.get('stage') != stage:
                return None
            files = meta.get('files') or []
            pages_meta = meta.get('payload') or []
            if not files or len(files) != len(pages_meta):
                return None
            for info in files:
                cached_file = entry_dir / info['name']
                if not cached_file.is_file() or file_sha256(cached_file) != info['sha256']:
                    shutil.rmtree(entry_dir, ignore_errors=True)
                    return None
            dst_dir = Path(destination_dir)
            dst_dir.mkdir(parents=True, exist_ok=True)
            restored = []
            for page_meta, info in zip(pages_meta, files):
                cached_file = entry_dir / info['name']
                dst_file = dst_dir / info['name']
                shutil.copy2(cached_file, dst_file)
                dst_file.chmod(stat.S_IREAD | stat.S_IWRITE)
                record = dict(page_meta)
                record['file'] = str(dst_file)
                restored.append(record)
            try:
                os.utime(meta_path, None)
            except OSError:
                pass
            self.record_hit()
            return restored
        except Exception:
            return None

    def put_plot_pages(self, stage: str, key: str, pages: list[dict]):
        """Atomically cache a plot-review drawing's output PDFs and page metadata."""
        if not pages:
            return
        entry_dir = self._entry_dir(stage, key)
        entry_dir.parent.mkdir(parents=True, exist_ok=True)
        staging = entry_dir.parent / f'.tmp-{key[:12]}-{uuid.uuid4().hex[:8]}'
        try:
            staging.mkdir(parents=True, exist_ok=True)
            files_meta = []
            pages_payload = []
            for idx, page in enumerate(pages):
                src = Path(page['file'])
                stored_name = f'{idx:04d}.pdf'
                stored_path = staging / stored_name
                shutil.copy2(src, stored_path)
                files_meta.append({'name': stored_name, 'sha256': file_sha256(stored_path)})
                cleaned_record = {k: v for k, v in page.items() if k != 'file'}
                pages_payload.append(cleaned_record)
            meta = {
                'schema': CACHE_SCHEMA_VERSION,
                'stage': stage,
                'createdAt': time.time(),
                'payload': pages_payload,
                'files': files_meta,
            }
            (staging / 'meta.json').write_text(json.dumps(meta), encoding='utf-8')
            if entry_dir.exists():
                shutil.rmtree(staging, ignore_errors=True)
                return
            try:
                os.replace(staging, entry_dir)
            except OSError:
                shutil.rmtree(staging, ignore_errors=True)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)

    def get_json(self, stage: str, key: str):
        """Restore a cached metadata-only entry (no binary file)."""
        if not self.read_enabled:
            return None
        entry_dir = self._entry_dir(stage, key)
        meta_path = entry_dir / 'meta.json'
        if not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            if meta.get('schema') != CACHE_SCHEMA_VERSION or meta.get('stage') != stage:
                return None
            try:
                os.utime(meta_path, None)
            except OSError:
                pass
            self.record_hit()
            return meta.get('payload')
        except Exception:
            return None

    def put_json(self, stage: str, key: str, payload):
        entry_dir = self._entry_dir(stage, key)
        entry_dir.parent.mkdir(parents=True, exist_ok=True)
        staging = entry_dir.parent / f'.tmp-{key[:12]}-{uuid.uuid4().hex[:8]}'
        try:
            staging.mkdir(parents=True, exist_ok=True)
            meta = {
                'schema': CACHE_SCHEMA_VERSION,
                'stage': stage,
                'createdAt': time.time(),
                'payload': payload,
                'files': [],
            }
            (staging / 'meta.json').write_text(json.dumps(meta), encoding='utf-8')
            if entry_dir.exists():
                shutil.rmtree(staging, ignore_errors=True)
                return
            try:
                os.replace(staging, entry_dir)
            except OSError:
                shutil.rmtree(staging, ignore_errors=True)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)

    def prune(self):
        """Remove expired entries and trim total cache size below max_bytes (LRU)."""
        if not self.root.is_dir():
            return
        now = time.time()
        entries = []
        total_bytes = 0
        try:
            for meta_path in self.root.glob('*/*/*/meta.json'):
                entry_dir = meta_path.parent
                try:
                    mtime = meta_path.stat().st_mtime
                except OSError:
                    continue
                if self.max_age_seconds > 0 and (now - mtime) > self.max_age_seconds:
                    shutil.rmtree(entry_dir, ignore_errors=True)
                    continue
                size = 0
                try:
                    for item in entry_dir.iterdir():
                        if item.is_file():
                            size += item.stat().st_size
                except OSError:
                    continue
                entries.append((mtime, size, entry_dir))
                total_bytes += size
            # Also clean any orphaned .tmp-* directories older than 1 hour.
            for tmp_dir in self.root.glob('*/*/.tmp-*'):
                try:
                    if (now - tmp_dir.stat().st_mtime) > 3600:
                        shutil.rmtree(tmp_dir, ignore_errors=True)
                except OSError:
                    continue
            if self.max_bytes > 0 and total_bytes > self.max_bytes:
                entries.sort(key=lambda row: row[0])  # Oldest first
                for _, size, entry_dir in entries:
                    if total_bytes <= self.max_bytes:
                        break
                    shutil.rmtree(entry_dir, ignore_errors=True)
                    total_bytes -= size
        except Exception:
            pass
