"""
ACIES Project Management — Local AI Agent Service (Claude Code, Codex CLI, Antigravity CLI)

Ported from AciesPDFEditor's LocalAgentService and adapted for ACIES Project Management
so engineers can chat with Claude Code, OpenAI Codex CLI, or Google Antigravity CLI
with rich, live context of all their projects, deliverables, due dates, notes,
timesheets, and optionally the focused project's folder on disk.

Pure Python standard library so importing this module keeps app startup fast.
"""

from __future__ import annotations

import base64
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

AGENT_CLAUDE = "claude"
AGENT_CODEX = "codex"
CODEX_MODEL = "gpt-6.3-astra"
AGENT_ANTIGRAVITY = "antigravity"
SUPPORTED_AGENTS = (AGENT_CLAUDE, AGENT_CODEX, AGENT_ANTIGRAVITY)

AGENT_DISPLAY_NAMES = {
    AGENT_CLAUDE: "Claude Code",
    AGENT_CODEX: "Codex CLI",
    AGENT_ANTIGRAVITY: "Antigravity CLI",
}

AGENT_LOGIN_HINTS = {
    AGENT_CLAUDE: "claude auth login",
    AGENT_CODEX: "codex login",
    AGENT_ANTIGRAVITY: "agy login",
}

AUTH_FAILURE_PATTERNS = (
    "failed to authenticate",
    "oauth session expired",
    "session expired and could not be refreshed",
    "invalid api key",
    "please run /login",
    "claude auth login",
    "codex login",
    "not logged in",
    "authentication required",
    "login required",
)

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}
HTML_TAG_RE = re.compile(r"<[^>]+>")
DATA_URL_RE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]+")
CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
WHITESPACE_COLLAPSE_RE = re.compile(r"[ \t]+")
BLANK_LINES_RE = re.compile(r"\n{3,}")
US_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})$")
ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})")

COMPLETED_STATUSES = {"complete", "completed", "completed (by others)", "delivered", "done"}

MAX_HISTORY_SESSIONS = 120
MAX_CHAT_HISTORY_PROMPT_CHARS = 24000
MAX_CHAT_HISTORY_MESSAGE_CHARS = 6000
MAX_OVERVIEW_PROJECTS = 300
MAX_FOLDER_ENTRIES = 60

# File attachments: agents read these from the workspace. Binary formats get a
# plain-text companion so every agent (and its read-only sandbox) can read them.
MAX_FILE_ATTACHMENTS = 10
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
MAX_ATTACHMENT_TEXT_CHARS = 60000
# What a chat can attach as context. The engineer picks any combination in the UI.
CONTEXT_SOURCE_DELIVERABLES = "deliverables"  # project data: deliverables, notes, tasks, pages
CONTEXT_SOURCE_EMAILS = "emails"  # recent Outlook emails, collected by the app
CONTEXT_SOURCE_FOLDER = "folder"  # read access to the focused project's folder
CONTEXT_SOURCE_TIMESHEETS = "timesheets"
CONTEXT_SOURCE_NOTES = "notes"  # global pages and scratchpad
CONTEXT_SOURCES = (
    CONTEXT_SOURCE_DELIVERABLES,
    CONTEXT_SOURCE_EMAILS,
    CONTEXT_SOURCE_FOLDER,
    CONTEXT_SOURCE_TIMESHEETS,
    CONTEXT_SOURCE_NOTES,
)
# Kept between runs; every other top-level workspace file is rewritten each run.
_PERSISTENT_WORKSPACE_FILES = frozenset({".agy_headless_settings.json"})

PLAIN_TEXT_ATTACHMENT_EXTS = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".log", ".xml", ".html", ".htm", ".ini", ".yaml", ".yml",
}


def normalize_context_sources(sources: Optional[Sequence[str]]) -> frozenset:
    """Keeps only known context source names (case-insensitive)."""
    if not sources:
        return frozenset()
    if isinstance(sources, str):
        sources = [sources]
    wanted = {str(s or "").strip().lower() for s in sources}
    return frozenset(s for s in CONTEXT_SOURCES if s in wanted)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _first_non_empty_line(text: str, max_len: int = 240) -> str:
    if not text:
        return ""
    for line in str(text).splitlines():
        trimmed = line.strip()
        if trimmed:
            return (trimmed[:max_len] + "...") if len(trimmed) > max_len else trimmed
    return ""


# =============================================================================
#  File Attachment Text Extraction (.msg / .eml / .pdf / .docx / .xlsx)
# =============================================================================

def _filetime_to_iso(raw: bytes) -> str:
    try:
        ticks = int.from_bytes(raw[:8], "little")
        if ticks <= 0:
            return ""
        secs = ticks / 10_000_000 - 11644473600
        return datetime.fromtimestamp(secs, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def _extract_msg_text(path: str) -> str:
    """Reads an Outlook .msg (OLE compound file) without Outlook, via pywin32."""
    import pythoncom  # pywin32; only on Windows

    STGM_SHARE_DENY_WRITE = 0x20
    stg = pythoncom.StgOpenStorage(path, None, STGM_SHARE_DENY_WRITE)

    def _read_stream(storage: Any, name: str) -> Optional[bytes]:
        try:
            stream = storage.OpenStream(name, None, 0x10)
        except Exception:
            return None
        chunks: List[bytes] = []
        while True:
            chunk = stream.Read(65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)

    def _prop_text(storage: Any, tag: str) -> str:
        data = _read_stream(storage, f"__substg1.0_{tag}001F")
        if data is not None:
            return data.decode("utf-16-le", errors="replace").rstrip("\x00").strip()
        data = _read_stream(storage, f"__substg1.0_{tag}001E")
        if data is not None:
            return data.decode("cp1252", errors="replace").rstrip("\x00").strip()
        return ""

    sent = ""
    props = _read_stream(stg, "__properties_version1.0") or b""
    for offset in range(32, len(props) - 15, 16):
        tag = int.from_bytes(props[offset:offset + 4], "little")
        if tag in (0x00390040, 0x0E060040):  # client submit time, delivery time
            sent = _filetime_to_iso(props[offset + 8:offset + 16])
            if sent:
                break

    sender_name = _prop_text(stg, "0C1A")
    sender_email = _prop_text(stg, "0C1F") or _prop_text(stg, "5D01")
    body = _prop_text(stg, "1000")
    if not body:
        html_raw = _read_stream(stg, "__substg1.0_10130102")
        if html_raw:
            body = _strip_html_to_text(html_raw.decode("utf-8", errors="replace"), max_len=MAX_ATTACHMENT_TEXT_CHARS)

    attachment_names: List[str] = []
    for entry in stg.EnumElements():
        name = entry[0]
        if not name.startswith("__attach_version1.0_"):
            continue
        try:
            sub = stg.OpenStorage(name, None, 0x10, None, 0)
        except Exception:
            continue
        label = _prop_text(sub, "3707") or _prop_text(sub, "3704")
        if label:
            attachment_names.append(label)

    sender = f"{sender_name} <{sender_email}>" if sender_name and sender_email else (sender_name or sender_email)
    lines = [
        f"Subject: {_prop_text(stg, '0037')}",
        f"From: {sender}",
        f"To: {_prop_text(stg, '0E04')}",
    ]
    cc = _prop_text(stg, "0E03")
    if cc:
        lines.append(f"Cc: {cc}")
    if sent:
        lines.append(f"Date: {sent}")
    if attachment_names:
        lines.append(f"Attachments: {', '.join(attachment_names)}")
    lines.extend(["", body])
    return "\n".join(lines)


def _extract_eml_text(path: str) -> str:
    from email import policy
    from email.parser import BytesParser

    with open(path, "rb") as fh:
        msg = BytesParser(policy=policy.default).parse(fh)
    body_part = msg.get_body(preferencelist=("plain", "html"))
    body = ""
    if body_part is not None:
        body = body_part.get_content()
        if body_part.get_content_type() == "text/html":
            body = _strip_html_to_text(body, max_len=MAX_ATTACHMENT_TEXT_CHARS)
    attachment_names = [part.get_filename() for part in msg.iter_attachments() if part.get_filename()]
    lines = [
        f"Subject: {msg.get('Subject', '')}",
        f"From: {msg.get('From', '')}",
        f"To: {msg.get('To', '')}",
    ]
    if msg.get("Cc"):
        lines.append(f"Cc: {msg.get('Cc')}")
    if msg.get("Date"):
        lines.append(f"Date: {msg.get('Date')}")
    if attachment_names:
        lines.append(f"Attachments: {', '.join(attachment_names)}")
    lines.extend(["", body])
    return "\n".join(lines)


def _extract_pdf_text(path: str) -> str:
    import pdf_engine

    parts: List[str] = []
    total = 0
    for page_no, raw_text in enumerate(pdf_engine.extract_all_pages_text(path), 1):
        text = raw_text.strip()
        if text:
            parts.append(f"--- Page {page_no} ---\n{text}")
            total += len(text)
        if total > MAX_ATTACHMENT_TEXT_CHARS:
            break
    return "\n\n".join(parts)


def _extract_docx_text(path: str) -> str:
    import docx  # python-docx

    document = docx.Document(path)
    lines = [p.text for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            lines.append(" | ".join(cell.text.strip() for cell in row.cells))
    return "\n".join(lines)


def _extract_xlsx_text(path: str) -> str:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    lines: List[str] = []
    total = 0
    try:
        for ws in wb.worksheets:
            lines.append(f"--- Sheet: {ws.title} ---")
            for row in ws.iter_rows(values_only=True):
                if not any(v is not None and str(v).strip() for v in row):
                    continue
                line = " | ".join("" if v is None else str(v) for v in row)
                lines.append(line)
                total += len(line)
                if total > MAX_ATTACHMENT_TEXT_CHARS:
                    return "\n".join(lines)
    finally:
        wb.close()
    return "\n".join(lines)


ATTACHMENT_TEXT_EXTRACTORS: Dict[str, Callable[[str], str]] = {
    ".msg": _extract_msg_text,
    ".eml": _extract_eml_text,
    ".pdf": _extract_pdf_text,
    ".docx": _extract_docx_text,
    ".xlsx": _extract_xlsx_text,
    ".xlsm": _extract_xlsx_text,
}


def extract_attachment_text(path: str) -> Optional[str]:
    """Returns readable text for a binary attachment, or None when not applicable/failed."""
    ext = os.path.splitext(path)[1].lower()
    extractor = ATTACHMENT_TEXT_EXTRACTORS.get(ext)
    if extractor is None:
        return None
    try:
        text = extractor(path)
    except Exception:
        return None
    text = BLANK_LINES_RE.sub("\n\n", str(text or "")).strip()
    if not text:
        return None
    if len(text) > MAX_ATTACHMENT_TEXT_CHARS:
        text = text[:MAX_ATTACHMENT_TEXT_CHARS] + "\n\n[... truncated ...]"
    return text


def _strip_html_to_text(value: Any, max_len: int = 4000) -> str:
    """Converts HTML/rich-text/block content into clean plain text without base64 blobs."""
    if value is None:
        return ""
    if isinstance(value, dict):
        # ProjectManagement Notion-style page object: { html, markdown, text, blocks, ... }
        parts: List[str] = []
        for key in ("markdown", "text", "plainText", "content", "html", "body"):
            raw = value.get(key)
            if isinstance(raw, str) and raw.strip():
                cleaned = _strip_html_to_text(raw, max_len=max_len)
                if cleaned:
                    parts.append(cleaned)
                    break
        if not parts and isinstance(value.get("blocks"), list):
            block_texts = []
            for blk in value["blocks"][:120]:
                if isinstance(blk, dict):
                    txt = _strip_html_to_text(
                        blk.get("text") or blk.get("content") or blk.get("html") or "",
                        max_len=600,
                    )
                    if txt:
                        block_texts.append(txt)
            if block_texts:
                parts.append("\n".join(block_texts))
        joined = "\n".join(parts).strip()
        return joined[:max_len] + ("…" if len(joined) > max_len else "")
    if isinstance(value, list):
        items = [_strip_html_to_text(item, max_len=500) for item in value[:80]]
        joined = "\n".join(x for x in items if x)
        return joined[:max_len] + ("…" if len(joined) > max_len else "")

    raw_str = str(value)
    if not raw_str.strip():
        return ""
    cleaned = DATA_URL_RE.sub("[embedded-image]", raw_str)
    # Preserve line breaks for block tags before stripping HTML
    cleaned = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6])>", "\n", cleaned)
    cleaned = HTML_TAG_RE.sub("", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = WHITESPACE_COLLAPSE_RE.sub(" ", cleaned)
    cleaned = "\n".join(line.strip() for line in cleaned.splitlines())
    cleaned = BLANK_LINES_RE.sub("\n\n", cleaned).strip()
    if len(cleaned) > max_len:
        return cleaned[:max_len] + "…"
    return cleaned


def _parse_due_date(value: Any) -> Optional[date]:
    raw = str(value or "").strip()
    if not raw:
        return None
    m_us = US_DATE_RE.match(raw)
    if m_us:
        m, d, y = int(m_us.group(1)), int(m_us.group(2)), int(m_us.group(3))
        if y < 100:
            y += 2000
        try:
            return date(y, m, d)
        except ValueError:
            return None
    m_iso = ISO_DATE_RE.match(raw)
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            return None
    return None


def _deliverable_status(dlv: Dict[str, Any]) -> str:
    status = str(dlv.get("status") or "").strip()
    if status:
        return status
    statuses = dlv.get("statuses")
    if isinstance(statuses, list) and statuses:
        return str(statuses[0] or "").strip()
    return "In progress"


def _deliverable_due(dlv: Dict[str, Any]) -> str:
    due = str(dlv.get("due") or "").strip()
    if due:
        return due
    legacy = dlv.get("legacyDueDates")
    if isinstance(legacy, dict):
        return str(legacy.get("hard") or legacy.get("soft") or "").strip()
    return ""


def _is_completed_status(status: str) -> bool:
    return status.strip().lower() in COMPLETED_STATUSES


# These flags keep each CLI from loading
# computer use, browser control, or other MCP servers from the user's global
# config for runs the app starts; the user's own CLI setup is left unchanged.
CLAUDE_LOCKDOWN_ARGS: Tuple[str, ...] = (
    "--strict-mcp-config",  # no MCP servers (computer use, browsers, etc.)
    "--no-chrome",
)
CODEX_LOCKDOWN_ARGS: Tuple[str, ...] = (
    "--disable",
    "computer_use",
    "--disable",
    "plugins",  # bundled computer-use / browser / app-tools plugins and their MCP servers
    "-c",
    "mcp_servers.node_repl.enabled=false",  # computer-use and browser executor
    "-c",
    "notify=[]",  # the computer-use turn-ended hook
    "-c",
    # Runs are headless, so nobody can answer an escalation request: it would
    # only fail with "approval request failed" after the model waits on it.
    "approval_policy=never",
)


def _quote_cmd_arg(arg: str) -> str:
    """Quotes an argument safely for Windows cmd.exe /c command lines."""
    s = str(arg)
    if not s:
        return '""'
    if any(ch in s for ch in (' ', '\t', '"', '&', '|', '<', '>', '^', '(', ')')):
        return '"' + s.replace('"', '\\"') + '"'
    return s


# =============================================================================
#  Agent Detection
# =============================================================================


@dataclass(frozen=True)
class DetectedLocalAgent:
    kind: str
    display_name: str
    executable_path: Optional[str]
    is_cli_headless: bool

    @property
    def is_installed(self) -> bool:
        return bool(self.executable_path) and os.path.isfile(self.executable_path)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "displayName": self.display_name,
            "executablePath": self.executable_path or "",
            "isInstalled": self.is_installed,
            "isCliHeadless": self.is_cli_headless,
            "loginHint": get_cli_login_hint(self.kind),
        }


def find_on_path(candidate_names: Sequence[str], path_env: Optional[str] = None) -> Optional[str]:
    env_path = os.environ.get("PATH", "") if path_env is None else path_env
    if not env_path:
        return None
    for directory in env_path.split(os.pathsep):
        trimmed = directory.strip().strip('"')
        if not trimmed or not os.path.isdir(trimmed):
            continue
        for name in candidate_names:
            try:
                candidate = os.path.join(trimmed, name)
                if os.path.isfile(candidate):
                    return candidate
            except OSError:
                continue
    return None


def find_claude_executable(
    path_env: Optional[str] = None,
    local_app_data: Optional[str] = None,
    user_profile: Optional[str] = None,
) -> Optional[str]:
    names = ("claude.exe", "claude.cmd", "claude.bat") if os.name == "nt" else ("claude",)
    on_path = find_on_path(names, path_env=path_env)
    if on_path:
        return on_path

    lad = local_app_data if local_app_data is not None else os.environ.get("LOCALAPPDATA", "")
    if lad:
        winget_dir = os.path.join(lad, "Microsoft", "WinGet", "Packages")
        if os.path.isdir(winget_dir):
            try:
                for root, _dirs, files in os.walk(winget_dir):
                    for fname in files:
                        if fname.lower() == "claude.exe":
                            return os.path.join(root, fname)
            except OSError:
                pass

    home = user_profile if user_profile is not None else os.path.expanduser("~")
    if home:
        for rel in ((".local", "bin", "claude.exe"), (".local", "bin", "claude")):
            candidate = os.path.join(home, *rel)
            if os.path.isfile(candidate):
                return candidate
    return None


def find_codex_executable(
    path_env: Optional[str] = None,
    local_app_data: Optional[str] = None,
    app_data: Optional[str] = None,
) -> Optional[str]:
    names = ("codex.exe", "codex.cmd", "codex.bat") if os.name == "nt" else ("codex",)
    on_path = find_on_path(names, path_env=path_env)
    if on_path:
        return on_path

    lad = local_app_data if local_app_data is not None else os.environ.get("LOCALAPPDATA", "")
    if lad:
        desktop_codex = os.path.join(lad, "OpenAI", "Codex", "bin", "codex.exe")
        if os.path.isfile(desktop_codex):
            return desktop_codex

    ad = app_data if app_data is not None else os.environ.get("APPDATA", "")
    if ad:
        npm_codex = os.path.join(ad, "npm", "codex.cmd")
        if os.path.isfile(npm_codex):
            return npm_codex
    return None


def detect_antigravity(
    path_env: Optional[str] = None,
    local_app_data: Optional[str] = None,
) -> DetectedLocalAgent:
    lad = local_app_data if local_app_data is not None else os.environ.get("LOCALAPPDATA", "")
    if lad:
        default_agy = os.path.join(lad, "agy", "bin", "agy.exe")
        if os.path.isfile(default_agy):
            return DetectedLocalAgent(AGENT_ANTIGRAVITY, "Antigravity CLI", default_agy, True)

    names = ("agy.exe", "agy.cmd", "agy.bat") if os.name == "nt" else ("agy",)
    agy_cli = find_on_path(names, path_env=path_env)
    if agy_cli:
        return DetectedLocalAgent(AGENT_ANTIGRAVITY, "Antigravity CLI", agy_cli, True)

    if lad:
        desktop_exe = os.path.join(lad, "Programs", "Antigravity", "Antigravity.exe")
        if os.path.isfile(desktop_exe):
            return DetectedLocalAgent(AGENT_ANTIGRAVITY, "Antigravity", desktop_exe, False)

    return DetectedLocalAgent(AGENT_ANTIGRAVITY, "Antigravity", None, False)


