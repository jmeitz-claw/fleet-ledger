"""OpenAI Codex CLI rollout JSONL session transcript adapter.

Matches the real Codex CLI rollout format stored under:
  ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from fleet_ledger_lite.adapters.base import (
    MAX_STORED_LINES,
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

_PATCH_HEADER_RE = re.compile(r"^\*\*\* (Update|Add|Delete) File:\s*(.+?)\s*$")
_SHELL_READ_RE = re.compile(r"\b(?:cat|head|tail|sed\s+-n|less)\s+([A-Za-z0-9_./\-]+)")


def _parse_apply_patch(patch_text: str) -> List[Tuple[str, str, List[str], List[str]]]:
    """Parse Codex apply_patch format into (action, path, added_lines, removed_lines)."""
    results: List[Tuple[str, str, List[str], List[str]]] = []
    cur_action = ""
    cur_path = ""
    added: List[str] = []
    removed: List[str] = []

    def flush() -> None:
        if cur_path:
            results.append((cur_action, cur_path, added[:MAX_STORED_LINES], removed[:MAX_STORED_LINES]))

    for line in patch_text.replace("\r\n", "\n").split("\n"):
        m = _PATCH_HEADER_RE.match(line)
        if m:
            flush()
            cur_action = m.group(1).lower()
            cur_path = m.group(2).strip()
            added = []
            removed = []
            continue
        if line.startswith("*** End Patch") or line.startswith("*** Move to:"):
            continue
        if not cur_path:
            continue
        if line.startswith("@@"):
            continue
        if line.startswith("+") and not line.startswith("+++"):
            added.append(line[1:])
        elif line.startswith("-") and not line.startswith("---"):
            removed.append(line[1:])
    flush()
    return results


def _parse_args(raw_args: Any) -> Dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        s = raw_args.strip()
        if not s:
            return {}
        if s.startswith("{"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, dict):
                    return parsed
            except (json.JSONDecodeError, RecursionError, ValueError):
                pass
        return {"raw": s}
    return {}


class CodexAdapter(TranscriptAdapter):
    name = "codex"
    vendor = "openai"

    def detect(self, path: str, sample: Optional[List[Dict[str, Any]]] = None) -> bool:
        if not path.lower().endswith(".jsonl"):
            return False
        rows = sample if sample is not None else peek_jsonl_dicts(path)
        for row in rows:
            rtype = row.get("type")
            if rtype in ("session_meta", "response_item", "event_msg", "turn_context"):
                if isinstance(row.get("payload"), dict):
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
            rtype = obj.get("type")
            payload = obj.get("payload")
            if not isinstance(payload, dict):
                continue

            ts_iso, ts_epoch = parse_timestamp(obj.get("timestamp") or payload.get("timestamp"))

            if rtype == "session_meta":
                sid = payload.get("session_id") or payload.get("id")
                if isinstance(sid, str) and sid.strip():
                    session_id = sid.strip()
                if isinstance(payload.get("cwd"), str):
                    cwd = payload["cwd"].strip()
                git_info = payload.get("git")
                if isinstance(git_info, dict) and isinstance(git_info.get("branch"), str):
                    branch = git_info["branch"].strip()
                continue

            agent_id = f"codex:{session_id[:8]}" if session_id else UNKNOWN_AGENT
            vendor = self.vendor
            raw_ref = f"{base_name}:{line_no}"

            if rtype == "response_item":
                ptype = payload.get("type")
                tool_name = payload.get("name")
                if ptype in ("custom_tool_call", "function_call") and isinstance(tool_name, str):
                    raw_input = payload.get("input") if "input" in payload else payload.get("arguments")
                    args = _parse_args(raw_input)

                    if tool_name == "apply_patch":
                        patch_text = ""
                        if isinstance(raw_input, str) and "*** " in raw_input:
                            patch_text = raw_input
                        elif isinstance(args.get("patch"), str):
                            patch_text = args["patch"]
                        elif isinstance(args.get("input"), str):
                            patch_text = args["input"]
                        elif isinstance(args.get("raw"), str):
                            patch_text = args["raw"]

                        for p_idx, (action, raw_fp, added, removed) in enumerate(_parse_apply_patch(patch_text)):
                            rel = safe_rel_path(raw_fp, repo_root=repo_root)
                            if not rel:
                                rel = external_temp_path(raw_fp, repo_root=repo_root)
                                if not rel:
                                    continue
                            is_shared, shared_kind = classify_shared_file(rel)
                            ev_type = "file_write" if action == "add" else "file_edit"
                            chash = sha256_text("\n".join(added)) if added else ""
                            bhash = sha256_text("\n".join(removed)) if removed else ""
                            sub_ref = f"{raw_ref}#{p_idx}"
                            ev_id = make_event_id(
                                self.name, ev_type, ts_iso, agent_id, session_id, "", rel, sub_ref, chash
                            )
                            events.append(
                                Event(
                                    event_id=ev_id,
                                    source=self.name,
                                    event_type=ev_type,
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
                                    summary=f"apply_patch ({action}) {rel} (+{len(added)}/-{len(removed)})",
                                    raw_ref=sub_ref,
                                )
                            )
                    elif tool_name in ("read_file", "view_file", "open_file"):
                        raw_fp = args.get("path") or args.get("file_path") or ""
                        rel = safe_rel_path(str(raw_fp), repo_root=repo_root)
                        if rel:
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
                    elif tool_name in ("write_file", "create_file"):
                        raw_fp = args.get("path") or args.get("file_path") or ""
                        rel = safe_rel_path(str(raw_fp), repo_root=repo_root)
                        if not rel:
                            rel = external_temp_path(str(raw_fp), repo_root=repo_root)
                        if rel:
                            content = args.get("content") if isinstance(args.get("content"), str) else ""
                            added = split_lines_capped(content)
                            chash = sha256_text(content) if content else ""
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
                    elif tool_name in ("exec_command", "shell_command", "shell"):
                        cmd = args.get("cmd") or args.get("command") or ""
                        if isinstance(cmd, list):
                            cmd = " ".join(str(x) for x in cmd)
                        if isinstance(cmd, str) and cmd.strip():
                            for m_idx, m in enumerate(_SHELL_READ_RE.finditer(cmd)):
                                rel = safe_rel_path(m.group(1), repo_root=repo_root)
                                if not rel:
                                    rel = external_temp_path(m.group(1), repo_root=repo_root)
                                    if not rel:
                                        continue
                                is_shared, shared_kind = classify_shared_file(rel)
                                if not is_shared:
                                    continue
                                sub_ref = f"{raw_ref}#cmd{m_idx}"
                                ev_id = make_event_id(
                                    self.name, "file_read", ts_iso, agent_id, session_id, "", rel, sub_ref, ""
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
                                        summary=f"{tool_name} read {rel}",
                                        raw_ref=sub_ref,
                                    )
                                )

        return events, warnings
