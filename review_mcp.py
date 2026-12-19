"""Short-lived loopback MCP transport for read-only review evidence."""
import base64
from contextlib import contextmanager
import csv
from email import policy as email_policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import secrets
from threading import Lock, Thread
import time

MCP_TOOL_NAMES = (
    "list_files",
    "get_document_index",
    "search_text",
    "read_page",
    "read_region",
)

SUPPORTED_EXTENSIONS = (".pdf", ".docx", ".xlsx", ".csv", ".txt", ".eml")

_SHEET_ID_RE = re.compile(
    r"\b(?:(?:ED|EL|EP|ES|ET|FA|LT|PV|T24|[EMPAFSLCG])[A-Z]?\d{0,3}[-.]\d{1,3}[A-Z]?"
    r"|[EMPAFSLCG]\d{1,3}(?:\.\d{1,2})?[A-Z]?)\b"
)

TOOLS = [
    {
        "name": "list_files",
        "description": "List all selected review files with their 1-based file ID, filename, role/kind, extension, and page/sheet count.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "get_document_index",
        "description": "Get a fast sheet/page index (TOC bookmarks, detected sheet numbers, titles, or Excel sheet names) for a file by 1-based file ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "integer", "minimum": 1},
            },
            "required": ["file"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "search_text",
        "description": "Case-insensitive text search across all pages or worksheets of a file. Returns matching 1-based page numbers, detected sheet IDs, and snippets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "integer", "minimum": 1},
                "query": {"type": "string", "minLength": 1, "maxLength": 200},
                "max_matches": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "required": ["file", "query"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "read_page",
        "description": "Read text from a selected file by 1-based file ID and 1-based page/sheet. Request image=true for a drawing, scan, or visual check (text layer is also included when available).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "integer", "minimum": 1},
                "page": {"type": "integer", "minimum": 1},
                "image": {"type": "boolean"},
                "include_text": {"type": "boolean"},
            },
            "required": ["file", "page"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "read_region",
        "description": "Zoom into a cropped rectangular region of a PDF page using normalized 0.0-1.0 coordinates (x0, y0, x1, y1 from top-left). Returns a high-resolution JPEG crop plus text inside that region—ideal for schedules, catalog tables, keynotes, and titleblocks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "integer", "minimum": 1},
                "page": {"type": "integer", "minimum": 1},
                "x0": {"type": "number", "minimum": 0, "maximum": 1},
                "y0": {"type": "number", "minimum": 0, "maximum": 1},
                "x1": {"type": "number", "minimum": 0, "maximum": 1},
                "y1": {"type": "number", "minimum": 0, "maximum": 1},
                "dpi": {"type": "integer", "minimum": 100, "maximum": 360},
            },
            "required": ["file", "page", "x0", "y0", "x1", "y1"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
]
TOOL = TOOLS[3]


class ReviewAccessTracker(set):
    """Set of (file_index, page) tuples plus auxiliary tool usage telemetry."""

    def __init__(self):
        super().__init__()
        self.indexed_files = set()
        self.searched_files = set()
        self.last_action = ""


def _detect_sheet_id(text: str) -> str:
    if not text:
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # Sheet numbers are typically in the titleblock (near end) or header (first lines).
    candidates = lines[-12:] + lines[:8]
    for line in candidates:
        if len(line) <= 24:
            match = _SHEET_ID_RE.search(line)
            if match:
                token = match.group(0)
                if not re.fullmatch(r"(?:19|20)\d\d", token):
                    return token
    for line in candidates:
        match = _SHEET_ID_RE.search(line)
        if match:
            token = match.group(0)
            if not re.fullmatch(r"(?:19|20)\d\d", token):
                return token
    return ""


def _first_meaningful_line(text: str) -> str:
    for line in text.splitlines():
        cleaned = " ".join(line.split())
        if len(cleaned) >= 4:
            return cleaned[:100]
    return ""


def page_count(path: Path) -> int:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        import pdf_engine
        return pdf_engine.page_count(path)
    if suffix == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            return max(1, len(wb.sheetnames))
        finally:
            wb.close()
    return 1


def _read_eml_text(path: Path) -> str:
    with path.open("rb") as fh:
        msg = BytesParser(policy=email_policy.default).parse(fh)
    headers = []
    for key in ("Subject", "From", "To", "Cc", "Date"):
        value = msg.get(key)
        if value:
            headers.append(f"{key}: {value}")
    body = ""
    plain = msg.get_body(preferencelist=("plain", "html"))
    if plain is not None:
        try:
            body = plain.get_content()
        except Exception:
            body = ""
        if plain.get_content_type() == "text/html" and body:
            body = re.sub(r"<[^>]+>", " ", body)
            body = re.sub(r"\s+", " ", body).strip()
    return ("\n".join(headers) + "\n\n" + body).strip()


def _read_xlsx_sheet(path: Path, page: int, max_rows: int = 350, max_cols: int = 32) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        names = wb.sheetnames
        if not 1 <= page <= len(names):
            raise ValueError("Worksheet out of range.")
        name = names[page - 1]
        ws = wb[name]
        lines = [f"Worksheet {page} of {len(names)}: {name}"]
        row_count = 0
        truncated = False
        for row in ws.iter_rows(values_only=True):
            cells = ["" if v is None else str(v).replace("\n", " ").strip() for v in row[:max_cols]]
            if not any(cells):
                continue
            while cells and not cells[-1]:
                cells.pop()
            lines.append(" | ".join(cells))
            row_count += 1
            if row_count >= max_rows:
                truncated = True
                break
        if truncated:
            lines.append(f"[Truncated after {max_rows} non-empty rows. Use search_text to locate specific rows.]")
        return "\n".join(lines)
    finally:
        wb.close()


def _read_csv_text(path: Path, max_rows: int = 350) -> str:
    lines = []
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        for idx, row in enumerate(reader):
            if idx >= max_rows:
                lines.append(f"[Truncated after {max_rows} rows.]")
                break
            cleaned = [c.replace("\n", " ").strip() for c in row[:32]]
            if any(cleaned):
                lines.append(" | ".join(cleaned))
    return "\n".join(lines)


def _read_docx_full(path: Path) -> str:
    from local_agent_service import _extract_docx_text
    return _extract_docx_text(str(path)) or ""


def get_document_index(path: Path) -> dict:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader
        import pdf_engine
        reader = PdfReader(str(path))
        toc = []
        try:
            def _walk_outline(items, level=1):
                for item in items:
                    if len(toc) >= 80:
                        return
                    if isinstance(item, list):
                        _walk_outline(item, level + 1)
                    else:
                        title = str(getattr(item, "title", "") or "")[:120]
                        try:
                            pno = reader.get_destination_page_number(item) + 1
                        except Exception:
                            pno = 1
                        toc.append({"level": level, "title": title, "page": pno})
            _walk_outline(reader.outline or [])
        except Exception:
            pass
        all_texts = pdf_engine.extract_all_pages_text(path)
        total = len(all_texts)
        pages = []
        max_index_pages = 250
        for idx in range(min(total, max_index_pages)):
            text = all_texts[idx] or ""
            sheet = _detect_sheet_id(text)
            preview = _first_meaningful_line(text)
            pages.append({
                "page": idx + 1,
                "sheet": sheet,
                "preview": preview,
                "scanned": not bool(text.strip()),
            })
        result = {
            "file": path.name,
            "type": "pdf",
            "pageCount": total,
            "toc": toc,
            "pages": pages,
        }
        if total > max_index_pages:
            result["note"] = f"Indexed first {max_index_pages} of {total} pages. Use search_text to search all pages."
        return result
    if suffix == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            sheets = []
            for idx, name in enumerate(wb.sheetnames, 1):
                ws = wb[name]
                header = ""
                for row in ws.iter_rows(max_row=6, values_only=True):
                    vals = [str(v).strip() for v in row[:12] if v is not None and str(v).strip()]
                    if vals:
                        header = " | ".join(vals)[:140]
                        break
                sheets.append({
                    "page": idx,
                    "sheet": name,
                    "rows": ws.max_row or 0,
                    "cols": ws.max_column or 0,
                    "preview": header,
                })
            return {"file": path.name, "type": "xlsx", "pageCount": len(sheets), "pages": sheets}
        finally:
            wb.close()
    if suffix == ".docx":
        text = _read_docx_full(path)
        headings = [line.strip()[:120] for line in text.splitlines() if line.strip()][:25]
        return {"file": path.name, "type": "docx", "pageCount": 1, "headings": headings}
    if suffix == ".eml":
        text = _read_eml_text(path)
        headers = [line for line in text.splitlines()[:8] if line.strip()]
        return {"file": path.name, "type": "eml", "pageCount": 1, "headers": headers}
    text = _read_csv_text(path, max_rows=10) if suffix == ".csv" else path.read_text(encoding="utf-8-sig", errors="replace")[:1500]
    return {"file": path.name, "type": suffix.lstrip("."), "pageCount": 1, "preview": text[:600]}


def search_text(path: Path, query: str, max_matches: int = 25) -> dict:
    needle = (query or "").strip()
    if not needle:
        raise ValueError("Search query is required.")
    max_matches = max(1, min(int(max_matches or 25), 50))
    pattern = re.compile(re.escape(needle), re.I)
    matches = []
    total = 0
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        import pdf_engine
        for idx, text in enumerate(pdf_engine.extract_all_pages_text(path), 1):
            if not text:
                continue
            found = list(pattern.finditer(text))
            if not found:
                continue
            total += len(found)
            sheet = _detect_sheet_id(text)
            for m in found[:3]:
                if len(matches) >= max_matches:
                    break
                start = max(0, m.start() - 80)
                end = min(len(text), m.end() + 120)
                snippet = " ".join(text[start:end].split())
                matches.append({"page": idx, "sheet": sheet, "snippet": snippet})
            if len(matches) >= max_matches:
                break
        return {"file": path.name, "query": needle, "totalMatches": total, "matches": matches}
    if suffix == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            for idx, name in enumerate(wb.sheetnames, 1):
                ws = wb[name]
                for r_idx, row in enumerate(ws.iter_rows(values_only=True), 1):
                    row_str = " | ".join("" if v is None else str(v).strip() for v in row[:32] if v is not None)
                    if row_str and pattern.search(row_str):
                        total += 1
                        if len(matches) < max_matches:
                            matches.append({"page": idx, "sheet": name, "row": r_idx, "snippet": row_str[:220]})
            return {"file": path.name, "query": needle, "totalMatches": total, "matches": matches}
        finally:
            wb.close()
    if suffix == ".docx":
        text = _read_docx_full(path)
    elif suffix == ".eml":
        text = _read_eml_text(path)
    elif suffix == ".csv":
        text = _read_csv_text(path, max_rows=2000)
    else:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    for m in pattern.finditer(text):
        total += 1
        if len(matches) < max_matches:
            start = max(0, m.start() - 80)
            end = min(len(text), m.end() + 120)
            matches.append({"page": 1, "sheet": "", "snippet": " ".join(text[start:end].split())})
    return {"file": path.name, "query": needle, "totalMatches": total, "matches": matches}


def read_page(path, page, image=False, include_text=True):
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".docx":
        if page != 1:
            raise ValueError()
        text = _read_docx_full(path)
    elif suffix == ".xlsx":
        text = _read_xlsx_sheet(path, page)
    elif suffix == ".eml":
        if page != 1:
            raise ValueError()
        text = _read_eml_text(path)
    elif suffix == ".csv":
        if page != 1:
            raise ValueError()
        text = _read_csv_text(path)
    elif suffix == ".txt":
        if page != 1:
            raise ValueError()
        text = path.read_text(encoding="utf-8-sig", errors="replace")[:50000]
    else:
        import pdf_engine
        total = pdf_engine.page_count(path)
        if not 1 <= page <= total:
            raise ValueError()
        text = pdf_engine.extract_page_text(path, page - 1) or ""
        heading = f"Page {page} of {total}"
        if image or not text.strip():
            rw, rh = pdf_engine.get_page_dimensions(path, page - 1)
            max_dim = max(rw, rh) or 1.0
            zoom = 2400 / max_dim
            data = pdf_engine.render_page_jpeg(path, page - 1, scale=zoom, quality=86)
            page_info = heading
            if include_text and text.strip():
                trimmed = text.strip()
                if len(trimmed) > 12000:
                    trimmed = trimmed[:12000] + "\n[Text truncated; use read_region or read_page(image=false) for full text]"
                page_info = heading + "\n" + trimmed
            return {
                "type": "image",
                "mimeType": "image/jpeg",
                "data": base64.b64encode(data).decode(),
                "pageInfo": page_info,
            }
        text = heading + "\n" + text
    return {"type": "text", "text": text or "[No readable text]"}


def read_region(path, page, x0, y0, x1, y1, dpi=220):
    path = Path(path)
    if path.suffix.lower() != ".pdf":
        raise ValueError("read_region is only supported for PDF files.")
    for val in (x0, y0, x1, y1):
        if type(val) not in (int, float) or not 0 <= float(val) <= 1:
            raise ValueError("Region coordinates must be between 0 and 1.")
    x0, y0, x1, y1 = float(x0), float(y0), float(x1), float(y1)
    if x1 <= x0 or y1 <= y0:
        raise ValueError("Invalid region bounds.")
    dpi = max(100, min(int(dpi or 220), 360))
    import pdf_engine
    total = pdf_engine.page_count(path)
    if not 1 <= page <= total:
        raise ValueError("Page out of range.")
    rw, rh = pdf_engine.get_page_dimensions(path, page - 1)
    clip = (x0 * rw, y0 * rh, x1 * rw, y1 * rh)
    zoom = dpi / 72.0
    max_clip_dim = max(clip[2] - clip[0], clip[3] - clip[1]) or 1.0
    if max_clip_dim * zoom > 2400:
        zoom = 2400 / max_clip_dim
    data = pdf_engine.render_page_jpeg(path, page - 1, scale=zoom, clip_box=clip, quality=88)
    region_text = (pdf_engine.extract_page_text(path, page - 1, clip_box=clip) or "").strip()
    heading = f"Page {page} of {total} · Region ({x0:.2f},{y0:.2f})-({x1:.2f},{y1:.2f})"
    if region_text:
        heading += "\n" + region_text[:10000]
    return {
        "type": "image",
        "mimeType": "image/jpeg",
        "data": base64.b64encode(data).decode(),
        "pageInfo": heading,
    }


def _write_progress(progress_target, state):
    if progress_target is None:
        return
    if callable(progress_target):
        try:
            progress_target(state)
        except Exception:
            pass
        return
    try:
        target = Path(progress_target)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf8")
        tmp.replace(target)
    except OSError:
        pass


@contextmanager
def serve(files, receipt=None, progress=None, metadata=None):
    route = "/" + secrets.token_urlsafe(32)
    file_paths = [Path(f) for f in files]
    accessed = ReviewAccessTracker()
    lock = Lock()
    meta_by_index = {}
    if isinstance(metadata, list):
        for idx, item in enumerate(metadata, 1):
            if isinstance(item, dict):
                meta_by_index[idx] = item

    def _file_manifest():
        rows = []
        for idx, path in enumerate(file_paths, 1):
            info = meta_by_index.get(idx, {})
            try:
                pages = int(info["pages"]) if "pages" in info else page_count(path)
            except Exception:
                pages = 1
            rows.append({
                "file": idx,
                "name": path.name,
                "role": info.get("role", "source" if idx == 1 else "reference"),
                "kind": info.get("kind", ""),
                "extension": path.suffix.lower(),
                "pages": pages,
            })
        return rows

    def _record_access(index, page=None, action="", kind="read"):
        with lock:
            if page is not None:
                accessed.add((index, page))
            if kind == "index":
                accessed.indexed_files.add(index)
            elif kind == "search":
                accessed.searched_files.add(index)
            if action:
                accessed.last_action = action
            files_read = sorted({i for i, _ in accessed} | accessed.indexed_files | accessed.searched_files)
            if receipt and any(i == 1 for i, _ in accessed) and len(files_read) == len(file_paths):
                Path(receipt).touch(exist_ok=True)
            _write_progress(progress, {
                "filesRead": files_read,
                "totalFiles": len(file_paths),
                "pagesRead": len(accessed),
                "lastAction": accessed.last_action,
                "updated": time.time(),
            })

    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_error(405)

        def do_POST(self):
            if (self.path != route or self.headers.get("Origin") or
                    self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"):
                return self.send_error(403)
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 65536:
                    raise ValueError()
                req = json.loads(self.rfile.read(size))
                method = req["method"]
                params = req.get("params", {})
                if not isinstance(params, dict):
                    raise ValueError()
            except (ValueError, TypeError, KeyError):
                return self.send_error(400)
            if "id" not in req:
                self.send_response(202)
                self.end_headers()
                return
            reply = {"jsonrpc": "2.0", "id": req["id"]}
            if method == "initialize":
                reply["result"] = dict(
                    protocolVersion="2025-06-18",
                    capabilities={"tools": {}},
                    serverInfo={"name": "acies", "version": "2.0"},
                )
            elif method == "tools/list":
                reply["result"] = {"tools": TOOLS}
            elif method == "ping":
                reply["result"] = {}
            elif method == "tools/call":
                tool_name = params.get("name")
                args = params.get("arguments") or {}
                try:
                    if not isinstance(args, dict):
                        raise ValueError()
                    if tool_name == "list_files":
                        manifest = _file_manifest()
                        _record_access(0, action=f"Listed {len(manifest)} review files", kind="list")
                        reply["result"] = {
                            "content": [{"type": "text", "text": json.dumps(manifest, indent=2)}]
                        }
                    elif tool_name == "get_document_index":
                        index = args["file"]
                        if type(index) is not int or not 1 <= index <= len(file_paths):
                            raise ValueError()
                        path = file_paths[index - 1]
                        idx_data = get_document_index(path)
                        _record_access(index, action=f"Indexed {path.name}", kind="index")
                        reply["result"] = {
                            "content": [{"type": "text", "text": json.dumps(idx_data, indent=2)}]
                        }
                    elif tool_name == "search_text":
                        index = args["file"]
                        query = args["query"]
                        if type(index) is not int or not 1 <= index <= len(file_paths) or not isinstance(query, str):
                            raise ValueError()
                        path = file_paths[index - 1]
                        result = search_text(path, query, args.get("max_matches", 25))
                        _record_access(index, action=f"Searched {path.name} for '{query[:40]}'", kind="search")
                        reply["result"] = {
                            "content": [{"type": "text", "text": json.dumps(result, indent=2)}]
                        }
                    elif tool_name == "read_page":
                        index, page = args["file"], args["page"]
                        if type(index) is not int or type(page) is not int or not 1 <= index <= len(file_paths):
                            raise ValueError()
                        path = file_paths[index - 1]
                        content = read_page(
                            path,
                            page,
                            bool(args.get("image", False)),
                            bool(args.get("include_text", True)),
                        )
                        _record_access(index, page=page, action=f"Reading {path.name} p.{page}", kind="read")
                        heading = content.pop("pageInfo", None)
                        blocks = [{"type": "text", "text": heading}] if heading else []
                        reply["result"] = {"content": [*blocks, content]}
                    elif tool_name == "read_region":
                        index, page = args["file"], args["page"]
                        if type(index) is not int or type(page) is not int or not 1 <= index <= len(file_paths):
                            raise ValueError()
                        path = file_paths[index - 1]
                        content = read_region(
                            path,
                            page,
                            args["x0"],
                            args["y0"],
                            args["x1"],
                            args["y1"],
                            args.get("dpi", 220),
                        )
                        _record_access(index, page=page, action=f"Zooming {path.name} p.{page}", kind="read")
                        heading = content.pop("pageInfo", None)
                        blocks = [{"type": "text", "text": heading}] if heading else []
                        reply["result"] = {"content": [*blocks, content]}
                    else:
                        reply["error"] = {"code": -32601, "message": "Unknown tool"}
                except Exception:
                    reply["result"] = {
                        "isError": True,
                        "content": [{"type": "text", "text": "Cannot read the selected file or page."}],
                    }
            else:
                reply["error"] = {"code": -32601, "message": "Method not found"}
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = True
        server.timeout = 10
        worker = Thread(target=server.serve_forever, args=(.1,), daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{route}", accessed
        finally:
            server.shutdown()
            worker.join()