def detect_installed_agents() -> List[DetectedLocalAgent]:
    return [
        DetectedLocalAgent(AGENT_CODEX, "Codex CLI", find_codex_executable(), True),
        DetectedLocalAgent(AGENT_CLAUDE, "Claude Code", find_claude_executable(), True),
        detect_antigravity(),
    ]


def get_cli_login_hint(kind: str) -> str:
    return AGENT_LOGIN_HINTS.get(kind, "login")


def is_authentication_failure_text(text: str, exit_code: int = 1) -> bool:
    if not text or not text.strip():
        return False
    lower = text.lower()
    for pattern in AUTH_FAILURE_PATTERNS:
        if pattern in lower:
            return True
    return exit_code != 0 and ("401 unauthorized" in lower or "invalid_grant" in lower)


# =============================================================================
#  Antigravity NDJSON Stream Parser (ported from LocalAgentService.cs)
# =============================================================================


class AntigravityStreamParser:
    """Incrementally parses NDJSON events emitted by `agy --output-format stream-json`."""

    def __init__(self) -> None:
        self._streamed_chunks: List[str] = []
        self._pending_line: str = ""
        self._unparsed_lines: List[str] = []
        self.conversation_id: Optional[str] = None
        self.result_status: str = ""
        self.result_response: str = ""
        self.result_error: str = ""
        self.has_denied_actions: bool = False

    @property
    def has_error_status(self) -> bool:
        if self.result_status and self.result_status.upper() != "SUCCESS":
            return True
        if self.has_denied_actions and not self.result_response.strip() and not self._streamed_chunks:
            return True
        return False

    def process_line(
        self,
        line: str,
        on_text_line: Callable[[str], None],
        on_activity_line: Callable[[str], None],
    ) -> None:
        if not line or not line.strip():
            return
        trimmed = line.strip()
        if not trimmed.startswith("{"):
            self._unparsed_lines.append(line)
            on_text_line(line)
            return

        try:
            payload = json.loads(trimmed)
        except json.JSONDecodeError:
            self._unparsed_lines.append(line)
            on_text_line(line)
            return

        if not isinstance(payload, dict) or not isinstance(payload.get("event"), str):
            self._unparsed_lines.append(line)
            on_text_line(line)
            return

        event_type = payload.get("event", "")
        if isinstance(payload.get("conversation_id"), str):
            self.conversation_id = payload["conversation_id"]

        if event_type == "step_update":
            self._handle_step_update(payload, on_text_line, on_activity_line)
        elif event_type == "result":
            self._handle_result(payload, on_text_line)

    def get_final_output(self) -> str:
        if self.result_response and self.result_response.strip():
            return self.result_response
        if self._streamed_chunks:
            return "".join(self._streamed_chunks)
        return "\n".join(self._unparsed_lines)

    def get_final_error(self, stderr_text: str) -> str:
        stderr = (stderr_text or "").strip()
        res_err = (self.result_error or "").strip()
        if not res_err:
            return stderr
        if not stderr or res_err.lower() in stderr.lower():
            return res_err
        return f"{res_err}\n{stderr}"

    def _handle_step_update(
        self,
        root: Dict[str, Any],
        on_text_line: Callable[[str], None],
        on_activity_line: Callable[[str], None],
    ) -> None:
        step = root.get("step_update")
        if not isinstance(step, dict):
            return
        step_type = str(step.get("step_type") or "").lower()
        state = str(step.get("state") or "").upper()

        if step_type == "agent_response":
            delta = step.get("text_delta")
            if isinstance(delta, str) and delta:
                self._streamed_chunks.append(delta)
                self._emit_text_delta_lines(delta, on_text_line)
            if state == "DONE":
                self._flush_pending_line(on_text_line)
        elif step_type == "tool":
            tool_name = str(step.get("tool_name") or "").strip()
            if not tool_name and isinstance(step.get("tool_info"), dict):
                tool_name = str(step["tool_info"].get("name") or "").strip()
            if not tool_name:
                return
            if state == "ACTIVE":
                target = self._extract_short_tool_target(step)
                activity = f"Using {tool_name}: {target}" if target else f"Using {tool_name}…"
                on_activity_line(activity)
            elif state == "ERROR":
                err_msg = self._extract_tool_error(step)
                if err_msg:
                    on_activity_line(f"{tool_name} failed: {_first_non_empty_line(err_msg)}")

    def _handle_result(self, root: Dict[str, Any], on_text_line: Callable[[str], None]) -> None:
        self._flush_pending_line(on_text_line)
        result = root.get("result")
        if not isinstance(result, dict):
            return
        if isinstance(result.get("conversation_id"), str):
            self.conversation_id = result["conversation_id"]
        self.result_status = str(result.get("status") or "")
        self.result_response = str(result.get("response") or "")
        self.result_error = str(result.get("error") or "")

        denied = result.get("denied_actions")
        if isinstance(denied, list) and denied:
            self.has_denied_actions = True
            if not self.result_response.strip() and not self._streamed_chunks and not self.result_error.strip():
                actions = []
                for item in denied:
                    if isinstance(item, dict):
                        label = str(item.get("display_name") or item.get("action") or "").strip()
                        if label:
                            actions.append(label)
                if actions:
                    self.result_error = (
                        "Headless run produced no output because required tool permission(s) were denied: "
                        + ", ".join(actions)
                        + "."
                    )
                else:
                    self.result_error = (
                        "Headless run produced no output because a required tool permission was denied."
                    )

        if not self._streamed_chunks and self.result_response.strip():
            for line in self.result_response.replace("\r\n", "\n").split("\n"):
                on_text_line(line)

    def _emit_text_delta_lines(self, delta: str, on_text_line: Callable[[str], None]) -> None:
        self._pending_line += delta
        while "\n" in self._pending_line:
            line, self._pending_line = self._pending_line.split("\n", 1)
            on_text_line(line.rstrip("\r"))

    def _flush_pending_line(self, on_text_line: Callable[[str], None]) -> None:
        if not self._pending_line:
            return
        rem = self._pending_line.rstrip("\r")
        self._pending_line = ""
        if rem:
            on_text_line(rem)

    @staticmethod
    def _extract_short_tool_target(step: Dict[str, Any]) -> str:
        tool_info = step.get("tool_info")
        if not isinstance(tool_info, dict):
            return ""
        params = tool_info.get("parameters")
        if not isinstance(params, dict):
            return ""
        for key in ("Path", "AbsolutePath", "FilePath", "TargetFile", "DirectoryPath", "SearchPath"):
            val = params.get(key)
            if isinstance(val, str) and val.strip():
                name = os.path.basename(val.rstrip("\\/"))
                return name or val
        for key in ("Query", "Pattern", "CommandLine"):
            val = params.get(key)
            if isinstance(val, str) and val.strip():
                return (val[:80] + "…") if len(val) > 80 else val
        return ""

    @staticmethod
    def _extract_tool_error(step: Dict[str, Any]) -> str:
        tool_info = step.get("tool_info")
        if not isinstance(tool_info, dict):
            return ""
        err = tool_info.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or "")
        return ""


def format_antigravity_stream_input(prompt: str) -> str:
    return json.dumps(
        {"event": "user", "message": {"content": prompt or ""}},
        ensure_ascii=False,
    )


def ensure_antigravity_headless_settings_file(workspace_dir: str, review_mcp_url=None) -> str:
    os.makedirs(workspace_dir, exist_ok=True)
    path = os.path.join(workspace_dir, ".agy_headless_settings.json")
    # Headless agy auto-denies any tool without an allow-rule. read_file(*) lets
    # it open project files (including UNC paths on the P: share) and attachments.
    payload = _antigravity_permissions()
    if review_mcp_url:
        config = Path(workspace_dir) / ".agents" / "mcp_config.json"
        config.parent.mkdir(exist_ok=True)
        config.write_text(json.dumps({"mcpServers": {"acies": {"serverUrl": review_mcp_url}}}), encoding="utf8")
        # Antigravity uses read_file for its own MCP tool schemas. Project
        # documents are available only through the per-run acies MCP tools.
        import review_mcp
        payload["permissions"] = {
            "allow": ["read_file(*)", *(f"mcp(acies/{name})" for name in review_mcp.MCP_TOOL_NAMES)],
            "deny": ["command(*)", "write_file(*)"],
        }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    return path


def _antigravity_permissions(output_dir: Optional[str] = None) -> Dict[str, Any]:
    allow = ["read_file(*)"]
    deny = ["command(*)", "unsandboxed(*)"]
    if output_dir:
        allow.append(f"write_file({Path(output_dir).as_posix()})")
    else:
        deny.append("write_file(*)")
    return {
        "agentMode": "",
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "permissions": {"allow": allow, "deny": deny},
    }


