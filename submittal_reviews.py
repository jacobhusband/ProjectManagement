"""Local handoff to the ACIES PDF Editor. Review state is separate from tasks.json."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid

import rfi_reviews
import review_context
import review_mcp

SUBMITTAL_PRESETS = {
    "": "",
    "general": "",
    "lighting_fixtures": (
        "ACIES Lighting Fixtures Submittal Focus: Verify every luminaire type tag, full catalog/ordering string, "
        "voltage, wattage, delivered lumens, CCT, CRI, distribution/optics, mounting/trim kit, dimming driver "
        "(0-10V/DALI), damp/wet/IC rating, emergency battery pack or UL 924 inverter compatibility, and Title 24 / "
        "Title 20 / CEC / UL listings against the lighting schedule and plans. Flag missing selections or unhighlighted "
        "ordering tables clearly."
    ),
    "lighting_controls": (
        "ACIES Lighting Controls Submittal Focus: Verify control intent and sequence of operations, room controllers, "
        "dimmers/wall stations, occupancy/vacancy sensor coverage and technology, daylight harvesting/photocells, "
        "timeclock/panel interfaces, UL 924 ELCU / emergency lighting control bypass devices, low-voltage wiring "
        "topology, and Title 24 mandatory controls & acceptance test compliance against plans and control schedules."
    ),
    "gear_distribution": (
        "ACIES Switchgear & Distribution Submittal Focus: Verify voltage/phase/wire, bus ampacity & material (Cu/Al), "
        "SCCR/AIC short-circuit rating, main breaker/main lugs, feeder & branch breaker frame/trip sizes, trip unit "
        "functions (LSIG/GFPE), NEMA enclosure type, seismic & UL listings, physical dimensions/NEC 110.26 clearances, "
        "and transformer kVA/impedance/temperature rise against the single-line diagram and panel schedules."
    ),
    "tesla": (
        "ACIES Tesla Electrical Submittal Focus: Verify against Tesla National / AWC / Siemens / Acuity nLight / "
        "Lutron Vive standards, prototype drawings, equipment schedules, EV/Supercharger coordination, and strict "
        "catalog string and option compliance. Distinguish prototype guidance from project-specific sheets."
    ),
}


def editor_path():
    override = os.environ.get("ACIES_PDF_EDITOR")
    if override:
        path = Path(override)
        if path.is_file():
            return path
        raise FileNotFoundError("Build ACIES PDF Editor in Release mode or set ACIES_PDF_EDITOR to its executable.")

    bundled_candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled_candidates.append(Path(meipass) / "AciesPdfEditor" / "AciesPdfEditor.App.exe")
    if getattr(sys, "frozen", False):
        bundled_candidates.append(Path(sys.executable).resolve().parent / "_internal" / "AciesPdfEditor" / "AciesPdfEditor.App.exe")
    bundled_candidates.append(Path(__file__).resolve().parent / "AciesPdfEditor" / "AciesPdfEditor.App.exe")

    roots = [Path(__file__).resolve().parent.parent, Path.home() / "Documents" / "ACIES development"]
    dev_candidates = [
        root / "AciesPDFEditor" / "src" / "AciesPdfEditor.App" / "bin" / "Release"
        / "net8.0-windows10.0.19041.0" / "AciesPdfEditor.App.exe" for root in roots
    ]
    for path in [*bundled_candidates, *dev_candidates]:
        if path.is_file():
            return path
    raise FileNotFoundError("Build ACIES PDF Editor in Release mode or set ACIES_PDF_EDITOR to its executable.")


def launch(command, job, files=None, folder=None):
    exe = editor_path()
    if files is None:
        return subprocess.Popen([str(exe), command, job], cwd=exe.parent)
    # Keep the random endpoint out of persisted requests. Its lifetime follows
    # this editor process, independently of history polling or dialog closure.
    from contextlib import ExitStack
    metadata = None
    if folder is not None:
        req_file = Path(folder) / "request.json"
        if req_file.is_file():
            try:
                req = json.loads(req_file.read_text(encoding="utf8"))
                refs = req.get("References") or []
                metadata = [{"role": "source", "kind": req.get("ReviewType", "Submittal")}] + [
                    {"role": "reference", "kind": r.get("kind", "")} for r in refs
                ]
            except (OSError, ValueError):
                metadata = None
    progress_file = Path(folder) / "progress.json" if folder is not None else None
    with ExitStack() as stack:
        endpoint, _ = stack.enter_context(
            review_mcp.serve(files, Path(folder) / "references-read", progress=progress_file, metadata=metadata)
        )
        proc = subprocess.Popen([str(exe), command, job], cwd=exe.parent,
                                env=dict(os.environ, ACIES_REVIEW_MCP=endpoint))
        lifetime = stack.pop_all()

    def monitor():
        with lifetime:
            try:
                proc.wait(timeout=4200)
            except subprocess.TimeoutExpired:
                pass

    threading.Thread(target=monitor, daemon=True).start()
    return proc


def review_sources(pdf, review_type, selection):
    path = Path(pdf)
    if review_type == "RFI":
        return rfi_reviews.confirmed_files(path, selection)
    if review_type != "Submittal" or path.suffix.lower() != ".pdf" or not path.is_absolute() or not path.is_file():
        raise ValueError("Choose an accessible review PDF.")
    return [path]


def checked_references(items, sources):
    if not isinstance(items, list):
        raise ValueError("Review the reference list first.")
    rows = []
    seen = {p.resolve() for p in sources}
    allowed_kinds = {k for k, _ in review_context.RULES} | {"Manual", "Other"}
    for item in items:
        path = Path(item["path"])
        if (not path.is_absolute() or path.suffix.lower() not in review_mcp.SUPPORTED_EXTENSIONS
                or not path.is_file() or not path.stat().st_size or path.is_symlink()):
            raise ValueError(f"Remove or replace the unavailable reference {path.name}.")
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        kind = item.get("kind", "Manual")
        if kind not in allowed_kinds:
            raise ValueError("Unknown reference type.")
        rows.append(dict(kind=kind, path=str(path)))
    return rows


class ReviewQueue:
    def __init__(self, root=None):
        self.root = root or Path(os.getenv("APPDATA", Path.home())) / "AciesPdfEditor" / "project-reviews"
        self.lock = threading.Lock()
        self.workers = {}

    def _read(self, folder):
        request = json.loads((folder / "request.json").read_text(encoding="utf8"))
        job = folder.name
        result = folder / "result.json"
        interrupted = folder / "interrupted"
        progress_file = folder / "progress.json"
        progress = None
        if progress_file.is_file():
            try:
                progress = json.loads(progress_file.read_text(encoding="utf8"))
            except (OSError, ValueError):
                progress = None
        if job in self.workers and self.workers[job].poll() is not None:
            self.workers.pop(job)
            if not result.exists():
                interrupted.touch()
        if result.exists():
            state = json.loads(result.read_text(encoding="utf-8-sig"))
            self.workers.pop(job, None)
        elif interrupted.exists() or time.time() - request["started"] > 4500:
            state = dict(status="failed", message="Review interrupted. Check the PDF Editor build and retry.")
        else:
            state = dict(status="running")
        return dict(
            state,
            id=job,
            project=request["Project"],
            deliverable=request["deliverable"],
            selectionMessage=request.get("SelectionMessage", ""),
            reviewType=request.get("ReviewType", "Submittal"),
            pdf=request["Pdf"],
            agent=request["Agent"],
            started=request["started"],
            focus=request.get("UserFocus", request.get("Focus", "")),
            preset=request.get("Preset", ""),
            references=request.get("References", []),
            progress=progress,
        )

    def _list(self):
        rows = []
        for path in self.root.glob("*/request.json"):
            if re.fullmatch("[a-f0-9]{32}", path.parent.name):
                try:
                    rows.append(self._read(path.parent))
                except (OSError, ValueError, KeyError, TypeError):
                    continue
        return sorted(rows, key=lambda row: row["started"], reverse=True)

    def list(self):
        with self.lock:
            return self._list()

    def start(self, project, deliverable, pdf, root, focus, agent, review_type="Submittal", selection=None,
              key="", url="", approved=None, preset="", discipline="Electrical"):
        if review_type not in ("Submittal", "RFI"):
            raise ValueError("Unknown review type.")
        if not project or not deliverable or agent not in ("codex", "claude", "antigravity"):
            raise ValueError("Select a deliverable and AI provider.")
        sources = review_sources(pdf, review_type, selection)
        path = sources[0]
        if approved is not None:
            rows = checked_references(approved, sources)
            references = dict(files=rows, message=f"{len(rows)} selected references · MCP")
        else:
            references = review_context.select(root, review_type, focus, sources, key, url, discipline=discipline)
            references["files"] = checked_references(references["files"], sources)
            references["message"] += " · MCP"
        user_focus = focus or ""
        preset_key = preset if preset in SUBMITTAL_PRESETS else ""
        effective_focus = user_focus
        if review_type == "Submittal" and SUBMITTAL_PRESETS.get(preset_key):
            effective_focus = (effective_focus + "\n" + SUBMITTAL_PRESETS[preset_key]).strip()
        with self.lock:
            if any(row["status"] == "running" and row["project"] == project and
                   row["deliverable"] == deliverable for row in self._list()):
                raise ValueError("This deliverable already has a review running.")
            job = uuid.uuid4().hex
            folder = self.root / job
            folder.mkdir(parents=True)
            if review_type == "RFI":
                path, context = rfi_reviews.make_packet(sources, folder)
                effective_focus += context
            request = dict(
                Project=project,
                deliverable=deliverable,
                Pdf=str(path),
                Root=root,
                References=references["files"],
                SelectionMessage=references["message"],
                ReviewType=review_type,
                Focus=effective_focus,
                UserFocus=user_focus,
                Preset=preset_key,
                Agent=agent,
                started=time.time(),
                modified=path.stat().st_mtime_ns,
            )
            if review_type == "RFI":
                request["RfiSources"] = list(map(str, sources))
            request["ReviewedSelection"] = True
            (folder / "request.json").write_text(json.dumps(request), encoding="utf8")
            try:
                files = [path, *(Path(r["path"]) for r in references["files"])]
                self.workers[job] = launch("--pm-review", job, files, folder)
            except OSError as exc:
                (folder / "result.json").write_text(json.dumps(dict(status="failed", message=str(exc))), encoding="utf8")
                raise
            return self._read(folder)

    def cancel(self, job):
        if not re.fullmatch("[a-f0-9]{32}", str(job or "")):
            raise ValueError("Invalid review ID.")
        folder = self.root / job
        with self.lock:
            proc = self.workers.pop(job, None)
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            result_file = folder / "result.json"
            if not result_file.exists():
                tmp = folder / "result.tmp"
                tmp.write_text(json.dumps(dict(status="cancelled", message="Review cancelled by user.")), encoding="utf8")
                tmp.replace(result_file)
            return self._read(folder)

    def open(self, job):
        if not re.fullmatch("[a-f0-9]{32}", job):
            raise ValueError("Invalid review ID.")
        folder = self.root / job
        with self.lock:
            row = self._read(folder)
        if row["status"] != "ready":
            raise ValueError("Review is not ready.")
        request = json.loads((folder / "request.json").read_text(encoding="utf8"))
        if Path(row["pdf"]).stat().st_mtime_ns != request["modified"]:
            raise ValueError("The PDF changed since this review. Request a new review before applying markups.")
        launch("--pm-open", job)
