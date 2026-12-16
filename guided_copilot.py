"""ACIES Guided Design Copilot — Backend Engine (Steps 1–7, with full CAD automation for Steps 1 & 2).

Provides:
- Project Context Pack inspection (Arch/, Survey/, Xrefs/, Electrical/, Mechanical/, Plumbing/, Checklist.txt, similar past projects)
- Per-project persisted guided state (<ProjectPath>/.acies/copilot_state.json)
- Step 1: Initial Scope Brief generation & Site Survey vs. As-Built detection
- Step 2: Architectural PDF/DWG sheet classification, auto sheet numbering style detection,
          template copy, Xref staging/cleanup, and headless AutoCAD Core Console sheet setup
          via scripts/RunSheetSetup.ps1 (SheetSetup.dll).
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import pymupdf as fitz
except ImportError:
    try:
        import fitz  # PyMuPDF fallback
    except ImportError:
        fitz = None

import new_backgrounds

LOGGER = logging.getLogger("acies.guided_copilot")

DEFAULT_CAD_TEMPLATE_DIR = r"C:\Users\JacobH\OneDrive - ACIES Engineering\Documents\Company Files\Electrical\CAD Template"

SHEET_STYLES = ("E00.00", "E0.0", "E-0", "E-0.0")

TEMPLATE_DWG_RE = re.compile(
    r"^E(?P<dash>-)?(?P<major>\d+)(?:\.(?P<minor>\d+))?(?P<rest>.*)\.dwg$",
    re.IGNORECASE,
)

ARCH_SHEET_STYLE_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("E00.00", re.compile(r"\b[A-Z]{1,2}\d{2}\.\d{2}\b")),
    ("E-0.0", re.compile(r"\b[A-Z]{1,2}-\d{1,2}\.\d{1,2}\b")),
    ("E0.0", re.compile(r"\b[A-Z]{1,2}\d\.\d{1,2}\b")),
    ("E-0", re.compile(r"\b[A-Z]{1,2}-\d{1,2}\b")),
]

ARCH_SHEET_CODE_RE = re.compile(
    r"\b([A-Z]{1,2})([-_.]?)(\d{1,2})(?:\.(\d{1,2}))?([A-Z])?\b",
    re.IGNORECASE,
)

TITLE_BLOCK_NAME_RE = re.compile(
    r"(?i)(?:^|[\s_\-.])(?:x[-_]?tb|tb|tblk|title[\s_\-]?block|border)(?:$|[\s_\-.])"
)

ROLE_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "lighting": (
        "REFLECTED CEILING",
        "CEILING PLAN",
        "RCP",
        "CLG PLAN",
        "REFLECTED CLG",
    ),
    "roof": (
        "ROOF PLAN",
        "ROOFTOP",
        "MECHANICAL ROOF",
        "ROOF LEVEL",
    ),
    "power": (
        "FLOOR PLAN",
        "OVERALL PLAN",
        "FIRST FLOOR",
        "GROUND FLOOR",
        "LEVEL 1",
        "CONSTRUCTION PLAN",
        "PARTITION PLAN",
        "DIMENSION PLAN",
        "ARCHITECTURAL PLAN",
        "BASE PLAN",
        "FP",
    ),
}

STEP_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "id": "intake",
        "phase": "Kickoff & Scope",
        "headline": "Build your initial project scope",
        "toolLabel": "Scope & Reference Analyzer",
    },
    {
        "id": "setup",
        "phase": "CAD & Backgrounds",
        "headline": "Set up your electrical sheets and backgrounds",
        "toolLabel": "Smart Sheet & Background Setup",
    },
    {
        "id": "lighting",
        "phase": "Lighting Plan",
        "headline": "Build and tag your lighting plan",
        "toolLabel": "Light Fixture Scheduler + LFSCommands",
    },
    {
        "id": "power",
        "phase": "Power & Equipment",
        "headline": "Lay out power and capture equipment loads",
        "toolLabel": "Checklist Guard + Power Plan Tools",
    },
    {
        "id": "mep",
        "phase": "Roof, Mech & Plumb",
        "headline": "Recapture mechanical, plumbing & roof scope",
        "toolLabel": "Prepare New Backgrounds + MEP Checklist",
    },
    {
        "id": "distribution",
        "phase": "Panels & Calcs",
        "headline": "Sync panel schedules and check voltage drop",
        "toolLabel": "Panel Studio + WireSizer",
    },
    {
        "id": "qa",
        "phase": "QA/QC & Issue",
        "headline": "Audit drawings and publish your PDF set",
        "toolLabel": "Clean Drawings + PlotDWGs",
    },
]


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def format_sheet_number(major: int, minor: int, style: str) -> str:
    """Format an electrical sheet prefix matching Jacob's rename_dwgs.py conventions."""
    style = style if style in SHEET_STYLES else "E00.00"
    if style == "E00.00":
        return f"E{major:02d}.{minor:02d}"
    if style == "E0.0":
        return f"E{major}.{minor}"
    if style == "E-0":
        if minor != 0:
            return f"E-{major}.{minor}"
        return f"E-{major}"
    if style == "E-0.0":
        return f"E-{major}.{minor}"
    return f"E{major:02d}.{minor:02d}"


def detect_sheet_numbering_style(codes: List[str], default_style: str = "E00.00") -> str:
    """Infer the electrical sheet numbering style from architectural sheet codes."""
    counts = {style: 0 for style in SHEET_STYLES}
    for raw in codes or []:
        text = str(raw or "").strip().upper()
        if not text:
            continue
        for style, regex in ARCH_SHEET_STYLE_PATTERNS:
            if regex.search(text):
                counts[style] += 1
                break
    best_style = default_style
    best_count = 0
    for style in SHEET_STYLES:
        if counts[style] > best_count:
            best_style = style
            best_count = counts[style]
    return best_style


