"""Select completed projects, prepare current job fields and reconstruct last-resort borders."""
import math
import re
from pathlib import Path

import pymupdf
import project_setup


def project_fields(label, project_id):
    """Split ACIES project folder names conservatively. Never infer an address from a prior job."""
    clean = " ".join(re.sub(r"[\\{}%<>]+", " ", label).split())
    if project_id:
        clean = re.sub(r"^" + re.escape(project_id) + r"(?:\s*[-,]\s*|\s+|$)", "", clean)
    parts = re.split(r"(?:,\s*|\s+-\s+)(?=\d+\s+\S)", clean, maxsplit=1)
    name = parts[0].strip() or project_id
    address, _, city = parts[1].partition(",") if len(parts)>1 else ("", "", "")
    return dict(ProjectLabel=name.upper(), CurrentNumber=project_id, CurrentAddress=address.strip().upper(),
                CurrentCity=city.strip().upper())


def complete_set(path):
    """Require distinct electrical index entries, in sheet order, on every page."""
    try:
        with pymupdf.open(path) as doc:
            if doc.needs_pass or not 2 <= len(doc) <= 100:
                return False
            code = re.compile(r"(?im)^[ \t]*(E-?\d{1,3}(?:[.-]\d{1,3})?[A-Z]?)[ \t]*$")
            index = list(dict.fromkeys(code.findall(doc[0].get_text().upper())))
            if len(index) != len(doc):
                return False
            return all(index[n] in code.findall(doc[n].get_text().upper()) for n in range(1, len(doc)))
    except (RuntimeError, OSError, ValueError, IndexError):
        return False


def _firm(path):
    # The office uses M:\Firm\[Client]\Year and \\server\...\Projects2\Firm\...
    parts = re.split(r"[\\/]+", str(path).lower())[:-1]
    for marker in ("projects2", "m:"):
        if marker in parts:
            tail = parts[parts.index(marker)+1:]
            if tail and not project_setup.YEAR_SEGMENT_RE.match(tail[0]):
                return tail[0]
            return ""
    if not parts or parts[-1] in {"local projects", "projects", "documents", "desktop"}:
        return ""
    return project_setup.architect_key(path)


def previous_borders(root, projects, project_id):
    if not root:
        return
    entries = [p for p in projects or [] if isinstance(p, dict) and p.get("path")]
    local = Path(root).parent.name.lower() == "local projects"
    if local:
        # Local copies lose the architect folder. Recover it only by an unambiguous ID.
        firms = {_firm(p["path"]) for p in entries if project_id and str(p.get("id")) == project_id}
        firms.discard("")
        key = next(iter(firms)) if len(firms) == 1 else ""
    else:
        key = _firm(root)
    if not key:
        return
    # Prefer the same client within the same firm to reduce tenant-logo mismatches.
    current = next((p.get("name") for p in entries if str(p.get("id")) == project_id), "")
    client = project_setup.client_key(current or Path(root).name)
    matches = []
    for project in entries:
        path = str(project.get("path") or "").strip()
        number = str(project.get("id") or "").strip()
        if not number or number == project_id or not path or Path(path) == Path(root):
            continue
        if _firm(path) != key:
            continue
        folder = Path(path)
        if local:
            if not re.fullmatch(r"\d{5,7}(?:\.\d+)?", number):
                continue
            copies = [p for p in Path(root).parent.glob(number+"*")
                      if project_setup.project_id_from(p.name) == number and p.is_dir()]
            if len(copies) != 1:
                continue
            folder = copies[0]
        previous = project_setup.client_key(project.get("name") or folder.name)
        matches.append((bool(client and client == previous), number, folder))
    for _, number, folder in sorted(matches, reverse=True)[:10]:
        border = folder / "Xrefs" / "x-TB.dwg"
        if not border.is_file():
            continue
        pdfs = []
        try:
            for depth in ("*.pdf", "*/*.pdf", "*/*/*.pdf"):
                for pdf in (folder / "PDF").glob(depth):
                    relative = str(pdf.relative_to(folder))
                    if not project_setup.landlord_reference(relative) and not re.search(
                            r"(?i)checkset|archive|draft|progress|prelim", relative):
                        pdfs.append(pdf)
        except OSError:
            continue
        for pdf in sorted(pdfs, reverse=True)[:12]:
            if complete_set(pdf):
                yield number, border
                break


