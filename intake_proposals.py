"""
ACIES Project Management — AI Email Intake Proposals Staging Queue

Provides a safe staging layer between external AI models (connected to Outlook
email or web chat) and the live project database (`tasks.json`).

External AI agents drop JSON files into `<app_data_dir>/intake_queue/` (or the
user pastes/imports JSON in the UI). This module ingests, validates, normalizes,
deduplicates, and persists proposals in `<app_data_dir>/intake_proposals.json`
so the user can review, edit, and confirm each addition in the UI before it is
written into `tasks.json`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

PROPOSALS_SCHEMA_VERSION = 1
MAX_PROPOSALS_HISTORY = 300

PROPOSAL_TYPES = ("new_deliverable", "new_project", "update_deliverable")
PROPOSAL_STATUSES = ("pending", "approved", "dismissed")

TYPE_ALIASES = {
    "new_deliverable": "new_deliverable",
    "deliverable": "new_deliverable",
    "add_deliverable": "new_deliverable",
    "create_deliverable": "new_deliverable",
    "new-deliverable": "new_deliverable",
    "new deliverable": "new_deliverable",
    "new_project": "new_project",
    "project": "new_project",
    "add_project": "new_project",
    "create_project": "new_project",
    "new-project": "new_project",
    "new project": "new_project",
    "update_deliverable": "update_deliverable",
    "update": "update_deliverable",
    "deliverable_update": "update_deliverable",
    "add_note": "update_deliverable",
    "note": "update_deliverable",
    "add_task": "update_deliverable",
    "task": "update_deliverable",
    "update-deliverable": "update_deliverable",
    "update deliverable": "update_deliverable",
}

DELIVERABLE_STATUS_ALIASES = {
    "in progress": "In progress",
    "in-progress": "In progress",
    "inprogress": "In progress",
    "working": "In progress",
    "waiting": "Waiting",
    "wait": "Waiting",
    "blocked": "Waiting",
    "on hold": "On hold",
    "on-hold": "On hold",
    "onhold": "On hold",
    "hold": "On hold",
    "paused": "On hold",
    "pause": "On hold",
    "pending review": "Pending Review",
    "pending-review": "Pending Review",
    "review": "Pending Review",
    "pr": "Pending Review",
    "pending": "Pending Review",
    "complete": "Complete",
    "completed": "Complete",
    "done": "Complete",
    "completed (by others)": "Completed (by others)",
    "delivered": "Delivered",
    "sent": "Delivered",
    "shipped": "Delivered",
}

CONFIDENCE_ALIASES = {
    "high": "high",
    "medium": "medium",
    "med": "medium",
    "low": "low",
}

ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T\s].*)?$")
US_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})$")
CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)

_STORE_LOCK = threading.RLock()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_due_date(value: Any) -> str:
    """Normalizes YYYY-MM-DD or M/D/YYYY dates to MM/DD/YYYY; returns '' if blank/unparseable."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    m_iso = ISO_DATE_RE.match(raw)
    if m_iso:
        year, month, day = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        try:
            dt = datetime(year, month, day)
            return f"{dt.month:02d}/{dt.day:02d}/{dt.year:04d}"
        except ValueError:
            return ""
    m_us = US_DATE_RE.match(raw)
    if m_us:
        month, day, year = int(m_us.group(1)), int(m_us.group(2)), int(m_us.group(3))
        if year < 100:
            year += 2000
        try:
            dt = datetime(year, month, day)
            return f"{dt.month:02d}/{dt.day:02d}/{dt.year:04d}"
        except ValueError:
            return ""
    return ""


def normalize_deliverable_status(value: Any, *, allow_empty: bool = True) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return "" if allow_empty else "In progress"
    mapped = DELIVERABLE_STATUS_ALIASES.get(raw)
    if mapped:
        return mapped
    return "" if allow_empty else "In progress"