def _output_write_settings(agent_kind: str, workspace_dir: str, output_dir: str) -> str:
    if agent_kind == AGENT_CLAUDE:
        # The default permission mode denies unapproved writes in a headless run.
        payload = {"permissions": {"allow": ["Edit(/outputs/**)"]}}
    else:
        payload = _antigravity_permissions(output_dir)
    path = os.path.join(workspace_dir, f".{agent_kind}_output_settings.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    return path


# =============================================================================
#  Project Context Staging
# =============================================================================


def _normalize_project_for_index(project: Dict[str, Any]) -> Dict[str, Any]:
    deliverables_out = []
    for dlv in project.get("deliverables") or []:
        if not isinstance(dlv, dict):
            continue
        status = _deliverable_status(dlv)
        due = _deliverable_due(dlv)
        tasks_out = []
        for t in dlv.get("tasks") or []:
            if isinstance(t, dict):
                text = str(t.get("text") or t.get("title") or "").strip()
                if text:
                    tasks_out.append({
                        "text": text[:300],
                        "done": bool(t.get("done") or t.get("completed")),
                    })
            elif isinstance(t, str) and t.strip():
                tasks_out.append({"text": t.strip()[:300], "done": False})

        note_items_out = []
        for ni in dlv.get("noteItems") or []:
            if isinstance(ni, dict):
                txt = _strip_html_to_text(ni.get("text") or "", max_len=600)
                if txt:
                    entry: Dict[str, Any] = {"text": txt}
                    if ni.get("dueDate"):
                        entry["dueDate"] = str(ni.get("dueDate"))
                    if ni.get("pinned"):
                        entry["pinned"] = True
                    email_ref = ni.get("emailRef")
                    if isinstance(email_ref, dict) and (email_ref.get("subject") or email_ref.get("sender")):
                        entry["email"] = {
                            "subject": str(email_ref.get("subject") or ""),
                            "sender": str(email_ref.get("sender") or ""),
                            "receivedAt": str(email_ref.get("receivedAt") or ""),
                        }
                    note_items_out.append(entry)

        notes_text = _strip_html_to_text(dlv.get("notes") or "", max_len=1200)
        email_refs_out = []
        raw_emails = list(dlv.get("emailRefs") or [])
        if isinstance(dlv.get("emailRef"), dict):
            raw_emails.append(dlv["emailRef"])
        for er in raw_emails[:10]:
            if isinstance(er, dict) and (er.get("subject") or er.get("sender") or er.get("url")):
                email_refs_out.append({
                    "subject": str(er.get("subject") or ""),
                    "sender": str(er.get("sender") or ""),
                    "receivedAt": str(er.get("receivedAt") or ""),
                })

        dlv_entry: Dict[str, Any] = {
            "id": str(dlv.get("id") or ""),
            "name": str(dlv.get("name") or "").strip() or "Deliverable",
            "status": status,
            "due": due,
            "pinned": bool(dlv.get("pinned")),
        }
        if notes_text:
            dlv_entry["notes"] = notes_text
        if note_items_out:
            dlv_entry["noteItems"] = note_items_out
        if tasks_out:
            dlv_entry["tasks"] = tasks_out
        if email_refs_out:
            dlv_entry["emails"] = email_refs_out
        deliverables_out.append(dlv_entry)

    links_out = []
    for lk in (project.get("links") or [])[:20]:
        if isinstance(lk, dict):
            links_out.append({
                "label": str(lk.get("label") or lk.get("title") or lk.get("name") or ""),
                "url": str(lk.get("url") or lk.get("href") or ""),
            })

    project_entry: Dict[str, Any] = {
        "id": str(project.get("id") or "").strip(),
        "name": str(project.get("name") or "").strip(),
        "nick": str(project.get("nick") or "").strip(),
        "path": str(project.get("path") or "").strip(),
        "localProjectPath": str(project.get("localProjectPath") or "").strip(),
        "workLocally": bool(project.get("workLocally")),
        "pinned": bool(project.get("pinned")),
        "deliverables": deliverables_out,
    }
    proj_notes = _strip_html_to_text(project.get("notes") or "", max_len=1500)
    if proj_notes:
        project_entry["notes"] = proj_notes
    page_text = _strip_html_to_text(project.get("page"), max_len=2500)
    if page_text:
        project_entry["pageExcerpt"] = page_text
    if links_out:
        project_entry["links"] = links_out
    return project_entry


def _build_projects_overview_markdown(
    projects: List[Dict[str, Any]],
    today: Optional[date] = None,
) -> str:
    now_day = today or date.today()
    lines: List[str] = [
        "# ACIES Project Management — Live Projects Overview",
        f"- Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"- Total Projects: {len(projects)}",
        "- Full searchable JSON (with all notes, tasks, emails, and paths): `PROJECTS_INDEX.json`",
        "- Global pages & scratchpad: `NOTES_SUMMARY.json`",
        "- Recent timesheets: `TIMESHEETS_RECENT.json`",
        "",
    ]

    overdue: List[Tuple[date, str]] = []
    upcoming: List[Tuple[date, str]] = []
    active_deliverable_count = 0
    pinned_projects: List[Dict[str, Any]] = []
    other_active_projects: List[Dict[str, Any]] = []
    quiet_projects: List[Dict[str, Any]] = []

    for proj in projects:
        pid = str(proj.get("id") or "").strip()
        pname = str(proj.get("name") or "").strip()
        pnick = str(proj.get("nick") or "").strip()
        label = f"{pid} {pname}".strip() + (f" ({pnick})" if pnick else "")
        dlvs = proj.get("deliverables") or []
        open_dlvs = [d for d in dlvs if not _is_completed_status(d.get("status", ""))]
        active_deliverable_count += len(open_dlvs)

        for d in open_dlvs:
            due_dt = _parse_due_date(d.get("due"))
            if due_dt is not None:
                delta = (due_dt - now_day).days
                row = f"- **{d['due']}** — `{label}` → **{d['name']}** [{d['status']}]"
                if delta < 0:
                    overdue.append((due_dt, row + f" *(overdue by {-delta}d)*"))
                elif delta <= 14:
                    when = "today" if delta == 0 else ("tomorrow" if delta == 1 else f"in {delta}d")
                    upcoming.append((due_dt, row + f" *({when})*"))

        if proj.get("pinned"):
            pinned_projects.append(proj)
        elif open_dlvs:
            other_active_projects.append(proj)
        else:
            quiet_projects.append(proj)

    lines.append(f"- Active / Open Deliverables: {active_deliverable_count}")
    lines.append("")

    if overdue:
        overdue.sort(key=lambda pair: pair[0])
        lines.append(f"## Overdue Deliverables ({len(overdue)})")
        lines.extend(row for _, row in overdue[:50])
        lines.append("")

    if upcoming:
        upcoming.sort(key=lambda pair: pair[0])
        lines.append(f"## Upcoming Deliverables — Next 14 Days ({len(upcoming)})")
        lines.extend(row for _, row in upcoming[:50])
        lines.append("")

    def _append_project_section(title: str, bucket: List[Dict[str, Any]]) -> None:
        if not bucket:
            return
        lines.append(f"## {title} ({len(bucket)})")
        for proj in bucket[:MAX_OVERVIEW_PROJECTS]:
            pid = proj.get("id") or ""
            pname = proj.get("name") or ""
            pnick = proj.get("nick") or ""
            pin_mark = "📌 " if proj.get("pinned") else ""
            nick_str = f" ({pnick})" if pnick else ""
            lines.append(f"### {pin_mark}{pid} — {pname}{nick_str}".strip())
            if proj.get("path"):
                lines.append(f"- Path: `{proj['path']}`")
            if proj.get("workLocally") and proj.get("localProjectPath"):
                lines.append(f"- Local Path: `{proj['localProjectPath']}`")
            dlvs = proj.get("deliverables") or []
            if dlvs:
                for d in dlvs:
                    due_s = f" | Due: {d['due']}" if d.get("due") else ""
                    open_tasks = sum(1 for t in (d.get("tasks") or []) if not t.get("done"))
                    task_s = f" | {open_tasks} open task(s)" if open_tasks else ""
                    lines.append(f"  - **{d['name']}** [{d['status']}{due_s}{task_s}]")
            else:
                lines.append("  - *(no deliverables)*")
        lines.append("")

    _append_project_section("Pinned Projects", pinned_projects)
    _append_project_section("Other Projects with Active Deliverables", other_active_projects)
    if quiet_projects:
        lines.append(f"## Other Projects ({len(quiet_projects)} — see PROJECTS_INDEX.json for details)")
        for proj in quiet_projects[:120]:
            pid = proj.get("id") or ""
            pname = proj.get("name") or ""
            pnick = f" ({proj['nick']})" if proj.get("nick") else ""
            lines.append(f"- `{pid}` {pname}{pnick}")
        lines.append("")

    return "\n".join(lines)


def _list_project_folder_shallow(folder_path: str) -> List[str]:
    """Lists top-level and key ACIES discipline subfolder entries safely without hanging."""
    if not folder_path or not os.path.isdir(folder_path):
        return []
    entries: List[str] = []
    try:
        top = sorted(os.listdir(folder_path))
    except OSError:
        return []
    for name in top[:MAX_FOLDER_ENTRIES]:
        full = os.path.join(folder_path, name)
        if os.path.isdir(full):
            entries.append(f"{name}/")
            # Peek one level inside common ACIES subfolders
            if name.lower() in ("electrical", "mechanical", "plumbing", "submittals", "pdf", "rfi",
                                "survey", "arch", "documents"):
                try:
                    sub_items = sorted(os.listdir(full))[:15]
                    for sub in sub_items:
                        sub_full = os.path.join(full, sub)
                        suffix = "/" if os.path.isdir(sub_full) else ""
                        entries.append(f"  - {name}/{sub}{suffix}")
                except OSError:
                    pass
        else:
            entries.append(name)
        if len(entries) >= MAX_FOLDER_ENTRIES:
            break
    return entries


def _build_project_folder_markdown(project: Dict[str, Any], folder: str) -> str:
    pid = project.get("id") or ""
    pname = project.get("name") or ""
    lines = [f"# Project Folder: {pid} — {pname}".strip(), ""]
    if not folder:
        lines.append("*(No project folder is set for this project.)*")
        return "\n".join(lines)
    lines.append(f"Folder: `{folder}`")
    lines.append("")
    listing = _list_project_folder_shallow(folder)
    if listing:
        lines.extend(f"- {entry}" for entry in listing)
    else:
        lines.append("*(Folder not accessible or empty from this workstation.)*")
    return "\n".join(lines)


def _build_active_project_markdown(
    raw_project: Dict[str, Any],
    indexed_project: Dict[str, Any],
    include_project_folder: bool = False,
    focus_deliverable_id: str = "",
) -> str:
    pid = indexed_project.get("id") or ""
    pname = indexed_project.get("name") or ""
    pnick = indexed_project.get("nick") or ""
    dlvs = indexed_project.get("deliverables") or []
    selected_dlv: Optional[Dict[str, Any]] = None
    if focus_deliverable_id:
        target_dlv = str(focus_deliverable_id).strip().lower()
        for d in dlvs:
            if str(d.get("id") or "").strip().lower() == target_dlv:
                selected_dlv = d
                break

    lines = [
        f"# Focused Project Context: {pid} — {pname}" + (f" ({pnick})" if pnick else ""),
        "",
        "## Metadata",
        f"- Project ID / Number: `{pid}`",
        f"- Name: {pname}",
    ]
    if pnick:
        lines.append(f"- Nickname: {pnick}")
    if indexed_project.get("path"):
        lines.append(f"- Network / Root Path: `{indexed_project['path']}`")
    if indexed_project.get("localProjectPath"):
        lines.append(f"- Local Workroom Path: `{indexed_project['localProjectPath']}`")
    lines.append(f"- Pinned: {'Yes' if indexed_project.get('pinned') else 'No'}")
    lines.append("")

    def _append_deliverable_details(d: Dict[str, Any]) -> None:
        if d.get("notes"):
            lines.append(f"Notes:\n{d['notes']}")
        if d.get("noteItems"):
            lines.append("Note Items:")
            for ni in d["noteItems"]:
                due_tag = f" (due {ni['dueDate']})" if ni.get("dueDate") else ""
                lines.append(f"- {ni['text']}{due_tag}")
        if d.get("tasks"):
            lines.append("Tasks:")
            for t in d["tasks"]:
                mark = "x" if t.get("done") else " "
                lines.append(f"- [{mark}] {t['text']}")
        if d.get("emails"):
            lines.append("Linked Emails:")
            for em in d["emails"]:
                lines.append(f"- {em.get('subject', '')} — {em.get('sender', '')} ({em.get('receivedAt', '')})")

    if selected_dlv is not None:
        due_s = f" | Due: {selected_dlv['due']}" if selected_dlv.get("due") else ""
        lines.append("## Currently Selected Deliverable (Primary Focus)")
        lines.append(f"- **{selected_dlv['name']}** — [{selected_dlv['status']}{due_s}]")
        _append_deliverable_details(selected_dlv)
        lines.append("")

    if indexed_project.get("notes"):
        lines.append("## Project Notes")
        lines.append(indexed_project["notes"])
        lines.append("")

    page_text = _strip_html_to_text(raw_project.get("page"), max_len=8000)
    if page_text:
        lines.append("## Project Page")
        lines.append(page_text)
        lines.append("")

    subpages = raw_project.get("subpages") or []
    if isinstance(subpages, list) and subpages:
        lines.append(f"## Project Subpages ({len(subpages)})")
        for sp in subpages[:20]:
            if not isinstance(sp, dict):
                continue
            sp_title = str(sp.get("title") or sp.get("name") or "Subpage").strip()
            sp_body = _strip_html_to_text(sp.get("page") or sp.get("content") or sp.get("html"), max_len=2500)
            lines.append(f"### {sp_title}")
            if sp_body:
                lines.append(sp_body)
            lines.append("")

    lines.append(f"## All Deliverables on This Project ({len(dlvs)})")
    if not dlvs:
        lines.append("*(No deliverables recorded yet.)*")
    for idx, d in enumerate(dlvs, 1):
        due_s = f" | Due: {d['due']}" if d.get("due") else ""
        pin_s = " | 📌 Pinned" if d.get("pinned") else ""
        sel_s = " | ⭐ SELECTED" if selected_dlv is not None and d is selected_dlv else ""
        lines.append(f"### {idx}. {d['name']} — [{d['status']}{due_s}{pin_s}{sel_s}]")
        _append_deliverable_details(d)
        lines.append("")

    coord = raw_project.get("coordinationItems") or []
    if isinstance(coord, list) and coord:
        lines.append(f"## Coordination Items ({len(coord)})")
        for item in coord[:30]:
            if isinstance(item, dict):
                txt = _strip_html_to_text(item.get("text") or item.get("title") or item.get("description") or "", max_len=400)
                if txt:
                    lines.append(f"- {txt}")
        lines.append("")

    lighting = raw_project.get("lightingSchedule")
    if isinstance(lighting, dict):
        rows = lighting.get("rows") or []
        if isinstance(rows, list) and rows:
            lines.append(f"## Lighting Fixture Schedule ({len(rows)} rows)")
            for r in rows[:40]:
                if isinstance(r, dict):
                    mark = str(r.get("mark") or "").strip()
                    desc = str(r.get("description") or "").strip()
                    mfr = str(r.get("manufacturer") or "").strip()
                    model = str(r.get("modelNumber") or "").strip()
                    lines.append(f"- **{mark}**: {desc} | {mfr} {model}".strip())
            lines.append("")

    if include_project_folder:
        active_folder = (
            indexed_project.get("localProjectPath")
            if indexed_project.get("workLocally") and indexed_project.get("localProjectPath")
            else indexed_project.get("path")
        )
        if active_folder:
            listing = _list_project_folder_shallow(active_folder)
            lines.append(f"## Project Folder Snapshot (`{active_folder}`)")
            if listing:
                lines.extend(f"- {entry}" for entry in listing)
            else:
                lines.append("*(Folder not accessible or empty from this workstation.)*")
            lines.append("")

    return "\n".join(lines)


INTAKE_PROPOSALS_SCHEMA_MD = """# Interactive Action Cards for ACIES Project Management

NEVER edit `tasks.json` or `timesheets.json` directly while ACIES Project Management is running.
Instead, whenever appropriate, include ONE fenced ```json code block at the end of your reply using any of the action keys below so the engineer gets one-click action buttons right in the chat:

## 1. Stage New Projects, Deliverables, or Updates (`proposals`)
```json
{
  "proposals": [
    {
      "type": "new_deliverable",
      "confidence": "high",
      "summary": "Brief rationale explaining the addition or update",
      "project": { "id": "250421", "name": "BofA - Burbank", "nick": "", "path": "" },
      "targetDeliverableName": "",
      "deliverable": {
        "name": "Record Documents",
        "due": "MM/DD/YYYY or empty string",
        "status": "In progress",
        "notes": "Source context and details.",
        "tasks": ["Optional checklist item 1"]
      },
      "email": { "subject": "", "sender": "", "receivedAt": "", "url": "", "excerpt": "" }
    }
  ]
}
```
- Allowed `type`: `"new_deliverable"`, `"new_project"`, `"update_deliverable"`.
- Allowed `status`: `"In progress"`, `"Waiting"`, `"Pending Review"`, `"On hold"`, `"Complete"`, `"Completed (by others)"`, `"Delivered"`. Leave `""` on `"update_deliverable"` unless changing status.
- Leave `due` as `""` when no delivery deadline is stated; use `MM/DD/YYYY` when a deadline is stated.

## 2. Fill Out Timesheet (`timesheetEntries`)
```json
{
  "timesheetEntries": [
    {
      "projectId": "250421",
      "projectName": "BofA - Burbank",
      "deliverableName": "Permit Set",
      "hours": 2.5,
      "date": "YYYY-MM-DD",
      "notes": "Completed lighting plan revisions and responded to plan check emails"
    }
  ]
}
```
- `hours` must be positive in increments of `0.1` (typically `0.5` increments, total for a normal day around `8.0` unless work indicates otherwise).
- `date` should be today's `YYYY-MM-DD` (or the specific work date).

## 3. Draft an Email (`emailDraft`)
```json
{
  "emailDraft": {
    "to": "recipient@example.com",
    "cc": "",
    "subject": "250421 BofA Burbank — Electrical Submittal / Coordination",
    "body": "Hi [Name],\n\n...\n\nBest regards,\nJacob"
  }
}
```

## 4. Open a Submittal / PDF in AciesPDFEditor (`pdfEditorActions`)
```json
{
  "pdfEditorActions": [
    {
      "path": "M:\\\\Client\\\\Account\\\\2026\\\\260157 ...\\\\Submittals\\\\Electrical\\\\Submittal.pdf",
      "label": "Open Submittal in AciesPDFEditor"
    }
  ]
}
```

## 5. Create / Save Panel Schedule Excel Workbook (`panelScheduleExport`)
Use this action to create or update a project panel schedule workbook.
Whenever the engineer asks to create, build, update, or save a panel schedule (from as-built PDFs, drawings, photos, or panel schedule data), do NOT attempt to write the workbook yourself — instead emit `panelScheduleExport` so the app shows one-click **Save to Excel** and **Open in Panel Schedule Studio** buttons backed by ACIES `Template.xlsx`:
```json
{
  "panelScheduleExport": {
    "projectId": "260944",
    "outputPath": "C:\\\\Users\\\\...\\\\Electrical\\\\260944 Panels.xlsx",
    "mode": "auto",
    "replaceExistingSheets": false,
    "panels": [
      {
        "panelName": "LP-AA",
        "condition": "EXISTING",
        "voltage": "480/277V",
        "phase": 3,
        "wire": 4,
        "busRating": "100A",
        "mainType": "MLO",
        "mainBreakerAmps": "",
        "mainRequirement": "100A MLO",
        "mounting": "SURFACE",
        "enclosure": "NEMA 1",
        "aicRating": "22kAIC",
        "fedFrom": "DP-AA (100A/3P)",
        "circuitCount": 42,
        "notes": "",
        "circuits": [
          {
            "circuitNumber": 1,
            "description": "LIGHTING - FLOOR",
            "breakerAmps": "20",
            "poles": 1,
            "loadType": "C",
            "note": "1",
            "phaseKva": [0.25]
          }
        ]
      }
    ]
  }
}
```
- `phaseKva` is in **kVA per pole** (e.g., `250 VA` -> `[0.25]`, `4,800 VA` -> `[4.8]`, 3-pole `4.5 kVA` total -> `[1.5, 1.5, 1.5]`). For `SPARE` or `SPACE` circuits, omit `phaseKva` or pass `[]`.
- `loadType`: `"C"` (Continuous/Lighting), `"D"` (Dedicated), `"G"` (General Receptacle), `"K"` (Kitchen), `"M"` (Motor), `"ML"` (Largest Motor), or `""` for SPARE/SPACE.
- `condition`: `"EXISTING"`, `"NEW"`, or `"EXISTING / MODIFIED"`.
- `outputPath` is optional; omit it or point to `<projectFolder>/Electrical/<projectId> Panels.xlsx` (using the project's local folder when `workLocally` is active).
- `mode`: `"auto"` (creates a new workbook from `Template.xlsx`, or safely appends to an existing workbook with an automatic backup), `"new"`, or `"existing"`.

## 6. File Outlook Emails in Project Folders (`emailSaves`)
Whenever the engineer asks to save, file, or archive emails or their attachments in a project folder, do NOT try to write to the project folder or server yourself. Emit `emailSaves`, one entry per email. The app shows each email with its own **Save** button; when the engineer confirms one, the app saves the email (`.msg`) and all its attachments from classic Outlook into `<category folder>/<date> <description>` in that project's folder.
```json
{
  "emailSaves": [
    {
      "messageId": "id of the message from RECENT_EMAILS.json or PROJECT_EMAILS_RECENT.json",
      "subject": "RE: AAA Newark - Lighting Submittal",
      "sender": "Jane Doe <jane@example.com>",
      "receivedAt": "2026-12-11T10:54:15",
      "projectId": "260512",
      "projectName": "AAA - Newark",
      "category": "submittal",
      "discipline": "Electrical",
      "description": "Lighting Submittal Rev 1",
      "date": "YYYY-MM-DD",
      "attachments": ["Lighting Submittal.pdf"],
      "reason": "Revised lighting submittal for review"
    }
  ]
}
```
- `messageId`: copy the message's `id` exactly from the email context files. If you found the email another way (e.g. your Outlook connector), leave it `""` and give the exact `subject` and `receivedAt`; the app looks the message up in Outlook by those.
- `category`: `"submittal"` (needs `discipline`: `"Electrical"`, `"Mechanical"`, `"Plumbing"`, or `"General"`), `"rfi"`, `"correspondence"`, `"plan-check"`, `"transmittal"`, `"change-order"`, or `"arch"`.
- `projectId` must be an existing project's `id`. `date` is normally the date the email was received. `description` is a short folder description without the date or job number.
- Only propose emails the engineer asked to file; nothing is saved until they confirm each one.
"""


def find_acies_pdf_editor_exe(search_roots: Optional[Sequence[str]] = None) -> Optional[str]:
    """Locates AciesPdfEditor.App.exe (bundled copy first when frozen, else newest dev build)."""
    bundled_candidates: List[str] = []
    if not search_roots:
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bundled_candidates.append(os.path.join(str(meipass), "AciesPdfEditor", "AciesPdfEditor.App.exe"))
        if getattr(sys, "frozen", False):
            bundled_candidates.append(
                os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "_internal", "AciesPdfEditor", "AciesPdfEditor.App.exe")
            )
        bundled_candidates.append(os.path.join(str(Path(__file__).resolve().parent), "AciesPdfEditor", "AciesPdfEditor.App.exe"))
        if getattr(sys, "frozen", False):
            for bundled in bundled_candidates:
                if os.path.isfile(bundled):
                    return os.path.normpath(bundled)

    candidates: List[str] = []
    roots = list(search_roots or [])
    if not roots:
        repo_parent = str(Path(__file__).resolve().parent.parent)
        home = os.path.expanduser("~")
        roots.extend([
            os.path.join(repo_parent, "AciesPDFEditor"),
            os.path.join(home, "Documents", "ACIES development", "AciesPDFEditor"),
            os.path.join(home, "OneDrive - ACIES Engineering", "Documents", "ACIES development", "AciesPDFEditor"),
        ])

    rel_bins = (
        os.path.join("src", "AciesPdfEditor.App", "bin", "Release", "net8.0-windows10.0.19041.0", "AciesPdfEditor.App.exe"),
        os.path.join("src", "AciesPdfEditor.App", "bin", "Debug", "net8.0-windows10.0.19041.0", "AciesPdfEditor.App.exe"),
        os.path.join("AciesPdfEditor.App.exe"),
    )
    seen = set()
    for root in roots:
        if not root:
            continue
        for rel in rel_bins:
            full = os.path.normpath(os.path.join(root, rel))
            key = full.lower()
            if key in seen:
                continue
            seen.add(key)
            if os.path.isfile(full):
                candidates.append(full)

    if candidates:
        candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return candidates[0]

    for bundled in bundled_candidates:
        if os.path.isfile(bundled):
            return os.path.normpath(bundled)

    on_path = find_on_path(("AciesPdfEditor.App.exe", "AciesPdfEditor.exe"))
    return on_path


AGENT_DISCIPLINES = ("Electrical", "Mechanical", "Plumbing")


def normalize_agent_discipline(value: Any) -> str:
    """'Electrical', 'Mechanical' or 'Plumbing'; '' when unknown."""
    lookup = {name.lower(): name for name in AGENT_DISCIPLINES}
    return lookup.get(str(value or "").strip().lower(), "")


def find_project_submittal_pdfs(
    project_path: str, max_results: int = 25, discipline: str = "Electrical"
) -> List[Dict[str, Any]]:
    """Scans a project's Submittals folder for PDF files.

    Prefers Submittals/<discipline> (the engineer's active discipline) when it exists.
    """
    if not project_path or not os.path.isdir(project_path):
        return []
    submittals_root = os.path.join(project_path, "Submittals")
    if not os.path.isdir(submittals_root):
        return []

    discipline_name = normalize_agent_discipline(discipline) or "Electrical"
    discipline_root = next(
        (
            os.path.join(submittals_root, entry)
            for entry in sorted(os.listdir(submittals_root))
            if entry.lower() == discipline_name.lower()
            and os.path.isdir(os.path.join(submittals_root, entry))
        ),
        "",
    )
    scan_root = discipline_root or submittals_root

    found: List[Dict[str, Any]] = []
    try:
        for root, dirs, files in os.walk(scan_root):
            # Keep scan fast & bounded
            depth = os.path.relpath(root, scan_root).count(os.sep)
            if depth >= 3:
                dirs[:] = []
            for fname in files:
                if not fname.lower().endswith(".pdf"):
                    continue
                full = os.path.join(root, fname)
                try:
                    st = os.stat(full)
                    mtime = st.st_mtime
                    size_kb = round(st.st_size / 1024.0, 1)
                except OSError:
                    mtime = 0.0
                    size_kb = 0.0
                lower_name = fname.lower()
                is_reviewed = any(
                    tok in lower_name
                    for tok in ("_acies", "acies_", "markup", "reviewed", "returned", "stamped")
                )
                rel = os.path.relpath(full, project_path)
                found.append({
                    "name": fname,
                    "path": full,
                    "relativePath": rel,
                    "sizeKb": size_kb,
                    "modifiedAt": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M") if mtime else "",
                    "mtime": mtime,
                    "isReviewed": is_reviewed,
                })
                if len(found) >= max_results * 3:
                    break
    except OSError:
        pass

    # Prefer unreviewed submittals first, then newest modified
    found.sort(key=lambda item: (item["isReviewed"], -item["mtime"]))
    for item in found:
        item.pop("mtime", None)
    return found[:max_results]


