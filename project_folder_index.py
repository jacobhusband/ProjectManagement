"""
ACIES Project Management — project folder index for the P: and M: drives.

A project folder starts with its six-digit number ("251406 BofA - Peppertree Plaza")
and sits at most four folders below a drive (P:\\Client\\Year\\Project or
M:\\Client\\Sub\\Year\\Project). The index lists those folders by walking only the
levels above them, as the AutoCAD ribbon's ProjectIndex does, and caches the list in
the app data folder (same file layout as the ribbon's cache, which it can also read).

`lookup_project_folder` answers one intake proposal: the project's own folder when it
exists, otherwise the closest existing parent folder where it would be created.
"""

from __future__ import annotations

import json
import ntpath
import os
import re
import threading
import time
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

INDEX_SCHEMA = 1
INDEX_FILENAME = "project_folder_index.json"
MAX_DEPTH = 4
DEFAULT_MAX_AGE_SECONDS = 12 * 3600
# The first scan takes a minute or two over VPN: answer "indexing" quickly and let the UI poll.
DEFAULT_LOOKUP_WAIT_SECONDS = 8.0
ROOT_PROBE_TIMEOUT_SECONDS = 4.0
ROOT_PROBE_CACHE_SECONDS = 60.0
LIVE_CHECK_TIMEOUT_SECONDS = 2.5
SCAN_WORKERS = 6

# The office maps these drives to the project shares; saved paths use the drive letter.
DRIVE_MAPPINGS: Tuple[Tuple[str, str], ...] = (
    ("P:\\", "\\\\acies.lan\\cachedrive\\projects\\"),
    ("M:\\", "\\\\acies.lan\\cachedrive\\projects2\\"),
)
DEFAULT_ROOTS: Tuple[str, ...] = tuple(letter for letter, _ in DRIVE_MAPPINGS)

PROJECT_FOLDER_RE = re.compile(r"^(?P<number>\d{6})(?!\d)[\s\-_.,]*(?P<name>.*)$")
LEADING_NUMBER_RE = re.compile(r"^\s*(\d{6})(?!\d)")
NUMBER_IN_TEXT_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
YEAR_FOLDER_RE = re.compile(r"^(19|20)\d{2}$")
ABSOLUTE_PATH_RE = re.compile(r"^(?:[A-Za-z]:\\|\\\\[^\\]+\\[^\\]+)")
EMAIL_DOMAIN_RE = re.compile(r"@([A-Za-z0-9.\-]+)")

SKIP_FOLDER_NAMES = frozenset({"$recycle.bin", "system volume information", "fonts", "dfsrprivate"})
ARCHIVE_FOLDER_NAMES = frozenset({"archive", "archives", "0 archive", "_archive", "old", "superseded"})
FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_SYSTEM = 0x4

# Words that say nothing about which project a name means.
STOP_TOKENS = frozenset({
    "the", "and", "of", "at", "in", "for", "on", "to", "ca", "inc", "llc", "co",
    "ste", "suite", "unit", "st", "ave", "av", "blvd", "dr", "rd", "street", "avenue",
    "road", "drive", "boulevard", "ln", "lane", "way", "ct", "court", "pkwy", "parkway",
    "hwy", "highway", "pl", "place", "bldg", "building", "floor", "tenant", "improvement",
    "ti", "project", "projects", "new", "remodel",
})

# Sender domains that never name an architect or client folder.
GENERIC_EMAIL_LABELS = frozenset({
    "gmail", "googlemail", "yahoo", "outlook", "hotmail", "live", "msn", "icloud", "me",
    "aol", "comcast", "att", "sbcglobal", "verizon", "mail", "email", "office365",
    "onmicrosoft", "microsoft", "sharepoint",
})
DOMAIN_SUFFIX_LABELS = frozenset({"com", "net", "org", "us", "io", "co", "biz", "info", "edu", "gov", "ca", "uk"})

NAME_EXACT_MIN_SCORE = 0.75
NAME_EXACT_MARGIN = 0.2
NAME_CANDIDATE_MIN_SCORE = 0.5
SIMILAR_PROJECT_MIN_SCORE = 0.25
BRAND_MIN_SCORE = 0.5
SIMILAR_PROJECT_POOL = 40
MAX_CANDIDATES = 5


# --------------------------------------------------------------------------- paths