def _normalize_sheet_code(code: str) -> str:
    m = ARCH_SHEET_CODE_RE.search(str(code or "").upper())
    if not m:
        return ""
    prefix = m.group(1)
    major = int(m.group(3))
    minor = m.group(4)
    suffix = m.group(5) or ""
    if minor is not None:
        return f"{prefix}{major:02d}.{int(minor):02d}{suffix}"
    return f"{prefix}{major:02d}{suffix}"


def _state_file_path(project_path: str) -> Path:
    return Path(project_path) / ".acies" / "copilot_state.json"


def load_copilot_state(project_path: str) -> Dict[str, Any]:
    if not project_path or not os.path.isdir(project_path):
        return {}
    fp = _state_file_path(project_path)
    if not fp.is_file():
        return {}
    try:
        return json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_copilot_state(project_path: str, state: Dict[str, Any]) -> Dict[str, Any]:
    if not project_path or not os.path.isdir(project_path):
        return state
    fp = _state_file_path(project_path)
    fp.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(state or {})
    payload["updatedAt"] = _utc_now_iso()
    tmp = fp.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, fp)
    return payload


def discover_template_profiles(template_root: str) -> List[Dict[str, str]]:
    """Detect available template folders (root + Florida / 24X36 variants)."""
    profiles: List[Dict[str, str]] = []
    root = Path(template_root or DEFAULT_CAD_TEMPLATE_DIR)
    if not root.is_dir():
        return profiles

    root_dwgs = [p for p in root.glob("*.dwg") if p.name.lower() != "x-tb.dwg"]
    if root_dwgs:
        profiles.append({
            "id": "standard",
            "label": "Standard (30x42)",
            "dir": str(root),
            "sheetWidth": 42.0,
            "sheetHeight": 30.0,
        })

    for sub in sorted(root.rglob("*")):
        if not sub.is_dir():
            continue
        sub_dwgs = [p for p in sub.glob("*.dwg") if p.name.lower() != "x-tb.dwg"]
        if not sub_dwgs:
            continue
        rel = sub.relative_to(root).as_posix()
        pid = re.sub(r"[^a-z0-9]+", "_", rel.lower()).strip("_")
        is_24x36 = "24x36" in rel.lower() or "24" in rel.lower()
        profiles.append({
            "id": pid,
            "label": rel.replace("/", " — "),
            "dir": str(sub),
            "sheetWidth": 36.0 if is_24x36 else 42.0,
            "sheetHeight": 24.0 if is_24x36 else 30.0,
        })
    return profiles


def _find_latest_arch_dir(project_root: Path) -> Optional[Path]:
    arch_dir = project_root / "Arch"
    if not arch_dir.is_dir():
        return None
    subdirs = [p for p in arch_dir.iterdir() if p.is_dir() and not p.name.startswith(".")]
    if not subdirs:
        return arch_dir

    def _score_dir(d: Path) -> Tuple[float, float]:
        ts, _ = new_backgrounds.parse_date_from_text(d.name)
        try:
            mtime = d.stat().st_mtime
        except OSError:
            mtime = 0.0
        # Prefer folders that actually hold PDFs/DWGs/ZIPs
        has_files = any(
            f.suffix.lower() in {".pdf", ".dwg", ".zip"}
            for f in d.rglob("*")
            if f.is_file()
        )
        return (1.0 if has_files else 0.0, max(ts, mtime))

    subdirs.sort(key=_score_dir, reverse=True)
    return subdirs[0]


def _find_similar_projects(project: Dict[str, Any], all_projects: List[Dict[str, Any]], limit: int = 3) -> List[Dict[str, Any]]:
    cur_id = str(project.get("id") or "").strip()
    cur_name = str(project.get("name") or "").lower()
    cur_path = str(project.get("path") or "").replace("/", "\\")
    cur_tokens = {w for w in re.findall(r"[a-z0-9]{3,}", cur_name) if w not in {"the", "and", "for", "new", "project", "inc", "llc"}}
    cur_parts = [p.lower() for p in cur_path.split("\\") if p]

    scored: List[Tuple[int, Dict[str, Any]]] = []
    for cand in all_projects or []:
        cid = str(cand.get("id") or "").strip()
        if not cid or cid == cur_id:
            continue
        cname = str(cand.get("name") or "")
        cpath = str(cand.get("path") or "").replace("/", "\\")
        ctokens = {w for w in re.findall(r"[a-z0-9]{3,}", cname.lower()) if w not in {"the", "and", "for", "new", "project", "inc", "llc"}}
        cparts = [p.lower() for p in cpath.split("\\") if p]

        score = 0
        # Shared client/account path segments (e.g., Gensler\BAC or Tesla)
        if len(cur_parts) >= 3 and len(cparts) >= 3:
            if cur_parts[1] == cparts[1]:
                score += 4
            if cur_parts[2] == cparts[2]:
                score += 6
        overlap = cur_tokens & ctokens
        score += len(overlap) * 3
        if score > 0:
            scored.append((score, {
                "id": cid,
                "name": cname,
                "path": cpath,
                "reason": "Same client/account" if score >= 6 else "Similar project type",
            }))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:limit]]