def pdf_lines(path, page_number):
    """Convert vector strokes into inches from the displayed lower-left corner."""
    lines = []
    try:
        with pymupdf.open(path) as doc:
            page = doc[page_number-1]
            matrix = page.rotation_matrix
            height = page.rect.height
            def segment(a, b):
                a, b = pymupdf.Point(a)*matrix, pymupdf.Point(b)*matrix
                if max(abs(a.x-b.x), abs(a.y-b.y)) >= 72:
                    lines.append([a.x/72, (height-a.y)/72, b.x/72, (height-b.y)/72])
            for drawing in page.get_cdrawings():
                for item in drawing["items"]:
                    if item[0] == "l":
                        segment(item[1], item[2])
                    elif item[0] == "re":
                        rect = pymupdf.Rect(item[1])
                        for a, b in ((rect.tl, rect.tr), (rect.tr, rect.br),
                                     (rect.br, rect.bl), (rect.bl, rect.tl)):
                            segment(a, b)
    except (RuntimeError, OSError, ValueError, IndexError):
        return []
    return lines


def closed_sheet_box(lines, sizes):
    """Use a unique four-sided paper outline even if text or loose graphics extend past it."""
    horizontal, vertical = set(), set()
    for x,y,u,v in lines:
        if abs(y-v) < .005 and abs(x-u) >= 33.95:
            horizontal.add((round(min(x,u), 3), round(y, 3), round(max(x,u), 3)))
        elif abs(x-u) < .005 and abs(y-v) >= 21.95:
            vertical.add((round(x, 3), round(min(y,v), 3), round(max(y,v), 3)))
    boxes = set()
    for left, bottom, right in horizontal:
        for width,height in sizes:
            top = round(bottom+height, 3)
            if (abs(right-left-width) < .005 and (left,top,right) in horizontal
                    and (left,bottom,top) in vertical and (right,bottom,top) in vertical):
                boxes.add((left,bottom,right,top))
    if len(boxes) == 1:
        return dict(zip(("MinX","MinY","MaxX","MaxY"), boxes.pop()))
    return None


def pdf_strip_anchors(path, page_number, width, height):
    """Locate sheet number and sheet title anchors from an architect PDF's right-hand title strip."""
    anchors = {}
    if not path or not page_number:
        return anchors
    try:
        with pymupdf.open(path) as doc:
            page = doc[page_number - 1]
            r = page.rect
            pw, ph = r.width / 72.0, r.height / 72.0
            if abs(pw - width) > 0.35 or abs(ph - height) > 0.35:
                return anchors
            rot = page.rotation_matrix
            strip_x0 = max(0.0, r.width - 5.2 * 72.0)
            clip = pymupdf.Rect(strip_x0, 0, r.width, r.height) * page.derotation_matrix
            lines = []
            for b in page.get_text("dict", clip=clip).get("blocks", []):
                for ln in b.get("lines", []):
                    text = "".join(s.get("text", "") for s in ln.get("spans", [])).strip()
                    if not text:
                        continue
                    bbox = pymupdf.Rect(ln["bbox"]) * rot
                    cx = ((bbox.x0 + bbox.x1) / 2.0) / 72.0
                    cy = (r.height - (bbox.y0 + bbox.y1) / 2.0) / 72.0
                    dx, dy = ln.get("dir", (1, 0))
                    # Transform the baseline into displayed paper space, with CAD Y up.
                    x, y = dx*rot.a + dy*rot.c, -(dx*rot.b + dy*rot.d)
                    angle = math.copysign(math.pi/2, y) if abs(y) > .999 else 0.
                    h_in = max(
                        (bbox.width if angle else bbox.height) / 72.0,
                        max((s.get("size", 0) for s in ln.get("spans", [])), default=0) / 72.0,
                    )
                    lines.append((text, cx, cy, h_in, angle, bbox.height / 72.0))
            code_re = re.compile(r"^(?:[A-Z]{1,2}|AD|AI|ID)-?\d{1,4}(?:[.-]\d{1,3})?[A-Z]?$", re.IGNORECASE)
            no_cands = [item for item in lines if code_re.fullmatch(item[0]) and 0.25 <= item[2] <= 6.5 and item[3] >= 0.12]
            if no_cands:
                _, nx, ny, nh, _, _ = max(no_cands, key=lambda item: (item[3], -item[2]))
                anchors["SheetNumberAnchor"] = dict(
                    X=round(nx, 3), Y=round(ny, 3), Height=round(min(0.45, max(0.22, nh * 0.72)), 3)
                )
            title_cands = [
                item for item in lines
                if not code_re.fullmatch(item[0])
                and (0.6 <= item[2] <= 11.5 or (item[4] and item[3] >= .15 and item[5] >= 1.0))
                and len(item[0]) >= 4
                and re.search(
                    r"(?i)\b(PLAN|PLANS|CEILING|ELEVATION|SECTION|DETAIL|SCHEDULE|COVER|GENERAL|SITE|SPEC|POWER|LIGHTING|RCP|FLOOR|DEMOLITION|FINISH)\b",
                    item[0],
                )
                and not re.search(r"(?i)^(SHEET TITLE|DRAWING TITLE|PROJECT|SCALE|DATE|DRAWN|CHECKED|REVISION|ISSUED)", item[0])
            ]
            if title_cands:
                ref_x = anchors["SheetNumberAnchor"]["X"] if "SheetNumberAnchor" in anchors else width - 2.0
                best_t = max(title_cands, key=lambda item: (item[3] >= 0.11, -abs(item[1] - ref_x), item[3]))
                grouped = [item for item in title_cands if item[4] == best_t[4] and abs(item[1] - best_t[1]) < 1.5 and abs(item[2] - best_t[2]) < 0.85]
                tx = sum(g[1] for g in grouped) / len(grouped)
                ty = sum(g[2] for g in grouped) / len(grouped)
                th = max(g[3] for g in grouped)
                anchors["SheetTitleAnchor"] = dict(
                    X=round(tx, 3), Y=round(ty, 3), Height=round(min(0.24, max(0.14, th * 0.72)), 3)
                )
                if best_t[4]:
                    anchors["SheetTitleAnchor"].update(Rotation=best_t[4], BoxWidth=best_t[5])
    except (RuntimeError, OSError, ValueError, IndexError):
        return {}
    return anchors