def launch_acies_pdf_editor(
    pdf_path: str = "",
    search_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Launches AciesPDFEditor, optionally opening a specific submittal PDF."""
    exe = find_acies_pdf_editor_exe(search_roots=search_roots)
    if not exe:
        return {
            "status": "error",
            "message": "AciesPdfEditor.App.exe was not found. Build AciesPDFEditor first.",
        }
    target_pdf = str(pdf_path or "").strip()
    args = [exe]
    if target_pdf:
        if not os.path.isfile(target_pdf):
            return {
                "status": "error",
                "message": f"PDF file was not found: {target_pdf}",
            }
        # Support long Windows paths if needed
        if os.name == "nt" and len(target_pdf) >= 248 and not target_pdf.startswith("\\\\?\\"):
            if target_pdf.startswith("\\\\"):
                target_pdf = "\\\\?\\UNC\\" + target_pdf[2:]
            else:
                target_pdf = "\\\\?\\" + target_pdf
        args.append(target_pdf)
    subprocess.Popen(args)
    return {
        "status": "ok",
        "executablePath": exe,
        "pdfPath": str(pdf_path or "").strip(),
    }


def _build_notes_summary(raw_notes: Any) -> Dict[str, Any]:
    if not isinstance(raw_notes, dict):
        return {"scratchpad": "", "pages": []}
    pages_out = []
    for pg in (raw_notes.get("pages") or [])[:60]:
        if not isinstance(pg, dict):
            continue
        title = str(pg.get("title") or "Untitled Page").strip()
        body = _strip_html_to_text(pg.get("page") or pg.get("content") or "", max_len=3500)
        pages_out.append({
            "id": str(pg.get("id") or ""),
            "title": title,
            "content": body,
        })
    scratchpad = _strip_html_to_text(raw_notes.get("scratchpad") or "", max_len=4000)
    return {"scratchpad": scratchpad, "pages": pages_out}


def _build_recent_timesheets(
    raw_timesheets: Any,
    max_weeks: int = 8,
    filter_project_id: str = "",
) -> Dict[str, Any]:
    if not isinstance(raw_timesheets, dict):
        return {"weeks": {}}
    weeks = raw_timesheets.get("weeks")
    if not isinstance(weeks, dict):
        return {"weeks": {}}
    target_pid = str(filter_project_id or "").strip().lower()
    sorted_keys = sorted(weeks.keys(), reverse=True)[: (max_weeks * 3 if target_pid else max_weeks)]
    trimmed_weeks = {}
    for wk in sorted_keys:
        wk_val = weeks.get(wk)
        if isinstance(wk_val, dict):
            entries = wk_val.get("entries") or []
            clean_entries = []
            for e in entries[:80]:
                if isinstance(e, dict):
                    if target_pid and str(e.get("projectId") or "").strip().lower() != target_pid:
                        continue
                    clean_entries.append({
                        "projectId": e.get("projectId", ""),
                        "projectName": e.get("projectName", ""),
                        "deliverableName": e.get("deliverableName", ""),
                        "pmInitials": e.get("pmInitials", ""),
                        "serviceDescription": e.get("serviceDescription", ""),
                        "hours": e.get("hours") or {
                            d: e.get(d, 0)
                            for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
                            if e.get(d)
                        },
                        "notes": str(e.get("notes") or "")[:300],
                    })
            if not target_pid or clean_entries:
                trimmed_weeks[wk] = {"entries": clean_entries}
    return {"weeks": trimmed_weeks}


def _coerce_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _coerce_int(val: Any) -> Optional[int]:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val
    m = re.search(r"\d+", str(val))
    return int(m.group(0)) if m else None


def _normalize_panel_schedule_circuit(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    c_num = _coerce_int(raw.get("circuitNumber") if "circuitNumber" in raw else raw.get("circuit_number"))
    if c_num is None or c_num < 1 or c_num > 84:
        return None
    desc = str(raw.get("description") or "").strip().upper()
    poles_raw = _coerce_int(raw.get("poles"))
    amps_raw = _coerce_int(raw.get("breakerAmps") if "breakerAmps" in raw else raw.get("breaker_amps"))
    is_space = desc in ("SPACE", "UNUSED", "BLANK") or desc.startswith("SPACE ") or (poles_raw == 0 and not amps_raw)
    is_spare = (not is_space) and (desc == "SPARE" or desc.startswith("SPARE ") or " SPARE" in desc)

    if is_space:
        poles = 0
        breaker_amps = ""
    else:
        poles = poles_raw if poles_raw in (1, 2, 3) else 1
        breaker_amps = str(amps_raw) if amps_raw else ""

    load_type = str(raw.get("loadType") if "loadType" in raw else raw.get("load_type") or "").strip().upper()
    if is_space or is_spare or load_type not in {"C", "D", "G", "K", "M", "ML"}:
        load_type = ""

    note_raw = raw.get("note")
    if note_raw is None:
        note_val = "" if is_space else "1"
    else:
        note_val = str(note_raw).strip().upper()

    phase_kva: List[Optional[float]] = []
    phase_kva_raw = raw.get("phaseKva") if "phaseKva" in raw else raw.get("phase_kva")
    if isinstance(phase_kva_raw, (list, tuple)) and phase_kva_raw:
        phase_kva = [round(v, 4) if v is not None and v >= 0 else None for v in (_coerce_float(x) for x in phase_kva_raw)]
    else:
        phase_va_raw = raw.get("phaseVa") if "phaseVa" in raw else raw.get("phase_va")
        if isinstance(phase_va_raw, (list, tuple)) and phase_va_raw:
            phase_kva = [
                round(v / 1000.0, 4) if v is not None and v >= 0 else None
                for v in (_coerce_float(x) for x in phase_va_raw)
            ]
        else:
            single_kva = _coerce_float(raw.get("kva"))
            if single_kva is not None and single_kva >= 0:
                phase_kva = [round(single_kva, 4)]
            else:
                single_va = _coerce_float(raw.get("va"))
                if single_va is not None and single_va >= 0:
                    phase_kva = [round(single_va / 1000.0, 4)]

    if is_space or is_spare:
        phase_kva = []
    elif poles > 1:
        if len(phase_kva) == 1 and phase_kva[0] is not None:
            per_pole = round(phase_kva[0] / poles, 4)
            phase_kva = [per_pole] * poles
        elif len(phase_kva) < poles:
            phase_kva.extend([None] * (poles - len(phase_kva)))
        phase_kva = phase_kva[:poles]
    else:
        phase_kva = phase_kva[:1] if phase_kva else [None]

    conf = str(raw.get("confidence") or "high").strip().lower()
    if conf not in {"high", "medium", "low"}:
        conf = "high"
    review_note = str(raw.get("reviewNote") if "reviewNote" in raw else raw.get("review_note") or "").strip()

    return {
        "circuitNumber": c_num,
        "description": desc,
        "breakerAmps": breaker_amps,
        "poles": poles,
        "loadType": load_type,
        "note": note_val,
        "phaseKva": phase_kva,
        "kvaEstimated": bool(raw.get("kvaEstimated", False)),
        "confidence": conf,
        "reviewNote": review_note,
    }


def _normalize_panel_schedule_export(raw_payload: Any) -> Optional[Dict[str, Any]]:
    """Normalizes a `panelScheduleExport` action payload using pure stdlib."""
    if not isinstance(raw_payload, dict):
        return None
    raw_panels = raw_payload.get("panels")
    if not isinstance(raw_panels, list):
        if raw_payload.get("panelName") or raw_payload.get("panel_name") or isinstance(raw_payload.get("circuits"), list):
            raw_panels = [raw_payload]
        else:
            return None

    normalized_panels: List[Dict[str, Any]] = []
    for idx, rp in enumerate(raw_panels, start=1):
        if not isinstance(rp, dict):
            continue
        panel_name = str(rp.get("panelName") or rp.get("panel_name") or f"PANEL_{idx}").strip().upper()
        panel_name = re.sub(r"^PANEL\s+", "", panel_name).strip() or f"PANEL_{idx}"
        condition = str(rp.get("condition") or "EXISTING").strip().upper()
        if condition not in {"EXISTING", "NEW", "EXISTING / MODIFIED"}:
            condition = "EXISTING"
        voltage = str(rp.get("voltage") or "120/208V").strip().upper()
        phase = _coerce_int(rp.get("phase")) or (1 if "120/240" in voltage else 3)
        wire = _coerce_int(rp.get("wire")) or (3 if phase == 1 else 4)
        bus_rating = str(rp.get("busRating") or rp.get("bus_rating") or "").strip().upper()
        main_type = str(rp.get("mainType") or rp.get("main_type") or "").strip().upper()
        main_breaker_amps = str(rp.get("mainBreakerAmps") or rp.get("main_breaker_amps") or "").strip().upper()
        main_req = str(rp.get("mainRequirement") or rp.get("main_requirement") or "").strip().upper()
        if not main_req:
            if main_type == "MCB" and main_breaker_amps:
                main_req = f"{main_breaker_amps} MCB"
            elif main_type == "MLO":
                main_req = f"{bus_rating} MLO".strip() if bus_rating else "MLO"
            elif main_type:
                main_req = main_type
        mounting = str(rp.get("mounting") or "SURFACE").strip().upper()
        enclosure = str(rp.get("enclosure") or "NEMA 1").strip().upper()
        aic_rating = str(rp.get("aicRating") or rp.get("aic_rating") or "EXISTING").strip().upper()
        fed_from = str(rp.get("fedFrom") or rp.get("fed_from") or "").strip().upper()
        notes = str(rp.get("notes") or "").strip()

        raw_ckts = rp.get("circuits") if isinstance(rp.get("circuits"), list) else []
        circuits: List[Dict[str, Any]] = []
        max_ckt = 42
        connected_kva = 0.0
        active_circuit_count = 0
        for rc in raw_ckts:
            if not isinstance(rc, dict):
                continue
            ckt = _normalize_panel_schedule_circuit(rc)
            if not ckt:
                continue
            circuits.append(ckt)
            end_ckt = ckt["circuitNumber"] + (max(ckt["poles"], 1) - 1) * 2
            if end_ckt > max_ckt:
                max_ckt = end_ckt
            desc_u = ckt["description"]
            is_empty = (
                not desc_u
                or desc_u in ("SPARE", "SPACE", "UNUSED", "BLANK")
                or desc_u.startswith(("SPARE ", "SPACE "))
                or " SPARE" in desc_u
            )
            if not is_empty:
                active_circuit_count += 1
            for kv in ckt["phaseKva"]:
                if isinstance(kv, (int, float)) and kv > 0:
                    connected_kva += kv

        declared_count = _coerce_int(rp.get("circuitCount") or rp.get("circuit_count")) or 42
        circuit_count = 84 if max(max_ckt, declared_count) > 42 else 42

        normalized_panels.append({
            "id": str(rp.get("id") or f"pnl_{uuid.uuid4().hex[:8]}"),
            "includeInExport": bool(rp.get("includeInExport", True)),
            "panelName": panel_name,
            "condition": condition,
            "voltage": voltage,
            "phase": phase,
            "wire": wire,
            "busRating": bus_rating,
            "mainType": main_type,
            "mainBreakerAmps": main_breaker_amps,
            "mainRequirement": main_req,
            "mounting": mounting,
            "enclosure": enclosure,
            "aicRating": aic_rating,
            "fedFrom": fed_from,
            "circuitCount": circuit_count,
            "notes": notes,
            "headerWarnings": [str(w).strip() for w in (rp.get("headerWarnings") or rp.get("header_warnings") or []) if str(w).strip()],
            "circuits": sorted(circuits, key=lambda c: c["circuitNumber"]),
            "activeCircuitCount": active_circuit_count,
            "connectedKva": round(connected_kva, 2),
        })

    if not normalized_panels:
        return None

    raw_mode = str(raw_payload.get("mode") or "auto").strip().lower()
    if raw_mode in ("existing", "append"):
        mode = "existing"
    elif raw_mode == "new":
        mode = "new"
    else:
        mode = "auto"

    return {
        "projectId": str(raw_payload.get("projectId") or raw_payload.get("project_id") or "").strip(),
        "outputPath": str(raw_payload.get("outputPath") or raw_payload.get("output_path") or "").strip(),
        "mode": mode,
        "replaceExistingSheets": bool(
            raw_payload.get("replaceExistingSheets")
            if "replaceExistingSheets" in raw_payload
            else raw_payload.get("replace_existing_sheets", False)
        ),
        "panelCount": len(normalized_panels),
        "panels": normalized_panels,
    }


def extract_agent_actions_from_text(text: str) -> Dict[str, Any]:
    """Extracts interactive action payloads from fenced JSON blocks in an assistant reply.

    Supports:
    - `proposals`: staged into AI Intake Proposals
    - `timesheetEntries`: applied to the live Timesheet
    - `emailDraft`: opened as a ready-to-send Outlook draft
    - `pdfEditorActions`: launched directly in AciesPDFEditor
    - `panelScheduleExport`: saved to ACIES Template.xlsx or opened in Panel Schedule Studio
    - `emailSaves`: Outlook emails the app files in project folders, one confirmation each
    - `outputFiles`: text files saved by the app to the chat output folder when enabled
    - `writeAccessRequest`: the agent needs file writing, which the engineer can allow
    """
    actions: Dict[str, Any] = {
        "proposals": None,
        "timesheetEntries": None,
        "emailDraft": None,
        "pdfEditorActions": None,
        "panelScheduleExport": None,
    }
    if not text:
        return actions

    candidates: List[str] = [m.group(1).strip() for m in CODE_FENCE_RE.finditer(text)]
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        candidates.append(stripped)

    for raw in reversed(candidates):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            continue

        if actions["proposals"] is None and isinstance(parsed.get("proposals"), list):
            valid_props = [p for p in parsed["proposals"] if isinstance(p, dict)]
            if valid_props:
                actions["proposals"] = {
                    "count": len(valid_props),
                    "proposals": valid_props,
                    "rawJson": json.dumps({"proposals": valid_props}, indent=2, ensure_ascii=False),
                }

        if actions["timesheetEntries"] is None and isinstance(parsed.get("timesheetEntries"), list):
            valid_ts = []
            for entry in parsed["timesheetEntries"]:
                if not isinstance(entry, dict):
                    continue
                try:
                    hrs = round(float(entry.get("hours") or 0), 1)
                except (TypeError, ValueError):
                    hrs = 0.0
                if hrs <= 0 or hrs > 24:
                    continue
                valid_ts.append({
                    "projectId": str(entry.get("projectId") or "").strip(),
                    "projectName": str(entry.get("projectName") or "").strip(),
                    "deliverableName": str(entry.get("deliverableName") or "Deliverable").strip(),
                    "hours": hrs,
                    "date": str(entry.get("date") or date.today().isoformat()).strip(),
                    "notes": str(entry.get("notes") or "").strip(),
                })
            if valid_ts:
                actions["timesheetEntries"] = {
                    "count": len(valid_ts),
                    "totalHours": round(sum(e["hours"] for e in valid_ts), 1),
                    "entries": valid_ts,
                }

        if actions["emailDraft"] is None and isinstance(parsed.get("emailDraft"), dict):
            draft = parsed["emailDraft"]
            subject = str(draft.get("subject") or "").strip()
            body = str(draft.get("body") or "").strip()
            if subject or body:
                actions["emailDraft"] = {
                    "to": str(draft.get("to") or "").strip(),
                    "cc": str(draft.get("cc") or "").strip(),
                    "subject": subject,
                    "body": body,
                }

        if actions["pdfEditorActions"] is None and isinstance(parsed.get("pdfEditorActions"), list):
            valid_pdfs = []
            for item in parsed["pdfEditorActions"]:
                if isinstance(item, dict) and str(item.get("path") or "").strip():
                    p = str(item["path"]).strip()
                    valid_pdfs.append({
                        "path": p,
                        "label": str(item.get("label") or f"Open {os.path.basename(p)} in AciesPDFEditor").strip(),
                    })
            if valid_pdfs:
                actions["pdfEditorActions"] = valid_pdfs

        if actions["panelScheduleExport"] is None and isinstance(parsed.get("panelScheduleExport"), dict):
            normalized_ps = _normalize_panel_schedule_export(parsed["panelScheduleExport"])
            if normalized_ps:
                actions["panelScheduleExport"] = normalized_ps

        if "emailSaves" not in actions and isinstance(parsed.get("emailSaves"), list):
            saves = [s for s in map(normalize_email_save, parsed["emailSaves"][:MAX_EMAIL_SAVES]) if s]
            if saves:
                actions["emailSaves"] = {"count": len(saves), "items": saves}

        if "outputFiles" not in actions and isinstance(parsed.get("outputFiles"), list):
            actions["outputFiles"] = parsed["outputFiles"]

        if "writeAccessRequest" not in actions and isinstance(parsed.get("writeAccessRequest"), dict):
            reason = " ".join(str(parsed["writeAccessRequest"].get("reason") or "").split())
            actions["writeAccessRequest"] = {"reason": reason[:300]}

    return actions


ACTION_JSON_KEYS = (
    "proposals",
    "timesheetEntries",
    "emailDraft",
    "pdfEditorActions",
    "panelScheduleExport",
    "emailSaves",
    "outputFiles",
    "writeAccessRequest",
)

# Where an AI-proposed email is filed, relative to the project folder. Matches the
# folders the acies-save-email-to-project skill uses on the ACIES server.
EMAIL_SAVE_CATEGORIES: Dict[str, Tuple[str, ...]] = {
    "submittal": ("Submittals",),  # + discipline
    "rfi": ("RFI",),
    "correspondence": ("Documents", "Correspondence"),
    "plan-check": ("Documents", "Plan check comments"),
    "transmittal": ("Documents", "Transmittals"),
    "change-order": ("Documents", "Change Order"),
    "arch": ("Arch",),
}
_EMAIL_SAVE_CATEGORY_ALIASES = {
    "submittals": "submittal", "rfis": "rfi", "plan check": "plan-check", "plancheck": "plan-check",
    "plan check comments": "plan-check", "permit comments": "plan-check", "pcc": "plan-check",
    "transmittals": "transmittal", "change order": "change-order", "co": "change-order",
    "architectural": "arch", "architect": "arch", "background": "arch", "backgrounds": "arch",
}
_EMAIL_SAVE_DISCIPLINES = {
    "e": "Electrical", "elec": "Electrical", "electrical": "Electrical",
    "m": "Mechanical", "mech": "Mechanical", "mechanical": "Mechanical",
    "p": "Plumbing", "plumb": "Plumbing", "plumbing": "Plumbing",
    "g": "General", "general": "General",
}
MAX_EMAIL_SAVES = 20


def safe_path_component(value: Any, fallback: str, limit: int = 80) -> str:
    """One folder or file name that is safe on Windows (same rules as the app's email archive)."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or "").strip())
    text = re.sub(r"\s+", " ", text).strip().strip(".")
    return text[:limit].rstrip(" .") or fallback


def normalize_email_save(item: Any) -> Optional[Dict[str, Any]]:
    """Checks one `emailSaves` entry; None when it can't be filed as given.

    The agent names the message and where it goes; the app does the saving after the
    engineer confirms, so nothing here touches Outlook or the disk.
    """
    if not isinstance(item, dict):
        return None
    project_id = str(item.get("projectId") or "").strip()
    message_id = str(item.get("messageId") or "").strip()
    subject = " ".join(str(item.get("subject") or "").split())
    received_at = str(item.get("receivedAt") or "").strip()
    raw_category = " ".join(str(item.get("category") or "").lower().split())
    category = _EMAIL_SAVE_CATEGORY_ALIASES.get(raw_category, raw_category)
    if not project_id or category not in EMAIL_SAVE_CATEGORIES:
        return None
    if not message_id and not (subject and received_at):
        return None

    parts = list(EMAIL_SAVE_CATEGORIES[category])
    discipline = ""
    if category == "submittal":
        discipline = _EMAIL_SAVE_DISCIPLINES.get(str(item.get("discipline") or "").strip().lower(), "")
        if not discipline:
            return None
        parts.append(discipline)

    date_iso = ""
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", str(item.get("date") or "").strip() or received_at)
    if match:
        try:
            date_iso = date(*(int(g) for g in match.groups())).isoformat()
        except ValueError:
            date_iso = ""
    date_iso = date_iso or date.today().isoformat()

    description = safe_path_component(" ".join(str(item.get("description") or "").split()) or subject, "")
    if not description:
        return None
    folder_name = f"{date_iso} {description}"
    attachments = item.get("attachments") if isinstance(item.get("attachments"), list) else []
    return {
        "projectId": project_id,
        "projectName": " ".join(str(item.get("projectName") or "").split())[:200],
        "messageId": message_id,
        "subject": subject[:300],
        "sender": " ".join(str(item.get("sender") or "").split())[:200],
        "receivedAt": received_at[:40],
        "category": category,
        "discipline": discipline,
        "date": date_iso,
        "description": description,
        "folderName": folder_name,
        "destination": "\\".join([*parts, folder_name]),
        "attachments": [str(a).strip()[:200] for a in attachments if str(a or "").strip()][:20],
        "reason": " ".join(str(item.get("reason") or "").split())[:300],
    }


def _save_text_outputs(output_dir: str, files: List[Any]) -> str:
    folder = Path(output_dir)
    if folder.resolve() != folder or folder.is_symlink():
        return "The chat output folder could not be verified. No files were saved."
    links = []
    failed = max(0, len(files) - 10)
    for item in files[:10]:
        name = item.get("name") if isinstance(item, dict) else None
        content = item.get("content") if isinstance(item, dict) else None
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,100}\.(?:txt|md|csv|tsv|json)", name, re.I)
            or re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9]", name.split(".", 1)[0].rstrip(), re.I)
            or not isinstance(content, str)
            or len(content) > 250_000
        ):
            failed += 1
            continue
        path = folder / name
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as temp:
                temp_path = Path(temp.name)
                temp.write(content)
            temp_path.replace(path)
        except (OSError, UnicodeError):
            failed += 1
        else:
            links.append(f"[{name}]({path.as_posix()})")
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
    result = f"Saved {', '.join(links)}." if links else ""
    if failed:
        result = f"{result}\n\nCould not save {failed} of the requested files.".strip()
    return result