def _load_checklist_highlights(app_root: Path, traits: Dict[str, bool]) -> List[str]:
    checklist_path = app_root / "Checklist.txt"
    if not checklist_path.is_file():
        return []
    try:
        lines = [ln.strip() for ln in checklist_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        return []

    picks: List[str] = []
    for ln in lines:
        low = ln.lower()
        if traits.get("hasKitchen") and any(k in low for k in ("kitchen", "gfci", "disposer")):
            picks.append(ln)
        elif traits.get("hasRoof") and any(k in low for k in ("rooftop", "roof", "2000cfm", "duct smoke")):
            picks.append(ln)
        elif any(k in low for k in ("controlled receptacle", "dimming", "dedicated service receptacle", "voltage drop")):
            picks.append(ln)
        if len(picks) >= 6:
            break
    return picks


def inspect_project_context(
    project: Dict[str, Any],
    all_projects: List[Dict[str, Any]],
    settings: Dict[str, Any],
    app_root: Path,
) -> Dict[str, Any]:
    """Assemble the live Context Pack and compute recommended guided step for a project."""
    proj_path_str = str(project.get("path") or "").strip()
    proj_root = Path(proj_path_str) if proj_path_str else None
    folder_exists = bool(proj_root and proj_root.is_dir())

    saved_state = load_copilot_state(proj_path_str) if folder_exists else {}
    completed_steps = list(saved_state.get("completedSteps") or [])

    arch_latest = _find_latest_arch_dir(proj_root) if folder_exists else None
    arch_pdfs: List[str] = []
    arch_dwgs: List[str] = []
    arch_zips: List[str] = []
    if arch_latest and arch_latest.is_dir():
        for f in arch_latest.rglob("*"):
            if not f.is_file():
                continue
            ext = f.suffix.lower()
            if ext == ".pdf":
                arch_pdfs.append(str(f))
            elif ext == ".dwg":
                arch_dwgs.append(str(f))
            elif ext == ".zip":
                arch_zips.append(str(f))

    elec_dir = (proj_root / "Electrical") if folder_exists else None
    elec_dwgs = sorted([p.name for p in elec_dir.glob("*.dwg")]) if (elec_dir and elec_dir.is_dir()) else []
    has_lighting_scan = bool(elec_dir and (elec_dir / "ACIESLightingPlan.snapshot.json").is_file())
    has_panel_xls = bool(elec_dir and any(elec_dir.glob("*.xls*")))

    xref_dir = (proj_root / "Xrefs") if folder_exists else None
    xref_dwgs = sorted([p.name for p in xref_dir.glob("*.dwg")]) if (xref_dir and xref_dir.is_dir()) else []

    survey_dir = (proj_root / "Survey") if folder_exists else None
    survey_files = [p.name for p in survey_dir.rglob("*") if p.is_file()] if (survey_dir and survey_dir.is_dir()) else []
    has_as_builts = any("as-built" in n.lower() or "asbuilt" in n.lower() or "existing" in n.lower() for n in survey_files)
    has_survey_report = any(n.lower().endswith((".docx", ".pdf")) and "survey" in n.lower() for n in survey_files)

    mech_dir = (proj_root / "Mechanical") if folder_exists else None
    mech_files = [p.name for p in mech_dir.rglob("*") if p.is_file() and p.suffix.lower() in {".pdf", ".dwg"}] if (mech_dir and mech_dir.is_dir()) else []
    plumb_dir = (proj_root / "Plumbing") if folder_exists else None
    plumb_files = [p.name for p in plumb_dir.rglob("*") if p.is_file() and p.suffix.lower() in {".pdf", ".dwg"}] if (plumb_dir and plumb_dir.is_dir()) else []

    all_names_blob = " ".join(arch_pdfs + arch_dwgs + elec_dwgs + mech_files + plumb_files + [str(project.get("name") or "")]).lower()
    traits = {
        "hasAsBuilts": has_as_builts,
        "hasSurveyReport": has_survey_report,
        "needsSiteSurvey": not has_as_builts and not has_survey_report,
        "hasArchBackgrounds": bool(arch_pdfs or arch_dwgs or arch_zips),
        "hasElectricalDwgs": len(elec_dwgs) > 0,
        "hasXrefs": len(xref_dwgs) > 0,
        "hasKitchen": any(k in all_names_blob for k in ("kitchen", "bistro", "cafe", "restaurant", "food", "k1.", "k-1")),
        "hasRoof": any(k in all_names_blob for k in ("roof", "rtu", "hvac", "mechanical")) or len(mech_files) > 0,
    }

    similar_projects = _find_similar_projects(project, all_projects)
    template_root = str(settings.get("cadTemplatePath") or DEFAULT_CAD_TEMPLATE_DIR).strip() or DEFAULT_CAD_TEMPLATE_DIR
    template_profiles = discover_template_profiles(template_root)
    checklist_highlights = _load_checklist_highlights(app_root, traits)

    # Determine recommended step index
    if "activeStepId" in saved_state and any(s["id"] == saved_state["activeStepId"] for s in STEP_DEFINITIONS):
        rec_step_id = saved_state["activeStepId"]
    else:
        if not traits["hasElectricalDwgs"] and traits["hasArchBackgrounds"]:
            rec_step_id = "setup" if "intake" in completed_steps else "intake"
        elif not traits["hasElectricalDwgs"]:
            rec_step_id = "intake"
        elif not has_lighting_scan:
            rec_step_id = "lighting"
        elif not has_panel_xls:
            rec_step_id = "distribution"
        else:
            rec_step_id = "qa"

    context_items = [
        {
            "label": "Arch Backgrounds",
            "status": f"{len(arch_pdfs)} PDFs, {len(arch_dwgs)} DWGs" + (f", {len(arch_zips)} ZIPs" if arch_zips else "") if traits["hasArchBackgrounds"] else "Not found yet",
            "detail": str(arch_latest) if arch_latest else "No Arch/ folder found",
        },
        {
            "label": "Electrical Folder",
            "status": f"{len(elec_dwgs)} DWGs" if elec_dwgs else "Empty (ready for templates)",
            "detail": ", ".join(elec_dwgs[:6]) if elec_dwgs else "No electrical sheets copied yet",
        },
        {
            "label": "Survey & As-Builts",
            "status": "As-Builts found" if has_as_builts else ("Survey on file" if has_survey_report else "Survey recommended"),
            "detail": f"{len(survey_files)} files in Survey/" if survey_files else "No Survey/ files detected",
        },
        {
            "label": "Similar Past Projects",
            "status": f"{len(similar_projects)} matched" if similar_projects else "None matched yet",
            "detail": ", ".join(f"{p['id']} {p['name']}" for p in similar_projects) if similar_projects else "Add more projects to improve matching",
        },
        {
            "label": "CAD Templates",
            "status": f"{len(template_profiles)} profile(s)" if template_profiles else "Path not found",
            "detail": template_root,
        },
    ]

    return {
        "project": {
            "id": str(project.get("id") or ""),
            "name": str(project.get("name") or ""),
            "path": proj_path_str,
            "folderExists": folder_exists,
        },
        "traits": traits,
        "contextItems": context_items,
        "similarProjects": similar_projects,
        "templateRoot": template_root,
        "templateProfiles": template_profiles,
        "archLatestDir": str(arch_latest) if arch_latest else "",
        "electricalDwgs": elec_dwgs,
        "xrefDwgs": xref_dwgs,
        "checklistHighlights": checklist_highlights,
        "steps": STEP_DEFINITIONS,
        "activeStepId": rec_step_id,
        "completedSteps": completed_steps,
        "savedState": saved_state,
    }


def generate_initial_scope(
    project: Dict[str, Any],
    all_projects: List[Dict[str, Any]],
    settings: Dict[str, Any],
    app_root: Path,
) -> Dict[str, Any]:
    """Step 1: Generate an Initial Scope Brief markdown file and mark Step 1 complete."""
    ctx = inspect_project_context(project, all_projects, settings, app_root)
    proj_path = ctx["project"]["path"]
    traits = ctx["traits"]
    similar = ctx["similarProjects"]

    lines = [
        f"# Initial Electrical Scope Brief — {ctx['project']['id']} {ctx['project']['name']}",
        f"_Generated {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}_",
        "",
        "## 1. Starting Baseline",
    ]
    if traits["hasAsBuilts"]:
        lines.append("- **As-Builts Available:** Existing electrical drawings were detected in `Survey/`. Review service capacity and panel locations before layout.")
    elif traits["hasSurveyReport"]:
        lines.append("- **Site Survey On File:** Survey documentation found in `Survey/`.")
    else:
        lines.append("- **Site Survey Recommended:** No electrical as-builts or survey report found in `Survey/`. Consider launching **AciesSurveyReports** to document existing service/panels before design.")

    if traits["hasArchBackgrounds"]:
        lines.append(f"- **Architectural Backgrounds:** Detected latest package at `{ctx['archLatestDir']}`.")
    else:
        lines.append("- **Architectural Backgrounds:** None found in `Arch/` yet — request CAD & PDF backgrounds from Architect.")

    lines.append("")
    lines.append("## 2. Similar Past Projects")
    if similar:
        for sp in similar:
            lines.append(f"- **{sp['id']} — {sp['name']}** ({sp['reason']}): `{sp['path']}`")
    else:
        lines.append("- No closely matching past projects found in `tasks.json`.")

    lines.append("")
    lines.append("## 3. Scope Flags & Early Code Checks")
    if traits["hasKitchen"]:
        lines.append("- **Commercial Kitchen detected:** Plan for dedicated equipment circuits, GFCI protection (CEC 210.8(B)), and exhaust hood/shunt-trip interlocks.")
    if traits["hasRoof"]:
        lines.append("- **Roof / Mechanical scope detected:** Plan for rooftop unit disconnects, rooftop GFCI service receptacle (CEC 210.63), and >=2,000 CFM duct smoke check.")
    for item in ctx["checklistHighlights"][:5]:
        lines.append(f"- {item}")

    scope_md = "\n".join(lines) + "\n"
    scope_file = ""
    if ctx["project"]["folderExists"]:
        out_path = Path(proj_path) / ".acies" / "initial_scope.md"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(scope_md, encoding="utf-8")
        scope_file = str(out_path)

        saved = load_copilot_state(proj_path)
        completed = list(dict.fromkeys(list(saved.get("completedSteps") or []) + ["intake"]))
        saved["completedSteps"] = completed
        saved["activeStepId"] = "setup"
        saved["scopeBriefPath"] = scope_file
        save_copilot_state(proj_path, saved)

    return {
        "status": "ok",
        "scopeFile": scope_file,
        "summaryLines": [
            "As-builts detected in Survey/" if traits["hasAsBuilts"] else "No as-builts detected — Site Survey recommended",
            f"Matched {len(similar)} similar past project(s)" if similar else "Using standard ACIES electrical baseline",
            f"Latest Arch package ready" if traits["hasArchBackgrounds"] else "Waiting on Arch backgrounds in Arch/",
        ],
        "scopeMarkdown": scope_md,
    }


def _classify_text_role(text: str) -> Optional[str]:
    up = str(text or "").upper()
    if not up.strip():
        return None
    for role in ("lighting", "roof", "power"):
        if any(kw in up for kw in ROLE_KEYWORDS[role]):
            return role
    return None


def _scan_arch_pdfs(arch_dir: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Use PyMuPDF to inspect PDF filenames, sheet indexes, and page title text."""
    discovered: List[Dict[str, Any]] = []
    all_codes: List[str] = []

    pdf_files = sorted([p for p in arch_dir.rglob("*.pdf") if p.is_file()])
    for pdf_path in pdf_files[:12]:
        stem_role = _classify_text_role(pdf_path.stem)
        stem_codes = [m.group(0).upper() for m in ARCH_SHEET_CODE_RE.finditer(pdf_path.stem)]
        all_codes.extend(stem_codes)

        if fitz is not None:
            try:
                doc = fitz.open(str(pdf_path))
                max_pages = min(len(doc), 25)
                for pno in range(max_pages):
                    page = doc[pno]
                    text = page.get_text("text") or ""
                    # Inspect lines for sheet index entries (e.g., "A1.01  FIRST FLOOR PLAN")
                    for line in text.splitlines():
                        clean_line = " ".join(line.split())
                        if not clean_line or len(clean_line) > 120:
                            continue
                        code_m = ARCH_SHEET_CODE_RE.search(clean_line)
                        if not code_m:
                            continue
                        code = code_m.group(0).upper()
                        # Architectural sheets usually start with A, ID, I, or G
                        if not code.startswith(("A", "I", "G")):
                            continue
                        all_codes.append(code)
                        role = _classify_text_role(clean_line)
                        if role:
                            discovered.append({
                                "role": role,
                                "sheetCode": code,
                                "normalizedCode": _normalize_sheet_code(code),
                                "label": clean_line[:85],
                                "pdfPath": str(pdf_path),
                                "page": pno + 1,
                            })
                    # Also check the page itself as a single sheet (bottom-right title block strip)
                    rect = page.rect
                    if rect.width > 0 and rect.height > 0:
                        tb_clip = fitz.Rect(rect.width * 0.65, rect.height * 0.55, rect.width, rect.height)
                        tb_text = " ".join((page.get_text("text", clip=tb_clip) or "").split())
                        role = _classify_text_role(tb_text)
                        if role:
                            codes = [m.group(0).upper() for m in ARCH_SHEET_CODE_RE.finditer(tb_text) if m.group(0).upper().startswith(("A", "I"))]
                            code = codes[-1] if codes else (stem_codes[0] if stem_codes else "")
                            all_codes.extend(codes)
                            discovered.append({
                                "role": role,
                                "sheetCode": code,
                                "normalizedCode": _normalize_sheet_code(code),
                                "label": f"{code} — {role.title()} Plan ({pdf_path.name} p.{pno + 1})" if code else f"{pdf_path.name} p.{pno + 1}",
                                "pdfPath": str(pdf_path),
                                "page": pno + 1,
                            })
                doc.close()
            except Exception as exc:
                LOGGER.warning("PDF inspection skipped for %s: %s", pdf_path, exc)

        if stem_role:
            code = stem_codes[0] if stem_codes else ""
            discovered.append({
                "role": stem_role,
                "sheetCode": code,
                "normalizedCode": _normalize_sheet_code(code),
                "label": pdf_path.stem,
                "pdfPath": str(pdf_path),
                "page": 1,
            })

    # Deduplicate by (role, normalizedCode) keeping first clean entry
    deduped: List[Dict[str, Any]] = []
    seen = set()
    for item in discovered:
        sig = (item["role"], item["normalizedCode"] or item["label"].lower())
        if sig in seen:
            continue
        seen.add(sig)
        deduped.append(item)

    return deduped, all_codes


def _collect_arch_cad_candidates(arch_dir: Path) -> List[Dict[str, Any]]:
    """Collect loose DWGs and zipped DWG entries inside Arch/."""
    candidates: List[Dict[str, Any]] = []
    for f in sorted(arch_dir.rglob("*")):
        if not f.is_file():
            continue
        ext = f.suffix.lower()
        if ext == ".dwg":
            stem = f.stem
            codes = [m.group(0).upper() for m in ARCH_SHEET_CODE_RE.finditer(stem)]
            candidates.append({
                "kind": "file",
                "path": str(f),
                "name": f.name,
                "stem": stem,
                "codes": codes,
                "normalizedCodes": [_normalize_sheet_code(c) for c in codes if c],
                "isTitleBlock": bool(TITLE_BLOCK_NAME_RE.search(stem)),
                "roleHint": _classify_text_role(stem),
            })
        elif ext == ".zip":
            try:
                with zipfile.ZipFile(f, "r") as zf:
                    for info in zf.infolist():
                        if info.is_dir() or not info.filename.lower().endswith(".dwg"):
                            continue
                        base = os.path.basename(info.filename)
                        stem = os.path.splitext(base)[0]
                        codes = [m.group(0).upper() for m in ARCH_SHEET_CODE_RE.finditer(stem)]
                        candidates.append({
                            "kind": "zipEntry",
                            "zipPath": str(f),
                            "entryName": info.filename,
                            "name": base,
                            "stem": stem,
                            "codes": codes,
                            "normalizedCodes": [_normalize_sheet_code(c) for c in codes if c],
                            "isTitleBlock": bool(TITLE_BLOCK_NAME_RE.search(stem)),
                            "roleHint": _classify_text_role(stem),
                        })
            except Exception as exc:
                LOGGER.warning("Could not scan ZIP %s: %s", f, exc)
    return candidates


def _match_cad_for_role(
    role: str,
    pdf_entries: List[Dict[str, Any]],
    cad_candidates: List[Dict[str, Any]],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Match the best PDF entry and best CAD candidate for a given role ('power', 'lighting', 'roof')."""
    role_pdfs = [p for p in pdf_entries if p.get("role") == role]
    primary_pdf = role_pdfs[0] if role_pdfs else None

    non_tb_cads = [c for c in cad_candidates if not c.get("isTitleBlock")]
    best_cad: Optional[Dict[str, Any]] = None
    best_score = 0

    pdf_norm_codes = {p["normalizedCode"] for p in role_pdfs if p.get("normalizedCode")}

    for cand in non_tb_cads:
        score = 0
        cand_norms = set(cand.get("normalizedCodes") or [])
        if pdf_norm_codes and (cand_norms & pdf_norm_codes):
            score += 100
        if cand.get("roleHint") == role:
            score += 50
        # Slight penalty if CAD clearly belongs to another role
        if cand.get("roleHint") and cand.get("roleHint") != role:
            score -= 60
        # Heuristic sheet numbering fallbacks when filenames only carry sheet codes
        if role == "lighting" and any(n.startswith(("A03", "A02.02", "A01.02", "A02")) for n in cand_norms):
            if "RCP" in cand["stem"].upper() or "CLG" in cand["stem"].upper():
                score += 40
        if role == "power" and any(n.startswith(("A01.01", "A02.01", "A01")) for n in cand_norms):
            score += 20
        if score > best_score:
            best_score = score
            best_cad = cand

    return primary_pdf, (best_cad if best_score >= 20 else None)


def plan_sheet_setup(
    project: Dict[str, Any],
    settings: Dict[str, Any],
    options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Step 2 Planner: inspect Arch/ PDFs & DWGs, pick style & templates, return preview plan."""
    opts = dict(options or {})
    proj_path = str(project.get("path") or "").strip()
    proj_root = Path(proj_path) if proj_path else None
    if not proj_root or not proj_root.is_dir():
        return {"status": "error", "message": "Project folder does not exist on disk."}

    template_root = str(opts.get("templateRoot") or settings.get("cadTemplatePath") or DEFAULT_CAD_TEMPLATE_DIR).strip() or DEFAULT_CAD_TEMPLATE_DIR
    profiles = discover_template_profiles(template_root)
    if not profiles:
        return {"status": "error", "message": f"No CAD templates found in {template_root}"}

    chosen_profile_id = str(opts.get("templateProfile") or "").strip()
    profile = next((p for p in profiles if p["id"] == chosen_profile_id), profiles[0])
    template_dir = Path(profile["dir"])

    arch_dir = _find_latest_arch_dir(proj_root)
    pdf_entries: List[Dict[str, Any]] = []
    cad_candidates: List[Dict[str, Any]] = []
    detected_codes: List[str] = []

    if arch_dir and arch_dir.is_dir():
        pdf_entries, pdf_codes = _scan_arch_pdfs(arch_dir)
        cad_candidates = _collect_arch_cad_candidates(arch_dir)
        detected_codes.extend(pdf_codes)
        for cand in cad_candidates:
            detected_codes.extend(cand.get("codes") or [])

    detected_style = detect_sheet_numbering_style(detected_codes, default_style="E00.00")
    override_style = str(opts.get("numberingStyle") or "").strip()
    numbering_style = override_style if override_style in SHEET_STYLES else detected_style

    # Title block selection: Architect title block DWG if found, else template x-TB.dwg
    arch_tb = next((c for c in cad_candidates if c.get("isTitleBlock")), None)
    tpl_tb = template_dir / "x-TB.dwg"
    if not tpl_tb.is_file():
        tpl_tb = Path(template_root) / "x-TB.dwg"

    prefer_tb_mode = str(opts.get("titleBlockMode") or "auto").strip().lower()
    if prefer_tb_mode == "template" or not arch_tb:
        tb_source = {
            "mode": "template",
            "label": f"ACIES Template ({tpl_tb.name})" if tpl_tb.is_file() else "No template x-TB.dwg found",
            "candidate": {"kind": "file", "path": str(tpl_tb), "name": tpl_tb.name} if tpl_tb.is_file() else None,
        }
    else:
        tb_source = {
            "mode": "architect",
            "label": f"Architect Title Block ({arch_tb['name']})",
            "candidate": arch_tb,
        }

    # Build starter template copy list (renaming with numbering_style)
    elec_dir = proj_root / "Electrical"
    templates_to_copy: List[Dict[str, Any]] = []
    role_target_dwgs: Dict[str, Dict[str, Any]] = {}

    for tpl_file in sorted(template_dir.glob("*.dwg")):
        if tpl_file.name.lower() == "x-tb.dwg":
            continue
        m = TEMPLATE_DWG_RE.match(tpl_file.name)
        if m:
            major = int(m.group("major"))
            minor = int(m.group("minor") or 0)
            rest = m.group("rest")
            sheet_no = format_sheet_number(major, minor, numbering_style)
            target_name = f"{sheet_no}{rest}.dwg"
        else:
            sheet_no = tpl_file.stem
            target_name = tpl_file.name

        target_path = elec_dir / target_name
        entry = {
            "sourcePath": str(tpl_file),
            "sourceName": tpl_file.name,
            "sheetNumber": sheet_no,
            "targetName": target_name,
            "targetPath": str(target_path),
            "alreadyExists": target_path.is_file(),
        }
        templates_to_copy.append(entry)

        low = tpl_file.name.lower()
        if "power" in low and "power" not in role_target_dwgs:
            role_target_dwgs["power"] = entry
        elif "light" in low and "lighting" not in role_target_dwgs:
            role_target_dwgs["lighting"] = entry

    # Build sheet automation tasks (Power, Lighting, optional Roof)
    sheet_specs = [
        ("power", "ELECTRICAL POWER PLAN", "OVERALL POWER PLAN", "1"),
        ("lighting", "ELECTRICAL LIGHTING PLAN", "OVERALL LIGHTING PLAN", "1"),
    ]
    roof_pdf, roof_cad = _match_cad_for_role("roof", pdf_entries, cad_candidates)
    if roof_pdf or roof_cad:
        sheet_specs.append(("roof", "ELECTRICAL ROOF PLAN", "ROOF POWER PLAN", "1"))

    sheet_tasks: List[Dict[str, Any]] = []
    missing_cad_sheets: List[Dict[str, Any]] = []

    for role, sheet_title, plan_title, detail_no in sheet_specs:
        pdf_match, cad_match = _match_cad_for_role(role, pdf_entries, cad_candidates)
        if role == "roof":
            # Roof uses Power template as base if no dedicated roof template exists
            base_entry = role_target_dwgs.get("power")
            if base_entry:
                roof_no = format_sheet_number(1, 1, numbering_style)
                target_entry = {
                    "sourcePath": base_entry["sourcePath"],
                    "sheetNumber": roof_no,
                    "targetName": f"{roof_no} Roof Power.dwg",
                    "targetPath": str(elec_dir / f"{roof_no} Roof Power.dwg"),
                }
            else:
                continue
        else:
            target_entry = role_target_dwgs.get(role)
            if not target_entry:
                continue

        status = "ready" if cad_match else ("missing_cad" if pdf_match else "no_background")
        if status == "missing_cad" and pdf_match:
            missing_cad_sheets.append({
                "role": role,
                "sheetCode": pdf_match.get("sheetCode") or "",
                "label": pdf_match.get("label") or role.title(),
                "pdfPath": pdf_match.get("pdfPath") or "",
            })

        sheet_tasks.append({
            "role": role,
            "sheetNumber": target_entry["sheetNumber"],
            "sheetTitle": sheet_title,
            "planTitle": plan_title,
            "detailNumber": detail_no,
            "sourceTemplate": target_entry["sourcePath"],
            "targetName": target_entry["targetName"],
            "targetDwg": target_entry["targetPath"],
            "archPdf": pdf_match,
            "matchedCad": cad_match,
            "status": status,
        })

    return {
        "status": "ok",
        "projectId": str(project.get("id") or ""),
        "projectName": str(project.get("name") or ""),
        "projectPath": proj_path,
        "archDir": str(arch_dir) if arch_dir else "",
        "templateProfile": profile["id"],
        "templateProfiles": profiles,
        "sheetWidth": profile["sheetWidth"],
        "sheetHeight": profile["sheetHeight"],
        "detectedNumberingStyle": detected_style,
        "numberingStyle": numbering_style,
        "availableStyles": list(SHEET_STYLES),
        "titleBlockSource": tb_source,
        "templatesToCopy": templates_to_copy,
        "sheetTasks": sheet_tasks,
        "missingCadSheets": missing_cad_sheets,
        "availableArchCads": [c for c in cad_candidates if not c.get("isTitleBlock")][:40],
    }


def _stage_cad_candidate_to_xrefs(
    candidate: Dict[str, Any],
    xrefs_dir: Path,
    dest_name: Optional[str] = None,
    app_root: Optional[Path] = None,
    acad_core: str = "",
    use_prepare_xrefs: bool = False,
) -> Path:
    """Extract/copy a loose or zipped CAD candidate into Xrefs/ (optionally running PrepareXrefs)."""
    xrefs_dir.mkdir(parents=True, exist_ok=True)
    target_name = dest_name or candidate["name"]
    dest_path = xrefs_dir / target_name

    kind = candidate.get("kind")
    if kind == "file":
        src = Path(candidate["path"])
        if src.resolve() != dest_path.resolve():
            shutil.copy2(src, dest_path)
    elif kind == "zipEntry":
        with zipfile.ZipFile(candidate["zipPath"], "r") as zf:
            with zf.open(candidate["entryName"]) as zsrc, open(dest_path, "wb") as out:
                shutil.copyfileobj(zsrc, out)
    else:
        raise ValueError(f"Unsupported CAD candidate kind: {kind}")

    # Optional headless PrepareXrefs pass when requested and available
    if use_prepare_xrefs and app_root and acad_core and os.path.isfile(acad_core):
        prep_script = app_root / "scripts" / "removeXREFPaths.ps1"
        if prep_script.is_file():
            try:
                manifest_dir = Path(tempfile.mkdtemp(prefix="acies-guided-prep-"))
                files_list = manifest_dir / "files.txt"
                files_list.write_text(str(dest_path), encoding="utf-8")
                cmd = [
                    "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", str(prep_script),
                    "-AcadCore", acad_core,
                    "-DisciplineShort", "E",
                    "-FilesListPath", str(files_list),
                    "-StripXrefs", "1",
                    "-SetByLayer", "0",
                    "-Audit", "1",
                    "-Purge", "1",
                ]
                env = dict(os.environ)
                env["ACIES_NONINTERACTIVE"] = "1"
                subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception as exc:
                LOGGER.warning("Optional PrepareXrefs pass skipped for %s: %s", dest_path.name, exc)
            finally:
                shutil.rmtree(manifest_dir, ignore_errors=True)

    return dest_path


def run_sheet_setup(
    project: Dict[str, Any],
    plan: Dict[str, Any],
    settings: Dict[str, Any],
    app_root: Path,
    acad_core: str = "",
    progress_cb: Optional[Callable[[str, int], None]] = None,
) -> Dict[str, Any]:
    """Execute Step 2 end-to-end: copy templates, stage Xrefs & x-TB, run headless SheetSetupWorker."""
    def emit(msg: str, pct: int) -> None:
        if progress_cb:
            try:
                progress_cb(msg, pct)
            except Exception:
                pass

    proj_path = str(plan.get("projectPath") or project.get("path") or "").strip()
    proj_root = Path(proj_path)
    if not proj_root.is_dir():
        return {"status": "error", "message": f"Project directory not found: {proj_path}"}

    elec_dir = proj_root / "Electrical"
    xrefs_dir = proj_root / "Xrefs"
    elec_dir.mkdir(parents=True, exist_ok=True)
    xrefs_dir.mkdir(parents=True, exist_ok=True)

    overwrite = bool(plan.get("overwriteExisting", False))
    emit("Copying electrical CAD template files...", 15)

    copied_files: List[str] = []
    skipped_files: List[str] = []
    for tpl in plan.get("templatesToCopy") or []:
        src = Path(tpl["sourcePath"])
        dst = Path(tpl["targetPath"])
        if not src.is_file():
            continue
        if dst.is_file() and not overwrite:
            skipped_files.append(dst.name)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied_files.append(dst.name)

    # Ensure roof DWG exists if a roof task is planned
    for task in plan.get("sheetTasks") or []:
        dst = Path(task["targetDwg"])
        src = Path(task.get("sourceTemplate") or "")
        if not dst.is_file() and src.is_file():
            shutil.copy2(src, dst)
            copied_files.append(dst.name)

    # Stage x-TB.dwg into Xrefs/
    emit("Staging title block (x-TB.dwg) into Xrefs/...", 30)
    tb_source = plan.get("titleBlockSource") or {}
    tb_candidate = tb_source.get("candidate")
    tb_staged = ""
    if tb_candidate:
        tb_dest = xrefs_dir / "x-TB.dwg"
        if not tb_dest.is_file() or overwrite:
            staged_tb = _stage_cad_candidate_to_xrefs(tb_candidate, xrefs_dir, dest_name="x-TB.dwg")
            tb_staged = str(staged_tb)
        else:
            tb_staged = str(tb_dest)

    # Stage matched architectural Xrefs and run Core Console SheetSetup per sheet
    sheet_tasks = list(plan.get("sheetTasks") or [])
    run_script = app_root / "scripts" / "RunSheetSetup.ps1"
    if not run_script.is_file():
        return {"status": "error", "message": f"Missing AutoCAD runner script: {run_script}"}

    sheet_results: List[Dict[str, Any]] = []
    work_dir = Path(tempfile.mkdtemp(prefix="acies-sheetsetup-run-"))

    try:
        batch_items: List[Dict[str, Any]] = []
        batch_task_meta: List[Tuple[Dict[str, Any], Path]] = []
        for idx, task in enumerate(sheet_tasks):
            target_dwg = Path(task["targetDwg"])
            if not target_dwg.is_file():
                sheet_results.append({
                    "sheetNumber": task.get("sheetNumber"),
                    "targetDwg": str(target_dwg),
                    "success": False,
                    "error": "Target DWG was not copied.",
                })
                continue

            xref_specs: List[Dict[str, Any]] = []
            matched_cad = task.get("matchedCad")
            if matched_cad:
                staged_xref = _stage_cad_candidate_to_xrefs(matched_cad, xrefs_dir)
                rel_xref = f"..\\Xrefs\\{staged_xref.name}"
                xref_specs.append({
                    "path": rel_xref,
                    "blockName": staged_xref.stem,
                    "layer": "X-ARCH",
                    "overlay": True,
                    "insertX": 0.0,
                    "insertY": 0.0,
                })

            req_payload = {
                "targetDwg": str(target_dwg),
                "sheetNumber": task.get("sheetNumber") or "",
                "sheetTitle": task.get("sheetTitle") or "",
                "planTitle": task.get("planTitle") or task.get("sheetTitle") or "",
                "detailNumber": task.get("detailNumber") or "1",
                "projectNumber": str(project.get("id") or ""),
                "projectName": str(project.get("name") or ""),
                "issueDate": datetime.date.today().strftime("%m/%d/%Y"),
                "titleBlockXrefPath": "..\\Xrefs\\x-TB.dwg" if tb_staged else "",
                "titleBarBlock": "Anno-Title-R",
                "xrefLayer": "X-ARCH",
                "viewportLayer": "DEFPOINTS",
                "reserveNotesColumn": True,
                "placeNotesTitleBar": True,
                "defaultSheetWidth": float(plan.get("sheetWidth") or 42.0),
                "defaultSheetHeight": float(plan.get("sheetHeight") or 30.0),
                "xrefs": xref_specs,
            }
            batch_items.append(req_payload)
            batch_task_meta.append((task, target_dwg))

        if batch_items:
            emit(
                f"Configuring {len(batch_items)} sheet(s) in a single AutoCAD Core Console session...",
                45,
            )
            batch_req_file = work_dir / "batch_req.json"
            batch_res_file = work_dir / "batch_res.json"
            batch_req_file.write_text(
                json.dumps({"items": batch_items}, indent=2),
                encoding="utf-8",
            )
            cmd = [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(run_script),
                "-BatchPlanJsonPath", str(batch_req_file),
                "-BatchResultJsonPath", str(batch_res_file),
            ]
            if acad_core:
                cmd += ["-AcadCore", acad_core]

            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=max(180, 45 * len(batch_items)),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

            parsed_batch: List[Dict[str, Any]] = []
            if batch_res_file.is_file():
                try:
                    raw = json.loads(batch_res_file.read_text(encoding="utf-8"))
                    parsed_batch = list(raw.get("results") or [])
                except Exception as exc:
                    parsed_batch = [
                        {"success": False, "error": f"Failed to parse batch result JSON: {exc}"}
                        for _ in batch_task_meta
                    ]
            else:
                err_msg = (proc.stdout + "\n" + proc.stderr).strip()[-600:] or f"Core Console exited with code {proc.returncode}"
                parsed_batch = [{"success": False, "error": err_msg} for _ in batch_task_meta]

            for idx, (task, target_dwg) in enumerate(batch_task_meta):
                parsed = dict(parsed_batch[idx]) if idx < len(parsed_batch) else {
                    "success": False,
                    "error": "No result returned from batch SheetSetup.",
                }
                parsed["sheetNumber"] = parsed.get("sheetNumber") or task.get("sheetNumber")
                parsed["targetDwg"] = str(target_dwg)
                parsed["targetName"] = target_dwg.name
                sheet_results.append(parsed)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    succeeded = [r for r in sheet_results if r.get("success")]
    all_ok = len(sheet_results) > 0 and len(succeeded) == len(sheet_results)

    # Persist state
    saved = load_copilot_state(proj_path)
    completed = list(saved.get("completedSteps") or [])
    if all_ok and "setup" not in completed:
        completed.append("setup")
    saved["completedSteps"] = completed
    if all_ok:
        saved["activeStepId"] = "lighting"
    saved["lastSheetSetup"] = {
        "ranAt": _utc_now_iso(),
        "numberingStyle": plan.get("numberingStyle"),
        "copiedFiles": copied_files,
        "results": sheet_results,
    }
    save_copilot_state(proj_path, saved)

    emit("Sheet setup complete.", 100)
    return {
        "status": "ok" if all_ok else ("partial" if succeeded else "error"),
        "copiedFiles": copied_files,
        "skippedFiles": skipped_files,
        "titleBlockStaged": tb_staged,
        "results": sheet_results,
        "missingCadSheets": plan.get("missingCadSheets") or [],
    }