def frame_spec(lines, width, height, label, historical=False, pdf_anchors=None):
    """Keep long orthogonal edges and full-width strip rules only. Reserve new lettering cells."""
    horizontal, vertical = [], []
    for x, y, u, v in lines:
        if not (-.05 <= min(x,u) <= max(x,u) <= width+.05 and
                -.05 <= min(y,v) <= max(y,v) <= height+.05):
            continue
        if abs(y-v) < .015:
            horizontal.append((y, min(x,u), max(x,u)))
        elif abs(x-u) < .015:
            vertical.append((x, min(y,v), max(y,v)))
    edges = [x for x, a, b in vertical if a < 1.6 and b > height-1.6]
    rows = [y for y, a, b in horizontal if a < 1.6 and b > width-1.6]
    strips = [x for x in edges if width-6 < x < width-2.85]
    if historical and not (strips or (len(edges) >= 2 and len(rows) >= 2)):
        return None

    def inset(values, dim, other=False):
        gaps = [dim-i if other else i for i in values]
        return max((i for i in gaps if .18 <= i <= 1.55), default=.5)

    left, right = inset(edges, width), width-inset(edges, width, True)
    bottom, top = inset(rows, height), height-inset(rows, height, True)
    strip = max((x for x in strips if right-x >= 2.6), default=right-3.25)
    span = right-strip
    result = []
    for x, y, u, v in [(0, 0, width, height), (left, bottom, right, top)]:
        result.extend([[x,y,u,y], [u,y,u,v], [u,v,x,v], [x,v,x,y]])
    result.append([strip,bottom,strip,top])
    rules = [bottom+t for t in (1.1,2,3.8,4.8)]
    if historical:
        for y, a, b in sorted(horizontal):
            if (bottom+5 < y < top-.1 and abs(a-strip)<.35 and abs(b-right)<.35
                    and y-rules[-1] > .12):
                rules.append(y)
    result.extend([strip,y,right,y] for y in rules)
    clean = re.sub(r"[\\{}%<>]+", " ", label)
    clean = " ".join(clean.split())[:min(110, int(span*28))]
    no_anchor = dict(X=strip+span/2, Y=bottom+.55, Height=.30, BoxWidth=span-.2)
    title_anchor = dict(X=strip+span/2, Y=bottom+1.55, Height=.14, BoxWidth=span-.2)
    if pdf_anchors:
        pa_no = pdf_anchors.get("SheetNumberAnchor")
        if pa_no and strip - 0.5 <= pa_no["X"] <= right and bottom <= pa_no["Y"] <= top - 1.0:
            no_anchor = dict(X=max(strip + 0.3, min(right - 0.3, pa_no["X"])), Y=pa_no["Y"],
                             Height=pa_no["Height"], BoxWidth=span - .2)
        pa_ti = pdf_anchors.get("SheetTitleAnchor")
        if pa_ti and strip - 0.5 <= pa_ti["X"] <= right and bottom <= pa_ti["Y"] <= top - 1.0:
            title_anchor = dict(X=max(strip + 0.3, min(right - 0.3, pa_ti["X"])), Y=pa_ti["Y"],
                                Height=pa_ti["Height"], BoxWidth=pa_ti.get("BoxWidth", span - .2),
                                Rotation=pa_ti.get("Rotation", 0.0))
    return dict(TitleblockScale=1, SheetWidth=width, SheetHeight=height, BorderLines=result,
                TitleStripLeftX=strip, BorderSpan=span, ProjectLabel=clean or "PROJECT",
                SheetNumberAnchor=no_anchor,
                SheetTitleAnchor=title_anchor)