def normalize_proposal_type(raw_type: Any, raw_obj: Optional[Dict[str, Any]] = None) -> str:
    cleaned = str(raw_type or "").strip().lower()
    if cleaned in TYPE_ALIASES:
        return TYPE_ALIASES[cleaned]
    if isinstance(raw_obj, dict):
        if raw_obj.get("targetDeliverableId") or raw_obj.get("targetDeliverableName"):
            return "update_deliverable"
        if isinstance(raw_obj.get("deliverables"), list) and raw_obj.get("deliverables"):
            return "new_project"
        if raw_obj.get("deliverable") or raw_obj.get("deliverableName"):
            return "new_deliverable"
        if raw_obj.get("project") or raw_obj.get("projectName") or raw_obj.get("projectId"):
            return "new_project"
    return "new_deliverable"


def normalize_tasks_list(raw_tasks: Any) -> List[str]:
    if isinstance(raw_tasks, str):
        lines = [line.strip().lstrip("-*• ").strip() for line in raw_tasks.splitlines()]
        return [line for line in lines if line]
    if not isinstance(raw_tasks, list):
        return []
    out: List[str] = []
    for item in raw_tasks:
        if isinstance(item, str):
            text = item.strip()
            if text:
                out.append(text)
        elif isinstance(item, dict):
            text = str(item.get("text") or item.get("title") or item.get("name") or "").strip()
            if text:
                out.append(text)
    return out