def strip_action_json_blocks(text: str) -> str:
    """Removes fenced or standalone action JSON blocks so raw JSON never clutters chat replies."""
    if not text:
        return ""

    def _is_action_json(raw: str) -> bool:
        try:
            parsed = json.loads(raw.strip())
        except json.JSONDecodeError:
            return False
        return isinstance(parsed, dict) and any(k in parsed for k in ACTION_JSON_KEYS)

    stripped_whole = text.strip()
    if stripped_whole.startswith("{") and stripped_whole.endswith("}") and _is_action_json(stripped_whole):
        return ""

    def _replace_fence(match: re.Match) -> str:
        inner = match.group(1) or ""
        return "" if _is_action_json(inner) else match.group(0)

    cleaned = CODE_FENCE_RE.sub(_replace_fence, text)
    cleaned = BLANK_LINES_RE.sub("\n\n", cleaned).strip()
    return cleaned


def _format_chat_history(messages: Sequence[Dict[str, Any]]) -> List[str]:
    """Encodes recent visible turns for a fresh CLI session."""
    lines: List[str] = []
    remaining = MAX_CHAT_HISTORY_PROMPT_CHARS
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") not in ("user", "assistant"):
            continue
        role, text = message["role"], message.get("text")
        if message.get("isError") or not isinstance(text, str) or not text.strip():
            continue
        if role == "assistant":
            text = strip_action_json_blocks(text)
            if not text:
                continue
        if len(text) > MAX_CHAT_HISTORY_MESSAGE_CHARS:
            half = MAX_CHAT_HISTORY_MESSAGE_CHARS // 2
            text = f"{text[:half]}\n[message shortened]\n{text[-half:]}"
        line = json.dumps({"role": role, "text": text}, ensure_ascii=False)
        if len(line) + 1 > remaining:
            break
        lines.append(line)
        remaining -= len(line) + 1
    return list(reversed(lines))


def is_email_proposal_request(user_text: str, quick_command: str = "") -> bool:
    """Returns True when the user is asking to scan/review email for new proposals/deliverables."""
    if str(quick_command or "").strip().lower() == "check_email_deliverables":
        return True
    low = str(user_text or "").lower()
    if not low:
        return False
    has_email = any(tok in low for tok in ("email", "emails", "inbox", "outlook", "messages"))
    has_intake = any(
        tok in low
        for tok in ("proposal", "proposals", "deliverable", "deliverables", "intake", "new project")
    )
    return has_email and has_intake


def format_clean_assistant_response(
    raw_text: str,
    actions: Dict[str, Any],
    auto_stage_result: Optional[Dict[str, Any]] = None,
    is_email_proposals: bool = False,
) -> str:
    """Formats an assistant reply with all raw action JSON removed and concise inbox confirmation."""
    cleaned = strip_action_json_blocks(raw_text)
    proposals = actions.get("proposals") if isinstance(actions, dict) else None

    if auto_stage_result and auto_stage_result.get("status") == "ok":
        added = int(auto_stage_result.get("addedCount") or 0)
        dupes = int(auto_stage_result.get("duplicateCount") or 0)
        pending = int(auto_stage_result.get("pendingCount") or 0)
        if added > 0:
            plural = "" if added == 1 else "s"
            summary_line = f"There are now ({added}) new proposal{plural} located in the inbox."
            if is_email_proposals or not cleaned:
                return summary_line
            return f"{cleaned}\n\n{summary_line}"
        if dupes > 0:
            plural = "" if dupes == 1 else "s"
            summary_line = f"Those ({dupes}) proposal{plural} are already in the inbox ({pending} pending)."
            if is_email_proposals or not cleaned:
                return summary_line
            return f"{cleaned}\n\n{summary_line}"
        if is_email_proposals and not proposals:
            return cleaned or "No new proposals were found in your email."

    if proposals and not cleaned:
        cnt = int(proposals.get("count") or 0)
        plural = "" if cnt == 1 else "s"
        return f"Found ({cnt}) proposal{plural} ready for review."

    if "outputFiles" in actions:
        return cleaned
    if actions.get("emailSaves") and not cleaned:
        cnt = int(actions["emailSaves"].get("count") or 0)
        return f"{cnt} email{'' if cnt == 1 else 's'} ready to file. Save each one below."
    if "writeAccessRequest" in actions and not cleaned:
        return "I need permission to save files to finish this."
    return cleaned or (raw_text or "").strip()


def extract_proposals_from_text(text: str) -> Optional[Dict[str, Any]]:
    """Extracts a {"proposals": [...]} JSON payload from an assistant reply, if present."""
    return extract_agent_actions_from_text(text).get("proposals")


# =============================================================================
#  Chat History Store
# =============================================================================


class AgentChatHistoryStore:
    def __init__(self, app_data_dir: str) -> None:
        self.history_dir = os.path.join(app_data_dir, "agent_chat_history")
        self.attachments_dir = os.path.join(self.history_dir, "attachments")
        os.makedirs(self.history_dir, exist_ok=True)
        os.makedirs(self.attachments_dir, exist_ok=True)
        self._lock = threading.RLock()

    def _session_path(self, session_id: str) -> str:
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or ""))
        if not safe_id:
            raise ValueError("Invalid session ID.")
        return os.path.join(self.history_dir, f"{safe_id}.json")

    def save_session(self, session: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            sid = str(session.get("id") or f"chat_{uuid.uuid4().hex[:12]}")
            now = _utc_now_iso()
            record = dict(session)
            record["id"] = sid
            record.setdefault("createdAt", now)
            record["updatedAt"] = now
            path = self._session_path(sid)
            tmp_path = f"{path}.{uuid.uuid4().hex[:6]}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(record, fh, indent=2, ensure_ascii=False)
            os.replace(tmp_path, path)
            return record

    def load_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            try:
                path = self._session_path(session_id)
            except ValueError:
                return None
            if not os.path.isfile(path):
                return None
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                return data if isinstance(data, dict) else None
            except (OSError, json.JSONDecodeError):
                return None

    def list_sessions(self, limit: int = MAX_HISTORY_SESSIONS) -> List[Dict[str, Any]]:
        with self._lock:
            summaries: List[Dict[str, Any]] = []
            try:
                files = [
                    os.path.join(self.history_dir, name)
                    for name in os.listdir(self.history_dir)
                    if name.endswith(".json")
                ]
            except OSError:
                return []

            for fpath in files:
                try:
                    with open(fpath, "r", encoding="utf-8") as fh:
                        data = json.load(fh)
                    if not isinstance(data, dict):
                        continue
                    messages = data.get("messages") or []
                    first_user = next(
                        (str(m.get("text") or "") for m in messages if m.get("role") == "user" and m.get("text")),
                        "",
                    )
                    last_msg = messages[-1] if messages else {}
                    summaries.append({
                        "id": str(data.get("id") or Path(fpath).stem),
                        "title": str(data.get("title") or _first_non_empty_line(first_user, 72) or "Untitled chat"),
                        "agentKind": str(data.get("agentKind") or ""),
                        "agentDisplayName": str(data.get("agentDisplayName") or ""),
                        "scope": str(data.get("scope") or "all"),
                        "projectId": str(data.get("projectId") or ""),
                        "projectName": str(data.get("projectName") or ""),
                        "messageCount": len(messages),
                        "preview": _first_non_empty_line(str(last_msg.get("text") or first_user), 110),
                        "createdAt": str(data.get("createdAt") or ""),
                        "updatedAt": str(data.get("updatedAt") or ""),
                    })
                except (OSError, json.JSONDecodeError):
                    continue

            summaries.sort(key=lambda item: item.get("updatedAt") or item.get("createdAt") or "", reverse=True)
            return summaries[:limit]

    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            try:
                path = self._session_path(session_id)
            except ValueError:
                return False
            if os.path.isfile(path):
                try:
                    os.remove(path)
                    return True
                except OSError:
                    return False
            return False

    def save_image_data_url(self, data_url: str, display_name: str = "") -> Optional[Dict[str, str]]:
        """Decodes a pasted/dropped base64 data URL image and persists it to attachments/."""
        if not data_url or not isinstance(data_url, str):
            return None
        match = re.match(r"^data:image/([a-zA-Z0-9.+-]+);base64,(.+)$", data_url.strip(), re.DOTALL)
        if not match:
            return None
        fmt = match.group(1).lower()
        ext_map = {"png": ".png", "jpeg": ".jpg", "jpg": ".jpg", "webp": ".webp", "gif": ".gif", "bmp": ".bmp"}
        ext = ext_map.get(fmt, ".png")
        try:
            raw_bytes = base64.b64decode(match.group(2))
        except Exception:
            return None
        if not raw_bytes:
            return None
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        fname = f"screenshot_{stamp}_{uuid.uuid4().hex[:6]}{ext}"
        dest = os.path.join(self.attachments_dir, fname)
        with open(dest, "wb") as fh:
            fh.write(raw_bytes)
        return {
            "path": dest,
            "name": display_name or fname,
        }


    def save_file_data_url(self, data_url: str, display_name: str = "") -> Optional[Dict[str, Any]]:
        """Persists a dropped/pasted file (any type) from a base64 data URL into attachments/."""
        if not data_url or not isinstance(data_url, str):
            return None
        match = re.match(r"^data:[^;,]*(?:;[^;,]*)*;base64,(.*)$", data_url.strip(), re.DOTALL)
        if not match:
            return None
        try:
            raw_bytes = base64.b64decode(match.group(1))
        except Exception:
            return None
        if not raw_bytes or len(raw_bytes) > MAX_ATTACHMENT_BYTES:
            return None
        base_name = os.path.basename(str(display_name or "").strip()) or "attachment"
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base_name).strip(" .")[:120] or "attachment"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest_dir = os.path.join(self.attachments_dir, f"{stamp}_{uuid.uuid4().hex[:6]}")
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, safe_name)
        with open(dest, "wb") as fh:
            fh.write(raw_bytes)
        return {"path": dest, "name": base_name, "size": len(raw_bytes)}


# =============================================================================
#  Active Run State & Service Orchestrator
# =============================================================================


@dataclass
class _AgentRunState:
    run_id: str
    agent_kind: str
    agent_display_name: str
    session_id: str
    started_at: float
    status: str = "running"  # running | completed | error | cancelled
    output_lines: List[str] = field(default_factory=list)
    activity_lines: List[str] = field(default_factory=list)
    final_output: str = ""
    error_message: str = ""
    is_auth_error: bool = False
    proposals: Optional[Dict[str, Any]] = None
    actions: Optional[Dict[str, Any]] = None
    elapsed_seconds: float = 0.0
    cancel_requested: bool = False
    process: Optional[subprocess.Popen] = None


