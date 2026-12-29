"""Claude Code JSONL session transcript adapter.

Matches the real Claude Code format stored under:
  ~/.claude/projects/<encoded-project-path>/<session-id>.jsonl
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from fleet_ledger_lite.adapters.base import (
    TranscriptAdapter,
    iter_jsonl_safe,
    peek_jsonl_dicts,
    split_lines_capped,
)
from fleet_ledger_lite.models import (
    UNKNOWN_AGENT,
    Event,
    classify_shared_file,
    make_event_id,
    parse_timestamp,
    external_temp_path,
    safe_rel_path,
    sha256_text,
)

_READ_TOOLS = {"Read", "read", "View", "view_file"}
_WRITE_TOOLS = {"Write", "write", "Create", "create_file", "write_to_file"}
_EDIT_TOOLS = {"Edit", "edit", "StrReplace", "NotebookEdit", "replace_file_content"}
_MULTI_EDIT_TOOLS = {"MultiEdit", "multi_edit"}


def _extract_file_path(tool_input: Dict[str, Any]) -> str:
    for key in ("file_path", "path", "notebook_path", "target_file"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


class ClaudeCodeAdapter(TranscriptAdapter):
    name = "claude_code"
    vendor = "anthropic"

    def detect(self, path: str, sample: Optional[List[Dict[str, Any]]] = None) -> bool:
        if not path.lower().endswith(".jsonl"):
            return False
        rows = sample if sample is not None else peek_jsonl_dicts(path)
        for row in rows:
            rtype = row.get("type")
            if rtype in ("user", "assistant", "system", "summary", "progress"):
                if any(k in row for k in ("sessionId", "parentUuid", "gitBranch", "uuid")):
                    return True
                msg = row.get("message")
                if isinstance(msg, dict) and msg.get("role") in ("user", "assistant"):
                    return True
        return False

    def parse(self, path: str, repo_root: str) -> Tuple[List[Event], List[str]]:
        events: List[Event] = []
        warnings: List[str] = []
        base_name = os.path.basename(path)
        session_id = ""
        branch = ""
        cwd = ""

        for line_no, obj in iter_jsonl_safe(path, warnings):
            if isinstance(obj.get("sessionId"), str) and obj["sessionId"].strip():
                session_id = obj["sessionId"].strip()
            if isinstance(obj.get("gitBranch"), str) and obj["gitBranch"].strip():
                branch = obj["gitBranch"].strip()
            if isinstance(obj.get("cwd"), str) and obj["cwd"].strip():
                cwd = obj["cwd"].strip()

            ts_iso, ts_epoch = parse_timestamp(obj.get("timestamp"))
            agent_id = f"claude-code:{session_id[:8]}" if session_id else UNKNOWN_AGENT
            vendor = self.vendor if session_id else "anthropic"

            rtype = obj.get("type")
            if rtype != "assistant":
                continue

            msg = obj.get("message")
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if not isinstance(content, list):
                continue

            for block_idx, block in enumerate(content):
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                tool_name = block.get("name")
                tool_input = block.get("input")
                if not isinstance(tool_name, str) or not isinstance(tool_input, dict):
                    continue
                raw_ref = f"{base_name}:{line_no}#{block_idx}"

                if tool_name in _READ_TOOLS:
                    raw_fp = _extract_file_path(tool_input)
                    rel = safe_rel_path(raw_fp, repo_root=repo_root)
                    if not rel:
                        rel = external_temp_path(raw_fp, repo_root=repo_root)
                        if not rel:
                            continue
                    is_shared, shared_kind = classify_shared_file(rel)
                    ev_id = make_event_id(
                        self.name, "file_read", ts_iso, agent_id, session_id, "", rel, raw_ref, ""
                    )
                    events.append(
                        Event(
                            event_id=ev_id,
                            source=self.name,
                            event_type="file_read",
                            timestamp=ts_iso,
                            ts_epoch=ts_epoch,
                            agent_id=agent_id,
                            vendor=vendor,
                            session_id=session_id,
                            branch=branch,
                            worktree=cwd,
                            file_path=rel,
                            is_shared_file=is_shared,
                            shared_kind=shared_kind,
                            summary=f"{tool_name} {rel}",
                            raw_ref=raw_ref,
                        )
                    )
                elif tool_name in _WRITE_TOOLS:
                    raw_fp = _extract_file_path(tool_input)
                    rel = safe_rel_path(raw_fp, repo_root=repo_root)
                    if not rel:
                        rel = external_temp_path(raw_fp, repo_root=repo_root)
                        if not rel:
                            continue
                    text = tool_input.get("content")
                    if not isinstance(text, str):
                        text = ""
                    added = split_lines_capped(text)
                    chash = sha256_text(text) if text else ""
                    is_shared, shared_kind = classify_shared_file(rel)
                    ev_id = make_event_id(
                        self.name, "file_write", ts_iso, agent_id, session_id, "", rel, raw_ref, chash
                    )
                    events.append(
                        Event(
                            event_id=ev_id,
                            source=self.name,
                            event_type="file_write",
                            timestamp=ts_iso,
                            ts_epoch=ts_epoch,
                            agent_id=agent_id,
                            vendor=vendor,
                            session_id=session_id,
                            branch=branch,
                            worktree=cwd,
                            file_path=rel,
                            is_shared_file=is_shared,
                            shared_kind=shared_kind,
                            added_lines=added,
                            content_hash=chash,
                            summary=f"{tool_name} {rel} ({len(added)} lines)",
                            raw_ref=raw_ref,
                        )
                    )
                elif tool_name in _EDIT_TOOLS:
                    raw_fp = _extract_file_path(tool_input)
                    rel = safe_rel_path(raw_fp, repo_root=repo_root)
                    if not rel:
                        rel = external_temp_path(raw_fp, repo_root=repo_root)
                        if not rel:
                            continue
                    old_s = tool_input.get("old_string")
                    new_s = tool_input.get("new_string")
                    if not isinstance(old_s, str):
                        old_s = ""
                    if not isinstance(new_s, str):
                        new_s = tool_input.get("new_source") if isinstance(tool_input.get("new_source"), str) else ""
                    removed = split_lines_capped(old_s)
                    added = split_lines_capped(new_s)
                    bhash = sha256_text(old_s) if old_s else ""
                    chash = sha256_text(new_s) if new_s else ""
                    is_shared, shared_kind = classify_shared_file(rel)
                    ev_id = make_event_id(
                        self.name, "file_edit", ts_iso, agent_id, session_id, "", rel, raw_ref, chash
                    )
                    events.append(
                        Event(
                            event_id=ev_id,
                            source=self.name,
                            event_type="file_edit",
                            timestamp=ts_iso,
                            ts_epoch=ts_epoch,
                            agent_id=agent_id,
                            vendor=vendor,
                            session_id=session_id,
                            branch=branch,
                            worktree=cwd,
                            file_path=rel,
                            is_shared_file=is_shared,
                            shared_kind=shared_kind,
                            added_lines=added,
                            removed_lines=removed,
                            content_hash=chash,
                            base_hash=bhash,
                            summary=f"{tool_name} {rel} (+{len(added)}/-{len(removed)})",
                            raw_ref=raw_ref,
                        )
                    )
                elif tool_name in _MULTI_EDIT_TOOLS:
                    raw_fp = _extract_file_path(tool_input)
                    rel = safe_rel_path(raw_fp, repo_root=repo_root)
                    edits = tool_input.get("edits")
                    if not rel or not isinstance(edits, list):
                        continue
                    is_shared, shared_kind = classify_shared_file(rel)
                    for e_idx, edit_obj in enumerate(edits[:200]):
                        if not isinstance(edit_obj, dict):
                            continue
                        old_s = edit_obj.get("old_string") if isinstance(edit_obj.get("old_string"), str) else ""
                        new_s = edit_obj.get("new_string") if isinstance(edit_obj.get("new_string"), str) else ""
                        removed = split_lines_capped(old_s)
                        added = split_lines_capped(new_s)
                        bhash = sha256_text(old_s) if old_s else ""
                        chash = sha256_text(new_s) if new_s else ""
                        sub_ref = f"{raw_ref}.{e_idx}"
                        ev_id = make_event_id(
                            self.name, "file_edit", ts_iso, agent_id, session_id, "", rel, sub_ref, chash
                        )
                        events.append(
                            Event(
                                event_id=ev_id,
                                source=self.name,
                                event_type="file_edit",
                                timestamp=ts_iso,
                                ts_epoch=ts_epoch,
                                agent_id=agent_id,
                                vendor=vendor,
                                session_id=session_id,
                                branch=branch,
                                worktree=cwd,
                                file_path=rel,
                                is_shared_file=is_shared,
                                shared_kind=shared_kind,
                                added_lines=added,
                                removed_lines=removed,
                                content_hash=chash,
                                base_hash=bhash,
                                summary=f"{tool_name} {rel} (+{len(added)}/-{len(removed)})",
                                raw_ref=sub_ref,
                            )
                        )

        return events, warnings