def normalize_email_meta(raw: Any, fallback_obj: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    src = raw if isinstance(raw, dict) else {}
    fb = fallback_obj if isinstance(fallback_obj, dict) else {}
    subject = str(src.get("subject") or fb.get("emailSubject") or "").strip()
    sender = str(src.get("sender") or src.get("from") or fb.get("emailSender") or "").strip()
    received_at = str(
        src.get("receivedAt")
        or src.get("received")
        or src.get("date")
        or fb.get("emailReceivedAt")
        or ""
    ).strip()
    url = str(
        src.get("url")
        or src.get("link")
        or src.get("webLink")
        or fb.get("emailUrl")
        or fb.get("emailLink")
        or ""
    ).strip()
    excerpt = str(
        src.get("excerpt")
        or src.get("snippet")
        or src.get("quote")
        or fb.get("emailExcerpt")
        or ""
    ).strip()
    message_id = str(src.get("messageId") or src.get("id") or fb.get("emailMessageId") or "").strip()
    return {
        "subject": subject,
        "sender": sender,
        "receivedAt": received_at,
        "url": url,
        "excerpt": excerpt,
        "messageId": message_id,
    }


def normalize_deliverable_draft(
    raw: Any,
    fallback_obj: Optional[Dict[str, Any]] = None,
    *,
    allow_empty_status: bool = False,
) -> Dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    fb = fallback_obj if isinstance(fallback_obj, dict) else {}
    name = str(
        src.get("name")
        or src.get("title")
        or (raw if isinstance(raw, str) else "")
        or fb.get("deliverableName")
        or ""
    ).strip()
    due_raw = (
        src.get("due")
        if "due" in src
        else src.get("dueDate")
        if "dueDate" in src
        else fb.get("due") or fb.get("dueDate") or ""
    )
    due = normalize_due_date(due_raw)
    status_raw = src.get("status") if "status" in src else fb.get("deliverableStatus") or ""
    if not status_raw and isinstance(src.get("statuses"), list) and src["statuses"]:
        status_raw = src["statuses"][0]
    status = normalize_deliverable_status(status_raw, allow_empty=allow_empty_status)

    notes_parts: List[str] = []
    raw_notes = src.get("notes") if "notes" in src else fb.get("notes")
    if isinstance(raw_notes, str) and raw_notes.strip():
        notes_parts.append(raw_notes.strip())
    elif isinstance(raw_notes, list):
        for entry in raw_notes:
            text = entry.get("text", "") if isinstance(entry, dict) else str(entry or "")
            text = str(text).strip()
            if text:
                notes_parts.append(text)
    if isinstance(src.get("noteItems"), list):
        for entry in src["noteItems"]:
            text = entry.get("text", "") if isinstance(entry, dict) else str(entry or "")
            text = str(text).strip()
            if text and text not in notes_parts:
                notes_parts.append(text)

    tasks = normalize_tasks_list(src.get("tasks") if "tasks" in src else fb.get("tasks"))
    return {
        "name": name,
        "due": due,
        "status": status,
        "notes": "\n\n".join(notes_parts),
        "tasks": tasks,
    }


def normalize_project_draft(raw: Any, fallback_obj: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    src = raw if isinstance(raw, dict) else {}
    fb = fallback_obj if isinstance(fallback_obj, dict) else {}
    proj_id = str(
        src.get("id")
        or src.get("number")
        or src.get("projectNumber")
        or fb.get("projectId")
        or fb.get("projectNumber")
        or ""
    ).strip()
    name = str(
        src.get("name")
        or src.get("projectName")
        or (raw if isinstance(raw, str) else "")
        or fb.get("projectName")
        or ""
    ).strip()
    nick = str(src.get("nick") or src.get("nickname") or fb.get("projectNick") or "").strip()
    path = str(src.get("path") or src.get("projectPath") or fb.get("projectPath") or "").strip()
    return {
        "id": proj_id,
        "name": name,
        "nick": nick,
        "path": path,
    }


def normalize_proposal(
    raw: Any,
    *,
    default_source: str = "Imported JSON",
    default_created_at: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Normalizes one raw proposal object into the canonical staging record."""
    if not isinstance(raw, dict):
        return None

    prop_type = normalize_proposal_type(raw.get("type") or raw.get("action") or raw.get("kind"), raw)
    project = normalize_project_draft(raw.get("project"), raw)
    email = normalize_email_meta(raw.get("email") or raw.get("sourceEmail"), raw)

    allow_empty_status = prop_type == "update_deliverable"
    deliverable = normalize_deliverable_draft(
        raw.get("deliverable"),
        raw,
        allow_empty_status=allow_empty_status,
    )

    extra_deliverables: List[Dict[str, Any]] = []
    if isinstance(raw.get("deliverables"), list):
        for item in raw["deliverables"]:
            draft = normalize_deliverable_draft(item, allow_empty_status=False)
            if draft["name"] or draft["notes"] or draft["tasks"]:
                extra_deliverables.append(draft)

    if prop_type == "new_project" and not deliverable["name"] and extra_deliverables:
        deliverable = extra_deliverables[0]

    target_deliverable_id = str(raw.get("targetDeliverableId") or "").strip()
    target_deliverable_name = str(
        raw.get("targetDeliverableName")
        or (deliverable["name"] if prop_type == "update_deliverable" else "")
    ).strip()

    # Reject completely empty proposals that carry no actionable information.
    has_project_info = bool(project["id"] or project["name"] or project["path"])
    has_deliverable_info = bool(
        deliverable["name"]
        or deliverable["notes"]
        or deliverable["tasks"]
        or extra_deliverables
        or target_deliverable_name
        or target_deliverable_id
    )
    if not has_project_info and not has_deliverable_info:
        return None

    raw_status = str(raw.get("status") or "pending").strip().lower()
    proposal_status = raw_status if raw_status in PROPOSAL_STATUSES else "pending"

    raw_conf = str(raw.get("confidence") or "").strip().lower()
    confidence = CONFIDENCE_ALIASES.get(raw_conf, "")

    prop_id = str(raw.get("id") or "").strip()
    if not prop_id:
        prop_id = f"prop_{uuid.uuid4().hex[:12]}"

    created_at = str(raw.get("createdAt") or default_created_at or _utc_now_iso()).strip()
    reviewed_at = str(raw.get("reviewedAt") or "").strip()
    source_label = str(raw.get("sourceLabel") or default_source or "Imported JSON").strip()
    summary = str(raw.get("summary") or raw.get("reason") or raw.get("rationale") or "").strip()

    applied_target = raw.get("appliedTarget")
    if not isinstance(applied_target, dict):
        applied_target = None

    return {
        "id": prop_id,
        "type": prop_type,
        "status": proposal_status,
        "createdAt": created_at,
        "reviewedAt": reviewed_at,
        "sourceLabel": source_label,
        "confidence": confidence,
        "summary": summary,
        "project": project,
        "targetDeliverableId": target_deliverable_id,
        "targetDeliverableName": target_deliverable_name,
        "deliverable": deliverable,
        "deliverables": extra_deliverables,
        "email": email,
        "appliedTarget": applied_target,
    }


def _extract_json_text(raw_text: str) -> str:
    text = str(raw_text or "").strip()
    if not text:
        raise ValueError("Paste or import JSON containing at least one proposal.")
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff").strip()
    fence_match = CODE_FENCE_RE.search(text)
    if fence_match:
        return fence_match.group(1).strip()
    return text


def parse_intake_payload(
    raw_input: Any,
    *,
    default_source: str = "Pasted JSON",
) -> List[Dict[str, Any]]:
    """Parses JSON text or a Python dict/list into normalized proposals."""
    if isinstance(raw_input, str):
        json_text = _extract_json_text(raw_input)
        try:
            parsed = json.loads(json_text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON: {exc.msg} (line {exc.lineno}, col {exc.colno}).") from exc
    else:
        parsed = raw_input

    if isinstance(parsed, dict):
        if isinstance(parsed.get("proposals"), list):
            items = parsed["proposals"]
        elif isinstance(parsed.get("items"), list):
            items = parsed["items"]
        else:
            items = [parsed]
    elif isinstance(parsed, list):
        items = parsed
    else:
        raise ValueError("Expected a JSON object or array of proposals.")

    now_iso = _utc_now_iso()
    normalized: List[Dict[str, Any]] = []
    for item in items:
        prop = normalize_proposal(item, default_source=default_source, default_created_at=now_iso)
        if prop is not None:
            normalized.append(prop)
    if not normalized:
        raise ValueError("No valid proposals were found in the JSON payload.")
    return normalized


def _proposal_fingerprint(proposal: Dict[str, Any]) -> Tuple[str, ...]:
    """Builds a deduplication key for pending proposals from repeated AI runs."""
    proj = proposal.get("project") or {}
    dlv = proposal.get("deliverable") or {}
    email = proposal.get("email") or {}
    return (
        str(proposal.get("type") or "").lower(),
        str(proj.get("id") or "").strip().lower(),
        str(proj.get("name") or "").strip().lower(),
        str(proposal.get("targetDeliverableName") or dlv.get("name") or "").strip().lower(),
        str(dlv.get("due") or "").strip().lower(),
        str(email.get("messageId") or email.get("url") or email.get("subject") or "").strip().lower(),
    )


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    if path.exists():
        try:
            bak_path = path.with_name(path.name + ".bak")
            shutil.copy2(path, bak_path)
        except OSError:
            pass
    tmp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp_path, "wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, path)


class IntakeProposalStore:
    """Manages `intake_proposals.json` and auto-ingests drop files from `intake_queue/`."""

    def __init__(
        self,
        app_data_dir: str | Path,
        *,
        read_fn: Optional[Callable[[str], Any]] = None,
        write_fn: Optional[Callable[[str, Any], None]] = None,
    ) -> None:
        self.app_data_dir = Path(app_data_dir)
        self.store_path = self.app_data_dir / "intake_proposals.json"
        self.queue_dir = self.app_data_dir / "intake_queue"
        self.processed_dir = self.queue_dir / "processed"
        self.errors_dir = self.queue_dir / "errors"
        self._read_fn = read_fn
        self._write_fn = write_fn

    def ensure_directories(self) -> None:
        self.app_data_dir.mkdir(parents=True, exist_ok=True)
        self.queue_dir.mkdir(parents=True, exist_ok=True)

    def _read_store_proposals(self) -> List[Dict[str, Any]]:
        if not self.store_path.exists():
            return []
        try:
            if self._read_fn is not None:
                raw = self._read_fn(str(self.store_path))
            else:
                raw = json.loads(self.store_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        items = raw.get("proposals") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return []
        out: List[Dict[str, Any]] = []
        seen_ids = set()
        for item in items:
            prop = normalize_proposal(item, default_source=str(item.get("sourceLabel") or "Staged") if isinstance(item, dict) else "Staged")
            if prop and prop["id"] not in seen_ids:
                seen_ids.add(prop["id"])
                out.append(prop)
        return out

    def _write_store_proposals(self, proposals: List[Dict[str, Any]]) -> None:
        # Keep all pending proposals plus the most recent reviewed ones up to MAX_PROPOSALS_HISTORY.
        pending = [p for p in proposals if p.get("status") == "pending"]
        reviewed = [p for p in proposals if p.get("status") != "pending"]
        reviewed.sort(key=lambda p: str(p.get("reviewedAt") or p.get("createdAt") or ""), reverse=True)
        trimmed = pending + reviewed[: max(0, MAX_PROPOSALS_HISTORY - len(pending))]
        payload = {
            "version": PROPOSALS_SCHEMA_VERSION,
            "updatedAt": _utc_now_iso(),
            "proposals": trimmed,
        }
        if self._write_fn is not None:
            self._write_fn(str(self.store_path), payload)
        else:
            _atomic_write_json(self.store_path, payload)

    def _merge_proposals(
        self,
        existing: List[Dict[str, Any]],
        incoming: List[Dict[str, Any]],
    ) -> Tuple[List[Dict[str, Any]], List[str], int]:
        existing_ids = {p["id"] for p in existing}
        pending_fps = {
            _proposal_fingerprint(p) for p in existing if p.get("status") == "pending"
        }
        merged = list(existing)
        added_ids: List[str] = []
        skipped_duplicates = 0

        for prop in incoming:
            if prop["id"] in existing_ids:
                skipped_duplicates += 1
                continue
            fp = _proposal_fingerprint(prop)
            if prop.get("status") == "pending" and fp in pending_fps:
                skipped_duplicates += 1
                continue
            merged.insert(0, prop)
            existing_ids.add(prop["id"])
            if prop.get("status") == "pending":
                pending_fps.add(fp)
            added_ids.append(prop["id"])

        return merged, added_ids, skipped_duplicates

    def _move_queue_file(self, src_file: Path, target_dir: Path) -> Path:
        target_dir.mkdir(parents=True, exist_ok=True)
        dest = target_dir / src_file.name
        if dest.exists():
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            dest = target_dir / f"{src_file.stem}_{stamp}_{uuid.uuid4().hex[:6]}{src_file.suffix}"
        shutil.move(str(src_file), str(dest))
        return dest

    def ingest_queue_dir(self) -> Dict[str, Any]:
        """Scans `intake_queue/*.json`, merges valid proposals, and archives processed files."""
        with _STORE_LOCK:
            self.ensure_directories()
            queue_files = sorted(
                (p for p in self.queue_dir.iterdir() if p.is_file() and p.suffix.lower() == ".json"),
                key=lambda p: (p.stat().st_mtime, p.name.lower()),
            )
            if not queue_files:
                return {"ingestedFiles": 0, "addedCount": 0, "notices": []}

            existing = self._read_store_proposals()
            changed = False
            total_added = 0
            ingested_files = 0
            notices: List[str] = []

            for file_path in queue_files:
                try:
                    raw_text = file_path.read_text(encoding="utf-8")
                    incoming = parse_intake_payload(
                        raw_text,
                        default_source=f"Queue: {file_path.name}",
                    )
                    existing, added_ids, skipped = self._merge_proposals(existing, incoming)
                    total_added += len(added_ids)
                    if added_ids:
                        changed = True
                    self._move_queue_file(file_path, self.processed_dir)
                    ingested_files += 1
                    if added_ids:
                        notices.append(
                            f"Loaded {len(added_ids)} proposal{'s' if len(added_ids) != 1 else ''} from {file_path.name}."
                        )
                    elif skipped:
                        notices.append(
                            f"Skipped {skipped} duplicate proposal{'s' if skipped != 1 else ''} in {file_path.name}."
                        )
                except Exception as exc:
                    try:
                        moved = self._move_queue_file(file_path, self.errors_dir)
                        notices.append(
                            f"Could not read {file_path.name} ({exc}); moved to intake_queue/errors/{moved.name}."
                        )
                    except OSError:
                        notices.append(f"Could not read {file_path.name}: {exc}")

            if changed:
                self._write_store_proposals(existing)

            return {
                "ingestedFiles": ingested_files,
                "addedCount": total_added,
                "notices": notices,
            }

    def list_proposals(self, *, ingest_queue: bool = True) -> Dict[str, Any]:
        with _STORE_LOCK:
            self.ensure_directories()
            ingest_info = self.ingest_queue_dir() if ingest_queue else {
                "ingestedFiles": 0,
                "addedCount": 0,
                "notices": [],
            }
            proposals = self._read_store_proposals()
            pending_count = sum(1 for p in proposals if p.get("status") == "pending")
            return {
                "status": "success",
                "proposals": proposals,
                "pendingCount": pending_count,
                "queueDir": str(self.queue_dir),
                "storePath": str(self.store_path),
                "ingestNotices": ingest_info["notices"],
                "newlyIngestedCount": ingest_info["addedCount"],
            }

    def import_raw(self, raw_input: Any, *, source_label: str = "Pasted JSON") -> Dict[str, Any]:
        with _STORE_LOCK:
            self.ensure_directories()
            incoming = parse_intake_payload(raw_input, default_source=source_label)
            existing = self._read_store_proposals()
            merged, added_ids, skipped_duplicates = self._merge_proposals(existing, incoming)
            if added_ids:
                self._write_store_proposals(merged)
            pending_count = sum(1 for p in merged if p.get("status") == "pending")
            return {
                "status": "success",
                "addedCount": len(added_ids),
                "skippedDuplicates": skipped_duplicates,
                "addedIds": added_ids,
                "proposals": merged,
                "pendingCount": pending_count,
                "queueDir": str(self.queue_dir),
                "storePath": str(self.store_path),
            }

    def update_status(
        self,
        proposal_id: str,
        next_status: str,
        *,
        applied_target: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        clean_id = str(proposal_id or "").strip()
        clean_status = str(next_status or "").strip().lower()
        if not clean_id:
            return {"status": "error", "message": "Proposal ID is required."}
        if clean_status not in PROPOSAL_STATUSES:
            return {"status": "error", "message": f"Invalid proposal status: {next_status}"}

        with _STORE_LOCK:
            proposals = self._read_store_proposals()
            updated = None
            now_iso = _utc_now_iso()
            for prop in proposals:
                if prop["id"] == clean_id:
                    prop["status"] = clean_status
                    prop["reviewedAt"] = "" if clean_status == "pending" else now_iso
                    if clean_status == "approved" and isinstance(applied_target, dict):
                        prop["appliedTarget"] = applied_target
                    elif clean_status == "pending":
                        prop["appliedTarget"] = None
                    updated = prop
                    break
            if updated is None:
                return {"status": "error", "message": f"Proposal '{clean_id}' not found."}
            self._write_store_proposals(proposals)
            pending_count = sum(1 for p in proposals if p.get("status") == "pending")
            return {
                "status": "success",
                "proposal": updated,
                "proposals": proposals,
                "pendingCount": pending_count,
            }

    def update_status_bulk(self, updates: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not isinstance(updates, list) or not updates:
            return {"status": "error", "message": "Updates list is required."}
        with _STORE_LOCK:
            proposals = self._read_store_proposals()
            by_id = {p["id"]: p for p in proposals}
            now_iso = _utc_now_iso()
            updated_count = 0
            for item in updates:
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("id") or "").strip()
                st = str(item.get("status") or "").strip().lower()
                if pid not in by_id or st not in PROPOSAL_STATUSES:
                    continue
                prop = by_id[pid]
                prop["status"] = st
                prop["reviewedAt"] = "" if st == "pending" else now_iso
                if st == "approved" and isinstance(item.get("appliedTarget"), dict):
                    prop["appliedTarget"] = item["appliedTarget"]
                elif st == "pending":
                    prop["appliedTarget"] = None
                updated_count += 1
            if updated_count:
                self._write_store_proposals(proposals)
            pending_count = sum(1 for p in proposals if p.get("status") == "pending")
            return {
                "status": "success",
                "updatedCount": updated_count,
                "proposals": proposals,
                "pendingCount": pending_count,
            }

    def clear_reviewed(self, *, status_filter: str = "all") -> Dict[str, Any]:
        clean_filter = str(status_filter or "all").strip().lower()
        with _STORE_LOCK:
            proposals = self._read_store_proposals()
            if clean_filter in ("approved", "dismissed"):
                kept = [p for p in proposals if p.get("status") != clean_filter]
            else:
                kept = [p for p in proposals if p.get("status") == "pending"]
            removed_count = len(proposals) - len(kept)
            if removed_count:
                self._write_store_proposals(kept)
            pending_count = sum(1 for p in kept if p.get("status") == "pending")
            return {
                "status": "success",
                "removedCount": removed_count,
                "proposals": kept,
                "pendingCount": pending_count,
            }
