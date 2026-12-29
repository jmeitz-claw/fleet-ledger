"""Generic / TraceReplay cassette adapter for FleetLedger."""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Tuple

from fleet_ledger_lite.adapters.base import (
    MAX_FILE_BYTES,
    TranscriptAdapter,
    iter_jsonl_safe,
    peek_jsonl_dicts,
    split_lines_capped,
)
from fleet_ledger_lite.models import (
    UNKNOWN_AGENT,
    UNKNOWN_VENDOR,
    Event,
    classify_shared_file,
    make_event_id,
    parse_timestamp,
    external_temp_path,
    safe_rel_path,
    sha256_text,
)

_READ_NAMES = {"read", "read_file", "view_file", "open_file"}
_WRITE_NAMES = {"write", "write_file", "create_file"}
_EDIT_NAMES = {"edit", "edit_file", "str_replace", "patch_file"}


class GenericTraceAdapter(TranscriptAdapter):
    name = "generic_trace"
    vendor = UNKNOWN_VENDOR

    def detect(self, path: str, sample: Optional[List[Dict[str, Any]]] = None) -> bool:
        low = path.lower()
        if low.endswith(".json"):
            try:
                if os.path.getsize(path) > MAX_FILE_BYTES:
                    return False
                with open(path, "rb") as fh:
                    raw = fh.read(MAX_FILE_BYTES).replace(b"\x00", b"").decode("utf-8", errors="replace")
                obj = json.loads(raw)
                return isinstance(obj, dict) and obj.get("schema") == "trace-replay.cassette"
            except (OSError, json.JSONDecodeError, RecursionError, ValueError):
                return False
        if low.endswith(".jsonl"):
            rows = sample if sample is not None else peek_jsonl_dicts(path)
            for row in rows:
                if "tool" in row and isinstance(row.get("args"), dict):
                    return True
        return False

    def _step_to_event(
        self,
        step: Dict[str, Any],
        raw_ref: str,
        repo_root: str,
        default_agent: str,
        default_session: str,
        default_vendor: str,
    ) -> Optional[Event]:
        tool = step.get("tool")
        args = step.get("args")
        if not isinstance(tool, str) or not isinstance(args, dict):
            return None
        tlow = tool.strip().lower()
        raw_fp = args.get("file_path") or args.get("path") or ""
        if not isinstance(raw_fp, str):
            return None
        rel = safe_rel_path(raw_fp, repo_root=repo_root)
        if not rel:
            rel = external_temp_path(raw_fp, repo_root=repo_root)
            if not rel:
                return None

        agent_id = step.get("agent_id") if isinstance(step.get("agent_id"), str) and step["agent_id"].strip() else default_agent
        session_id = step.get("session_id") if isinstance(step.get("session_id"), str) else default_session
        vendor = step.get("vendor") if isinstance(step.get("vendor"), str) and step["vendor"].strip() else default_vendor
        ts_iso, ts_epoch = parse_timestamp(step.get("timestamp"))
        is_shared, shared_kind = classify_shared_file(rel)

        if tlow in _READ_NAMES:
            ev_id = make_event_id(self.name, "file_read", ts_iso, agent_id, session_id, "", rel, raw_ref, "")
            return Event(
                event_id=ev_id,
                source=self.name,
                event_type="file_read",
                timestamp=ts_iso,
                ts_epoch=ts_epoch,
                agent_id=agent_id,
                vendor=vendor,
                session_id=session_id,
                file_path=rel,
                is_shared_file=is_shared,
                shared_kind=shared_kind,
                summary=f"{tool} {rel}",
                raw_ref=raw_ref,
            )
        if tlow in _WRITE_NAMES:
            content = args.get("content") if isinstance(args.get("content"), str) else ""
            added = split_lines_capped(content)
            chash = sha256_text(content) if content else ""
            ev_id = make_event_id(self.name, "file_write", ts_iso, agent_id, session_id, "", rel, raw_ref, chash)
            return Event(
                event_id=ev_id,
                source=self.name,
                event_type="file_write",
                timestamp=ts_iso,
                ts_epoch=ts_epoch,
                agent_id=agent_id,
                vendor=vendor,
                session_id=session_id,
                file_path=rel,
                is_shared_file=is_shared,
                shared_kind=shared_kind,
                added_lines=added,
                content_hash=chash,
                summary=f"{tool} {rel} ({len(added)} lines)",
                raw_ref=raw_ref,
            )
        if tlow in _EDIT_NAMES:
            old_s = args.get("old_string") if isinstance(args.get("old_string"), str) else ""
            new_s = args.get("new_string") if isinstance(args.get("new_string"), str) else ""
            removed = split_lines_capped(old_s)
            added = split_lines_capped(new_s)
            chash = sha256_text(new_s) if new_s else ""
            bhash = sha256_text(old_s) if old_s else ""
            ev_id = make_event_id(self.name, "file_edit", ts_iso, agent_id, session_id, "", rel, raw_ref, chash)
            return Event(
                event_id=ev_id,
                source=self.name,
                event_type="file_edit",
                timestamp=ts_iso,
                ts_epoch=ts_epoch,
                agent_id=agent_id,
                vendor=vendor,
                session_id=session_id,
                file_path=rel,
                is_shared_file=is_shared,
                shared_kind=shared_kind,
                added_lines=added,
                removed_lines=removed,
                content_hash=chash,
                base_hash=bhash,
                summary=f"{tool} {rel} (+{len(added)}/-{len(removed)})",
                raw_ref=raw_ref,
            )
        return None

    def parse(self, path: str, repo_root: str) -> Tuple[List[Event], List[str]]:
        events: List[Event] = []
        warnings: List[str] = []
        base_name = os.path.basename(path)
        if path.lower().endswith(".json"):
            try:
                with open(path, "rb") as fh:
                    raw = fh.read(MAX_FILE_BYTES).replace(b"\x00", b"").decode("utf-8", errors="replace")
                obj = json.loads(raw)
            except (OSError, json.JSONDecodeError, RecursionError, ValueError) as exc:
                warnings.append(f"{path}: failed to parse cassette JSON ({exc})")
                return events, warnings
            meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
            default_agent = str(meta.get("agent_id") or UNKNOWN_AGENT)
            default_session = str(meta.get("session_id") or "")
            default_vendor = str(meta.get("vendor") or UNKNOWN_VENDOR)
            steps = obj.get("steps")
            if isinstance(steps, list):
                for idx, step in enumerate(steps):
                    if isinstance(step, dict):
                        ev = self._step_to_event(
                            step, f"{base_name}#step{idx}", repo_root, default_agent, default_session, default_vendor
                        )
                        if ev:
                            events.append(ev)
            return events, warnings

        for line_no, row in iter_jsonl_safe(path, warnings):
            ev = self._step_to_event(
                row, f"{base_name}:{line_no}", repo_root, UNKNOWN_AGENT, "", UNKNOWN_VENDOR
            )
            if ev:
                events.append(ev)
        return events, warnings