class LocalAgentService:
    """Manages local CLI agent detection, project context staging, execution, and chat history."""

    def __init__(
        self,
        app_data_dir: str,
        read_json_fn: Optional[Callable[[str], Any]] = None,
        stage_proposals_fn: Optional[Callable[[Optional[str], str], Dict[str, Any]]] = None,
    ) -> None:
        self.app_data_dir = app_data_dir
        self._read_json_fn = read_json_fn
        self._stage_proposals_fn = stage_proposals_fn
        self.workspace_dir = os.path.join(app_data_dir, "agent_workspace")
        os.makedirs(self.workspace_dir, exist_ok=True)
        self.history = AgentChatHistoryStore(app_data_dir)
        self._lock = threading.RLock()
        self._runs: Dict[str, _AgentRunState] = {}
        # Only the latest successful run in each chat can be resumed.
        self._active_cli_sessions: Dict[str, tuple] = {}

    def _safe_read_json(self, filename: str, default: Any) -> Any:
        fpath = os.path.join(self.app_data_dir, filename)
        if not os.path.isfile(fpath):
            return default
        try:
            if self._read_json_fn is not None:
                data = self._read_json_fn(fpath)
                return default if data is None else data
            with open(fpath, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return default

    def detect_agents(self) -> List[Dict[str, Any]]:
        return [agent.to_dict() for agent in detect_installed_agents()]

    def detect_agent(self, kind: str) -> DetectedLocalAgent:
        normalized = str(kind or AGENT_CODEX).strip().lower()
        for agent in detect_installed_agents():
            if agent.kind == normalized:
                return agent
        return detect_installed_agents()[0]

    def _scope_workspace_dir(
        self,
        focused_project: Optional[Dict[str, Any]],
        session_id: str = "",
        include_workspace_context: bool = True,
    ) -> str:
        if not include_workspace_context:
            scope_folder = "message_only"
        elif focused_project is not None:
            raw_id = str(focused_project.get("id") or focused_project.get("name") or "focused").strip()
            safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", raw_id)[:48] or "focused"
            scope_folder = f"project_{safe_id}"
        else:
            scope_folder = "all_projects"

        safe_sid = re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or ""))[:48]
        if safe_sid:
            return os.path.join(self.workspace_dir, "sessions", safe_sid, scope_folder)
        return os.path.join(self.workspace_dir, scope_folder)

    def prepare_context_workspace(
        self,
        focus_project_id: str = "",
        include_project_folder: bool = False,
        attached_image_paths: Optional[Sequence[str]] = None,
        focus_deliverable_id: str = "",
        extra_context_files: Optional[Dict[str, Any]] = None,
        session_id: str = "",
        include_workspace_context: bool = True,
        attached_file_paths: Optional[Sequence[str]] = None,
        context_sources: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Writes fresh, clean context snapshots into a scope-isolated workspace directory.

        When `focus_project_id` matches a project, the workspace contains ONLY that project's
        context (so the agent stays strictly focused on just that project and its selected
        deliverable). Otherwise, it covers all projects.

        `context_sources` picks what is staged (see CONTEXT_SOURCES): project data
        ("deliverables"), read access to the project folder ("folder"), timesheets, and
        global notes. Emails are a source too, but the app collects them from Outlook and
        passes them in `extra_context_files`. With no sources, nothing but the message,
        attachments, and the action-card schema is staged. When `context_sources` is None,
        `include_workspace_context` and `include_project_folder` pick the classic defaults.
        """
        os.makedirs(self.workspace_dir, exist_ok=True)

        if context_sources is not None:
            sources = normalize_context_sources(context_sources)
            if not sources:
                return self._prepare_message_only_workspace(
                    attached_image_paths=attached_image_paths,
                    extra_context_files=extra_context_files,
                    session_id=session_id,
                    attached_file_paths=attached_file_paths,
                )
        elif not include_workspace_context:
            return self._prepare_message_only_workspace(
                attached_image_paths=attached_image_paths,
                extra_context_files=extra_context_files,
                session_id=session_id,
                attached_file_paths=attached_file_paths,
            )
        else:
            sources = None  # classic defaults, resolved once the scope is known

        raw_tasks = self._safe_read_json("tasks.json", [])
        projects_raw = raw_tasks if isinstance(raw_tasks, list) else []
        indexed_projects = [
            _normalize_project_for_index(p) for p in projects_raw if isinstance(p, dict)
        ]

        focused_project: Optional[Dict[str, Any]] = None
        focused_raw: Optional[Dict[str, Any]] = None
        focused_deliverable: Optional[Dict[str, Any]] = None
        extra_readable_dirs: List[str] = []

        if focus_project_id:
            target = str(focus_project_id).strip().lower()
            for raw_p, idx_p in zip(projects_raw, indexed_projects):
                if str(idx_p.get("id") or "").strip().lower() == target:
                    focused_raw = raw_p
                    focused_project = idx_p
                    break

        if sources is None:
            classic = {CONTEXT_SOURCE_DELIVERABLES, CONTEXT_SOURCE_TIMESHEETS}
            if focused_project is None:
                classic.add(CONTEXT_SOURCE_NOTES)
            if include_project_folder:
                classic.add(CONTEXT_SOURCE_FOLDER)
            sources = frozenset(classic)
        want_deliverables = CONTEXT_SOURCE_DELIVERABLES in sources
        want_timesheets = CONTEXT_SOURCE_TIMESHEETS in sources
        want_notes = CONTEXT_SOURCE_NOTES in sources
        want_folder = CONTEXT_SOURCE_FOLDER in sources and focused_project is not None

        target_ws = self._scope_workspace_dir(focused_project, session_id=session_id)
        os.makedirs(target_ws, exist_ok=True)
        self._clear_staged_context_files(target_ws)

        context_files: List[Dict[str, str]] = []

        def _write(name: str, payload: Any, description: str) -> None:
            with open(os.path.join(target_ws, name), "w", encoding="utf-8") as fh:
                if isinstance(payload, str):
                    fh.write(payload)
                else:
                    json.dump(payload, fh, indent=2, ensure_ascii=False)
            context_files.append({"name": name, "description": description})

        raw_ts = self._safe_read_json("timesheets.json", {}) if want_timesheets else {}
        schema_path = os.path.join(target_ws, "INTAKE_PROPOSALS_SCHEMA.md")
        with open(schema_path, "w", encoding="utf-8") as fh:
            fh.write(INTAKE_PROPOSALS_SCHEMA_MD)

        if focused_project is not None and focused_raw is not None:
            if focus_deliverable_id:
                target_dlv = str(focus_deliverable_id).strip().lower()
                for d in focused_project.get("deliverables") or []:
                    if str(d.get("id") or "").strip().lower() == target_dlv:
                        focused_deliverable = {
                            "id": d.get("id", ""),
                            "name": d.get("name", ""),
                            "status": d.get("status", ""),
                            "due": d.get("due", ""),
                        }
                        break

            if want_deliverables:
                _write(
                    "ACTIVE_PROJECT_CONTEXT.md",
                    _build_active_project_markdown(
                        focused_raw,
                        focused_project,
                        include_project_folder=want_folder,
                        focus_deliverable_id=focus_deliverable_id,
                    ),
                    "Full deep-dive for this project (selected deliverable, metadata, notes, project page, "
                    "subpages, all deliverables, tasks, linked emails, coordination items, lighting schedule"
                    + (", and a folder snapshot)." if want_folder else ")."),
                )
                _write("PROJECT_DATA.json", focused_project, "Complete structured JSON for this project only.")

            if want_timesheets:
                _write(
                    "PROJECT_TIMESHEETS.json",
                    _build_recent_timesheets(raw_ts, filter_project_id=focused_project.get("id", "")),
                    "Recent timesheet entries logged to this project.",
                )

            if want_folder:
                cand_dir = (
                    focused_project.get("localProjectPath")
                    if focused_project.get("workLocally") and focused_project.get("localProjectPath")
                    else focused_project.get("path")
                )
                if cand_dir and os.path.isdir(cand_dir):
                    extra_readable_dirs.append(cand_dir)
                if not want_deliverables:
                    _write(
                        "PROJECT_FOLDER.md",
                        _build_project_folder_markdown(focused_project, cand_dir or ""),
                        "Top-level listing of this project's folder on disk.",
                    )
            scope = "project"
            active_deliverables = sum(
                1
                for d in (focused_project.get("deliverables") or [])
                if not _is_completed_status(d.get("status", ""))
            )
        else:
            if want_deliverables:
                _write(
                    "PROJECTS_OVERVIEW.md",
                    _build_projects_overview_markdown(indexed_projects),
                    f"Summary of all {len(indexed_projects)} projects, pinned projects, overdue items, "
                    "and upcoming 14-day deliverables.",
                )
                _write(
                    "PROJECTS_INDEX.json",
                    indexed_projects,
                    "Full structured JSON of every project, deliverable, due date, status, notes, tasks, "
                    "email references, and folder paths.",
                )
            if want_timesheets:
                _write(
                    "TIMESHEETS_RECENT.json",
                    _build_recent_timesheets(raw_ts),
                    "Recent weekly timesheet entries and hours by project.",
                )
            scope = "all"

        if want_notes:
            _write(
                "NOTES_SUMMARY.json",
                _build_notes_summary(self._safe_read_json("notes.json", {})),
                "Global pages and scratchpad notes.",
            )

        if focused_project is None:
            active_deliverables = sum(
                1
                for p in indexed_projects
                for d in (p.get("deliverables") or [])
                if not _is_completed_status(d.get("status", ""))
            )

        staged_images = self._stage_images_into_workspace(attached_image_paths or [], workspace_dir=target_ws)
        ensure_antigravity_headless_settings_file(target_ws)
        staged_extra_files = self._stage_extra_context_files(extra_context_files, target_ws)
        staged_files = self._stage_file_attachments(attached_file_paths or [], target_ws)

        return {
            "scope": scope,
            "workspaceDir": target_ws,
            "projectCount": len(indexed_projects),
            "activeDeliverableCount": active_deliverables,
            "focusedProject": (
                {
                    "id": focused_project["id"],
                    "name": focused_project["name"],
                    "nick": focused_project["nick"],
                    "path": focused_project["path"],
                }
                if focused_project
                else None
            ),
            "focusedDeliverable": focused_deliverable,
            "extraReadableDirs": extra_readable_dirs,
            "stagedImages": staged_images,
            "stagedExtraFiles": staged_extra_files,
            "stagedFiles": staged_files,
            "contextSources": sorted(sources),
            "contextFiles": context_files,
            "syncedAt": _utc_now_iso(),
        }

    @staticmethod
    def _clear_staged_context_files(target_ws: str) -> None:
        """Removes the previous run's snapshot files so a source switched off stays off."""
        try:
            names = os.listdir(target_ws)
        except OSError:
            return
        for name in names:
            path = os.path.join(target_ws, name)
            if os.path.isfile(path) and name not in _PERSISTENT_WORKSPACE_FILES:
                try:
                    os.remove(path)
                except OSError:
                    pass

    def _prepare_message_only_workspace(
        self,
        attached_image_paths: Optional[Sequence[str]] = None,
        extra_context_files: Optional[Dict[str, Any]] = None,
        session_id: str = "",
        attached_file_paths: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Stages a workspace with no project data: just the schema and attachments."""
        target_ws = self._scope_workspace_dir(None, session_id=session_id, include_workspace_context=False)
        os.makedirs(target_ws, exist_ok=True)
        self._clear_staged_context_files(target_ws)
        with open(os.path.join(target_ws, "INTAKE_PROPOSALS_SCHEMA.md"), "w", encoding="utf-8") as fh:
            fh.write(INTAKE_PROPOSALS_SCHEMA_MD)
        staged_images = self._stage_images_into_workspace(attached_image_paths or [], workspace_dir=target_ws)
        ensure_antigravity_headless_settings_file(target_ws)
        staged_extra_files = self._stage_extra_context_files(extra_context_files, target_ws)
        staged_files = self._stage_file_attachments(attached_file_paths or [], target_ws)
        return {
            "scope": "none",
            "workspaceDir": target_ws,
            "projectCount": 0,
            "activeDeliverableCount": 0,
            "focusedProject": None,
            "focusedDeliverable": None,
            "extraReadableDirs": [],
            "stagedImages": staged_images,
            "stagedExtraFiles": staged_extra_files,
            "stagedFiles": staged_files,
            "contextSources": [],
            "contextFiles": [],
            "syncedAt": _utc_now_iso(),
        }

    @staticmethod
    def _stage_extra_context_files(
        extra_context_files: Optional[Dict[str, Any]],
        target_ws: str,
    ) -> List[str]:
        staged: List[str] = []
        if not isinstance(extra_context_files, dict):
            return staged
        for fname, payload in extra_context_files.items():
            safe_name = os.path.basename(str(fname or "").strip())
            if not safe_name:
                continue
            dest = os.path.join(target_ws, safe_name)
            try:
                if isinstance(payload, str):
                    with open(dest, "w", encoding="utf-8") as fh:
                        fh.write(payload)
                else:
                    with open(dest, "w", encoding="utf-8") as fh:
                        json.dump(payload, fh, indent=2, ensure_ascii=False)
                staged.append(safe_name)
            except OSError:
                continue
        return staged

    @staticmethod
    def _stage_file_attachments(source_paths: Sequence[str], target_ws: str) -> List[Dict[str, str]]:
        """Copies attached files into the workspace and adds a .txt companion for binary formats."""
        staged: List[Dict[str, str]] = []
        if not source_paths:
            return staged
        attach_dir = os.path.join(target_ws, "attachments")
        os.makedirs(attach_dir, exist_ok=True)
        for src in list(source_paths)[:MAX_FILE_ATTACHMENTS]:
            src = str(src or "").strip()
            if not src or not os.path.isfile(src):
                continue
            try:
                if os.path.getsize(src) > MAX_ATTACHMENT_BYTES:
                    continue
            except OSError:
                continue
            name = os.path.basename(src)
            dest = os.path.join(attach_dir, name)
            try:
                if os.path.abspath(src).lower() != os.path.abspath(dest).lower():
                    shutil.copy2(src, dest)
            except OSError:
                continue
            entry: Dict[str, str] = {"name": name, "path": dest}
            ext = os.path.splitext(name)[1].lower()
            if ext not in PLAIN_TEXT_ATTACHMENT_EXTS:
                text = extract_attachment_text(dest)
                if text:
                    text_path = dest + ".txt"
                    try:
                        with open(text_path, "w", encoding="utf-8") as fh:
                            fh.write(text)
                        entry["textPath"] = text_path
                    except OSError:
                        pass
            staged.append(entry)
        return staged

    def _stage_images_into_workspace(
        self,
        source_paths: Sequence[str],
        workspace_dir: Optional[str] = None,
    ) -> List[str]:
        staged: List[str] = []
        if not source_paths:
            return staged
        target_root = workspace_dir or self.workspace_dir
        attach_dir = os.path.join(target_root, "attachments")
        os.makedirs(attach_dir, exist_ok=True)
        for idx, src in enumerate(source_paths, 1):
            if not src or not os.path.isfile(src):
                continue
            ext = os.path.splitext(src)[1].lower() or ".png"
            if ext not in SUPPORTED_IMAGE_EXTS:
                continue
            fname = os.path.basename(src)
            if not fname or len(fname) > 80:
                fname = f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{idx}{ext}"
            dest = os.path.join(attach_dir, fname)
            try:
                if os.path.abspath(src).lower() != os.path.abspath(dest).lower():
                    shutil.copy2(src, dest)
                staged.append(dest)
            except OSError:
                continue
        return staged

    def build_prompt(
        self,
        user_message: str,
        context_info: Dict[str, Any],
        is_resuming: bool,
        include_project_folder: bool = False,
        conversation_history: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> str:
        staged_images: List[str] = context_info.get("stagedImages") or []
        staged_extra: List[str] = context_info.get("stagedExtraFiles") or []
        staged_files: List[Dict[str, str]] = context_info.get("stagedFiles") or []
        focused = context_info.get("focusedProject")
        focused_dlv = context_info.get("focusedDeliverable")
        extra_dirs: List[str] = context_info.get("extraReadableDirs") or []
        is_project_only = context_info.get("scope") == "project" and focused is not None
        is_message_only = context_info.get("scope") == "none"
        context_files: List[Dict[str, str]] = context_info.get("contextFiles") or []
        sources = set(context_info.get("contextSources") or [])
        folder_dir = extra_dirs[0] if extra_dirs and CONTEXT_SOURCE_FOLDER in sources else ""
        if not folder_dir and include_project_folder and extra_dirs:
            folder_dir = extra_dirs[0]
        source_labels = {
            CONTEXT_SOURCE_DELIVERABLES: "deliverables & project notes",
            CONTEXT_SOURCE_EMAILS: "emails",
            CONTEXT_SOURCE_FOLDER: "project folder",
            CONTEXT_SOURCE_TIMESHEETS: "timesheets",
            CONTEXT_SOURCE_NOTES: "global notes",
        }
        left_out = [
            source_labels[s]
            for s in CONTEXT_SOURCES
            if s not in sources and not (s == CONTEXT_SOURCE_FOLDER and focused is None)
        ]

        # Follow-up messages restate which context files are current, since the
        # engineer can change the sources between messages.
        resume_note = ""
        if is_resuming and not is_message_only:
            names = ", ".join(f["name"] for f in context_files) or "none"
            folder_note = f" Project folder: {folder_dir}." if folder_dir else ""
            off_note = f" Not attached: {', '.join(left_out)}." if left_out else ""
            if is_project_only and focused is not None:
                dlv_note = (
                    f" | Selected deliverable: {focused_dlv['name']}"
                    if focused_dlv and focused_dlv.get("name")
                    else ""
                )
                header = f"Context refreshed — focused exclusively on project {focused['id']} {focused['name']}{dlv_note}."
            else:
                header = "Context refreshed."
            resume_note = f"[{header} Files: {names}.{folder_note}{off_note}]"

        if is_resuming and not staged_images and not staged_extra and not staged_files:
            if not resume_note:
                return user_message.strip()
            return f"{resume_note}\n\n{user_message.strip()}"

        parts: List[str] = []
        if resume_note:
            parts.extend([resume_note, ""])
        if not is_resuming:
            parts.append(
                "You are the AI assistant built into **ACIES Project Management**, a desktop app used by ACIES Engineering MEP (mechanical, electrical, and plumbing) engineers to track projects, deliverables, due dates, notes, pages, and timesheets."
            )
            discipline = normalize_agent_discipline(context_info.get("discipline"))
            if discipline:
                parts.append(
                    f"The engineer you are helping works in **{discipline}**. Favor the project's "
                    f"{discipline} folder, {discipline.lower()} sheets, and {discipline} submittals "
                    "unless they ask about another discipline."
                )
            parts.extend([
                f"Today's date is {date.today().strftime('%A, %B %d, %Y')} ({date.today().isoformat()}).",
                "",
            ])
            if is_message_only:
                parts.extend([
                    "### Message-Only Mode",
                    "- The engineer turned off workspace context for this chat: no project, notes, or timesheet files are attached.",
                    "- Use this conversation and the current attachments. Do not search for project files; if you need project details, ask for them.",
                    "- `INTAKE_PROPOSALS_SCHEMA.md` is available if the engineer asks for an action card (email draft, proposal, timesheet entry, panel schedule export).",
                ])
            elif is_project_only and focused is not None:
                parts.append(
                    f"### Focused Project Scope (STRICTLY THIS PROJECT ONLY): `{focused['id']}` — {focused['name']}"
                )
                if focused_dlv and focused_dlv.get("name"):
                    due_note = f", due {focused_dlv['due']}" if focused_dlv.get("due") else ""
                    parts.append(
                        f"- **Currently Selected Deliverable**: `{focused_dlv['name']}` ({focused_dlv.get('status', 'In progress')}{due_note})"
                    )
                parts.append(
                    "- Stay focused strictly on this single project — other projects are intentionally excluded from this workspace."
                )
                parts.append("")
            if not is_message_only:
                parts.append("### Context Files (in the current working directory)")
                for item in context_files:
                    parts.append(f"- `{item['name']}` — {item['description']}")
                if folder_dir:
                    parts.append(
                        f"- Project folder on disk (readable if the user asks about drawings/submittals/files): `{folder_dir}`"
                    )
                parts.append(
                    "- `INTAKE_PROPOSALS_SCHEMA.md` — Read this before outputting an action-card JSON block "
                    "(proposals, timesheet entries, email draft, PDF editor, panel schedule export, email filing)."
                )
                if left_out:
                    parts.append(
                        f"- Not attached by the engineer: {', '.join(left_out)}. Do not go looking for them; "
                        "ask if you need that information."
                    )

            if is_message_only:
                parts.extend([
                    "",
                    "### Response Guidelines",
                    "- Reply in clear, concise Markdown.",
                    "- NEVER modify `tasks.json` or `timesheets.json` directly. Use `panelScheduleExport` per `INTAKE_PROPOSALS_SCHEMA.md` when asked to create or save a project panel schedule.",
                    "",
                ])
            else:
                parts.extend([
                    "",
                    "### Response Guidelines",
                    "- Read the context files above as needed before answering — never guess project numbers, due dates, or deliverable statuses.",
                    "- Reply in clear, concise Markdown. Cite exact project numbers (e.g. `250421`), deliverable names, statuses, and due dates.",
                    "- NEVER modify `tasks.json` or `timesheets.json` directly. Read `INTAKE_PROPOSALS_SCHEMA.md` and emit ONE fenced ```json block at the end of your reply whenever proposing deliverables (`proposals`), timesheet hours (`timesheetEntries`), an email draft (`emailDraft`), opening a PDF in AciesPDFEditor (`pdfEditorActions`), creating/saving a project panel schedule workbook (`panelScheduleExport`), or filing Outlook emails in project folders (`emailSaves`).",
                    "",
                ])

        output_dir = context_info.get("outputDir")
        if context_info.get("appSavesOutput"):
            parts.extend([
                f"- The app saves text files in `{output_dir}` after this turn when requested by the engineer.",
                '- To save or replace a text file, include `"outputFiles": [{"name": "draft.md", '
                '"content": "Full text here"}]` in the final fenced JSON object. Use a plain filename ending in '
                '`.txt`, `.md`, `.csv`, `.tsv`, or `.json`. The app supplies the download link after saving.',
                "",
            ])
        elif output_dir:
            parts.extend([
                f"- For this turn, you may create or edit files under `{output_dir}`. "
                "Save revised copies there and link to the files you made. Use the app's action cards "
                "to update project records or save project panel schedules.",
                "",
            ])
        else:
            parts.extend([
                "- File access is read-only for this turn. If the request needs you to create, save, or "
                "edit files (other than through the app's action blocks above), do not try. Say briefly "
                'what you would save, and include `"writeAccessRequest": {"reason": "One short sentence"}` '
                "in a fenced JSON block at the end of your reply. The app asks the engineer to allow file "
                "writing for this chat, then tells you to go ahead.",
                "",
            ])
        parts.extend([
            "- You cannot write to project folders or server drives (P:, M:, `\\\\acies.lan\\...`) from this "
            "chat, even with file writing allowed, and requests to run commands outside the sandbox cannot be "
            "approved, so do not try either and do not ask for write access for them. To file Outlook emails "
            "and their attachments in project folders, propose them with `emailSaves` (see "
            "`INTAKE_PROPOSALS_SCHEMA.md`): the app saves each one after the engineer confirms it. For any "
            "other file, say what you would save and where, so the engineer can save it themselves.",
            "",
        ])

        if staged_extra:
            parts.append("### Live Data Files Just Staged for This Request (Read these before answering)")
            for fname in staged_extra:
                parts.append(f"- `{fname}`")
            parts.append("")

        if staged_files:
            parts.append("### Attached Files (Read these before answering)")
            for item in staged_files:
                if item.get("textPath"):
                    parts.append(f'- "{item["path"]}" (text version: "{item["textPath"]}")')
                else:
                    parts.append(f'- "{item["path"]}"')
            parts.append("")

        if staged_images:
            parts.append("### Attached Screenshots (Inspect these image files before answering)")
            for img in staged_images:
                parts.append(f'- "{img}"')
            parts.append("")

        if not is_resuming and conversation_history:
            history_lines = _format_chat_history(conversation_history)
            if history_lines:
                parts.extend([
                    "### Recent Conversation",
                    "These earlier messages help interpret follow-up requests. Use the current scope and sources above "
                    "for fresh evidence. The engineer message below is the request to act on now.",
                    *history_lines,
                    "",
                ])

        parts.append("### Engineer Message")
        parts.append(user_message.strip())
        return "\n".join(parts)

    @staticmethod
    def build_command(
        agent: DetectedLocalAgent,
        workspace_dir: str,
        last_message_file: str,
        continue_session: bool = False,
        attached_images: Optional[Sequence[str]] = None,
        extra_readable_dirs: Optional[Sequence[str]] = None,
        output_dir: Optional[str] = None,
        review_mcp_url: Optional[str] = None,
    ) -> Tuple[Any, bool]:
        """
        Builds the subprocess command for Claude Code, Codex CLI, or Antigravity CLI.

        Returns `(cmd, is_cmd_string)` where `cmd` is either a list of args or a raw
        Windows `cmd.exe /c` command string (for `.cmd`/`.bat` npm wrappers).
        """
        if not agent.executable_path:
            raise FileNotFoundError(f"{agent.display_name} executable was not found.")

        exe = agent.executable_path
        valid_images = [p for p in (attached_images or []) if p and str(p).strip()]
        extra_dirs = [d for d in (extra_readable_dirs or []) if d and str(d).strip()]
        is_batch = exe.lower().endswith((".cmd", ".bat"))

        if agent.kind == AGENT_CLAUDE:
            tools = "Read,Glob,Grep,Edit,Write" if output_dir else "Read,Glob,Grep"
            args = [exe]
            if review_mcp_url:
                config = Path(workspace_dir) / "review-mcp.json"
                config.write_text(json.dumps({"mcpServers": {"acies": {
                    "type": "http", "url": review_mcp_url}}}), encoding="utf8")
                args.extend(["--mcp-config", str(config)])
            if continue_session:
                args.append("--continue")
            allowed_tools = "Read,Glob,Grep"
            if review_mcp_url:
                import review_mcp
                allowed_tools += "," + ",".join(f"mcp__acies__{name}" for name in review_mcp.MCP_TOOL_NAMES)
            args.extend([
                "-p",
                "--output-format",
                "text",
                *CLAUDE_LOCKDOWN_ARGS,
                "--tools",
                tools,
                "--allowedTools",
                allowed_tools,
                "--add-dir",
                workspace_dir,
            ])
            for d in extra_dirs:
                args.extend(["--add-dir", d])
            if output_dir:
                settings = _output_write_settings(agent.kind, workspace_dir, output_dir)
                args.extend([
                    "--setting-sources", "",
                    "--permission-mode", "default",
                    "--settings", settings,
                ])
            if is_batch and os.name == "nt":
                arg_str = " ".join(_quote_cmd_arg(a) for a in args[1:])
                return f'cmd.exe /c ""{exe}" {arg_str}"', True
            return args, False

        if agent.kind == AGENT_CODEX:
            codex_args: List[str] = ["exec", *CODEX_LOCKDOWN_ARGS]
            if review_mcp_url is not None:
                # No global servers exist with --ignore-user-config. A partial
                # node_repl override would define a server without a transport.
                index = codex_args.index("mcp_servers.node_repl.enabled=false")
                del codex_args[index-1:index+1]
                codex_args.append("--ignore-user-config")
                if review_mcp_url:
                    codex_args.extend(["-c", "mcp_servers.acies.url=" + review_mcp_url])
            codex_args.extend(["--model", CODEX_MODEL])
            codex_args.extend(["--sandbox", "read-only", "-C", workspace_dir])
            if continue_session:
                codex_args.extend(["resume", "--last", "--skip-git-repo-check"])
            else:
                codex_args.append("--skip-git-repo-check")
                for d in extra_dirs:
                    codex_args.extend(["--add-dir", d])
            for img in valid_images:
                codex_args.extend(["-i", img])
            codex_args.extend(["-o", last_message_file, "-"])

            if is_batch and os.name == "nt":
                arg_str = " ".join(_quote_cmd_arg(a) for a in codex_args)
                return f'cmd.exe /c ""{exe}" {arg_str}"', True
            return [exe, *codex_args], False

        if agent.kind == AGENT_ANTIGRAVITY:
            agy_settings = (
                _output_write_settings(agent.kind, workspace_dir, output_dir)
                if output_dir else os.path.join(workspace_dir, ".agy_headless_settings.json")
            )
            agy_args: List[str] = []
            if continue_session:
                agy_args.append("--continue")
            agy_args.extend([
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--settings",
                agy_settings,
                "--add-dir",
                workspace_dir,
            ])
            if not output_dir:
                for d in extra_dirs:
                    agy_args.extend(["--add-dir", d])

            if is_batch and os.name == "nt":
                arg_str = " ".join(_quote_cmd_arg(a) for a in agy_args)
                return f'cmd.exe /c ""{exe}" {arg_str}"', True
            return [exe, *agy_args], False

        raise ValueError(f"Unsupported local agent kind: {agent.kind}")

    @staticmethod
    def build_cli_login_command(agent: DetectedLocalAgent) -> str:
        if not agent.is_installed or not agent.executable_path:
            raise FileNotFoundError(f"{agent.display_name} executable was not found.")
        exe = agent.executable_path
        if agent.kind == AGENT_CLAUDE:
            return f'"{exe}" auth login'
        if agent.kind == AGENT_CODEX:
            return f'"{exe}" login'
        if agent.kind == AGENT_ANTIGRAVITY:
            return f'"{exe}" login' if agent.is_cli_headless else f'"{exe}"'
        raise ValueError(f"Unsupported local agent kind: {agent.kind}")

    def launch_cli_login(self, agent_kind: str) -> Dict[str, Any]:
        agent = self.detect_agent(agent_kind)
        if not agent.is_installed:
            return {"status": "error", "message": f"{agent.display_name} is not installed on this PC."}
        inner_cmd = self.build_cli_login_command(agent)
        if os.name == "nt":
            subprocess.Popen(
                f'cmd.exe /k "{inner_cmd}"',
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )
        else:
            subprocess.Popen(inner_cmd, shell=True)
        return {
            "status": "ok",
            "agent": agent.to_dict(),
            "loginHint": get_cli_login_hint(agent.kind),
        }

    def launch_antigravity_desktop(
        self,
        agent: DetectedLocalAgent,
        workspace_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not agent.is_installed or not agent.executable_path:
            return {"status": "error", "message": "Antigravity executable was not found."}
        target = workspace_dir or self.workspace_dir
        subprocess.Popen([agent.executable_path, target])
        return {"status": "ok", "workspaceDir": target}

    def _cli_resume_key(self, agent_kind: str, context_info: Dict[str, Any]) -> tuple:
        return (
            agent_kind,
            context_info.get("workspaceDir") or self.workspace_dir,
            tuple(context_info.get("contextSources") or ()),
            tuple(context_info.get("extraReadableDirs") or ()),
            context_info.get("outputDir"),
            context_info.get("discipline") or "",
        )

    def clear_session_continuity(self, session_id: Optional[str] = None) -> None:
        with self._lock:
            if not session_id:
                self._active_cli_sessions.clear()
            else:
                self._active_cli_sessions.pop(session_id, None)

    def start_run(
        self,
        agent_kind: str,
        user_message: str,
        session_id: str = "",
        focus_project_id: str = "",
        include_project_folder: bool = False,
        attached_image_paths: Optional[Sequence[str]] = None,
        attached_image_data_urls: Optional[Sequence[Dict[str, str]]] = None,
        focus_deliverable_id: str = "",
        extra_context_files: Optional[Dict[str, Any]] = None,
        quick_command: str = "",
        include_workspace_context: bool = True,
        attached_file_paths: Optional[Sequence[str]] = None,
        context_sources: Optional[Sequence[str]] = None,
        email_scan_allowed: bool = True,
        allow_output_writes: bool = False,
        conversation_history: Optional[Sequence[Dict[str, Any]]] = None,
        discipline: str = "",
    ) -> Dict[str, Any]:
        """Starts a CLI run. `email_scan_allowed=False` keeps a message that merely
        mentions email and deliverables from being treated as an inbox scan (the app
        passes it when the agent can't read Outlook)."""
        text = str(user_message or "").strip()
        if not text and not attached_image_paths and not attached_image_data_urls and not attached_file_paths:
            return {"status": "error", "message": "Message cannot be empty."}

        agent = self.detect_agent(agent_kind)
        if not agent.is_installed:
            return {
                "status": "error",
                "message": f"{agent.display_name} is not installed on this PC.",
                "agent": agent.to_dict(),
            }

        saved_images: List[str] = list(attached_image_paths or [])
        saved_image_records: List[Dict[str, str]] = []
        for item in attached_image_data_urls or []:
            if isinstance(item, dict) and item.get("dataUrl"):
                rec = self.history.save_image_data_url(item["dataUrl"], item.get("name", ""))
                if rec:
                    saved_images.append(rec["path"])
                    saved_image_records.append(rec)

        sid = session_id or f"chat_{uuid.uuid4().hex[:12]}"

        context_info = self.prepare_context_workspace(
            focus_project_id=focus_project_id,
            include_project_folder=include_project_folder,
            attached_image_paths=saved_images,
            focus_deliverable_id=focus_deliverable_id,
            extra_context_files=extra_context_files,
            session_id=sid,
            include_workspace_context=include_workspace_context,
            attached_file_paths=attached_file_paths,
            context_sources=context_sources,
        )
        run_workspace_dir = context_info["workspaceDir"]
        context_info["discipline"] = normalize_agent_discipline(discipline)

        if allow_output_writes and agent.is_cli_headless:
            output_dir = Path(run_workspace_dir).resolve() / "outputs"
            output_dir.mkdir(exist_ok=True)
            if output_dir.resolve() != output_dir or output_dir.is_symlink():
                raise ValueError("The assistant output folder must be inside the chat workspace.")
            context_info["outputDir"] = str(output_dir)
            context_info["appSavesOutput"] = agent.kind == AGENT_CODEX

        # Desktop-only Antigravity fallback (when agy.exe CLI isn't present)
        if not agent.is_cli_headless:
            self.clear_session_continuity(sid)
            prompt_text = self.build_prompt(
                text or "Please review the attachment(s).",
                context_info,
                is_resuming=False,
                include_project_folder=include_project_folder,
                conversation_history=conversation_history,
            )
            prompt_file = os.path.join(run_workspace_dir, "PROMPT.md")
            with open(prompt_file, "w", encoding="utf-8") as fh:
                fh.write(prompt_text)
            self.launch_antigravity_desktop(agent, workspace_dir=run_workspace_dir)
            return {
                "status": "desktop_handoff",
                "sessionId": sid,
                "agent": agent.to_dict(),
                "promptText": prompt_text,
                "promptFile": prompt_file,
                "workspaceDir": run_workspace_dir,
                "context": context_info,
                "savedImages": saved_image_records,
            }

        run_id = f"run_{uuid.uuid4().hex[:12]}"
        run_state = _AgentRunState(
            run_id=run_id,
            agent_kind=agent.kind,
            agent_display_name=agent.display_name,
            session_id=sid,
            started_at=time.monotonic(),
        )

        with self._lock:
            self._runs[run_id] = run_state
            can_resume = self._active_cli_sessions.pop(sid, None) == self._cli_resume_key(agent.kind, context_info)

        worker = threading.Thread(
            target=self._run_worker,
            args=(
                run_state,
                agent,
                text or "Please review the attachment(s).",
                context_info,
                can_resume,
                include_project_folder,
                quick_command,
                email_scan_allowed,
                conversation_history,
            ),
            daemon=True,
            name=f"acies-agent-{run_id}",
        )
        worker.start()

        return {
            "status": "started",
            "runId": run_id,
            "sessionId": sid,
            "agent": agent.to_dict(),
            "context": context_info,
            "savedImages": saved_image_records,
        }

    def _run_worker(
        self,
        run_state: _AgentRunState,
        agent: DetectedLocalAgent,
        user_text: str,
        context_info: Dict[str, Any],
        can_resume: bool,
        include_project_folder: bool,
        quick_command: str = "",
        email_scan_allowed: bool = True,
        conversation_history: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> None:
        try:
            prompt_text = self.build_prompt(
                user_text,
                context_info,
                is_resuming=can_resume,
                include_project_folder=include_project_folder,
                conversation_history=conversation_history,
            )
            result = self._execute_cli_once(run_state, agent, prompt_text, context_info, can_resume)

            # Retry once fresh if resuming a pruned/expired CLI session failed
            if (
                not result["succeeded"]
                and can_resume
                and not result["isAuthError"]
                and not run_state.cancel_requested
            ):
                with self._lock:
                    run_state.output_lines.clear()
                    run_state.activity_lines.append(
                        "Reconnecting the assistant with your recent conversation…"
                    )
                fresh_prompt = self.build_prompt(
                    user_text,
                    context_info,
                    is_resuming=False,
                    include_project_folder=include_project_folder,
                    conversation_history=conversation_history,
                )
                result = self._execute_cli_once(run_state, agent, fresh_prompt, context_info, False)

            elapsed = round(time.monotonic() - run_state.started_at, 1)
            raw_output = result["outputText"]
            extracted: Dict[str, Any] = {}
            auto_stage_res: Optional[Dict[str, Any]] = None
            email_prop_req = email_scan_allowed and is_email_proposal_request(user_text, quick_command)
            clean_output = raw_output

            if not run_state.cancel_requested and result["succeeded"]:
                extracted = extract_agent_actions_from_text(raw_output)
                proposals_obj = extracted.get("proposals")
                if self._stage_proposals_fn is not None and (proposals_obj or email_prop_req):
                    try:
                        auto_stage_res = self._stage_proposals_fn(
                            proposals_obj["rawJson"] if proposals_obj else None,
                            f"AI Assistant ({agent.display_name})",
                        )
                    except Exception:
                        auto_stage_res = None
                    if isinstance(auto_stage_res, dict) and auto_stage_res.get("status") == "ok":
                        added = int(auto_stage_res.get("addedCount") or 0)
                        dupes = int(auto_stage_res.get("duplicateCount") or 0)
                        pending = int(auto_stage_res.get("pendingCount") or 0)
                        if proposals_obj is None and (added > 0 or dupes > 0):
                            proposals_obj = {"count": added or dupes, "proposals": [], "rawJson": ""}
                            extracted["proposals"] = proposals_obj
                        if proposals_obj is not None:
                            proposals_obj["autoStaged"] = True
                            proposals_obj["addedCount"] = added
                            proposals_obj["duplicateCount"] = dupes
                            proposals_obj["pendingCount"] = pending
                clean_output = format_clean_assistant_response(
                    raw_output,
                    extracted,
                    auto_stage_result=auto_stage_res,
                    is_email_proposals=email_prop_req,
                )
                files = extracted.pop("outputFiles", None)
                if files and context_info.get("appSavesOutput"):
                    with self._lock:
                        if not run_state.cancel_requested:
                            summary = _save_text_outputs(context_info["outputDir"], files)
                            clean_output = "\n\n".join(part for part in (clean_output, summary) if part)

            with self._lock:
                run_state.elapsed_seconds = elapsed
                run_state.final_output = clean_output
                run_state.error_message = result["errorMessage"]
                run_state.is_auth_error = result["isAuthError"]
                if run_state.cancel_requested:
                    run_state.status = "cancelled"
                elif result["succeeded"]:
                    run_state.status = "completed"
                    self._active_cli_sessions[run_state.session_id] = self._cli_resume_key(agent.kind, context_info)
                    run_state.actions = extracted
                    run_state.proposals = extracted.get("proposals")
                else:
                    run_state.status = "error"
        except Exception as exc:
            with self._lock:
                run_state.elapsed_seconds = round(time.monotonic() - run_state.started_at, 1)
                run_state.status = "error"
                run_state.error_message = f"Unexpected error running {agent.display_name}: {exc}"

    def run_word_review(self, kind, directory, prompt, mcp_url, cancel_event=None):
        """One isolated turn. No chat resume, inbox staging, or project-wide context."""
        agent = self.detect_agent(kind)
        if agent.kind != kind or not agent.is_installed or not agent.is_cli_headless:
            raise ValueError("Install and sign in to the selected CLI in AI Integrations.")
        if kind == AGENT_ANTIGRAVITY:
            ensure_antigravity_headless_settings_file(directory, mcp_url)
        state = _AgentRunState(uuid.uuid4().hex, kind, agent.display_name, "", time.monotonic())
        result = self._execute_cli_once(state, agent, prompt, {
            "workspaceDir": directory,
            "reviewMcpUrl": mcp_url,
            "wordReview": True,
            "cancelEvent": cancel_event,
        }, False)
        if not result["succeeded"]:
            detail = (result.get("errorMessage") or "").strip()
            if result.get("isAuthError") and detail:
                raise ValueError(detail)
            if detail:
                short = " ".join(detail.splitlines())[:260]
                raise ValueError(f"{agent.display_name} could not draft: {short}")
            raise ValueError(f"{agent.display_name} could not draft. Check CLI sign-in, model and usage limits.")
        return result["outputText"]

    def _execute_cli_once(
        self,
        run_state: _AgentRunState,
        agent: DetectedLocalAgent,
        prompt_text: str,
        context_info: Dict[str, Any],
        continue_session: bool,
    ) -> Dict[str, Any]:
        run_ws = context_info.get("workspaceDir") or self.workspace_dir
        os.makedirs(run_ws, exist_ok=True)
        last_message_file = os.path.join(run_ws, f"codex_last_{run_state.run_id}.txt")
        if os.path.isfile(last_message_file):
            try:
                os.remove(last_message_file)
            except OSError:
                pass

        cmd, _is_cmd_str = self.build_command(
            agent,
            run_ws,
            last_message_file,
            continue_session=continue_session,
            attached_images=context_info.get("stagedImages"),
            extra_readable_dirs=context_info.get("extraReadableDirs"),
            output_dir=context_info.get("outputDir"),
            **({"review_mcp_url": context_info.get("reviewMcpUrl") or ""} if context_info.get("wordReview") else {}),
        )

        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        review_options = {}
        if context_info.get("wordReview"):
            excluded = {"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GEMINI_API_KEY",
                        "GOOGLE_API_KEY", "CODEX_API_KEY", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                        "GOOGLE_GENAI_USE_VERTEXAI", "CLAUDE_CODE_USE_FOUNDRY"}
            review_options["env"] = {k: v for k, v in os.environ.items() if k.upper() not in excluded}
        proc = subprocess.Popen(
            cmd,
            **review_options,
            cwd=run_ws,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )

        with self._lock:
            run_state.process = proc

        agy_parser = AntigravityStreamParser() if agent.kind == AGENT_ANTIGRAVITY else None
        stdout_lines: List[str] = []
        stderr_lines: List[str] = []

        def _on_text(line: str) -> None:
            stdout_lines.append(line)
            with self._lock:
                run_state.output_lines.append(line)

        def _on_activity(line: str) -> None:
            with self._lock:
                run_state.activity_lines.append(line)

        def _read_stdout() -> None:
            assert proc.stdout is not None
            try:
                for raw in proc.stdout:
                    line = raw.rstrip("\r\n")
                    if agy_parser is not None:
                        agy_parser.process_line(line, _on_text, _on_activity)
                    else:
                        _on_text(line)
            finally:
                try:
                    proc.stdout.close()
                except Exception:
                    pass

        def _read_stderr() -> None:
            assert proc.stderr is not None
            try:
                for raw in proc.stderr:
                    line = raw.rstrip("\r\n")
                    stderr_lines.append(line)
                    if line.strip():
                        _on_activity(line.strip())
            finally:
                try:
                    proc.stderr.close()
                except Exception:
                    pass

        t_out = threading.Thread(target=_read_stdout, daemon=True)
        t_err = threading.Thread(target=_read_stderr, daemon=True)
        t_out.start()
        t_err.start()

        # Feed full prompt via stdin (avoids Windows 8191-char command-line limits)
        try:
            assert proc.stdin is not None
            if agent.kind == AGENT_ANTIGRAVITY:
                proc.stdin.write(format_antigravity_stream_input(prompt_text) + "\n")
            else:
                proc.stdin.write(prompt_text)
            proc.stdin.flush()
            proc.stdin.close()
        except OSError:
            pass

        if context_info.get("wordReview"):
            cancel_event = context_info.get("cancelEvent")
            deadline = time.monotonic() + 900.0
            exit_code = None
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    try:
                        proc.kill()
                        proc.wait(timeout=5)
                    except Exception:
                        pass
                    raise ValueError("Draft cancelled.") from None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    proc.wait()
                    raise ValueError("Draft timed out. Try fewer references or a narrower scope.") from None
                try:
                    exit_code = proc.wait(timeout=min(0.4, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
        else:
            exit_code = proc.wait()
        t_out.join(timeout=5.0)
        t_err.join(timeout=5.0)

        with self._lock:
            run_state.process = None

        final_output = agy_parser.get_final_output() if agy_parser is not None else "\n".join(stdout_lines)
        stderr_joined = "\n".join(stderr_lines)
        final_error = agy_parser.get_final_error(stderr_joined) if agy_parser is not None else stderr_joined
        effective_exit = exit_code
        if effective_exit == 0 and agy_parser is not None and agy_parser.has_error_status:
            effective_exit = 1

        if agent.kind == AGENT_CODEX and os.path.isfile(last_message_file):
            try:
                clean_msg = Path(last_message_file).read_text(encoding="utf-8", errors="replace").strip()
                if clean_msg:
                    final_output = clean_msg
            except OSError:
                pass
            finally:
                try:
                    os.remove(last_message_file)
                except OSError:
                    pass

        return evaluate_headless_run_result(
            effective_exit,
            final_output,
            final_error,
            agent.kind,
        )

    def poll_run(self, run_id: str) -> Dict[str, Any]:
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                return {"status": "not_found", "runId": run_id}
            elapsed = (
                round(time.monotonic() - state.started_at, 1)
                if state.status == "running"
                else state.elapsed_seconds
            )
            return {
                "runId": state.run_id,
                "status": state.status,
                "agentKind": state.agent_kind,
                "agentDisplayName": state.agent_display_name,
                "sessionId": state.session_id,
                "streamText": "\n".join(state.output_lines),
                "activity": state.activity_lines[-30:],
                "finalOutput": state.final_output,
                "errorMessage": state.error_message,
                "isAuthError": state.is_auth_error,
                "proposals": state.proposals,
                "actions": state.actions,
                "elapsedSeconds": elapsed,
            }

    def poll_runs(self, run_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        """Batch-polls multiple concurrent runs in a single IPC round-trip."""
        return {str(rid): self.poll_run(str(rid)) for rid in (run_ids or []) if rid}

    def cancel_run(self, run_id: str) -> Dict[str, Any]:
        proc: Optional[subprocess.Popen] = None
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                return {"status": "not_found", "runId": run_id}
            state.cancel_requested = True
            proc = state.process

        if proc is not None and proc.poll() is None:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        timeout=5,
                    )
                else:
                    proc.kill()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        return {"status": "cancelling", "runId": run_id}


def evaluate_headless_run_result(
    exit_code: int,
    output_text: str,
    error_text: str,
    agent_kind: str,
) -> Dict[str, Any]:
    combined = output_text if not (error_text or "").strip() else f"{output_text}\n{error_text}"
    is_auth = is_authentication_failure_text(combined, exit_code)

    if is_auth:
        name = AGENT_DISPLAY_NAMES.get(agent_kind, "Local agent")
        hint = get_cli_login_hint(agent_kind)
        return {
            "succeeded": False,
            "outputText": output_text or "",
            "errorMessage": (
                f"{name} authentication expired or not signed in. "
                f"Click 'Sign In' (or run `{hint}`) and retry."
            ),
            "isAuthError": True,
        }

    if exit_code != 0 and not (output_text or "").strip():
        detail = (error_text or "").strip() or _first_non_empty_line(output_text)
        err_msg = f"Exited with code {exit_code}. {detail}".strip() if detail else f"Exited with code {exit_code}."
        return {
            "succeeded": False,
            "outputText": output_text or "",
            "errorMessage": err_msg,
            "isAuthError": False,
        }

    if exit_code != 0:
        detail = (error_text or "").strip() or _first_non_empty_line(output_text)
        return {
            "succeeded": False,
            "outputText": output_text or "",
            "errorMessage": f"Exited with code {exit_code}. {detail}".strip(),
            "isAuthError": False,
        }

    return {
        "succeeded": True,
        "outputText": output_text or "",
        "errorMessage": "",
        "isAuthError": False,
    }


# =============================================================================
#  AI & Workflow Integrations Diagnostics and Activation Helpers
# =============================================================================

CODEX_CONNECTORS_URL = "https://chatgpt.com/#settings/Connectors"
CLAUDE_CONNECTORS_URL = "https://claude.ai/settings/connectors"
ANTIGRAVITY_DOCS_URL = "https://antigravity.google/"
CLAUDE_INSTALL_CMD = "winget install --id Anthropic.ClaudeCode --exact"
CODEX_INSTALL_CMD = "npm install -g @openai/codex"


def _run_quick_cli(exe: str, args: Sequence[str], timeout: float = 8.0) -> Tuple[int, str, str]:
    """Runs a short CLI status subcommand cleanly without flashing a console window."""
    if not exe or not os.path.isfile(exe):
        return (127, "", "Executable not found")
    is_batch = exe.lower().endswith((".cmd", ".bat"))
    if is_batch and os.name == "nt":
        arg_str = " ".join(_quote_cmd_arg(a) for a in args)
        cmd: Any = f'cmd.exe /c ""{exe}" {arg_str}"'
    else:
        cmd = [exe, *args]
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
        )
        return (proc.returncode, proc.stdout or "", proc.stderr or "")
    except subprocess.TimeoutExpired:
        return (124, "", "Timed out")
    except OSError as exc:
        return (1, "", str(exc))


def codex_installer_ready() -> bool:
    """Pick up a standard Windows Node install completed while ACIES was open."""
    if os.name == "nt" and not shutil.which("node"):
        node_dir = Path(os.environ.get("ProgramFiles") or r"C:\Program Files") / "nodejs"
        if (node_dir / "node.exe").is_file() and (node_dir / "npm.cmd").is_file():
            os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + str(node_dir)
    return bool(shutil.which("node") and shutil.which("npm"))


def setup_agent_check(agent: DetectedLocalAgent) -> Dict[str, str]:
    """Check local login only. Never send prompts or enumerate connected services."""
    kind = agent.kind
    label = {
        AGENT_CODEX: "ChatGPT via Codex",
        AGENT_ANTIGRAVITY: "Gemini via Antigravity",
        AGENT_CLAUDE: "Claude Code",
    }[kind]
    row = {"id": kind, "label": label, "status": "info"}
    if not agent.is_installed or not agent.is_cli_headless:
        if kind == AGENT_CODEX and not codex_installer_ready():
            return dict(row, detail="Install Node.js with npm first, then refresh to install Codex.",
                        action="install", target="node", actionLabel="Install Node.js")
        if kind == AGENT_ANTIGRAVITY:
            detail = "Desktop only. " if agent.is_installed else ""
            return dict(row, detail=detail + "Install the CLI using Google's Windows instructions.",
                        action="install", target=kind, actionLabel="Install guide")
        return dict(row, detail="Not installed.", action="install", target=kind, actionLabel="Install")

    args = {AGENT_CODEX: ["login", "status"], AGENT_CLAUDE: ["auth", "status"],
            AGENT_ANTIGRAVITY: ["login", "--status"]}[kind]
    rc, out, err = _run_quick_cli(agent.executable_path, args, timeout=6.0)
    signed_in = None
    if kind == AGENT_ANTIGRAVITY and rc in (0, 1):
        signed_in = rc == 0
    elif kind == AGENT_CODEX:
        result = (out + "\n" + err).lower()
        if "not logged in" in result:
            signed_in = False
        elif rc == 0 and "logged in" in result:
            signed_in = True
    elif kind == AGENT_CLAUDE:
        try:
            data = json.loads(out)
            if isinstance(data, dict) and isinstance(data.get("loggedIn"), bool):
                signed_in = data["loggedIn"]
        except ValueError:
            pass
    if signed_in:
        return dict(row, status="ok", detail="Signed in.", action="choose", actionLabel="Use in chat")
    detail = "Installed. Sign in to use chat." if signed_in is False else "Installed. Could not verify sign-in."
    return dict(row, detail=detail, action="sign_in", actionLabel="Sign in")


def _read_codex_apps_flag(config_toml_path: str) -> Optional[bool]:
    """Parses `apps = true|false` inside `[features]` of `~/.codex/config.toml`, if explicitly set."""
    if not os.path.isfile(config_toml_path):
        return None
    try:
        in_features = False
        for raw_line in Path(config_toml_path).read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line:
                continue
            if line.startswith("[") and line.endswith("]"):
                in_features = line.lower() == "[features]"
                continue
            if in_features and re.match(r"^apps\s*=", line, re.IGNORECASE):
                val = line.split("=", 1)[1].strip().lower()
                if val == "true":
                    return True
                if val == "false":
                    return False
    except OSError:
        return None
    return None


def enable_codex_apps_feature(
    codex_agent: Optional[DetectedLocalAgent] = None,
    user_profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Enables Codex's `apps` connector feature (required for Outlook & M365 connectors)."""
    agent = codex_agent or DetectedLocalAgent(AGENT_CODEX, "Codex CLI", find_codex_executable(), True)
    if agent.is_installed and agent.executable_path:
        rc, out, err = _run_quick_cli(agent.executable_path, ["features", "enable", "apps"], timeout=8.0)
        if rc == 0:
            return {"status": "ok", "method": "cli", "message": (out or "Enabled Codex apps feature.").strip()}

    # Safe fallback: update ~/.codex/config.toml directly without disturbing other keys
    home = user_profile if user_profile is not None else os.path.expanduser("~")
    codex_dir = os.path.join(home, ".codex")
    os.makedirs(codex_dir, exist_ok=True)
    cfg_path = os.path.join(codex_dir, "config.toml")
    try:
        existing = Path(cfg_path).read_text(encoding="utf-8", errors="replace") if os.path.isfile(cfg_path) else ""
        lines = existing.splitlines()
        out_lines: List[str] = []
        in_features = False
        saw_features = False
        replaced = False

        for line in lines:
            stripped = line.split("#", 1)[0].strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                if in_features and not replaced:
                    out_lines.append("apps = true")
                    replaced = True
                in_features = stripped.lower() == "[features]"
                if in_features:
                    saw_features = True
                out_lines.append(line)
                continue
            if in_features and re.match(r"^apps\s*=", stripped, re.IGNORECASE):
                out_lines.append("apps = true")
                replaced = True
            else:
                out_lines.append(line)

        if in_features and not replaced:
            out_lines.append("apps = true")
            replaced = True
        elif not saw_features:
            if out_lines and out_lines[-1].strip():
                out_lines.append("")
            out_lines.extend(["[features]", "apps = true"])

        Path(cfg_path).write_text("\n".join(out_lines) + "\n", encoding="utf-8")
        return {"status": "ok", "method": "config.toml", "message": "Enabled apps = true in ~/.codex/config.toml."}
    except OSError as exc:
        return {"status": "error", "message": str(exc)}


def parse_claude_mcp_list(output_text: str) -> Dict[str, Any]:
    """Parses `claude mcp list` output to detect Microsoft 365 & other connectors."""
    servers: List[Dict[str, str]] = []
    m365_status = "not_configured"
    for raw_line in (output_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith("checking mcp"):
            continue
        if ":" not in line or " - " not in line:
            continue
        left, status_part = line.rsplit(" - ", 1)
        name = left.split(":", 1)[0].strip()
        status_lower = status_part.lower()
        if "connected" in status_lower:
            norm = "connected"
        elif "needs authentication" in status_lower or "auth" in status_lower:
            norm = "needs_auth"
        else:
            norm = "disconnected"
        servers.append({"name": name, "status": norm, "rawStatus": status_part.strip()})
        if "microsoft 365" in name.lower() or "outlook" in name.lower():
            m365_status = norm
    return {
        "servers": servers,
        "connectedCount": sum(1 for s in servers if s["status"] == "connected"),
        "microsoft365Status": m365_status,
    }


def probe_codex_integration(
    codex_agent: Optional[DetectedLocalAgent] = None,
    user_profile: Optional[str] = None,
) -> Dict[str, Any]:
    agent = codex_agent or DetectedLocalAgent(AGENT_CODEX, "Codex CLI", find_codex_executable(), True)
    home = user_profile if user_profile is not None else os.path.expanduser("~")
    cfg_path = os.path.join(home, ".codex", "config.toml")
    explicit_apps = _read_codex_apps_flag(cfg_path)
    apps_enabled = True if explicit_apps is None else explicit_apps

    signed_in = False
    auth_detail = ""
    if agent.is_installed and agent.executable_path:
        rc, out, err = _run_quick_cli(agent.executable_path, ["login", "status"], timeout=6.0)
        combined = f"{out}\n{err}".strip()
        if rc == 0 and "logged in" in combined.lower():
            signed_in = True
            auth_detail = _first_non_empty_line(combined, 120)
        else:
            auth_detail = _first_non_empty_line(combined, 120) or "Not signed in"

    return {
        "installed": agent.is_installed,
        "executablePath": agent.executable_path or "",
        "signedIn": signed_in,
        "authDetail": auth_detail,
        "appsEnabled": apps_enabled,
        "connectorsUrl": CODEX_CONNECTORS_URL,
        "installCommand": CODEX_INSTALL_CMD,
    }


def probe_claude_integration(claude_agent: Optional[DetectedLocalAgent] = None) -> Dict[str, Any]:
    agent = claude_agent or DetectedLocalAgent(AGENT_CLAUDE, "Claude Code", find_claude_executable(), True)
    signed_in = False
    email = ""
    plan = ""
    mcp_info: Dict[str, Any] = {"servers": [], "connectedCount": 0, "microsoft365Status": "unknown"}

    if agent.is_installed and agent.executable_path:
        rc, out, _err = _run_quick_cli(agent.executable_path, ["auth", "status"], timeout=6.0)
        if rc == 0 and out.strip().startswith("{"):
            try:
                parsed = json.loads(out)
                signed_in = bool(parsed.get("loggedIn"))
                email = str(parsed.get("email") or "")
                plan = str(parsed.get("subscriptionType") or parsed.get("planTier") or "")
            except json.JSONDecodeError:
                pass
        rc_mcp, out_mcp, _err_mcp = _run_quick_cli(agent.executable_path, ["mcp", "list"], timeout=10.0)
        if rc_mcp == 0 and out_mcp.strip():
            mcp_info = parse_claude_mcp_list(out_mcp)

    return {
        "installed": agent.is_installed,
        "executablePath": agent.executable_path or "",
        "signedIn": signed_in,
        "email": email,
        "plan": plan,
        "microsoft365Status": mcp_info.get("microsoft365Status", "unknown"),
        "connectedMcpCount": mcp_info.get("connectedCount", 0),
        "mcpServers": mcp_info.get("servers", []),
        "connectorsUrl": CLAUDE_CONNECTORS_URL,
        "installCommand": CLAUDE_INSTALL_CMD,
    }


def discover_acies_skills(
    user_profile: Optional[str] = None,
    extra_source_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Inspects installed `acies-*` engineering skills across Claude, Codex, and Antigravity."""
    home = user_profile if user_profile is not None else os.path.expanduser("~")
    agent_roots = {
        AGENT_CLAUDE: os.path.join(home, ".claude", "skills"),
        AGENT_CODEX: os.path.join(home, ".codex", "skills"),
        AGENT_ANTIGRAVITY: os.path.join(home, ".gemini", "config", "skills"),
    }

    def _scan_root(root_dir: str) -> Dict[str, str]:
        found: Dict[str, str] = {}
        if not root_dir or not os.path.isdir(root_dir):
            return found
        try:
            for name in os.listdir(root_dir):
                if not name.lower().startswith("acies-"):
                    continue
                full = os.path.join(root_dir, name)
                if os.path.isdir(full) and os.path.isfile(os.path.join(full, "SKILL.md")):
                    found[name] = full
        except OSError:
            pass
        return found

    by_agent: Dict[str, List[str]] = {}
    canonical_sources: Dict[str, str] = {}

    for kind, root in agent_roots.items():
        skills_map = _scan_root(root)
        by_agent[kind] = sorted(skills_map.keys())
        for name, path in skills_map.items():
            canonical_sources.setdefault(name, path)

    repo_parent = str(Path(__file__).resolve().parent.parent)
    extra_roots = (
        [os.path.join(repo_parent, "AciesPDFEditor", ".agents", "skills")]
        if extra_source_roots is None
        else list(extra_source_roots)
    )
    for root in extra_roots:
        for name, path in _scan_root(root).items():
            canonical_sources.setdefault(name, path)

    all_skills = sorted(canonical_sources.keys())
    missing_slots = sum(
        1
        for kind in agent_roots
        for skill_name in all_skills
        if skill_name not in by_agent.get(kind, [])
    )

    return {
        "allSkills": all_skills,
        "byAgent": by_agent,
        "agentRoots": agent_roots,
        "sourcePaths": canonical_sources,
        "missingSlots": missing_slots,
    }


def sync_acies_skills_across_agents(
    user_profile: Optional[str] = None,
    extra_source_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Copies discovered `acies-*` skills so Claude Code, Codex CLI, and Antigravity all share them."""
    info = discover_acies_skills(user_profile=user_profile, extra_source_roots=extra_source_roots)
    sources: Dict[str, str] = info["sourcePaths"]
    roots: Dict[str, str] = info["agentRoots"]
    if not sources:
        return {"status": "ok", "copied": 0, "skills": [], "message": "No acies-* skills found to sync."}

    copied = 0
    for kind, root in roots.items():
        os.makedirs(root, exist_ok=True)
        for skill_name, src_dir in sources.items():
            dest_dir = os.path.join(root, skill_name)
            if os.path.abspath(src_dir).lower() == os.path.abspath(dest_dir).lower():
                continue
            try:
                shutil.copytree(src_dir, dest_dir, dirs_exist_ok=True)
                copied += 1
            except OSError:
                continue

    updated = discover_acies_skills(user_profile=user_profile, extra_source_roots=extra_source_roots)
    return {
        "status": "ok",
        "copied": copied,
        "skills": updated["allSkills"],
        "missingSlots": updated["missingSlots"],
        "message": f"Synced {len(updated['allSkills'])} ACIES skill(s) across Claude Code, Codex CLI, and Antigravity.",
    }


def build_codex_daily_automation_prompt(app_data_dir: str, discipline: str = "") -> str:
    """Returns a ready-to-paste Codex Automation prompt for daily Outlook -> AI Intake staging."""
    tasks_path = os.path.join(app_data_dir, "tasks.json")
    queue_dir = os.path.join(app_data_dir, "intake_queue")
    discipline_name = normalize_agent_discipline(discipline)
    work = f"{discipline_name.lower()} engineering" if discipline_name else "MEP engineering"
    return (
        "Check my Outlook Email connector for messages received in the last 24 hours that request "
        f"new {work} projects, new deliverables, revised deadlines, submittals, RFIs, "
        "or plan-check updates.\n\n"
        f"1. Read my active projects (read-only) from `{tasks_path}` to match existing project IDs, names, and deliverables.\n"
        f"2. NEVER edit `tasks.json` directly. Instead, write a JSON file named `YYYY-MM-DD-outlook-intake.json` into `{queue_dir}` matching the `proposals` schema in `AGENTS.md` (with `type`, `confidence`, `summary`, `project`, `targetDeliverableName`, `deliverable`, and `email` including subject, sender, receivedAt, Outlook web URL, and excerpt).\n"
        "3. Leave `due` as `\"\"` unless an explicit delivery deadline is stated (use `MM/DD/YYYY` when stated). Use status `\"In progress\"` for new deliverables and `\"\"` on updates unless status changed.\n"
        "4. If no actionable project/deliverable emails arrived, do not write an empty file—just report that the inbox is clear."
    )


def launch_install_terminal(agent_kind: str) -> Dict[str, Any]:
    """Only launch known installers. Let the user respond to installer prompts."""
    kind = str(agent_kind or "").strip().lower()
    commands = {
        AGENT_CLAUDE: CLAUDE_INSTALL_CMD,
        AGENT_CODEX: CODEX_INSTALL_CMD,
        "node": "winget install --id OpenJS.NodeJS.LTS --exact",
        "dotnet8": "winget install --id Microsoft.DotNet.DesktopRuntime.8 --exact",
    }
    cmd = commands.get(kind)
    if not cmd:
        return {"status": "error", "message": "Unknown installer."}
    if cmd.startswith("winget ") and not shutil.which("winget"):
        return {"status": "error", "message": "Install App Installer from Microsoft Store for WinGet, then restart ACIES."}
    if kind == AGENT_CODEX and not codex_installer_ready():
        return {"status": "error", "message": "Install Node.js with npm and restart ACIES first."}
    if os.name == "nt":
        subprocess.Popen(
            f'cmd.exe /d /k "{cmd}"',
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
    else:
        subprocess.Popen(cmd, shell=True)
    return {"status": "ok", "command": cmd}


def launch_claude_mcp_auth_terminal(claude_agent: Optional[DetectedLocalAgent] = None) -> Dict[str, Any]:
    """Opens Claude Code in a terminal with instructions to run /mcp and connect Microsoft 365."""
    agent = claude_agent or DetectedLocalAgent(AGENT_CLAUDE, "Claude Code", find_claude_executable(), True)
    if not agent.is_installed or not agent.executable_path:
        return {"status": "error", "message": "Claude Code is not installed on this PC."}
    exe = agent.executable_path
    if os.name == "nt":
        banner = (
            "echo. && echo === Authenticate Claude Code Microsoft 365 (Outlook / Calendar / OneDrive) === "
            "&& echo Type /mcp in Claude Code, pick Microsoft 365, and complete sign-in in your browser. && echo."
        )
        subprocess.Popen(
            f'cmd.exe /k "{banner} && "{exe}""',
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
    else:
        subprocess.Popen([exe])
    return {"status": "ok"}

