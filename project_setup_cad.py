"""Autonomous CAD background setup for Start Project.

Discovers incoming architectural DWGs (titleblock, floor plan, RCP, site plan)
under Arch/ and Xrefs/, inspects them headlessly through AutoCAD Core Console
(`ACIESCLEANJOB`), prepares the architect's titleblock and cleaned Xrefs into
Xrefs/, and configures each newly copied E-sheet (Overlay Xrefs, headless
VPFROMREG viewport matching the architect's crop/scale, Page Setup, layout tab
name, sheet title/number alignment, and Anno-Title-R view title bar scale).
"""

import filecmp
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PureWindowsPath

import clean_drawings
import project_setup

MANIFEST_FILE_NAME = "template_manifest.json"
MAX_SCAN_DEPTH = 3
MAX_SCAN_ENTRIES = 2000

TITLEBLOCK_RE = re.compile(
    r"(?i)(?:^|[\s_\-.])(?:x-?tb|x?ttbl|x?t?blk|x?title[\s_\-]?block|x-?title|title(?=\.dwg$)|tblock|x?r?[-_]?brdr|bdr|border|tb)(?:$|[\s_\-.])"
)
RCP_RE = re.compile(
    r"(?i)(?:x?rcp|reflected[\s_\-]?ceiling|ceiling[\s_\-]?plan|\bclg\b|(?<![a-z])cp\d{1,2}(?!\d)|\ba0?4[\-.]?\d|\ba2\.?2\b)"
)
FLOOR_PLAN_RE = re.compile(
    r"(?i)(?:floor[\s_\-]?plan|base[\s_\-]?floor|\bx?base\b|\bx?plan\b|aplan|(?<![a-z])a?fp\d{1,2}(?!\d)|\bfp\b|\ba0?[12][\-.]?\d|\ba-?[12]0[1-4]\b|\ba-?1\b)"
)
SITE_PLAN_RE = re.compile(
    r"(?i)(?:site[\s_\-]?plan|\bsite\b|\ba0\.?\d|\bc0?1\b|\bc101\b)"
)
NON_PLAN_RE = re.compile(
    r"(?i)(?:elevation|elev|section|detail|schedule|cover|demo|demolition|enlarged|roof|finish|furniture|life[\s_\-]?safety)"
)
DATE_PREFIX_RE = re.compile(r"(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})")