def canonical_path(path: Any) -> str:
    """Drive-letter form of a path on a project share, without a trailing slash."""
    value = str(path or "").strip().strip("\"'").strip()
    if not value:
        return ""
    value = value.replace("/", "\\")
    lowered = value.lower()
    for letter, unc in DRIVE_MAPPINGS:
        if lowered == unc.rstrip("\\"):
            return letter
        if lowered.startswith(unc):
            value = letter + value[len(unc):]
            break
    value = ntpath.normpath(value)
    if len(value) >= 2 and value[1] == ":":
        value = value[0].upper() + value[1:]
        if len(value) == 2:
            value += "\\"
    if len(value) > 3 and value.endswith("\\"):
        value = value.rstrip("\\")
    return value


def is_absolute_path(path: str) -> bool:
    return bool(ABSOLUTE_PATH_RE.match(path or ""))


def path_leaf(path: str) -> str:
    return ntpath.basename(str(path or "").rstrip("\\/"))


def path_parent(path: str) -> str:
    value = str(path or "").rstrip("\\/")
    if not value:
        return ""
    parent = ntpath.dirname(value)
    if not parent or parent.lower() == value.lower():
        return ""
    return canonical_path(parent)


def path_ancestors(path: str) -> List[str]:
    """Parents of a path, nearest first, ending at the drive or share root."""
    out: List[str] = []
    current = canonical_path(path)
    while True:
        parent = path_parent(current)
        if not parent or parent.lower() == current.lower():
            break
        out.append(parent)
        current = parent
    return out


def path_depth(path: str) -> int:
    """Folders below the drive root: P:\\ is 0, P:\\Gensler is 1."""
    value = canonical_path(path)
    if not value:
        return -1
    drive, rest = ntpath.splitdrive(value)
    return len([part for part in rest.split("\\") if part])


def is_under(root: str, path: str) -> bool:
    r = canonical_path(root).lower()
    p = canonical_path(path).lower()
    if not r or not p:
        return False
    if r == p:
        return True
    prefix = r if r.endswith("\\") else r + "\\"
    return p.startswith(prefix)


def parse_project_folder(folder_name: Any) -> Optional[Tuple[str, str]]:
    match = PROJECT_FOLDER_RE.match(str(folder_name or "").strip())
    if not match:
        return None
    return match.group("number"), match.group("name").strip()


def is_year_folder(folder_name: Any) -> bool:
    return bool(YEAR_FOLDER_RE.match(str(folder_name or "").strip()))


# --------------------------------------------------------------------------- names


def name_tokens(text: Any) -> Dict[str, float]:
    """Words of a project name with weights: street numbers count double."""
    raw = str(text or "").lower().replace("&", " and ")
    out: Dict[str, float] = {}
    for token in re.split(r"[^a-z0-9]+", raw):
        if len(token) < 2 or token in STOP_TOKENS:
            continue
        weight = 2.0 if token.isdigit() and len(token) >= 3 else 1.0
        if weight > out.get(token, 0.0):
            out[token] = weight
    return out


BRAND_SPLIT_RE = re.compile(r"\s[-–—]\s|,|\(|:|\s@\s")


def brand_of(name: Any) -> str:
    """The client part a project name starts with: "BofA - Cedar Shields, ..." gives "BofA"."""
    text = str(name or "").strip()
    return BRAND_SPLIT_RE.split(text, 1)[0].strip() if text else ""


def brand_tokens(name: Any) -> frozenset:
    return frozenset(name_tokens(brand_of(name)))


def brand_similarity(query: frozenset, candidate: frozenset) -> float:
    """Dice overlap of two client names, so "BofA ATM Lobby" still resembles "BofA"."""
    if not query or not candidate:
        return 0.0
    return 2.0 * len(query & candidate) / (len(query) + len(candidate))


def name_similarity(query: Dict[str, float], candidate: Dict[str, float]) -> float:
    """Share of the query's weighted words that the candidate name also has."""
    total = sum(query.values())
    if total <= 0 or not candidate:
        return 0.0
    return sum(weight for token, weight in query.items() if token in candidate) / total


def _compact(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def sender_domain_labels(sender: Any) -> List[str]:
    """Organization words from an email sender ("jo@gensler.com" gives ["gensler"])."""
    labels: List[str] = []
    for domain in EMAIL_DOMAIN_RE.findall(str(sender or "")):
        for part in domain.lower().split("."):
            label = _compact(part)
            if (
                len(label) >= 3
                and label not in DOMAIN_SUFFIX_LABELS
                and label not in GENERIC_EMAIL_LABELS
                and "acies" not in label
                and label not in labels
            ):
                labels.append(label)
    return labels


def _label_matches_folder(label: str, folder_name: str) -> bool:
    folder = _compact(folder_name)
    if len(folder) < 3 or len(label) < 3:
        return False
    if folder == label:
        return True
    if min(len(folder), len(label)) < 4:
        return False
    return folder in label or label in folder


# --------------------------------------------------------------------------- entries


class ProjectFolderEntry:
    __slots__ = ("path", "folder", "number", "name", "parent", "created", "segments", "tokens", "brand")

    def __init__(self, path: str, created: str = "", segments: Optional[Sequence[str]] = None) -> None:
        self.path = canonical_path(path)
        self.folder = path_leaf(self.path)
        parsed = parse_project_folder(self.folder) or ("", self.folder)
        self.number, self.name = parsed
        self.parent = path_parent(self.path)
        self.created = str(created or "")
        if segments is None:
            drive, rest = ntpath.splitdrive(self.parent)
            segments = [part for part in rest.split("\\") if part]
        self.segments = list(segments)
        self.tokens = name_tokens(self.name)
        self.brand = brand_tokens(self.name)

    def to_cache_row(self) -> List[str]:
        return [self.path, self.created, "\\".join(self.segments)]

    def describe(self) -> Dict[str, str]:
        return {"number": self.number, "name": self.name, "path": self.path, "folderName": self.folder}


class IndexContext:
    """Lookup tables built once per index version."""

    def __init__(self, entries: Sequence[ProjectFolderEntry]) -> None:
        self.entries = list(entries)
        self.by_number: Dict[str, List[ProjectFolderEntry]] = defaultdict(list)
        self.by_path: Dict[str, ProjectFolderEntry] = {}
        self.known_folders = set()
        for entry in self.entries:
            if entry.number:
                self.by_number[entry.number].append(entry)
            self.by_path[entry.path.lower()] = entry
            for ancestor in [entry.parent] + path_ancestors(entry.parent):
                key = ancestor.lower()
                if not key or key in self.known_folders:
                    break
                self.known_folders.add(key)


# --------------------------------------------------------------------------- scanning


def _entry_is_hidden(entry: os.DirEntry) -> bool:
    try:
        attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attributes & (FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM))


def _entry_created(entry: os.DirEntry) -> str:
    try:
        stat = entry.stat(follow_symlinks=False)
        stamp = getattr(stat, "st_birthtime", None) or stat.st_ctime
        return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d")
    except (OSError, OverflowError, ValueError):
        return ""


def _list_child_folders(path: str) -> List[os.DirEntry]:
    try:
        with os.scandir(path) as iterator:
            children = []
            for entry in iterator:
                name = entry.name
                lowered = name.strip().lower()
                if (
                    lowered in SKIP_FOLDER_NAMES
                    or lowered in ARCHIVE_FOLDER_NAMES
                    or name.startswith((".", "~"))
                ):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if _entry_is_hidden(entry):
                    continue
                children.append(entry)
            return children
    except OSError:
        return []


def _walk(entry: os.DirEntry, depth: int, above: List[str], found: List[ProjectFolderEntry]) -> None:
    if parse_project_folder(entry.name):
        # The listing that found this folder already carries its dates.
        found.append(ProjectFolderEntry(entry.path, _entry_created(entry), above))
        return
    if depth >= MAX_DEPTH:
        return
    below = above + [entry.name]
    for child in _list_child_folders(entry.path):
        _walk(child, depth + 1, below, found)


def scan_project_folders(roots: Iterable[str], workers: int = SCAN_WORKERS) -> List[ProjectFolderEntry]:
    """Every project folder under the roots, newest number first."""
    found: List[ProjectFolderEntry] = []
    for root in roots:
        top = _list_child_folders(root)
        if not top:
            continue

        def walk_top(entry: os.DirEntry) -> List[ProjectFolderEntry]:
            bucket: List[ProjectFolderEntry] = []
            _walk(entry, 1, [], bucket)
            return bucket

        with ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="project-index") as pool:
            for bucket in pool.map(walk_top, top):
                found.extend(bucket)

    unique: Dict[str, ProjectFolderEntry] = {}
    for entry in found:
        unique.setdefault(entry.path.lower(), entry)
    return sorted(unique.values(), key=lambda e: (-int(e.number or 0), e.path.lower()))