def load_template_manifest(template_folder):
    """Loads template_manifest.json if present; returns a default manifest otherwise."""
    default = {
        "schemaVersion": 1,
        "units": "inches",
        "titleblock": {
            "fileName": "x-TB.dwg",
            "xrefName": "x-TB",
            "relativePath": "..\\Xrefs\\x-TB.dwg",
            "attachmentType": "overlay",
            "layer": "E-TBLK",
        },
        "conventions": {
            "sheetNumberLayer": "E-TTLB-NO",
            "sheetTitleLayer": "E-TTLB-TITLE",
            "viewportLayer": "E-VPORT",
            "viewTitleBlock": {
                "name": "Anno-Title-R",
                "attributes": {
                    "number": "NO",
                    "title": "DETAILTITLE",
                    "conditions": "CONDITIONS",
                    "scaleLabel": "SCALE1",
                    "scaleValue": "SCALE2",
                },
            },
            "xrefLayers": {
                "floor_plan": "E-XREF-ARCH",
                "rcp": "E-XREF-RCP",
                "site_plan": "E-XREF-SITE",
            },
            "pageSetups": {
                "22x34": "ACIES-22x34",
                "24x36": "ACIES-24x36",
                "30x42": "ACIES-30x42",
                "36x48": "ACIES-36x48",
            },
        },
        "sheets": [],
    }
    if not template_folder:
        return default
    manifest_path = os.path.join(template_folder, MANIFEST_FILE_NAME)
    if not os.path.isfile(manifest_path):
        return default
    try:
        with open(manifest_path, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            return loaded
    except Exception:
        pass
    return default


def resolve_accoreconsole(configured_path=""):
    """Finds accoreconsole.exe from user settings or standard Autodesk install folders."""
    raw = str(configured_path or "").strip()
    if raw:
        p = Path(raw)
        if p.name.lower() == "accoreconsole.exe" and p.is_file():
            return str(p)
        if p.is_dir() and (p / "accoreconsole.exe").is_file():
            return str(p / "accoreconsole.exe")
        if p.parent.is_dir() and (p.parent / "accoreconsole.exe").is_file():
            return str(p.parent / "accoreconsole.exe")

    autodesk_root = Path(r"C:\Program Files\Autodesk")
    if autodesk_root.is_dir():
        candidates = sorted(
            autodesk_root.glob("AutoCAD */accoreconsole.exe"),
            reverse=True,
        )
        for cand in candidates:
            if cand.is_file():
                return str(cand)
    return ""


def _date_score(text):
    m = DATE_PREFIX_RE.search(str(text or ""))
    if not m:
        return 0
    return int(f"{m.group(1)}{m.group(2)}{m.group(3)}")


def _scan_dwg_sources(arch_folder, xrefs_folder):
    """Returns a list of candidate DWG descriptors from Arch/ (loose + newest ZIP) and Xrefs/."""
    sources = []
    seen = set()

    def add_file(path_str, origin):
        if os.path.basename(path_str).lower().startswith(("._", "acies-bg-")):
            return
        norm = os.path.normpath(path_str)
        key = os.path.normcase(norm)
        if key in seen:
            return
        seen.add(key)
        try:
            mtime = os.path.getmtime(norm)
        except OSError:
            mtime = 0.0
        rel = os.path.basename(norm)
        if origin == "arch" and arch_folder:
            try:
                rel = os.path.relpath(norm, arch_folder)
            except ValueError:
                pass
        elif origin == "xrefs" and xrefs_folder:
            try:
                rel = os.path.relpath(norm, xrefs_folder)
            except ValueError:
                pass
        sources.append({
            "id": f"file::{norm}",
            "kind": "file",
            "origin": origin,
            "path": norm,
            "fileName": os.path.basename(norm),
            "label": f"{'Arch' if origin == 'arch' else 'Xrefs'}\\{rel}",
            "mtime": mtime,
            "dateScore": _date_score(rel),
            "landlord": project_setup.landlord_reference(rel),
        })

    zip_paths = []
    if arch_folder and os.path.isdir(arch_folder):
        def _walk_arch(include_archive=False):
            scanned = 0
            stack = [(arch_folder, 0)]
            while stack and scanned < MAX_SCAN_ENTRIES:
                current, depth = stack.pop()
                try:
                    entries = list(os.scandir(current))
                except OSError:
                    continue
                for entry in entries:
                    scanned += 1
                    if scanned > MAX_SCAN_ENTRIES:
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            low_dir = entry.name.lower()
                            if low_dir == "__macosx":
                                continue
                            if depth + 1 <= MAX_SCAN_DEPTH and (
                                include_archive or low_dir not in {"archive", "0 archive", "_archive"}
                            ):
                                stack.append((entry.path, depth + 1))
                            continue
                    except OSError:
                        continue
                    low = entry.name.lower()
                    if low.endswith(".dwg"):
                        add_file(entry.path, "arch")
                    elif low.endswith(".zip") and not project_setup.landlord_reference(os.path.relpath(entry.path, arch_folder)):
                        try:
                            zip_paths.append((_date_score(entry.path), entry.stat().st_mtime, entry.path))
                        except OSError:
                            pass

        _walk_arch(include_archive=False)
        if not any(s["origin"] == "arch" and not s["landlord"] for s in sources) and not zip_paths:
            _walk_arch(include_archive=True)

    if xrefs_folder and os.path.isdir(xrefs_folder):
        try:
            for entry in os.scandir(xrefs_folder):
                if entry.is_file() and entry.name.lower().endswith(".dwg"):
                    add_file(entry.path, "xrefs")
        except OSError:
            pass

    # If Arch/ has no loose DWGs, inspect the newest ZIP archive in Arch/
    if not any(s["origin"] == "arch" and not s["landlord"] for s in sources) and zip_paths:
        zip_paths.sort(reverse=True)
        newest_zip = zip_paths[0][2]
        try:
            with zipfile.ZipFile(newest_zip, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir() or not info.filename.lower().endswith(".dwg"):
                        continue
                    base = os.path.basename(info.filename)
                    if not base or base.startswith("._"):
                        continue
                    sources.append({
                        "id": f"zip::{newest_zip}::{info.filename}",
                        "kind": "zipEntry",
                        "origin": "arch_zip",
                        "zipPath": newest_zip,
                        "entryName": info.filename,
                        "landlord": project_setup.landlord_reference(info.filename),
                        "fileName": base,
                        "label": f"{os.path.basename(newest_zip)} / {base}",
                        "mtime": zip_paths[0][1],
                        "dateScore": zip_paths[0][0],
                    })
        except Exception:
            pass

    sources.sort(key=lambda item: (-item["dateScore"], -item["mtime"], item["fileName"].lower()))
    return sources


def _score_titleblock(item):
    name = item["fileName"]
    if item["origin"] == "xrefs" and name.lower() == "x-tb.dwg":
        return 0
    if TITLEBLOCK_RE.search(name):
        # Prefer Arch titleblock over an already-copied placeholder x-TB.dwg
        return 100 if item["origin"] != "xrefs" else 40
    return 0


def _score_rcp(item):
    name = item["fileName"]
    if TITLEBLOCK_RE.search(name):
        return 0
    score = 0
    if re.search(r"(?i)(?:rcp|reflected[\s_\-]?ceiling|ceiling)", name):
        score += 100
    elif re.search(r"(?i)\ba-?140\b", name) or RCP_RE.search(name):
        score += 50
    if NON_PLAN_RE.search(name):
        score -= 40
    if score > 0 and item["origin"] == "arch":
        score += 10
    return 0 if re.search(r"(?i)-legend\b|\bviewport\b", name) else max(0, score)


def _score_floor_plan(item):
    name = item["fileName"]
    if TITLEBLOCK_RE.search(name) or re.search(r"(?i)(?:rcp|ceiling|(?<![a-z])roof(?:[ _-]*plan)?(?![a-z]))", name):
        return 0
    # Sheet wrappers may contain "plan" even when they only show a storefront or site.
    if re.search(r"(?i)(?:^|[^a-z])(?:site(?:[ _-]*plan)?|elevations?|sections?|storefront)(?:[^a-z]|$)", name):
        return 0
    score = 0
    if re.search(r"(?i)^x[-_]\d+[-_]\d+[-_]bs\.dwg$", name):
        # Consultant base plan paired with X-<job>_TB, not the A1.0 sheet wrapper.
        score += 85
    elif re.search(r"(?i)^XR[-_].+[-_]FP[ _-]+TI[.]dwg$", name):
        # The tenant floor Xref contains model geometry. A plotted A-101 wrapper
        # may contain only annotations and references to a separate base.
        score += 115
    elif re.search(r"(?i)(?:^|[-_ ])power[.]dwg$", name):
        score += 95
    elif re.search(r"(?i)(?:main[ _-]house|[-_]AQ[-_]ER[.]dwg$|equipment[ _-]rm)", name) or (
        re.search(r"(?i)(?:^|[^a-z0-9])adu(?:[^a-z0-9]|$)", name) and not _filename_size_hint(name)
    ):
        score += 55
    elif re.search(r"(?i)power[ _&-]+(?:and[ _-]+)?(?:data|communication|systems?)", name):
        score += 120
        if re.search(r"(?i)floor[ _-]*plan", name):
            score += 15
    elif re.search(r"(?i)(?:floor[\s_\-]?plan|base[\s_\-]?floor)", name):
        score += 100
    elif re.search(r"(?i)\ba-?130\b|\bpower\b|\bx?base\b|\bx?plan\b|aplan|(?<![a-z])a?fp\d{1,2}(?!\d)", name) or FLOOR_PLAN_RE.search(name):
        score += 60
    if NON_PLAN_RE.search(name):
        score -= 45
    if SITE_PLAN_RE.search(name):
        score -= 30
    if re.search(r"(?i)millwork|casework|enlarged detail", name):
        return 0
    if score > 0 and item["origin"] == "arch":
        score += 10
    return 0 if re.search(r"(?i)-legend\b|\bviewport\b", name) else max(0, score)


def _score_site_plan(item):
    name = item["fileName"]
    if TITLEBLOCK_RE.search(name):
        return 0
    if SITE_PLAN_RE.search(name) and not NON_PLAN_RE.search(name):
        return 80 + (10 if item["origin"] == "arch" else 0)
    return 0


_ZONE_BUILDING_PATS = [
    (re.compile(r"(?i)(?:^|[^a-z0-9])clergy(?:[\s_-]+bldg|[\s_-]+building)?(?:[^a-z0-9]|$)"), "clergy-building", "Clergy Building", 1),
    (re.compile(r"(?i)(?:^|[^a-z0-9])social[\s_-]+hall(?:[^a-z0-9]|$)"), "social-hall", "Social Hall", 2),
    (re.compile(r"(?i)(?:^|[^a-z0-9])main[\s_-]+house(?:[^a-z0-9]|$)"), "main-house", "Main House", 1),
    (re.compile(r"(?i)(?:^|[^a-z0-9])(?:adu|accessory[\s_-]+structure)(?:[^a-z0-9]|$)"), "adu", "ADU", 3),
    (re.compile(r"(?i)(?:^|[^a-z0-9])lap[\s_-]+pool(?:[^a-z0-9]|$)"), "lap-pool", "Lap Pool", 1),
    (re.compile(r"(?i)(?:^|[^a-z0-9])leisure[\s_-]+pool(?:[^a-z0-9]|$)"), "leisure-pool", "Leisure Pool", 2),
    (re.compile(r"(?i)(?:^|[^a-z0-9])b(?:ldg|uilding)[\s._-]*([a-z0-9])(?:[^a-z0-9]|$)"), None, None, 4),
]

_ZONE_LEVEL_PATS = [
    (re.compile(r"(?i)(?:^|[^a-z0-9])(?:basement|bsmt|b1)(?:[^a-z0-9]|$)"), "basement", "Basement", 0),
    (re.compile(r"(?i)(?:first[\s_-]*floor|1st[\s_-]*floor|ground[\s_-]*floor|level[\s_-]*0?1\b|\b1f\b|\bl0?1\b|\bgf\b|\ba-?201\b|\ba0?[23]-0?1\b)"), "level-1", "Level 1", 1),
    (re.compile(r"(?i)(?:second[\s_-]*(?:floor|level)|2nd[\s_-]*(?:floor|level)|level[\s_-]*0?2\b|\b2f\b|\bl0?2\b|\ba-?202\b|\ba0?[23]-0?2\b)"), "level-2", "Level 2", 2),
    (re.compile(r"(?i)(?:third[\s_-]*(?:floor|level)|3rd[\s_-]*(?:floor|level)|level[\s_-]*0?3\b|\b3f\b|\bl0?3\b|\ba-?203\b|\ba0?[23]-0?3\b)"), "level-3", "Level 3", 3),
    (re.compile(r"(?i)(?:fourth[\s_-]*(?:floor|level)|4th[\s_-]*(?:floor|level)|level[\s_-]*0?4\b|\b4f\b|\bl0?4\b|\ba-?204\b|\ba0?[23]-0?4\b)"), "level-4", "Level 4", 4),
    (re.compile(r"(?i)(?:fifth[\s_-]*(?:floor|level)|5th[\s_-]*(?:floor|level)|level[\s_-]*0?5\b|\b5f\b|\bl0?5\b)"), "level-5", "Level 5", 5),
]


def _extract_zone(name):
    """Extract a canonical (zone_id, zone_label, sort_key) from a plan DWG filename, or None."""
    stem = Path(str(name or "")).stem.replace("_", " ")
    if not stem or re.search(r"(?i)\broof\b", stem):
        return None
    b_key, b_label, b_ord = "", "", 0
    for pat, key, label, order in _ZONE_BUILDING_PATS:
        m = pat.search(stem)
        if m:
            if key is None:
                tag = m.group(1).upper()
                b_key, b_label, b_ord = f"bldg-{tag.lower()}", f"Bldg {tag}", 10 + ord(tag[0])
            else:
                b_key, b_label, b_ord = key, label, order
            break
    l_key, l_label, l_ord = "", "", 0
    for pat, key, label, order in _ZONE_LEVEL_PATS:
        if pat.search(stem):
            l_key, l_label, l_ord = key, label, order
            break
    if not b_key and not l_key:
        return None
    if b_key and l_key:
        return f"{b_key}-{l_key}", f"{b_label} - {l_label}", (b_ord, l_ord)
    if b_key:
        return b_key, b_label, (b_ord, 0)
    return l_key, l_label, (0, l_ord)


def _discover_zones(sources):
    """Group non-landlord floor plans and RCPs by floor/building zone when >= 2 zones exist."""
    fp_by_zone = {}
    rcp_by_zone = {}
    meta = {}
    for item in sources:
        if item.get("landlord"):
            continue
        zone = _extract_zone(item["fileName"])
        if not zone:
            continue
        z_id, z_label, z_ord = zone
        fp_score = _score_floor_plan(item)
        if fp_score > 0:
            cand = (fp_score, item["dateScore"], item["mtime"], item)
            prev = fp_by_zone.get(z_id)
            if not prev or cand[:3] > prev[:3]:
                fp_by_zone[z_id] = cand
                meta[z_id] = (z_label, z_ord)
        rcp_score = _score_rcp(item)
        if rcp_score > 0:
            cand = (rcp_score, item["dateScore"], item["mtime"], item)
            prev = rcp_by_zone.get(z_id)
            if not prev or cand[:3] > prev[:3]:
                rcp_by_zone[z_id] = cand
                meta.setdefault(z_id, (z_label, z_ord))
    if len(fp_by_zone) < 2:
        return []
    zones = []
    for z_id in sorted(fp_by_zone.keys(), key=lambda k: (meta[k][1], meta[k][0])):
        fp_item = fp_by_zone[z_id][3]
        rcp_item = rcp_by_zone[z_id][3] if z_id in rcp_by_zone else None
        zones.append({
            "id": z_id,
            "label": meta[z_id][0],
            "floorPlanId": fp_item["id"],
            "floorPlanLabel": fp_item["label"],
            "rcpId": rcp_item["id"] if rcp_item else "",
            "rcpLabel": rcp_item["label"] if rcp_item else "",
        })
    return zones


def discover_arch_backgrounds(arch_folder, xrefs_folder, autocad_path="", project_root="",
                              projects=(), project_id=""):
    """Fast filesystem discovery for the Start Project preview dialog (does not launch AutoCAD)."""
    sources = _scan_dwg_sources(arch_folder, xrefs_folder)
    for source in sources:
        folder = xrefs_folder if source["origin"] == "xrefs" else arch_folder
        if project_setup.landlord_folder(folder, project_root):
            source["landlord"] = True
    acad = resolve_accoreconsole(autocad_path)

    def best_match(scorer):
        ranked = [(scorer(item), item["dateScore"], item["mtime"], item) for item in sources if not item["landlord"]]
        ranked = [r for r in ranked if r[0] > 0]
        if not ranked:
            return ""
        # Within one issue, prefer the entrance level for the single-sheet default.
        # Keep specialty power plans and newer releases ahead of that tie-break.
        def rank(row):
            score, date, modified, item = row
            zone = _extract_zone(item["fileName"]) if scorer is _score_floor_plan else None
            ground = bool(zone and zone[0].endswith("level-1"))
            return (-score, -date, not ground, -modified)
        ranked.sort(key=rank)
        return ranked[0][3]["id"]

    rec_tb = best_match(_score_titleblock)
    rec_fp = best_match(_score_floor_plan)
    if not rec_fp and rec_tb:
        # Some packages pair a numbered Xref with just the matching border.
        remaining = [item for item in sources if not item["landlord"] and item["id"] != rec_tb]
        border = next(item for item in sources if item["id"] == rec_tb)
        if len(remaining) == 1 and re.fullmatch(r"(?i)\d+[-_]xref\.dwg", remaining[0]["fileName"]):
            job = re.split("[-_]", remaining[0]["fileName"])[0]
            if re.match(re.escape(job) + "[-_]", border["fileName"]):
                rec_fp = remaining[0]["id"]
    plan_zone = next((_extract_zone(src["fileName"]) for src in sources if src["id"] == rec_fp), None)

    def compatible_rcp(src):
        score = _score_rcp(src)
        zone = _extract_zone(src["fileName"])
        if score and plan_zone and zone:
            return score + 200 if plan_zone[0] == zone[0] else 0
        return score

    rec_rcp = best_match(compatible_rcp)
    rec_site = best_match(_score_site_plan)
    zones = _discover_zones(sources)

    # A same-named Xref can be a different issue or a previously cleaned plan.
    # Only substitute an identical copy for the recommended architect source.
    sources_by_id = {item["id"]: item for item in sources}
    xref_id_by_name = {
        item["fileName"].lower(): item["id"]
        for item in sources
        if item["origin"] == "xrefs"
    }

    def _prefer_existing_xref(source_id):
        item = sources_by_id.get(source_id)
        if item and item["origin"] == "arch":
            existing_id = xref_id_by_name.get(item["fileName"].lower())
            if existing_id:
                try:
                    if filecmp.cmp(item["path"], sources_by_id[existing_id]["path"], shallow=False):
                        return existing_id
                except OSError:
                    pass
        return source_id

    rec_fp = _prefer_existing_xref(rec_fp)
    rec_rcp = _prefer_existing_xref(rec_rcp)
    rec_site = _prefer_existing_xref(rec_site)
    for z in zones:
        if z.get("floorPlanId"):
            z["floorPlanId"] = _prefer_existing_xref(z["floorPlanId"])
        if z.get("rcpId"):
            z["rcpId"] = _prefer_existing_xref(z["rcpId"])

    recommended = {rec_tb, rec_fp, rec_rcp, rec_site}
    for z in zones:
        if z.get("floorPlanId"):
            recommended.add(z["floorPlanId"])
        if z.get("rcpId"):
            recommended.add(z["rcpId"])
    sources.sort(key=lambda item: (item["landlord"], item["id"] not in recommended))
    if any(item["origin"] == "xrefs" and item["fileName"].lower() == "x-tb.dwg" for item in sources):
        rec_tb = ""
    elif not rec_tb and (rec_fp or rec_rcp or rec_site or
                         (project_root and project_setup.architectural_pdf_paths(arch_folder, project_root))):
        rec_tb = "auto"
    elif not rec_tb and projects and project_root and acad:
        import titleblock_fallback
        if next(titleblock_fallback.previous_borders(project_root, projects, project_id), None):
            rec_tb = "auto"

    return {
        "available": bool(acad and (sources or rec_tb)),
        "acadPath": acad,
        "hasCoreConsole": bool(acad),
        "candidates": [
            {
                "id": item["id"],
                "fileName": item["fileName"],
                "label": ("[Landlord] " if item["landlord"] else "") + item["label"],
                "origin": item["origin"],
            }
            for item in sources[:80]
        ],
        "recommended": {
            "titleblockId": rec_tb,
            "floorPlanId": rec_fp,
            "rcpId": rec_rcp,
            "sitePlanId": rec_site,
        },
        "zones": zones,
        "sourceMap": {item["id"]: item for item in sources},
    }


def _materialize_source(source, staging_dir):
    """Copies a loose file or extracts a ZIP entry into staging_dir and returns the local Path."""
    staging_dir = Path(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)
    if source["kind"] == "file":
        dst = staging_dir / source["fileName"]
        if dst.exists():
            dst = staging_dir / f"{dst.stem}_{abs(hash(source['path'])) % 10000}{dst.suffix}"
        shutil.copy2(source["path"], dst)
        return dst
    if source["kind"] == "zipEntry":
        dst = staging_dir / source["fileName"]
        with zipfile.ZipFile(source["zipPath"], "r") as zf:
            with zf.open(source["entryName"], "r") as src_fh, open(dst, "wb") as dst_fh:
                shutil.copyfileobj(src_fh, dst_fh)
        return dst
    raise ValueError(f"Unsupported source kind: {source.get('kind')}")


SHEET_SIZES = {"22x34": (34, 22), "24x36": (36, 24), "30x42": (42, 30), "36x48": (48, 36)}


def _copy_titleblock_media(source, names, stage, destination, *, publish=True):
    """Resolve only referenced raster basenames next to the DWG, including ZIP siblings."""
    missing = []
    for name in set(names):
        if Path(name).suffix.lower() == ".pdf" and Path(name).name == name:
            # Some Revit exports list PDF artwork in the raster dictionary.
            # Do not treat it as a raster or block unrelated text extraction.
            missing.append(name)
            continue
        if (Path(name).name != name or any(c in name for c in ":/\\")
                or Path(name).suffix.lower() not in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".gif"}):
            raise ValueError(f"Unsupported titleblock image name: {name}")
        local, final = Path(stage) / name, Path(destination) / name
        if final.is_file():
            shutil.copyfile(final, local)
            continue
        if not local.is_file() and source["kind"] == "file":
            sibling = Path(source["path"]).with_name(name)
            if sibling.is_file():
                shutil.copyfile(sibling, local)
        elif not local.is_file():
            sibling = Path(source["entryName"]).with_name(name).as_posix().casefold()
            with zipfile.ZipFile(source["zipPath"]) as archive:
                for entry in archive.infolist():
                    if entry.filename.replace("\\", "/").casefold() == sibling:
                        with archive.open(entry) as stream, local.open("wb") as out:
                            shutil.copyfileobj(stream, out)
                        break
        if not publish:
            continue
        if local.is_file():
            with local.open("rb") as stream, final.open("xb") as out:
                shutil.copyfileobj(stream, out)
        else:
            missing.append(name)
    return sorted(missing)


def _delivery(src):
    if src["kind"] == "file":
        return os.path.normcase(os.path.dirname(src["path"]))
    return (src["zipPath"], os.path.dirname(src["entryName"]))


def _field_evidence(source, inspected, sources, arch_folder, project_root=""):
    """Prioritize different drawings from the same delivery, then names and local PDFs."""
    evidence = []
    for sibling, record in inspected:
        if sibling.get("landlord") or sibling["id"] == source["id"] or _delivery(sibling) != _delivery(source):
            continue
        for block in record.get("titleblockBlocks") or []:
            evidence.extend(block.get("evidence") or [])
    names = [s["fileName"] for s in sources if not s.get("landlord") and _delivery(s) == _delivery(source)]
    codes = sorted({m.upper() for name in names for m in re.findall(
        r"(?i)(?<![a-z0-9])(?:A|AD|AI|ID)-?\d{1,4}(?:[.-]\d{1,3})?[a-z]?(?![a-z0-9])",Path(name).stem)})
    evidence.extend({"Code": code} for code in codes[:40])
    if len({e["Code"] for e in evidence}) < 2 and arch_folder:
        pdfs = project_setup.architectural_pdf_paths(arch_folder, project_root)
        if pdfs:
            evidence.extend(project_setup.architectural_pdf_codes(pdfs))
    return evidence


def _choose_page_setup(width, height, page_setups):
    w, h = sorted((width, height), reverse=True)
    key = min(SHEET_SIZES, key=lambda k: math.dist((w, h), SHEET_SIZES[k])) if h > 0 else "30x42"
    return page_setups.get(key) or f"ACIES-{key}"


def _sheet_fit(width, height, override="", *, relaxed=False):
    """Match both axes. Prefer native units and known conversions over stretching margins."""
    if not all(math.isfinite(v) and v > 0 for v in (width, height)):
        return None
    sizes = [override] if override else SHEET_SIZES
    matches = []
    min_d = -.80 if override else -.45
    max_dx = 2.65 if (override or relaxed) else 1.95
    max_dy = 2.10 if (override or relaxed) else 1.95
    for key in sizes:
        w, h = SHEET_SIZES[key]
        for scale in (1, 2, .5, 4, .25, 12, 1/12, 1/25.4, 25.4, 1/48, 1/96, 10, .1):
            dx, dy = w - width * scale, h - height * scale
            if min_d <= dx <= max_dx and min_d <= dy <= max_dy:
                matches.append((math.hypot(dx, dy), key, scale))
        # Nonstandard uniform reduction, only with strong aspect-ratio evidence.
        scale = min(w / width, h / height)
        if abs(width / height * h / w - 1) < (.025 if override else .006):
            matches.append((3, key, scale))
    if not matches:
        return None
    _, key, scale = min(matches)
    return key, scale


def _pdf_page_sizes(path):
    """Sample displayed page dimensions in points, including scans and rotated pages.

    If a multi-page set has one dominant standard sheet size (>= 75% of standard pages
    and present on page 1), ignore isolated appendix/detail pages of a different size.
    """
    import pdf_engine
    sizes = {}
    counts = {}
    try:
        if pdf_engine.is_encrypted(path):
            return {}
        n_pages = pdf_engine.page_count(path)
        pages = range(n_pages) if n_pages <= 32 else [round(i * (n_pages - 1) / 31) for i in range(32)]
        for index in pages:
            rw, rh = pdf_engine.get_page_dimensions(path, index)
            w, h = sorted((rw / 72, rh / 72), reverse=True)
            for key, (width, height) in SHEET_SIZES.items():
                if max(abs(w - width), abs(h - height)) <= .20:
                    sizes.setdefault(key, index + 1)
                    counts[key] = counts.get(key, 0) + 1
                    break
    except (OSError, ValueError, RuntimeError, IndexError):
        return {}
    if len(sizes) > 1:
        total = sum(counts.values())
        best_key = max(counts, key=lambda k: (counts[k], sizes[k] == 1))
        if total >= 4 and counts[best_key] / total >= 0.75 and sizes[best_key] == 1:
            return {best_key: sizes[best_key]}
    return sizes


FILENAME_SIZE_RE = re.compile(r"(?i)(?<!\d)(22|24|30|36)\s*[xX]\s*(34|36|42|48)(?!\d)")


def _filename_size_hint(name):
    """Extract an explicit standard sheet size like '24 X 36' or '30x42' from a DWG filename."""
    m = FILENAME_SIZE_RE.search(str(name or ""))
    if not m:
        return ""
    a, b = sorted((int(m.group(1)), int(m.group(2))))
    candidate = f"{a}x{b}"
    return candidate if candidate in SHEET_SIZES else ""


def _pdf_size_hint(source, paths, cache, *, include_path=False):
    """Only accept agreement at the closest available level of association."""
    folder = Path(source.get("path") or source["zipPath"]).parent
    def tokens(name):
        return re.findall(r"[a-z0-9]+", DATE_PREFIX_RE.sub("", Path(name).stem.lower(), count=1))

    dwg = tokens(source["fileName"])
    def priority(path):
        pdf = tokens(path)
        same = Path(path).parent == folder
        if pdf == dwg:
            tier = 6 + same
        elif len(dwg) >= 2 and pdf[:2] == dwg[:2] and any(len(t) >= 4 for t in dwg[:2]):
            tier = 4 + same
        else:
            tier = 2 if same else 1
        return (tier, _date_score(path))

    ranked = sorted(paths, key=priority, reverse=True)
    matches = {}
    rank = None
    for index, path in enumerate(ranked):
        if matches and priority(path) != rank:
            break
        if index >= 24:
            return None
        if path not in cache:
            cache[path] = _pdf_page_sizes(path)
        for size, page in cache[path].items():
            rank = priority(path)
            hint = {"size": size, "fileName": Path(path).name, "page": page}
            if include_path:
                hint["path"] = path
            matches.setdefault(size, hint)
    if len(matches) > 1:
        raise ValueError("Architect PDFs show conflicting sheet sizes. Select a titleblock size.")
    return next(iter(matches.values()), None)


def _choose_border(inputs, override, arch_folder, project_root=""):
    """Try direct DWG evidence first, including same-delivery peers, then PDF geometry.

    When a direct match disagrees with an unambiguous Arch PDF or explicit filename size,
    prefer the PDF/filename-corroborated candidate if one fits cleanly.
    """
    paths = project_setup.architectural_pdf_paths(arch_folder, project_root) if (not override and arch_folder) else []
    cache = {}
    ambiguous = None
    for group in inputs:
        found = []
        for role, src, info, standalone in group:
            try:
                candidate = _titleblock_candidate(info, standalone, override)
                if not candidate and not override and standalone and not src.get("landlord"):
                    fn_size = _filename_size_hint(src.get("fileName", ""))
                    if fn_size:
                        candidate = _titleblock_candidate(info, standalone, pdf_size=fn_size)
            except ValueError as exc:
                ambiguous = exc
                break
            if candidate:
                hint = None
                if not override and not src.get("landlord"):
                    expected_size = _filename_size_hint(src.get("fileName", ""))
                    if paths:
                        try:
                            pdf_hint = _pdf_size_hint(src, paths, cache)
                        except ValueError:
                            pdf_hint = None
                        if pdf_hint:
                            expected_size = pdf_hint["size"]
                            hint = pdf_hint
                    if expected_size and candidate[0][0] != expected_size:
                        corroborated = _titleblock_candidate(info, standalone, pdf_size=expected_size)
                        if corroborated:
                            candidate = corroborated
                        else:
                            hint = None
                    else:
                        hint = None
                found.append((role, candidate, hint))
        if ambiguous:
            break
        if found:
            return found
    if not override and paths:
        for group in inputs:
            found = []
            for role, src, info, standalone in group:
                if src.get("landlord") or not (info.get("titleblockBlocks") or standalone):
                    continue
                hint = _pdf_size_hint(src, paths, cache)
                if hint:
                    candidate = _titleblock_candidate(info, standalone, pdf_size=hint["size"])
                    if candidate:
                        found.append((role, candidate, hint))
            if found:
                return found
    if ambiguous:
        raise ambiguous
    return []


def _titleblock_candidate(info, standalone, override="", *, pdf_size=""):
    choices = {}
    for block in info.get("titleblockBlocks") or []:
        name = block["name"]
        named = TITLEBLOCK_RE.search(name) or re.search(r"(?i)title[ _-]?block", name)
        if pdf_size:
            fit = _sheet_fit(block["width"], block["height"], pdf_size)
        else:
            fit = _sheet_fit(block["width"], block["height"], override)
        if not fit or not block.get("handle"):
            continue
        if block.get("pdfOnly") and not (pdf_size or override):
            continue
        if not named or block.get("pdfOnly"):
            if pdf_size or override:
                if (block.get("layout") == "Model" or fit[1] != 1) and not block.get("evidence"):
                    continue
                if block["width"] < 15:
                    continue
            elif fit[1] != 1 or (not info.get("viewports") and not (standalone and block.get("layout") != "Model")):
                continue
        rank = (bool(named), fit[1] == 1)
        choices.setdefault((rank, name, fit), block)
    if choices:
        best = max(k[0] for k in choices)
        winners = [(k[2], v) for k, v in choices.items() if k[0] == best]
        if len(winners) == 1:
            return winners[0]
        raise ValueError("Multiple possible titleblocks. Select a separate titleblock DWG.")
    if standalone:
        for key in ("rawModelExtents", "modelExtents"):
            bounds = info.get(key) or {}
            fit = _sheet_fit(bounds.get("MaxX", 0) - bounds.get("MinX", 0),
                             bounds.get("MaxY", 0) - bounds.get("MinY", 0), override or pdf_size, relaxed=True)
            if fit:
                return fit, {}
        frame_lines = info.get("frameLines") or []
        if frame_lines:
            outline = _standalone_frame_box(frame_lines, override or pdf_size)
            if outline:
                fit = _sheet_fit(outline["MaxX"] - outline["MinX"],
                                 outline["MaxY"] - outline["MinY"], override or pdf_size, relaxed=True)
                if fit:
                    return fit, {"outline": outline}
    return None


def _standalone_frame_box(lines, override=""):
    """Find the largest closed rectangular border in model-space frameLines matching a standard sheet."""
    horiz, vert = [], []
    for x, y, u, v in lines:
        if abs(y - v) < .01 and abs(x - u) >= 20:
            horiz.append((min(x, u), y, max(x, u)))
        elif abs(x - u) < .01 and abs(y - v) >= 15:
            vert.append((x, min(y, v), max(y, v)))
    if len(horiz) < 2 or len(vert) < 2:
        return None

    def has_h(x0, x1, y):
        return any(abs(hy - y) < .02 and abs(hx0 - x0) < .02 and abs(hx1 - x1) < .02 for hx0, hy, hx1 in horiz)

    def has_v(x, y0, y1):
        return any(abs(vx - x) < .02 and abs(vy0 - y0) < .02 and abs(vy1 - y1) < .02 for vx, vy0, vy1 in vert)

    best = None
    best_area = 0.0
    for x0, y0, x1 in horiz:
        for x0b, y1, x1b in horiz:
            if y1 <= y0 + 15 or abs(x0 - x0b) >= .02 or abs(x1 - x1b) >= .02:
                continue
            if not (has_v(x0, y0, y1) and has_v(x1, y0, y1)):
                continue
            w, h = x1 - x0, y1 - y0
            if _sheet_fit(w, h, override, relaxed=True) and w * h > best_area:
                best_area = w * h
                best = {"MinX": x0, "MinY": y0, "MaxX": x1, "MaxY": y1}
    return best


def _plan_viewport(viewports, width, height, *, power=False):
    # Revit exports can contain only small legend/detail viewports on the right.
    def usable(v):
        w, h = v["width"], v["height"]
        x, y = v["centerX"], v["centerY"]
        return (v.get("customScale", 0) > 0 and w * h >= width * height * .12
                and x - w / 2 >= -.5 and x + w / 2 <= width + .5
                and y - h / 2 >= -.5 and y + h / 2 <= height + .5)
    if not power:
        return max(filter(usable, viewports), key=lambda v: v["width"] * v["height"], default=None)

    def priority(v):
        layout = v.get("layout", "")
        return (bool(re.search(r"(?i)power|outlet|floor[ _-]*plan", layout)), v["width"] * v["height"])

    return max((v for v in viewports if usable(v) and not re.search(
        r"(?i)demo|ceiling|\brcp\b|roof|lighting|legend|detail", v.get("layout", ""))),
        key=priority, default=None)


def _wall_groups(boxes):
    # Split on both axes. A wall crossing the band keeps the two sides together.
    groups = [boxes]
    for axis in (0, 1, 0):
        parts = []
        for group in groups:
            end = -math.inf
            for box in sorted(group, key=lambda b: b[axis]):
                if box[axis] > end + 96:
                    parts.append([])
                parts[-1].append(box)
                end = max(end, box[axis + 2])
        groups = parts
    return groups


def _equipment_regions(prep):
    """Group equipment inserts near floor drains, independent of section line density."""
    points = list(prep.get("equipment") or [])
    if prep.get("insunits") != 1 or not 8 <= len(points) < 5000:
        return []
    regions = []
    while points:
        group = [points.pop()]
        for x, y, _ in group:
            rest = []
            for pt in points:
                if (pt[0]-x)**2 + (pt[1]-y)**2 <= 240**2:
                    group.append(pt)
                else:
                    rest.append(pt)
            points = rest
        xs, ys, drains = zip(*group)
        if len(group) >= 8 and sum(drains) >= 1 and min(max(xs)-min(xs), max(ys)-min(ys)) >= 72:
            regions.append((len(group), dict(MinX=min(xs)-146, MaxX=max(xs)+96,
                                             MinY=min(ys)-54, MaxY=max(ys)+54)))
    return sorted(regions, key=lambda pair: -pair[0])


def _equipped_room(prep):
    """Distinguish a furnished floor plan from nearby sections and empty copies."""
    points = prep.get("equipment") or []
    walls = prep.get("wallBoxes") or []
    if (prep.get("insunits") != 1 or prep.get("tenant") or not walls
            or not 6 <= len(points) < 5000):
        return None
    groups = _wall_groups(walls)
    if len(groups) < 2:
        return None
    # Count coincident symbols once. Require most equipment inside a single
    # substantial footprint, then frame its walls, not just the equipment.
    locations = {(round(x), round(y)) for x, y, _ in points}
    # A second furnished plan can contain more symbols than the intended
    # room. Preserve a dominant wall footprint with its own equipment.
    dominant = max(groups, key=len)
    if len(dominant) >= max(20, .65 * len(walls)):
        xs, ys, rights, tops = zip(*dominant)
        l, b, r, t = min(xs), min(ys), max(rights), max(tops)
        if sum(l <= x <= r and b <= y <= t
               for x, y in locations) >= 6 and _floor_region(prep):
            return None
    matches = []
    for group in groups:
        if len(group) < 8:
            continue
        xs, ys, rights, tops = zip(*group)
        l, b, r, t = min(xs), min(ys), max(rights), max(tops)
        if min(r-l, t-b) < 120:
            continue
        inside = [(x,y) for x,y in locations if l <= x <= r and b <= y <= t]
        if len(inside) < max(6, 2 * len(locations) / 3):
            continue
        xx, yy = zip(*inside)
        if min(max(xx)-min(xx), max(yy)-min(yy)) >= 48:
            # Allow exterior steps and roof overhangs, stopping midway to
            # neighboring views even when the plans are stacked closely.
            left, bottom, right, top = l-78, b-78, r+78, t+78
            for other in groups:
                if other is group:
                    continue
                for x0, y0, x1, y1 in other:
                    if y1 >= b-78 and y0 <= t+78:
                        if x1 < l:
                            left = max(left, (l+x1)/2)
                        if x0 > r:
                            right = min(right, (r+x0)/2)
                    if x1 >= l-78 and x0 <= r+78:
                        if y1 < b:
                            bottom = max(bottom, (b+y1)/2)
                        if y0 > t:
                            top = min(top, (t+y0)/2)
            matches.append(dict(MinX=left, MinY=bottom, MaxX=right, MaxY=top))
    return matches[0] if len(matches) == 1 else None


def _equipment_plan(prep):
    room = _equipped_room(prep)
    if room:
        return room
    regions = _equipment_regions(prep)
    if regions and regions[0][0] >= 12 and (len(regions) == 1 or regions[0][0] >= 1.5*regions[1][0]):
        return regions[0][1]


def _floor_region(prep):
    """Separate wall groups across empty bands in inch-based floor backgrounds."""
    boxes = prep.get("wallBoxes") or []
    original = prep.get("planExtents")
    if prep.get("insunits") != 1 or prep.get("tenant") or not original or len(boxes) < 25:
        return None

    groups = _wall_groups(boxes)
    if len(groups) == 1:
        return None

    # Duplicate plans sometimes include a diagonal crossing one copy. Prefer
    # the compact version only when wall counts tie.
    def group_rank(group):
        x, y, right, top = zip(*group)
        return len(group), -(max(right)-min(x))*(max(top)-min(y))

    main = max(groups, key=group_rank)
    if len(main) < max(20, len(boxes) * .35):
        return None
    x, y, right, top = zip(*main)
    w, h = max(right) - min(x), max(top) - min(y)
    if min(w, h) < 120:
        return None
    # Neighbouring wings of the same building can be separated by a lobby.
    # Keep both if the full footprint is close to the proposed crop on both axes.
    if (original["MaxX"] - original["MinX"] < 2.1*w and
            original["MaxY"] - original["MinY"] < 2.1*h and
            any(g is not main and len(g) >= .2*len(main) for g in groups)):
        return None
    # Leave room for doors and adjacent fixtures. Ignore minor changes in framing.
    if (original["MaxX"] - original["MinX"] < 1.4 * w and
            original["MaxY"] - original["MinY"] < 1.4 * h):
        return None
    return dict(MinX=min(x)-36, MinY=min(y)-36, MaxX=max(right)+36, MaxY=max(top)+36)


def _suite_area(prep):
    suite = prep.get("suite")
    if suite and prep.get("shellEntities") and prep.get("insunits") == 1:
        return dict(MinX=suite["MinX"]-96, MinY=suite["MinY"]-48,
                    MaxX=suite["MaxX"]+96, MaxY=suite["MaxY"]+48)


def _apply_floor_region(prep, vps, manual, warnings, name):
    if manual:
        return dict(prep, planExtents=manual, manualCrop=True, tenant=False), []
    suite = _suite_area(prep)
    if suite:
        return dict(prep, planExtents=suite, suitePlan=True), []
    equipment = _equipment_plan(prep)
    if equipment:
        return dict(prep, planExtents=equipment, equipmentPlan=True, boundedPlan=True), []
    region = _floor_region(prep)
    if region and re.search(r"(?i)(?:[-_]AQ[-_]ER|equipment[ _-]rm)", name) and prep.get("equipment"):
        # The wall-group crop has 36 inches of padding. Keep 24 inches
        # around equipment rooms so the full room can fit a larger scale.
        room = {key: value + (12 if key.startswith("Min") else -12) for key, value in region.items()}
        return dict(prep, planExtents=room, equipmentPlan=True, boundedPlan=True), []
    if region:
        warnings.append(f"{name}: separated wall groups. Verify the selected plan and crop.")
        # A broad or twisted architectural viewport can undo the crop.
        return dict(prep, planExtents=region, boundedPlan=True), []
    return prep, vps


def _validate_crop(crop, source_id, local):
    if (not isinstance(crop, dict) or crop.get("sourceId") != source_id or
            crop.get("digest") != hashlib.sha256(local.read_bytes()).hexdigest()):
        raise ValueError("Floor drawing changed. Reopen the floor preview and select the area again.")
    box = crop.get("box")
    keys = ("MinX", "MinY", "MaxX", "MaxY")
    if (not isinstance(box, dict) or any(type(box.get(k)) not in (int, float) or
            not math.isfinite(box[k]) for k in keys) or
            min(box["MaxX"]-box["MinX"], box["MaxY"]-box["MinY"]) < 1):
        raise ValueError("Choose a valid floor rectangle.")
    return {k: box[k] for k in keys}


def _upper_plan_center(top, bottom, height):
    # Leave the lower field open for notes. Inset short plans from the
    # architect's upper border without sacrificing scale or clipping the view.
    spare = max(0, top - bottom - height)
    return top - height/2 - min(1.25, max(0, spare - 4)*.18)


def _place_sheet_view(view, width, height, strip_left):
    """Keep the architectural model target and twist independent of paper location."""
    left, bottom, top = .85, 1.25, height - .60
    right = (strip_left if 10 < strip_left < width else width - 4) - .25
    w, h = view["width"], view["height"]
    scale = view["customScale"]
    if right <= left or top <= bottom:
        return None
    if w > (right-left)*1.03 or h > (top-bottom)*1.03:
        divisor = next((d for d in (24,32,48,64,96,128,192,384,768,1536)
                        if w/scale <= d*(right-left) and h/scale <= d*(top-bottom)), None)
        if not divisor:
            return None
        w, h, scale = w/scale/divisor, h/scale/divisor, 1/divisor
    # Standard architectural layouts often include a narrow nonprinting rim.
    w, h = min(w, right-left), min(h, top-bottom)
    return dict(view, centerX=(right+left)/2, centerY=_upper_plan_center(top, bottom, h), width=w, height=h,
                viewHeight=h/scale, customScale=scale)


def _layout_plan(viewports, prep, width, height, strip_left, *, power=True):
    """Mirror a usable sheet viewport. Reframe clipped/off-page plans at a drafting scale."""
    mirror = _plan_viewport(viewports, width, height, power=power)
    box = prep.get("planExtents")
    if mirror and (not box or prep.get("recoveredView") or abs(mirror.get("twistAngle", 0)) > .0001):
        return _place_sheet_view(mirror, width, height, strip_left) if power else mirror
    if not box:
        return None
    x0, y0, x1, y1 = (box[key] for key in ("MinX", "MinY", "MaxX", "MaxY"))
    if x1 <= x0 or y1 <= y0:
        return mirror
    left = 1.65 if width >= 36 else .85
    right = (strip_left if 10 < strip_left < width else width-4) - .25
    bottom, top = 1.25, height-.72
    scales = (48, 64, 96, 128, 192, 384, 768, 1536)
    if prep.get("equipmentPlan"):
        scales = (24, 32) + scales
    elif prep.get("manualCrop"):
        scales = (32,) + scales
    if mirror:
        scale = mirror["customScale"]
        cx = mirror["viewTargetX"] + mirror["viewCenterX"]
        cy = mirror["viewTargetY"] + mirror["viewCenterY"]
        w, h = mirror["width"], mirror["height"]
        if (any(abs(1/scale-r)<.01 for r in scales)
                and mirror["centerX"]-w/2 >= left-.1 and mirror["centerX"]+w/2 <= right
                and mirror["centerY"]-h/2 >= bottom and mirror["centerY"]+h/2 <= top
                and max(x1-cx,cx-x0)*scale <= w/2 and max(y1-cy,cy-y0)*scale <= h/2):
            return mirror
    # Include room tags, doors and a clear paper-space margin around the footprint.
    pad = 0 if prep.get("manualCrop") or prep.get("boundedPlan") else .48
    for divisor in scales:
        w = (x1-x0)/divisor + 2*pad
        h = (y1-y0)/divisor + 2*pad
        if w > right-left or h > top-bottom:
            continue
        if (power and not prep.get("manualCrop") and not prep.get("suitePlan")
                and right-left-w < 5.6 and top-bottom-h < 4 and divisor < 96):
            continue
        if prep.get("tenant") and h > height*.75:
            continue
        # Keep space for notes beside tall plans or below wide plans.
        side = (right-left-w >= 5.6 and not prep.get("equipmentPlan")
                and (not power or h > (top-bottom)*.6 or prep.get("suitePlan")))
        region_right = right-min(7.65, right-left-w) if side else right
        if side and prep.get("suitePlan"):
            region_right = left+w
        center_y = (bottom+top)/2 if side else top-h/2
        if power and not side and not prep.get("manualCrop"):
            center_y = _upper_plan_center(top, bottom, h)
        return dict(centerX=(left+region_right)/2, centerY=center_y, width=w, height=h,
                    viewTargetX=(x0+x1)/2, viewTargetY=(y0+y1)/2, viewCenterX=0,
                    viewCenterY=0, viewHeight=h*divisor, customScale=1/divisor, twistAngle=0)
    return None


def _viewport_spec(view):
    keys = ("centerX", "centerY", "width", "height", "viewTargetX", "viewTargetY",
            "viewCenterX", "viewCenterY", "viewHeight", "customScale", "twistAngle")
    return {k[0].upper() + k[1:]: view.get(k, 0) for k in keys}


def _power_detail(prep, cx, cy, w, h):
    """Use equipment and outlet locations or a separately labelled room plan."""
    hints = prep.get("detailHints") or []
    if not hints or len(hints) >= 2000:
        return None

    def extent(points, pad):
        xs, ys = zip(*points)
        return ((max(xs)+min(xs))/2, (max(ys)+min(ys))/2,
                max(xs)-min(xs)+pad*2, max(ys)-min(ys)+pad*2)

    tags = {(round(x),round(y)) for x,y,k in hints if k == 1}
    outlets = {(round(x),round(y)) for x,y,k in hints if k == 3}
    if len(tags) >= 4 and len(outlets) >= 3:
        x, y, dw, dh = extent(tags | outlets, 72)
        if (dw <= min(720,w*.5) and dh <= min(720,h*.5)
                and abs(x-cx)+dw/2 <= w/2 and abs(y-cy)+dh/2 <= h/2):
            return x,y,dw,dh

    labels = {(round(x),round(y)) for x,y,k in hints if k == 2}
    if len(labels) < 5:
        return None
    candidates = []
    for group in _wall_groups(prep.get("wallBoxes") or []):
        if len(group) < 40:
            continue
        x,y,dw,dh = extent([(l,b) for l,b,r,t in group] + [(r,t) for l,b,r,t in group], 16)
        if abs(x-cx) < (w+dw)/2 and abs(y-cy) < (h+dh)/2:
            continue
        if (min(dw,dh) >= 180 and dw*dh < w*h*.65 and
                sum(abs(px-x)<=dw/2 and abs(py-y)<=dh/2 for px,py in labels) >= 5):
            candidates.append((x,y,dw,dh))
    return candidates[0] if len(candidates)==1 else None


def _power_pair(view, prep, width, height, strip_left):
    """Pack a pair of model windows, leaving room for the template notes column."""
    if (not view or prep.get("insunits") != 1 or not 10 < strip_left < width
            or any(prep.get(k) for k in ("manualCrop","suitePlan","equipmentPlan","tenant","recoveredView"))
            or abs(view.get("twistAngle",0)) > 1e-6 or not prep.get("planExtents")):
        return None
    scale = view["customScale"]
    if not 0 < scale <= 1/96:
        return None
    left, divider = (1.55 if width >= 36 else .78), strip_left-5.8
    usable, available = divider-left-.8, height-2.6
    cx = view["viewTargetX"] + view["viewCenterX"]
    cy = view["viewTargetY"] + view["viewCenterY"]
    w, h = view["width"]/scale, view["height"]/scale
    mid = (left+divider)/2

    def window(px, py, x, y, pw, ph, ratio):
        return dict(CenterX=px, CenterY=py, ViewTargetX=x, ViewTargetY=y, ViewCenterX=0,
                    ViewCenterY=0, Width=pw, Height=ph, CustomScale=ratio, ViewHeight=ph/ratio, TwistAngle=0)

    def pair(one, two, title, second_title, split=0):
        return dict(ExactViewport=one, SecondViewport=two, ViewTitle=title,
                    SecondViewTitle=second_title, PlanDivider=divider, ColumnBreak=split)

    # Split an elongated floor only when BOTH halves fit at a larger standard
    # scale. Each half includes three feet beyond the common cut.
    if max(w,h) >= 2.5*min(w,h) and not prep.get("boundedPlan"):
        for d in (48,64,96,128):
            if 1/d <= scale:
                break
            if h > w and w/d <= usable/2-.4 and (h/2+36)/d <= available:
                ph = (h/2+36)/d
                offset = h/4-18
                return pair(window((left+mid)/2,height/2,cx,cy+offset,w/d,ph,1/d),
                            window((mid+divider)/2,height/2,cx,cy-offset,w/d,ph,1/d),
                            "POWER PLAN - PART A","POWER PLAN - PART B",mid)
            if w > h and (w/2+36)/d <= usable and 2*h/d+1 <= available:
                pw = (w/2+36)/d
                offset = w/4-18
                return pair(window(mid,height*.25,cx-offset,cy,pw,h/d,1/d),
                            window(mid,height*.75,cx+offset,cy,pw,h/d,1/d),
                            "POWER PLAN - PART A","POWER PLAN - PART B")

    # Keep the original overview at its original scale. Only use spare paper
    # for a detail, and never enlarge a guessed region on an unbounded site.
    pw, ph = view["width"], view["height"]
    room = available-ph-1.1
    if not prep.get("boundedPlan") or pw > usable or room < 6 or w < 1.8*h:
        return None
    detail = _power_detail(prep,cx,cy,w,h)
    if detail:
        x,y,dw,dh = detail
        for d in (48,64,96):
            if 1/d > scale and dw/d <= usable and dh/d <= room:
                return pair(window(mid,1.4+room/2,x,y,dw/d,dh/d,1/d),
                            window(mid,height-1.2-ph/2,cx,cy,pw,ph,scale),
                            "ENLARGED POWER PLAN","OVERALL POWER PLAN")
    return None


def _sheet_role_for_file(file_name, manifest):
    """Matches a copied E-sheet filename (any style) back to its manifest sheet entry."""
    parsed = project_setup.parse_sheet_file_name(file_name)
    for entry in manifest.get("sheets") or []:
        entry_parsed = project_setup.parse_sheet_file_name(entry.get("fileName", ""))
        if parsed and entry_parsed and parsed[0] == entry_parsed[0] and parsed[1] == entry_parsed[1]:
            return entry
    low = str(file_name or "").lower()
    if "power" in low:
        return {"role": "power_plan", "defaultSheetTitle": "ELECTRICAL POWER PLAN", "archBackground": "floor_plan", "needsViewport": True}
    if "light" in low and "detail" not in low:
        return {"role": "lighting_plan", "defaultSheetTitle": "ELECTRICAL LIGHTING PLAN", "archBackground": "rcp", "needsViewport": True}
    if "hvac" in low or "mech" in low:
        return {"role": "hvac_plan", "defaultSheetTitle": "ELECTRICAL HVAC PLAN", "archBackground": "floor_plan", "needsViewport": True}
    if "site" in low:
        return {"role": "site_plan", "defaultSheetTitle": "ELECTRICAL SITE PLAN", "archBackground": "site_plan", "needsViewport": True}
    return {"role": "other", "defaultSheetTitle": "", "archBackground": "none", "needsViewport": False}


def _stand_in(root, projects, project_id, project_name, arch_folder, primary, override, inspect, reuse=None):
    import titleblock_fallback as fallback

    paths = project_setup.architectural_pdf_paths(arch_folder, root)
    source = primary[0][1] if primary else dict(path=str(Path(arch_folder or root)/"sheet.dwg"), fileName="")
    hint = None
    try:
        hint = _pdf_size_hint(source, paths, {}, include_path=True)
    except ValueError:
        if not override:
            raise
    if override and hint and override != hint["size"]:
        hint = None
    pdf_path = hint.pop("path") if hint else None
    size = override or (hint and hint["size"])
    project_id = project_id or project_setup.project_id_from(Path(root).name)
    label = project_name or Path(root).name
    if project_id and not label.startswith(project_id):
        label = f"{project_id}  {label}"
    fields = fallback.project_fields(label, project_id)
    first_frame = None
    for number, border in fallback.previous_borders(root, projects, project_id):
        info = inspect(border)
        outline = fallback.closed_sheet_box(info.get("frameLines") or [], SHEET_SIZES.values())
        box = outline or info.get("rawModelExtents") or {}
        x, y = box.get("MinX", 0), box.get("MinY", 0)
        fit = _sheet_fit(box.get("MaxX", 0)-x, box.get("MaxY", 0)-y)
        if not fit or (size and fit[0] != size):
            continue
        key, scale = fit
        if reuse and fields["ProjectLabel"]:
            spec = dict(fields, PriorNumber=number, TitleblockScale=scale)
            if outline:
                spec["PriorOutline"] = outline
            copied = reuse(border, info, spec, key)
            if copied:
                return key, copied, f"prior project {number}", hint
        lines = [[(value-offset)*scale for value, offset in zip(line, (x,y,x,y))]
                 for line in info.get("frameLines") or []]
        spec = fallback.frame_spec(lines, *SHEET_SIZES[key], label, historical=True)
        if spec and not first_frame:
            first_frame = key, spec, f"prior project {number} border geometry", hint
    if first_frame:
        return first_frame
    if size:
        lines = []
        pdf_anchors = {}
        if hint:
            lines = fallback.pdf_lines(pdf_path, hint["page"])
            pdf_anchors = fallback.pdf_strip_anchors(pdf_path, hint["page"], *SHEET_SIZES[size])
        spec = fallback.frame_spec(lines, *SHEET_SIZES[size], label, pdf_anchors=pdf_anchors)
        return size, spec, "architect PDF" if hint else "selected sheet size", hint
    raise ValueError("No verified architect titleblock, matching prior border or PDF size. "
                     "Choose a sheet size to create a temporary border.")


def apply_backgrounds(
    *,
    copied_sheets,
    pending_sheets=None,
    project_root="",
    projects=(),
    project_id="",
    project_name="",
    electrical_folder,
    xrefs_folder,
    template_folder,
    arch_folder,
    style,
    selection,
    autocad_path="",
    notify=lambda message: None,
    worker=clean_drawings.run_worker,
    dll=None,
):
    """Configure new E-sheets. Pending targets are published only after CAD succeeds."""
    acad = Path(resolve_accoreconsole(autocad_path))
    if not acad.is_file():
        raise FileNotFoundError("AutoCAD Core Console (accoreconsole.exe) was not found.")
    dll = dll or clean_drawings.plugin_for(acad, project_setup=True)

    manifest = load_template_manifest(template_folder)
    conventions = manifest.get("conventions") or {}
    xref_layers = conventions.get("xrefLayers") or {}
    page_setups = conventions.get("pageSetups") or {}
    view_title_cfg = conventions.get("viewTitleBlock") or {}

    discovery = discover_arch_backgrounds(arch_folder, xrefs_folder, str(acad), project_root)
    source_map = discovery["sourceMap"]
    selection = dict(selection or {})

    chosen_ids = {
        "titleblock": str(selection.get("titleblockId") or "").strip(),
        "floor_plan": str(selection.get("floorPlanId") or "").strip(),
        "rcp": str(selection.get("rcpId") or "").strip(),
        "site_plan": str(selection.get("sitePlanId") or "").strip(),
    }

    chosen_zones = [
        {
            "id": str(z.get("id") or "").strip(),
            "label": str(z.get("label") or "").strip(),
            "floorPlanId": str(z.get("floorPlanId") or "").strip(),
            "rcpId": str(z.get("rcpId") or "").strip(),
        }
        for z in (selection.get("zones") or [])
        if isinstance(z, dict) and z.get("enabled", True) is not False and (z.get("floorPlanId") or z.get("rcpId"))
    ]
    if len(chosen_zones) == 1:
        # One checked level uses the ordinary sheet set with that level's sources.
        zone = chosen_zones[0]
        if chosen_ids["floor_plan"] != zone["floorPlanId"]:
            selection.pop("floorCrop", None)
        chosen_ids.update(floor_plan=zone["floorPlanId"], rcp=zone["rcpId"])
    if len(chosen_zones) < 2:
        chosen_zones = []
    elif chosen_ids["floor_plan"] not in {z["floorPlanId"] for z in chosen_zones}:
        selection.pop("floorCrop", None)
        chosen_ids["rcp"] = chosen_zones[0]["rcpId"]
        chosen_ids["floor_plan"] = chosen_zones[0]["floorPlanId"]

    override = selection.get("titleblockSize") or ""
    if override and override not in SHEET_SIZES:
        raise ValueError("Unsupported titleblock sheet size.")
    if chosen_ids["titleblock"] == "auto":
        chosen_ids["titleblock"] = ""
    elif chosen_ids["titleblock"] and chosen_ids["titleblock"] not in source_map:
        raise ValueError("Selected titleblock is no longer available. Refresh Start Project.")
    templates = {Path(target): Path(source) for target, source in (pending_sheets or {}).items()}
    sheet_paths = [
        Path(p) for p in (templates if pending_sheets is not None else copied_sheets or [])
        if str(p).lower().endswith(".dwg") and os.path.normcase(os.path.dirname(p)) == os.path.normcase(electrical_folder)
    ]
    if not sheet_paths:
        return {
            "titleblockPrepared": False,
            "xrefsPrepared": [],
            "sheetsConfigured": [],
            "warnings": ["No newly copied electrical sheet DWGs to configure."],
            "failed": [],
        }

    warnings = []
    failed = []
    xrefs_prepared = []
    sheets_configured = []
    titleblock_prepared = False

    with tempfile.TemporaryDirectory(prefix="acies-setup-", ignore_cleanup_errors=True) as tmp:
        workspace = Path(tmp)
        stage_in = workspace / "arch_in"
        stage_elec = workspace / "Electrical"
        stage_xrefs = workspace / "Xrefs"
        stage_elec.mkdir(parents=True)
        stage_xrefs.mkdir(parents=True)

        # Fail before publishing a border if any selected plan has gone stale.
        for role in ("floor_plan", "rcp", "site_plan"):
            if chosen_ids[role] and chosen_ids[role] not in source_map:
                raise ValueError(f"Selected {role} is no longer available. Refresh Start Project.")
        for z in chosen_zones:
            for z_key, z_role in (("floorPlanId", "floor_plan"), ("rcpId", "rcp")):
                if z[z_key] and z[z_key] not in source_map:
                    raise ValueError(f"Selected zone {z['label'] or z['id']} {z_role} is no longer available. Refresh Start Project.")

        crop = selection.get("floorCrop")
        manual_box = None
        # Materialize chosen Arch files into staging
        role_files = {}
        inspect_list = []
        staged_by_id = {}
        for role, src_id in chosen_ids.items():
            if not src_id or src_id not in source_map:
                continue
            local = _materialize_source(source_map[src_id], stage_in / role)
            if role == "floor_plan" and crop is not None:
                manual_box = _validate_crop(crop, src_id, local)
            role_files[role] = (source_map[src_id], local)
            staged_by_id[src_id] = local
            inspect_list.append(str(local))
        for z_idx, z in enumerate(chosen_zones):
            for z_key, z_role in (("floorPlanId", "floor_plan"), ("rcpId", "rcp")):
                src_id = z[z_key]
                if not src_id or src_id in staged_by_id:
                    continue
                local = _materialize_source(source_map[src_id], stage_in / f"zone-{z_idx}-{z_role}")
                staged_by_id[src_id] = local
                inspect_list.append(str(local))

        # Inspect a bounded sample of neighboring sheets in the same Core Console pass.
        peers = []
        selected = {s["id"] for s, _ in role_files.values()}
        groups = {_delivery(s) for s, _ in role_files.values() if s["origin"] != "xrefs"}
        if selection.get("titleblockId", "auto"):
            for sibling in source_map.values():
                if len(peers) >= 4:
                    break
                if sibling["landlord"] or sibling["id"] in selected or _delivery(sibling) not in groups:
                    continue
                if re.search(r"(?i)(?:-view-|-legend|^x[-_])", sibling["fileName"]):
                    continue
                try:
                    local = _materialize_source(sibling, stage_in / f"peer-{len(peers)}")
                except (OSError, KeyError, zipfile.BadZipFile):
                    continue
                peers.append((sibling,local))
                inspect_list.append(str(local))

        # Use first copied E-sheet as seed DWG for read-only setup-inspect
        seed = workspace / "seed.dwg"
        shutil.copy2(templates.get(sheet_paths[0], sheet_paths[0]), seed)

        inspected_by_path = {}
        if inspect_list:
            notify("Inspecting architect DWGs for titleblock, viewports, and sheet anchors...")
            inspect_res = worker(acad, dll, seed, {"Operation": "setup-inspect", "Files": inspect_list}, workspace)
            for rec in (inspect_res or {}).get("files") or []:
                if isinstance(rec, dict) and rec.get("file"):
                    inspected_by_path[os.path.normcase(os.path.normpath(rec["file"]))] = rec

        def inspection_for(role):
            pair = role_files.get(role)
            if not pair:
                return {}
            return inspected_by_path.get(os.path.normcase(os.path.normpath(str(pair[1]))), {})

        # Pick sheet dimensions + sheet number/title anchors from inspected Arch sheets
        sheet_width = 42.0
        sheet_height = 30.0
        title_strip_left_x = 0.0
        sheet_no_anchor = None
        sheet_title_anchor = None
        for role in ("floor_plan", "rcp", "site_plan", "titleblock"):
            info = inspection_for(role)
            if info.get("paperWidth", 0) > 10 and info.get("paperHeight", 0) > 10:
                sheet_width = float(info["paperWidth"])
                sheet_height = float(info["paperHeight"])
            if not sheet_no_anchor and info.get("sheetNumberAnchor"):
                sheet_no_anchor = info["sheetNumberAnchor"]
            if not sheet_title_anchor and info.get("sheetTitleAnchor"):
                sheet_title_anchor = info["sheetTitleAnchor"]

        # 1. Prepare Architect Titleblock -> Xrefs\x-TB.dwg
        os.makedirs(xrefs_folder, exist_ok=True)
        target_tb = Path(xrefs_folder) / "x-TB.dwg"
        tb_details = None
        requested = selection.get("titleblockId", "auto")
        if requested and target_tb.exists() and target_tb not in map(Path, copied_sheets):
            raise ValueError("Existing x-TB.dwg preserved. Choose Keep template / existing to use it.")
        if requested:
            # A selected sheet may supply a bound insert, never its entire floor plan.
            recommended_tb = (discovery.get("recommended") or {}).get("titleblockId") or ""
            allow_fallback = requested == "auto" or (recommended_tb and requested == recommended_tb)
            roles = ["titleblock"] if "titleblock" in role_files else ["floor_plan", "rcp", "site_plan"]
            primary, plan_sheets, neighboring = [], [], []
            for role in roles:
                if role not in role_files:
                    continue
                src, _ = role_files[role]
                info = inspection_for(role)
                standalone = (role == "titleblock" and not info.get("titleblockXrefs")
                              and (TITLEBLOCK_RE.search(src["fileName"])
                                   or (not info.get("viewports") and not _score_floor_plan(src)
                                       and not _score_rcp(src) and not _score_site_plan(src))))
                if not src.get("landlord") or role == "titleblock":
                    primary.append((role, src, info, standalone))
            if allow_fallback:
                if "titleblock" in role_files:
                    for role in ("floor_plan", "rcp", "site_plan"):
                        if role in role_files:
                            src, _ = role_files[role]
                            if not src.get("landlord"):
                                plan_sheets.append((role, src, inspection_for(role), False))
                for index, (src, local) in enumerate(peers):
                    if any(_delivery(src) == _delivery(item[1]) for item in primary):
                        peer_role = f"peer{index}"
                        role_files[peer_role] = (src, local)
                        neighboring.append((peer_role, src, inspection_for(peer_role), False))
            candidates = _choose_border((primary, plan_sheets, neighboring), override, arch_folder, project_root)
            temporary = not candidates
            if temporary:
                if not allow_fallback or any(info.get("error") for _, _, info, _ in primary):
                    reason = next((info["error"] for _, _, info, _ in primary if info.get("error")),
                                  "Choose automatic detection to try prior projects and PDF borders.")
                    raise ValueError("No verified architect titleblock. " + reason)
                if requested != "auto" and primary:
                    warnings.append(f"Could not verify titleblock {primary[0][1]['fileName']}; fell back to automatic border detection.")
                notify("Checking prior architect borders and current PDF dimensions...")
                def inspect_prior(path):
                    local = workspace / "prior" / "x-TB.dwg"
                    local.parent.mkdir(exist_ok=True)
                    try:
                        shutil.copyfile(path, local)
                        result = worker(acad, dll, seed, {"Operation": "setup-inspect",
                                        "Files": [str(local)]}, workspace)
                        return next(iter(result.get("files") or []), {})
                    except (OSError, RuntimeError):
                        return {}

                def reuse_prior(path, info, spec, key):
                    # Each attempt has private sidecars so rejected artwork cannot
                    # leak into the next candidate or overwrite existing project files.
                    prior = workspace / "prior" / "x-TB.dwg"
                    src = {"kind": "file", "path": str(path)}
                    notify(f"Checking full titleblock from project {spec['PriorNumber']}...")
                    try:
                        with tempfile.TemporaryDirectory(dir=workspace) as attempt:
                            dest = Path(attempt) / "Xrefs"
                            dest.mkdir()
                            output = dest / "x-TB.dwg"
                            names = [n for n in info.get("imageFiles") or [] if not re.search(
                                r"(?i)stamp|signature|seal|(?:^|[^a-z])[a-z]{0,3}sig(?:[^a-z]|$)", n)]
                            _copy_titleblock_media(src, names, dest, dest, publish=False)
                            res = worker(acad, dll, prior, {"Operation": "setup-prep-titleblock",
                                         "Output": str(output), "Setup": spec}, workspace) or {}
                            if (not res.get("reused") or not res.get("normalized")
                                    or not {"TITLE","NO"}.issubset(res.get("fieldRoles") or [])
                                    or not output.is_file() or not output.stat().st_size
                                    or _sheet_fit(res.get("width",0), res.get("height",0), key) != (key,1)):
                                return None
                            for name in res.get("media") or []:
                                image, existing = dest / name, Path(xrefs_folder) / name
                                if name not in names or not image.is_file() or (
                                        existing.exists() and not filecmp.cmp(image, existing, shallow=False)):
                                    return None
                            for name in res.get("media") or []:
                                shutil.copyfile(dest / name, stage_xrefs / name)
                            shutil.copyfile(output, stage_xrefs / "x-TB.dwg")
                            return dict(result=res, source=src, scale=spec["TitleblockScale"])
                    except (OSError, RuntimeError, ValueError) as exc:
                        notify(f"Skipped prior border {spec['PriorNumber']}: {str(exc)[:140]}")
                        return None

                size, spec, label, pdf_hint = _stand_in(
                    project_root, projects, project_id, project_name, arch_folder, primary, override,
                    inspect_prior, reuse_prior)
                tb_out = stage_xrefs / "x-TB.dwg"
                block = {}
                if "result" in spec:
                    temporary = False
                    tb_src, scale = dict(spec["source"], label=label), spec["scale"]
                    tb_res = spec["result"]
                    if tb_res.get("missingLogos"):
                        warnings.append("Relink missing office logo: " + ", ".join(tb_res["missingLogos"]))
                    warnings.append("Reused the full border from " + label +
                                    ". Review project fields, tenant logos, consultant graphics and the seal area before issue.")
                else:
                    tb_res = worker(acad, dll, seed, {"Operation": "setup-prep-titleblock",
                                    "Output": str(tb_out), "Setup": spec}, workspace) or {}
                    if not tb_res.get("temporary"):
                        raise ValueError("Temporary titleblock generation failed. Update the CAD worker.")
                    tb_src, scale = {"label": label}, 1
                    for key in ("SheetNumberAnchor", "SheetTitleAnchor"):
                        tb_res[key[0].lower()+key[1:]] = {k[0].lower()+k[1:]: v for k,v in spec[key].items()}
                    warnings.append("Temporary border from " + label + ". Review project details and replace before issue.")
            else:
                if len({candidate[0][0] for _, candidate, _ in candidates}) > 1:
                    raise ValueError("Architect sheets have different sizes. Select one titleblock source.")
                role, ((size, scale), block), pdf_hint = candidates[0]
                tb_src, tb_local = role_files[role]
                if pdf_hint:
                    notify(f"Matched {size} border using {pdf_hint['fileName']} page {pdf_hint['page']}.")
                notify(f"Preparing {size} titleblock from {tb_src['fileName']}...")
                tb_out = stage_xrefs / "x-TB.dwg"
                _copy_titleblock_media(tb_src, inspection_for(role).get("imageFiles") or [],
                                       stage_xrefs, xrefs_folder, publish=False)
                inspected = [(src, inspected_by_path.get(os.path.normcase(str(local)), {}))
                             for src, local in [*role_files.values(), *peers]]
                evidence = _field_evidence(tb_src, inspected, source_map.values(), arch_folder, project_root)
                setup_spec = {"ExtractBlockName": block.get("name", ""), "SheetEvidence": evidence,
                              "ExtractHandle": block.get("handle", ""), "TitleblockScale": scale}
                if block.get("outline"):
                    setup_spec["PriorOutline"] = block["outline"]
                tb_res = worker(acad, dll, tb_local, {
                    "Operation": "setup-prep-titleblock",
                    "Output": str(tb_out),
                    "Setup": setup_spec,
                }, workspace) or {}
            actual = _sheet_fit(tb_res.get("width", 0), tb_res.get("height", 0), size)
            if (not tb_res.get("normalized") or not actual or actual[1] != 1
                    or not tb_out.is_file() or not tb_out.stat().st_size):
                raise ValueError("Titleblock output failed size or origin verification. Original preserved.")
            missing = [] if temporary else _copy_titleblock_media(tb_src, tb_res.get("media") or [], stage_xrefs, xrefs_folder)
            if missing:
                warnings.append("Missing titleblock images: " + ", ".join(missing))
            sheet_width, sheet_height = SHEET_SIZES[size]
            title_strip_left_x = tb_res.get("titleStripLeftX") or 0
            def normalized_anchor(key, fallback):
                # A paper-space vertical title is stronger evidence than a generic
                # horizontal cell inferred just above the sheet number.
                if (key == "sheetTitleAnchor" and fallback
                        and abs(math.sin(fallback.get("rotation") or 0)) > .999
                        and 0 < fallback["x"] <= sheet_width and 0 < fallback["y"] <= sheet_height):
                    return fallback
                if tb_res.get(key):
                    return tb_res[key]
                anchor = inspection_for(role).get(key) if block else None
                if not anchor:
                    return fallback
                return {**anchor, "x": (anchor["x"] + tb_res.get("shiftX", 0)) * scale,
                        "y": (anchor["y"] + tb_res.get("shiftY", 0)) * scale,
                        "height": anchor.get("height", 0) * scale}

            sheet_no_anchor = normalized_anchor("sheetNumberAnchor", sheet_no_anchor)
            sheet_title_anchor = normalized_anchor("sheetTitleAnchor", sheet_title_anchor)
            with tempfile.NamedTemporaryFile(dir=xrefs_folder, delete=False) as temp:
                pending = Path(temp.name)
            try:
                shutil.copyfile(tb_out, pending)
                os.replace(pending, target_tb)
            finally:
                pending.unlink(missing_ok=True)
            roles_found = tb_res.get("fieldRoles", [])
            if "fieldRoles" in tb_res and not {"NO","TITLE"}.issubset(roles_found):
                warnings.append("Review sheet lettering. The architect’s title or number was missing or ambiguous.")
            named_size = _filename_size_hint(tb_src.get("fileName", ""))
            if named_size and named_size != size:
                warnings.append(f"Title block filename indicates {named_size}, selected border is {size}. Verify sheet size.")
            titleblock_prepared = True
            tb_details = {"reused": bool(tb_res.get("reused")), "temporary": temporary, "fieldRoles": roles_found, "source": tb_src["label"], "layout": block.get("layout", "Model"),
                          "block": block.get("name", ""), "scale": scale, "size": size}
            if pdf_hint:
                tb_details["pdfEvidence"] = pdf_hint
        elif target_tb.is_file():
            shutil.copy2(target_tb, stage_xrefs / "x-TB.dwg")

        page_setup_name = _choose_page_setup(sheet_width, sheet_height, page_setups)
        for key, dims in SHEET_SIZES.items():
            if page_setup_name == (page_setups.get(key) or f"ACIES-{key}"):
                sheet_width, sheet_height = dims
                break

        # 2. Prepare Arch plan Xrefs -> Xrefs\<name>.dwg
        prepared_plan_meta = {}
        prepared_sources = {}

        def prepare_plan_source(role, src_info, local_path, *, apply_manual_crop=False):
            if src_info["id"] in prepared_sources:
                return {**prepared_sources[src_info["id"]], "layer": xref_layers.get(role, "E-XREF-ARCH")}
            if src_info["fileName"].lower() == "x-tb.dwg":
                raise ValueError("x-TB.dwg cannot also be a plan background.")
            notify(f"Preparing {role.replace('_', ' ')} Xref ({src_info['fileName']})...")
            # Two issues or zones can have the same basename. Keep the selected
            # source and reserve a unique output, even if a file arrives during prep.
            def available_names():
                original = src_info["fileName"]
                for number in range(1 if src_info["origin"] == "xrefs" else 0, 10000):
                    name = f"ACIES-BG-{number:02d}-{original}" if number else original
                    if not (stage_xrefs / name).exists() and not (Path(xrefs_folder) / name).exists():
                        yield name
                raise ValueError("Cannot allocate a new background Xref name.")

            names = available_names()
            filename = next(names)
            out_xref = stage_xrefs / filename
            options = _shell_options(src_info, source_map.values(), workspace) if role == "floor_plan" else {}
            job = {"Operation": "setup-prep-xref", "Output": str(out_xref)}
            arch_info = inspected_by_path.get(os.path.normcase(os.path.normpath(str(local_path))), {})
            links = arch_info.get("planLinks", [])

            def inspect_dependencies(paths):
                return worker(acad, dll, seed, {"Operation": "setup-inspect", "Files": paths}, workspace)["files"]

            dependencies = _plan_dependencies(src_info, source_map.values(), links, local_path, inspect_dependencies)
            job["Setup"] = {"StyleBackground": True, **options}
            external = {}
            if arch_info.get("error") and links:
                # Native binding can crash on databases containing erased objects.
                # Preserve verified relative attachments on these backgrounds.
                external = _external_plan_files(dependencies)
                for raw in links:
                    if raw not in dependencies or _relative_plan_path(raw) not in external:
                        warnings.append(f"{filename}: unresolved nested Xref: {raw}")
                if external:
                    warnings.append(f"{filename}: inspection failed. Kept nested DWGs as relative references.")
                    _copy_plan_files(external, stage_xrefs)
            else:
                job["Setup"]["PlanDependencies"] = dependencies
            prep_res = worker(acad, dll, local_path, job, workspace)
            for message in (prep_res or {}).get("nestedWarnings", []):
                warnings.append(f"{filename}: {message}")
            if options and not (prep_res or {}).get("shellEntities"):
                warnings.append(f"{src_info['fileName']}: could not verify the companion shell. Check exterior walls.")
            if not out_xref.is_file() or not out_xref.stat().st_size:
                raise ValueError(f"Core Console did not write the prepared Xref for {filename}.")
            _copy_plan_files(external, Path(xrefs_folder))
            while True:
                final_xref = Path(xrefs_folder) / filename
                try:
                    destination = final_xref.open("xb")
                    break
                except FileExistsError:
                    filename = next(names)
                    out_xref = out_xref.rename(stage_xrefs / filename)
            with destination, out_xref.open("rb") as source:
                shutil.copyfileobj(source, destination)
            xrefs_prepared.append(str(final_xref))
            vps = arch_info.get("viewports") or []
            if role == "floor_plan":
                prep_res, vps = _apply_floor_region(prep_res or {}, vps, manual_box if apply_manual_crop else None, warnings, src_info["fileName"])
            if arch_info.get("error") and vps and role == "floor_plan":
                warnings.append(f"{filename}: using recovered architectural views. Verify the plan and scale.")
                prep_res = dict(prep_res or {}, recoveredView=True)
            primary_vp = (_plan_viewport(vps, sheet_width, sheet_height) if role == "site_plan"
                          else _layout_plan(vps, prep_res or {}, sheet_width, sheet_height, title_strip_left_x,
                                            power=role == "floor_plan"))
            if role == "floor_plan" and apply_manual_crop and manual_box and not primary_vp:
                raise ValueError("Selected floor area cannot fit the sheet. Choose a smaller area.")
            meta_entry = {
                "fileName": filename,
                "xrefName": Path(filename).stem,
                "relPath": f"..\\Xrefs\\{filename}",
                "layer": xref_layers.get(role, "E-XREF-ARCH"),
                "exactViewport": primary_vp,
                "powerPair": (_power_pair(primary_vp, prep_res or {}, sheet_width, sheet_height,
                                          title_strip_left_x) if role == "floor_plan" else None),
                "viewTitleAnchor": arch_info.get("viewTitleAnchor"),
                "modelExtents": (prep_res or {}).get("modelExtents") or arch_info.get("modelExtents"),
            }
            prepared_sources[src_info["id"]] = meta_entry
            return meta_entry

        for role in ("floor_plan", "rcp", "site_plan"):
            if role not in role_files:
                continue
            src_info, local_path = role_files[role]
            meta_entry = prepare_plan_source(role, src_info, local_path, apply_manual_crop=(role == "floor_plan"))
            if meta_entry:
                prepared_plan_meta[role] = meta_entry

        prepared_zone_meta = {}
        for z in chosen_zones:
            z_meta = {}
            for z_key, z_role in (("floorPlanId", "floor_plan"), ("rcpId", "rcp")):
                src_id = z[z_key]
                if not src_id or src_id not in staged_by_id:
                    continue
                meta_entry = prepare_plan_source(z_role, source_map[src_id], staged_by_id[src_id])
                if meta_entry:
                    z_meta[z_role] = meta_entry
            prepared_zone_meta[z["id"]] = z_meta

        def match_sheet_zone(file_name):
            if not chosen_zones:
                return None
            stem_low = Path(file_name).stem.lower()
            for z in chosen_zones:
                lbl = (z.get("label") or "").strip().lower()
                if lbl and stem_low.endswith(f" - {lbl}"):
                    return z
            return None

        # 3. Configure each newly copied E-sheet
        # The shared border may be in use by other disciplines. Reserve a
        # separate name only for the attributed guide-grid layout.
        electrical_border = None
        if not titleblock_prepared and (stage_xrefs / "x-TB.dwg").is_file():
            for n in range(1, 10000):
                name = f"ACIES-BG-{n:02d}-E-TB.dwg"
                if not (Path(xrefs_folder) / name).exists() and not (stage_xrefs / name).exists():
                    electrical_border = stage_xrefs / name
                    break
        published_border = None
        for idx, sheet_path in enumerate(sheet_paths, start=1):
            notify(f"Configuring sheet {idx}/{len(sheet_paths)}: {sheet_path.name}...")
            parsed = project_setup.parse_sheet_file_name(sheet_path.name)
            sheet_number = (
                project_setup.format_sheet_prefix(parsed[0], parsed[1], style)
                if parsed else sheet_path.stem
            )
            role_info = _sheet_role_for_file(sheet_path.name, manifest)
            bg_role = role_info.get("archBackground", "none")
            sheet_zone = match_sheet_zone(sheet_path.name)
            if sheet_zone and bg_role in ("floor_plan", "rcp"):
                z_meta = prepared_zone_meta.get(sheet_zone["id"]) or {}
                plan_meta = z_meta.get(bg_role)
                if bg_role == "rcp" and not plan_meta and "floor_plan" in z_meta:
                    plan_meta = z_meta["floor_plan"]
                    warnings.append(f"{sheet_path.name}: no RCP for {sheet_zone['label']}, used its Floor Plan Xref as fallback.")
            else:
                plan_meta = prepared_plan_meta.get(bg_role) if bg_role != "none" else None
                # Fallback: if Lighting has no dedicated RCP selected, use Floor Plan if available
                if bg_role == "rcp" and not plan_meta and "floor_plan" in prepared_plan_meta:
                    plan_meta = prepared_plan_meta["floor_plan"]
                    warnings.append(f"{sheet_path.name}: no RCP selected, used Floor Plan Xref as fallback.")

            base_title = role_info.get("defaultSheetTitle") or ""
            sheet_title = f"{base_title} - {sheet_zone['label'].upper()}" if (sheet_zone and base_title and bg_role in ("floor_plan", "rcp")) else base_title
            setup_spec = {
                "TargetLayoutName": sheet_number,
                "PageSetupName": page_setup_name,
                "SheetNumber": sheet_number,
                "SheetTitle": sheet_title,
                "ViewTitle": sheet_title,
                "ViewportLayer": conventions.get("viewportLayer", "E-VPORT"),
                "SheetNumberLayer": conventions.get("sheetNumberLayer", "E-TTLB-NO"),
                "SheetTitleLayer": conventions.get("sheetTitleLayer", "E-TTLB-TITLE"),
                "ViewTitleBlockName": view_title_cfg.get("name", "Anno-Title-R"),
                "SheetWidth": sheet_width,
                "SheetHeight": sheet_height,
                "TitleStripLeftX": title_strip_left_x,
            }
            if tb_details and set(tb_details["fieldRoles"]) & {"NO", "TITLE"}:
                setup_spec["FieldSource"] = str(stage_xrefs / "x-TB.dwg")
            if sheet_no_anchor:
                setup_spec["SheetNumberAnchor"] = {
                    "X": sheet_no_anchor["x"],
                    "Y": sheet_no_anchor["y"],
                    "Height": sheet_no_anchor.get("height", 0.0),
                    "Rotation": sheet_no_anchor.get("rotation", 0.0),
                    "BoxWidth": sheet_no_anchor.get("boxWidth", 0.0),
                }
            if sheet_title_anchor:
                setup_spec["SheetTitleAnchor"] = {
                    "X": sheet_title_anchor["x"],
                    "Y": sheet_title_anchor["y"],
                    "Height": sheet_title_anchor.get("height", 0.0),
                    "Rotation": sheet_title_anchor.get("rotation", 0.0),
                    "BoxWidth": sheet_title_anchor.get("boxWidth", 0.0),
                }
            if plan_meta:
                setup_spec["Xrefs"] = [
                    {
                        "Name": plan_meta["xrefName"],
                        "Path": plan_meta["relPath"],
                        "Layer": plan_meta["layer"],
                    }
                ]
                if role_info.get("needsViewport"):
                    if plan_meta.get("exactViewport"):
                        ev = plan_meta["exactViewport"]
                        setup_spec["ExactViewport"] = _viewport_spec(ev)
                        pair = plan_meta.get("powerPair")
                        if (pair and bg_role == "floor_plan" and
                                (role_info.get("role") == "power_plan" or "POWER PLAN" in base_title.upper())
                                and setup_spec["ViewTitleBlockName"].upper().endswith("-R")):
                            setup_spec.update(pair)
                            warnings.append(f"{sheet_path.name}: {pair['ViewTitle']} and {pair['SecondViewTitle']}. "
                                            "Verify the automatic division and coverage before issue.")
                        elif plan_meta.get("viewTitleAnchor"):
                            vta = plan_meta["viewTitleAnchor"]
                            setup_spec["ViewTitlePosition"] = {"X": vta["x"], "Y": vta["y"]}
                    elif plan_meta.get("modelExtents"):
                        me = plan_meta["modelExtents"]
                        setup_spec["RegionExtents"] = {
                            "MinX": me.get("MinX", me.get("minX", 0.0)),
                            "MinY": me.get("MinY", me.get("minY", 0.0)),
                            "MaxX": me.get("MaxX", me.get("maxX", 0.0)),
                            "MaxY": me.get("MaxY", me.get("maxY", 0.0)),
                        }

            staged_in = stage_elec / f"in_{sheet_path.name}"
            staged_out = stage_elec / f"out_{sheet_path.name}"
            try:
                shutil.copy2(templates.get(sheet_path, sheet_path), staged_in)
                job = {"Operation": "setup-apply", "Output": str(staged_out), "Setup": setup_spec}
                if (plan_meta and role_info.get("needsViewport") and not setup_spec.get("SecondViewport")
                        and setup_spec["ViewTitleBlockName"].lower() == "anno-title-r"
                        and setup_spec["ViewportLayer"].lower() == "e-vport"
                        and (stage_xrefs / "x-TB.dwg").is_file()):
                    job["AlignTitleblockGuides"] = True
                if (electrical_border and sheet_title
                        and setup_spec["SheetTitleLayer"].upper() == "E-TTLB-TITLE"
                        and setup_spec["SheetNumberLayer"].upper() == "E-TTLB-NO"):
                    job["ElectricalBorder"] = str(electrical_border)
                apply_res = worker(acad, dll, staged_in, job, workspace)
                if setup_spec.get("SecondViewport") and (apply_res or {}).get("viewportCount") != 2:
                    raise ValueError("The CAD worker did not create both power views. Update the bundled worker.")
                if staged_out.is_file() and staged_out.stat().st_size:
                    if (apply_res or {}).get("electricalBorder") and not published_border:
                        destination = Path(xrefs_folder) / electrical_border.name
                        project_setup._copy_no_overwrite(electrical_border, destination)
                        published_border = str(destination)
                    if sheet_path in templates:
                        if plan_meta and not (apply_res or {}).get("attachedXrefs"):
                            raise ValueError(f"{sheet_path.name}: CAD did not attach {plan_meta['fileName']}.")
                        if plan_meta and role_info.get("needsViewport") and not (apply_res or {}).get("viewportCreated"):
                            raise ValueError(f"{sheet_path.name}: CAD did not create the plan viewport.")
                        project_setup._copy_no_overwrite(staged_out, sheet_path)
                    else:
                        shutil.copy2(staged_out, sheet_path)
                    if (apply_res or {}).get("templateScale"):
                        warnings.append(f"{sheet_path.name}: template content fitted to the drawing area "
                                        f"at {apply_res['templateScale']:.0%}. Review plotted readability.")
                    if role_info.get("needsViewport") and not (apply_res or {}).get("viewportCreated"):
                        warnings.append(f"{sheet_path.name}: no viewport created. Check the {bg_role.replace('_', ' ')} selection and drawing extents.")
                    elif bg_role == "floor_plan" and 0 < ((apply_res or {}).get("customScale") or 0) < 1/192:
                        warnings.append(f"{sheet_path.name}: unusually small floor plan scale. Check for multiple views or distant objects before issue.")
                    sheets_configured.append({
                        "file": str(sheet_path),
                        "sheetNumber": sheet_number,
                        "pageSetup": page_setup_name,
                        **(apply_res or {}),
                    })
                else:
                    failed.append({"target": str(sheet_path), "reason": "Core Console did not write configured DWG."})
            except Exception as exc:
                failed.append({"target": str(sheet_path), "reason": str(exc)})

    return {
        "titleblockPrepared": titleblock_prepared,
        "titleblock": tb_details,
        "pageSetup": page_setup_name,
        "sheetSize": f"{sheet_width:g}x{sheet_height:g}",
        "xrefsPrepared": xrefs_prepared,
        "sheetsConfigured": sheets_configured,
        "electricalBorder": published_border,
        "warnings": warnings,
        "failed": failed,
    }

def _region_preview_data(prep):
    lines = prep.get("sketch") or []
    if not lines:
        raise ValueError("No preview geometry. Check visible layers and the installed CAD worker.")
    candidates = []

    def add(label, box):
        if box and box["MaxX"] > box["MinX"] and box["MaxY"] > box["MinY"]:
            if not any(c["box"] == box for c in candidates):
                candidates.append(dict(label=label, box=box))

    best = _suite_area(prep) or _equipment_plan(prep) or _floor_region(prep)
    add("Suggested area", best)
    for _, box in _equipment_regions(prep):
        add("Equipment and drains", box)
    walls = prep.get("wallBoxes") or []
    if walls and prep.get("insunits") == 1:
        for group in sorted(_wall_groups(walls), key=len, reverse=True):
            if len(group) < 8 or len(candidates) >= 15:
                break
            x, y, right, top = zip(*group)
            if min(max(right)-min(x), max(top)-min(y)) >= 72:
                add("Wall group", dict(MinX=min(x)-36, MinY=min(y)-36,
                                       MaxX=max(right)+36, MaxY=max(top)+36))
    add("Plan bounds", prep.get("planExtents") or prep.get("modelExtents"))
    return dict(lines=lines, candidates=candidates, limited=len(lines) >= 60000,
                backgroundStyle=prep.get("backgroundStyle"))


def _reserved_plan_name(part):
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(part)
    return PureWindowsPath(part).is_reserved()


def _relative_plan_path(raw):
    rel = PureWindowsPath(raw)
    if (rel.anchor or not rel.parts or ".." in rel.parts or
            any(re.search(r'[<>:"|?*]|[. ]$', part) or _reserved_plan_name(part) for part in rel.parts)):
        return None
    return Path(*rel.parts) if rel.suffix.lower() == ".dwg" else Path(*rel.parts[:-1], rel.name + ".dwg")


def _external_plan_files(dependencies):
    files = {}
    for raw, path in dependencies.items():
        rel = _relative_plan_path(raw)
        if rel is None:
            continue
        for child in Path(path).parent.glob("*.dwg"):
            target = rel.parent / child.name
            if target in files and not filecmp.cmp(files[target], child, shallow=False):
                raise ValueError(f"Conflicting nested Xrefs: {target}")
            files[target] = child
    return files


def _copy_plan_files(files, root):
    for rel, source in files.items():
        target = root / rel
        if not target.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"Invalid nested Xref destination: {rel}")
        if target.exists():
            if not filecmp.cmp(target, source, shallow=False):
                raise ValueError(f"Existing nested Xref preserved: {rel}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst)


def _plan_dependencies(source, sources, links, local, inspect=None):
    """Stage unique matches from the same delivery, never follow a DWG-supplied path."""
    def folder(item):
        return Path(item["entryName"] if item["kind"] == "zipEntry" else item["path"]).parent

    base = folder(source)
    result = {}
    staged = set()
    pending = []
    sources = list(sources)
    for index, raw in enumerate(sorted(set(links))):
        name = PureWindowsPath(raw).name
        if not name.lower().endswith(".dwg"):
            name += ".dwg"
        candidates = []
        for item in sources:
            if (item["kind"] != source["kind"] or item.get("zipPath") != source.get("zipPath")
                    or item.get("landlord") != source.get("landlord") or item["id"] == source["id"]
                    or item["fileName"].casefold() != name.casefold()):
                continue
            directory = folder(item)
            if directory != base:
                if base not in directory.parents:
                    continue
                suffix = PureWindowsPath(directory.relative_to(base) / name)
                if PureWindowsPath(*PureWindowsPath(raw).parts[-len(suffix.parts):]) != suffix:
                    continue
            candidates.append(item)
        if len(candidates) == 1:
            child = candidates[0]
            path = _materialize_source(child, Path(local).parent / "dependencies" / str(index))
            result[raw] = str(path)
            pending.append((child, path))
            staged.add(path)

    # AutoCAD resolves deeper links relative to their immediate parent. Keep
    # branches isolated and stop at cycles, ambiguous matches or excessive depth.
    for _ in range(8):
        if not pending or inspect is None:
            break
        records = inspect([str(path) for _, path in pending])
        by_path = {Path(rec["file"]): rec for rec in records if rec.get("file")}
        level, pending = pending, []
        for parent, path in level:
            for raw in by_path.get(path, {}).get("planLinks", []):
                leaf = PureWindowsPath(raw).name
                if not leaf.lower().endswith(".dwg"):
                    leaf += ".dwg"
                siblings = [item for item in sources if item["fileName"].casefold() == leaf.casefold()
                            and _delivery(item) == _delivery(parent) and item["kind"] == parent["kind"]]
                if len(siblings) != 1 or len(staged) >= 64:
                    continue
                item = siblings[0]
                target = path.parent / item["fileName"]
                if target in staged or item["id"] == source["id"]:
                    continue
                copied = _materialize_source(item, path.parent)
                staged.add(copied)
                pending.append((item, copied))
    return result


def _shell_options(source, sources, workspace):
    """Pair only a same-folder shell. Core Console verifies the link and transform."""
    name = source["fileName"]
    reverse = bool(re.fullmatch(r"(?i)XR[-_].+[-_]FP[ _-]+TI[.]dwg", name))
    if reverse:
        match = name[:-6] + "base.dwg"
    elif re.search(r"(?i)[-_]AQ_ER[.]dwg$", name):
        match = name[:-9] + "AR_SB.dwg"
    else:
        return {}

    def folder(item):
        if item["kind"] == "file":
            return Path(item["path"]).parent
        return (item["zipPath"], Path(item["entryName"]).parent)

    peers = [item for item in sources if item["fileName"].lower() == match.lower()
             and folder(item) == folder(source) and not item.get("landlord")]
    if len(peers) != 1:
        return {}
    shell = _materialize_source(peers[0], Path(workspace) / "shell")
    return dict(FloorShell=str(shell), ReverseShellLink=reverse,
                ShellLinkName=Path(name if reverse else match).stem)


def preview_floor_regions(project_root, arch, xrefs, source_id, autocad_path=""):
    discovery = discover_arch_backgrounds(arch, xrefs, autocad_path, project_root)
    source = discovery["sourceMap"].get(source_id)
    if not source:
        raise ValueError("Floor drawing is no longer available. Refresh Start Project.")
    acad = Path(resolve_accoreconsole(autocad_path))
    with tempfile.TemporaryDirectory(prefix="acies-region-", ignore_cleanup_errors=True) as folder:
        stage = Path(folder)
        local = _materialize_source(source, stage / "input")
        digest = hashlib.sha256(local.read_bytes()).hexdigest()
        dll = clean_drawings.plugin_for(acad, project_setup=True)
        seed = stage / "seed.dwg"
        shutil.copyfile(local, seed)

        def inspect_dependencies(paths):
            return clean_drawings.run_worker(acad, dll, seed, {
                "Operation": "setup-inspect", "Files": paths}, stage)["files"]

        inspection = inspect_dependencies([str(local)])[0]
        links = inspection.get("planLinks", [])
        sources = discovery["sourceMap"].values()
        dependencies = _plan_dependencies(source, sources, links, local, inspect_dependencies)
        if inspection.get("error"):
            _copy_plan_files(_external_plan_files(dependencies), local.parent)
            dependencies = None
        prep = clean_drawings.run_worker(acad, dll, local, {
            "Operation": "setup-prep-xref", "Output": str(stage / "preview.dwg"),
            "Setup": {"RegionPreview": True, "StyleBackground": True, "PlanDependencies": dependencies,
                      **_shell_options(source, sources, stage)}}, stage)
        return dict(_region_preview_data(prep), sourceId=source_id, digest=digest,
                    name=source["fileName"], status="success")