def run_with_timeout(fn: Callable[[], Any], timeout: float, default: Any) -> Any:
    """Runs a call that may hang on an offline network drive; gives up after the timeout."""
    box: Dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except Exception:  # noqa: BLE001 - an unreachable share raises many kinds of errors
            box["value"] = default

    worker = threading.Thread(target=target, name="project-folder-probe", daemon=True)
    worker.start()
    worker.join(timeout)
    return box.get("value", default)


def configured_roots() -> List[str]:
    """The AutoCAD ribbon's index-roots.txt when present (one root per line), else P:\\ and M:\\."""
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    settings = os.path.join(local_app_data, "ACIES", "AutoCAD", "index-roots.txt") if local_app_data else ""
    roots: List[str] = []
    if settings:
        try:
            with open(settings, "r", encoding="utf-8") as handle:
                roots = [
                    line.strip()
                    for line in handle
                    if line.strip() and not line.strip().startswith("#")
                ]
        except OSError:
            roots = []
    return roots or list(DEFAULT_ROOTS)


def autocad_ribbon_cache_path() -> str:
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if not local_app_data:
        return ""
    return os.path.join(local_app_data, "ACIES", "AutoCAD", "project-index.json")


def _utc_iso(stamp: float) -> str:
    if stamp <= 0:
        return ""
    return datetime.fromtimestamp(stamp, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_utc(text: Any) -> float:
    raw = str(text or "").strip()
    if not raw:
        return 0.0
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def read_index_cache(path: str) -> Tuple[List[ProjectFolderEntry], float]:
    if not path or not os.path.isfile(path):
        return [], 0.0
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            document = json.load(handle)
    except (OSError, ValueError):
        return [], 0.0
    if not isinstance(document, dict) or document.get("schema") != INDEX_SCHEMA:
        return [], 0.0
    entries: List[ProjectFolderEntry] = []
    for row in document.get("projects") or []:
        if not isinstance(row, list) or not row or not isinstance(row[0], str):
            continue
        created = row[1] if len(row) > 1 and isinstance(row[1], str) else ""
        segments = None
        if len(row) > 2 and isinstance(row[2], str):
            segments = [part for part in row[2].split("\\") if part]
        entry = ProjectFolderEntry(row[0], created, segments)
        if entry.number:
            entries.append(entry)
    return entries, _parse_utc(document.get("builtUtc"))


def write_index_cache(path: str, entries: Sequence[ProjectFolderEntry], roots: Sequence[str], elapsed: float) -> None:
    document = {
        "schema": INDEX_SCHEMA,
        "builtUtc": _utc_iso(time.time()),
        "elapsedMs": int(elapsed * 1000),
        "roots": list(roots),
        "count": len(entries),
        "projects": [entry.to_cache_row() for entry in entries],
    }
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp_path = os.path.join(os.path.dirname(path) or ".", f".{os.path.basename(path)}.{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(document, handle, ensure_ascii=False, separators=(",", ":"))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, path)


# --------------------------------------------------------------------------- lookup


class _Query:
    def __init__(self, raw: Dict[str, Any], today: date) -> None:
        number_text = str(raw.get("number") or raw.get("id") or "").strip()
        name = str(raw.get("name") or "").strip()
        nick = str(raw.get("nick") or "").strip()
        hint = canonical_path(raw.get("path") or "")
        self.path_hint = hint if is_absolute_path(hint) else ""

        number_match = LEADING_NUMBER_RE.match(number_text)
        name_match = LEADING_NUMBER_RE.match(name)
        hint_parsed = parse_project_folder(path_leaf(self.path_hint)) if self.path_hint else None
        if number_match:
            self.number = number_match.group(1)
        elif name_match:
            self.number = name_match.group(1)
        elif hint_parsed:
            self.number = hint_parsed[0]
        else:
            self.number = ""
        if name_match:
            name = name[name_match.end():].strip(" -_.,")

        self.name = name or nick or (hint_parsed[1] if hint_parsed else "")
        self.tokens = name_tokens(self.name)
        self.brand = brand_tokens(self.name)
        subject = str(raw.get("subject") or "")
        self.subject_numbers = [n for n in dict.fromkeys(NUMBER_IN_TEXT_RE.findall(subject)) if n != self.number]
        self.sender_labels = sender_domain_labels(raw.get("sender") or "")
        year = today.year
        if self.number:
            from_number = 2000 + int(self.number[:2])
            if 2000 <= from_number <= today.year + 1:
                year = from_number
        self.target_year = year


def _short_list(entries: Sequence[ProjectFolderEntry], limit: int = 2) -> str:
    return ", ".join(f"{e.number} {e.name}".strip() for e in entries[:limit])


def _exact_result(entry: ProjectFolderEntry, matched_by: str, message: str, candidates: Sequence[Dict[str, Any]] = ()) -> Dict[str, Any]:
    return {
        "status": "exact",
        "matchedBy": matched_by,
        "projectNumber": entry.number,
        "projectName": entry.name,
        "folderName": entry.folder,
        "path": entry.path,
        "parentSource": "",
        "message": message,
        "candidates": list(candidates)[:MAX_CANDIDATES],
    }


def _candidate(entry: ProjectFolderEntry, score: float, reason: str) -> Dict[str, Any]:
    out = entry.describe()
    out["score"] = round(score, 3)
    out["reason"] = reason
    return out


def _drive_label(path: str) -> str:
    drive = ntpath.splitdrive(path)[0]
    return drive if drive.endswith(":") else (drive or path)


def _folder_exists(path: str, context: IndexContext, dir_exists: Optional[Callable[[str], bool]]) -> bool:
    if not path:
        return False
    if path.lower() in context.known_folders:
        return True
    return bool(dir_exists and dir_exists(path))


def _score_by_name(context: IndexContext, query: _Query) -> List[Tuple[float, ProjectFolderEntry]]:
    if not query.tokens:
        return []
    scored = []
    for entry in context.entries:
        score = name_similarity(query.tokens, entry.tokens)
        if score > 0:
            scored.append((score, entry))
    scored.sort(key=lambda item: (-item[0], -int(item[1].number or 0), item[1].path.lower()))
    return scored


def _infer_parent_from_similar(
    query: _Query,
    context: IndexContext,
    dir_exists: Optional[Callable[[str], bool]],
) -> Tuple[str, List[ProjectFolderEntry]]:
    """The folder where this client's projects live, in the project's year when that folder exists.

    Only the client part of the name counts ("BofA" in "BofA, 406 N. Euclid Ave., Anaheim"):
    the address and city say nothing about which architect's folder a project goes in.
    """
    pool: List[Tuple[float, ProjectFolderEntry]] = []
    if query.brand:
        for entry in context.entries:
            score = brand_similarity(query.brand, entry.brand)
            if score >= BRAND_MIN_SCORE and entry.parent:
                pool.append((score, entry))
    # Most alike first, then the newest: the folders a client uses change over the years.
    pool.sort(key=lambda item: (-item[0], -int(item[1].number or 0)))

    groups: Dict[str, Dict[str, Any]] = {}
    for score, entry in pool[:SIMILAR_PROJECT_POOL]:
        has_year = is_year_folder(path_leaf(entry.parent))
        base = path_parent(entry.parent) if has_year else entry.parent
        if not base:
            continue
        group = groups.setdefault(base.lower(), {"base": base, "hasYear": has_year, "score": 0.0, "examples": []})
        group["hasYear"] = group["hasYear"] or has_year
        group["score"] += score
        group["examples"].append(entry)

    # The sender's firm decides between architects: a Nelson email about a BofA branch
    # belongs under Nelson even when most BofA projects sit under another firm.
    if query.sender_labels:
        from_sender = {}
        for key, group in groups.items():
            parts = [part for part in ntpath.splitdrive(group["base"])[1].split("\\") if part]
            if any(_label_matches_folder(label, part) for label in query.sender_labels for part in parts):
                from_sender[key] = group
        if from_sender:
            groups = from_sender
        else:
            # A new client for this architect: their own folder, in the project's year if it has one.
            firm = _sender_top_folder(query, context)
            if firm:
                year_folder = canonical_path(ntpath.join(firm, str(query.target_year)))
                return (year_folder if _folder_exists(year_folder, context, dir_exists) else firm), []

    if not groups:
        return "", []

    best = max(
        groups.values(),
        key=lambda g: (g["score"], max(int(e.number or 0) for e in g["examples"])),
    )
    if best["hasYear"]:
        year_folder = canonical_path(ntpath.join(best["base"], str(query.target_year)))
        if _folder_exists(year_folder, context, dir_exists):
            return year_folder, best["examples"]
    return best["base"], best["examples"]


def _sender_top_folder(query: _Query, context: IndexContext) -> str:
    """The top-level folder named for the sender's firm ("M:\\Gensler"), when one exists."""
    if not query.sender_labels:
        return ""
    counts: Dict[str, Tuple[str, int]] = {}
    for entry in context.entries:
        if not entry.segments:
            continue
        top_name = entry.segments[0]
        if not any(_label_matches_folder(label, top_name) for label in query.sender_labels):
            continue
        # The segments run from the scanned root down to the project's parent.
        top = entry.parent
        for _ in range(len(entry.segments) - 1):
            top = path_parent(top)
        if not top or path_leaf(top).lower() != top_name.lower():
            continue
        path, count = counts.get(top.lower(), (top, 0))
        counts[top.lower()] = (path, count + 1)
    if not counts:
        return ""
    return max(counts.values(), key=lambda item: item[1])[0]


def lookup_project_folder(
    raw_query: Dict[str, Any],
    context: IndexContext,
    *,
    dir_exists: Optional[Callable[[str], bool]] = None,
    list_dirs: Optional[Callable[[str], List[str]]] = None,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """Finds a proposal's project folder, or the closest existing parent folder for it."""
    query = _Query(raw_query or {}, today or date.today())
    # Another client is never the same project, however many address words match.
    scored = [
        (score, entry)
        for score, entry in _score_by_name(context, query)
        if score >= NAME_EXACT_MIN_SCORE
        or not query.brand
        or brand_similarity(query.brand, entry.brand) >= BRAND_MIN_SCORE
    ]

    # 1. The suggested path is itself a known project folder.
    if query.path_hint:
        entry = context.by_path.get(query.path_hint.lower())
        if entry and (not query.number or entry.number == query.number):
            return _exact_result(entry, "path", f"Found the suggested project folder on {_drive_label(entry.path)}.")

    # 2. The project number.
    if query.number:
        matches = context.by_number.get(query.number, [])
        if matches:
            ranked = sorted(
                matches,
                key=lambda e: (
                    0 if query.path_hint and e.path.lower() == query.path_hint.lower() else 1,
                    -name_similarity(query.tokens, e.tokens) if query.tokens else 0.0,
                    e.path.lower(),
                ),
            )
            best = ranked[0]
            others = [_candidate(e, 1.0, "Same project number") for e in ranked[1:]]
            note = f" {len(ranked)} folders use this number." if len(ranked) > 1 else ""
            return _exact_result(
                best,
                "number",
                f"Found project {best.number} on {_drive_label(best.path)}.{note}",
                others,
            )

    # 3. The suggested path exists but the index has not seen it yet.
    if query.path_hint and dir_exists:
        parsed = parse_project_folder(path_leaf(query.path_hint))
        if parsed and (not query.number or parsed[0] == query.number) and dir_exists(query.path_hint):
            entry = ProjectFolderEntry(query.path_hint)
            return _exact_result(entry, "path", f"Found the suggested project folder on {_drive_label(entry.path)}.")

    # 4. No number: a project number in the email subject, then the project name.
    if not query.number:
        for subject_number in query.subject_numbers:
            for entry in context.by_number.get(subject_number, []):
                similarity = name_similarity(query.tokens, entry.tokens) if query.tokens else 1.0
                if similarity >= SIMILAR_PROJECT_MIN_SCORE:
                    return _exact_result(
                        entry,
                        "subject",
                        f"Found project {entry.number} (from the email subject) on {_drive_label(entry.path)}.",
                    )
        if scored:
            top_score, top_entry = scored[0]
            runner_up = next((s for s, e in scored[1:] if e.path.lower() != top_entry.path.lower()), 0.0)
            if top_score >= NAME_EXACT_MIN_SCORE and top_score - runner_up >= NAME_EXACT_MARGIN:
                others = [
                    _candidate(e, s, "Similar name")
                    for s, e in scored[1:]
                    if s >= NAME_CANDIDATE_MIN_SCORE
                ]
                return _exact_result(
                    top_entry,
                    "name",
                    f"Found a project folder with this name on {_drive_label(top_entry.path)}.",
                    others,
                )

    candidates = [
        _candidate(e, s, "Similar name")
        for s, e in scored
        if s >= NAME_CANDIDATE_MIN_SCORE and (not query.number or e.number != query.number)
    ][:MAX_CANDIDATES]

    # 5. Closest existing parent: along the suggested path, or where similar projects live.
    hint_parent = ""
    if query.path_hint:
        hint_chain = [query.path_hint] + path_ancestors(query.path_hint)
        if parse_project_folder(path_leaf(query.path_hint)):
            hint_chain = hint_chain[1:]
        hint_parent = next((p for p in hint_chain if _folder_exists(p, context, dir_exists)), "")
    inferred, examples = _infer_parent_from_similar(query, context, dir_exists)

    hint_depth = path_depth(hint_parent) if hint_parent else -1
    if inferred and (hint_depth < 1 or (is_under(hint_parent, inferred) and path_depth(inferred) > hint_depth)):
        parent, source = inferred, ("similar_projects" if examples else "sender")
    elif hint_depth >= 1:
        parent, source, examples = hint_parent, "path_hint", []
    else:
        parent, source = "", ""

    # 6. The index may be older than the folder: look inside the parent once.
    if query.number and parent and list_dirs:
        for child in list_dirs(parent):
            parsed = parse_project_folder(child)
            if parsed and parsed[0] == query.number:
                entry = ProjectFolderEntry(ntpath.join(parent, child))
                return _exact_result(entry, "number", f"Found project {entry.number} on {_drive_label(entry.path)}.")

    missing = f"No folder for {query.number} yet." if query.number else "No project folder matched."
    if parent and path_depth(parent) >= 1:
        if source == "similar_projects":
            reason = f" Closest parent folder, where similar projects live ({_short_list(examples)})."
        elif source == "sender":
            reason = " Closest parent folder, named for the sender's firm."
        else:
            reason = " Closest existing folder on the suggested path."
        return {
            "status": "parent",
            "matchedBy": "",
            "projectNumber": "",
            "projectName": "",
            "folderName": path_leaf(parent),
            "path": parent,
            "parentSource": source,
            "message": missing + reason,
            "candidates": candidates,
        }

    return {
        "status": "not_found",
        "matchedBy": "",
        "projectNumber": "",
        "projectName": "",
        "folderName": "",
        "path": "",
        "parentSource": "",
        "message": missing + " No parent folder could be inferred either.",
        "candidates": candidates,
    }


# --------------------------------------------------------------------------- index


class ProjectFolderIndex:
    """The cached list of project folders, refreshed in the background twice a day."""

    def __init__(
        self,
        cache_dir: str,
        *,
        roots: Optional[Sequence[str]] = None,
        extra_cache_paths: Optional[Sequence[str]] = None,
        max_age_seconds: float = DEFAULT_MAX_AGE_SECONDS,
    ) -> None:
        self.cache_path = os.path.join(str(cache_dir), INDEX_FILENAME)
        self.roots = list(roots) if roots else configured_roots()
        self.extra_cache_paths = list(extra_cache_paths) if extra_cache_paths is not None else [autocad_ribbon_cache_path()]
        self.max_age_seconds = max_age_seconds
        self._lock = threading.RLock()
        self._entries: Optional[List[ProjectFolderEntry]] = None
        self._context: Optional[IndexContext] = None
        self._built_at = 0.0
        self._source = ""
        self._scan_thread: Optional[threading.Thread] = None
        self._scan_done = threading.Event()
        self._scan_done.set()
        self._root_probe: Dict[str, Tuple[bool, float]] = {}
        self.last_error = ""
        self.last_scan_seconds = 0.0

    # -- cache

    def _load_cache_locked(self) -> None:
        best_entries: List[ProjectFolderEntry] = []
        best_built = 0.0
        best_source = ""
        for path, source in [(self.cache_path, "app")] + [(p, "autocad") for p in self.extra_cache_paths if p]:
            entries, built = read_index_cache(path)
            if entries and built > best_built:
                best_entries, best_built, best_source = entries, built, source
        self._entries = best_entries if best_entries else None
        self._context = None
        self._built_at = best_built
        self._source = best_source

    # -- drives

    def root_reachable(self, root: str) -> bool:
        now = time.time()
        cached = self._root_probe.get(root.lower())
        if cached and now - cached[1] < ROOT_PROBE_CACHE_SECONDS:
            return cached[0]
        reachable = bool(run_with_timeout(lambda: os.path.isdir(root), ROOT_PROBE_TIMEOUT_SECONDS, False))
        self._root_probe[root.lower()] = (reachable, now)
        return reachable

    def _root_for(self, path: str) -> str:
        for root in self.roots:
            if is_under(root, path):
                return root
        return ""

    def dir_exists(self, path: str) -> bool:
        root = self._root_for(path)
        if root and not self.root_reachable(root):
            return False
        return bool(run_with_timeout(lambda: os.path.isdir(path), LIVE_CHECK_TIMEOUT_SECONDS, False))

    def list_dirs(self, path: str) -> List[str]:
        root = self._root_for(path)
        if root and not self.root_reachable(root):
            return []
        return run_with_timeout(
            lambda: [entry.name for entry in _list_child_folders(path)],
            LIVE_CHECK_TIMEOUT_SECONDS,
            [],
        )

    # -- scanning

    def _start_scan_locked(self) -> None:
        if self._scan_thread is not None and self._scan_thread.is_alive():
            return
        self._scan_done.clear()
        self._scan_thread = threading.Thread(target=self._run_scan, name="project-folder-index", daemon=True)
        self._scan_thread.start()

    def _run_scan(self) -> None:
        try:
            started = time.time()
            self._root_probe.clear()
            reachable = [root for root in self.roots if self.root_reachable(root)]
            if not reachable:
                self.last_error = f"{' and '.join(r.rstrip(chr(92)) for r in self.roots)} drives are not reachable."
                return
            entries = scan_project_folders(reachable)
            elapsed = time.time() - started
            if not entries:
                self.last_error = f"No project folders were found on {', '.join(reachable)}."
                return
            try:
                write_index_cache(self.cache_path, entries, reachable, elapsed)
            except OSError as exc:
                self.last_error = f"Could not save the project folder index: {exc}"
            else:
                self.last_error = ""
            with self._lock:
                self._entries = entries
                self._context = None
                self._built_at = time.time()
                self._source = "scan"
                self.last_scan_seconds = elapsed
        except Exception as exc:  # noqa: BLE001 - keep the old list on any failure
            self.last_error = str(exc)
        finally:
            self._scan_done.set()

    def snapshot(self, *, force_refresh: bool = False, wait_seconds: float = DEFAULT_LOOKUP_WAIT_SECONDS) -> Optional[IndexContext]:
        """The current lookup tables; scans first when there is no list at all."""
        with self._lock:
            if self._entries is None:
                self._load_cache_locked()
            stale = time.time() - self._built_at > self.max_age_seconds
            if self._entries is None or stale or force_refresh:
                self._start_scan_locked()
            must_wait = self._entries is None or force_refresh
        if must_wait and wait_seconds > 0:
            self._scan_done.wait(wait_seconds)
        with self._lock:
            if not self._entries:
                return None
            if self._context is None:
                self._context = IndexContext(self._entries)
            return self._context

    def info(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "count": len(self._entries or []),
                "builtAt": _utc_iso(self._built_at),
                "source": self._source,
                "roots": list(self.roots),
                "scanning": not self._scan_done.is_set(),
                "error": self.last_error,
                "scanSeconds": round(self.last_scan_seconds, 1),
            }

    def lookup_many(
        self,
        queries: Sequence[Dict[str, Any]],
        *,
        force_refresh: bool = False,
        wait_seconds: float = DEFAULT_LOOKUP_WAIT_SECONDS,
        today: Optional[date] = None,
    ) -> Dict[str, Any]:
        context = self.snapshot(force_refresh=force_refresh, wait_seconds=wait_seconds)
        info = self.info()
        if context is None:
            if info["scanning"]:
                return {
                    "status": "indexing",
                    "message": "Still listing project folders on the P: and M: drives.",
                    "results": {},
                    "index": info,
                }
            return {
                "status": "unavailable",
                "message": info["error"] or "No project folders were found on the P: and M: drives.",
                "results": {},
                "index": info,
            }

        results: Dict[str, Any] = {}
        exists_cache: Dict[str, bool] = {}
        listing_cache: Dict[str, List[str]] = {}

        def cached_exists(path: str) -> bool:
            key = path.lower()
            if key not in exists_cache:
                exists_cache[key] = self.dir_exists(path)
            return exists_cache[key]

        def cached_listing(path: str) -> List[str]:
            key = path.lower()
            if key not in listing_cache:
                listing_cache[key] = self.list_dirs(path)
            return listing_cache[key]

        for position, raw in enumerate(queries or []):
            if not isinstance(raw, dict):
                continue
            key = str(raw.get("key") or position)
            results[key] = lookup_project_folder(
                raw,
                context,
                dir_exists=cached_exists,
                list_dirs=cached_listing,
                today=today,
            )
        return {"status": "success", "results": results, "index": info}


_SHARED_INDEXES: Dict[str, ProjectFolderIndex] = {}
_SHARED_LOCK = threading.Lock()


def get_shared_index(cache_dir: str) -> ProjectFolderIndex:
    key = os.path.normcase(os.path.abspath(str(cache_dir)))
    with _SHARED_LOCK:
        index = _SHARED_INDEXES.get(key)
        if index is None:
            index = ProjectFolderIndex(cache_dir)
            _SHARED_INDEXES[key] = index
        return index
