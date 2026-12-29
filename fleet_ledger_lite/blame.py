"""Line-by-line agent/session/time blame for shared rules, memory, and code files."""

from __future__ import annotations

import os
import re
from typing import Dict, List, Tuple

from fleet_ledger_lite.git_collector import _run_git, infer_commit_identity, is_git_repo
from fleet_ledger_lite.models import (
    UNKNOWN_AGENT,
    UNKNOWN_VENDOR,
    BlameLine,
    Event,
    parse_timestamp,
    safe_rel_path,
)


def _norm(line: str) -> str:
    return re.sub(r"\s+", " ", line.strip())


def _git_blame_lines(repo_root: str, rel_path: str) -> Dict[int, Tuple[str, str, str, str, str]]:
    if not is_git_repo(repo_root):
        return {}
    rc, out, _ = _run_git(repo_root, ["blame", "--line-porcelain", "--", rel_path])
    if rc != 0:
        return {}

    result: Dict[int, Tuple[str, str, str, str, str]] = {}
    commit_cache: Dict[str, Tuple[str, str, str, str]] = {}

    cur_sha = ""
    cur_line = 0
    author = ""
    mail = ""
    author_time = ""
    summary = ""

    for raw in out.splitlines():
        if re.match(r"^[0-9a-f]{40}\s+\d+\s+\d+", raw):
            parts = raw.split()
            cur_sha = parts[0]
            cur_line = int(parts[2])
            author = ""
            mail = ""
            author_time = ""
            summary = ""
        elif raw.startswith("author "):
            author = raw[len("author "):].strip()
        elif raw.startswith("author-mail "):
            mail = raw[len("author-mail "):].strip().strip("<>")
        elif raw.startswith("author-time "):
            author_time = raw[len("author-time "):].strip()
        elif raw.startswith("summary "):
            summary = raw[len("summary "):].strip()
        elif raw.startswith("\t"):
            if cur_sha and cur_sha == "0" * 40:
                result[cur_line] = ("", UNKNOWN_AGENT, UNKNOWN_VENDOR, "", "")
            elif cur_sha:
                if cur_sha not in commit_cache:
                    aid, vendor, sid = infer_commit_identity(author, mail, summary)
                    ts_iso, _ = parse_timestamp(author_time)
                    commit_cache[cur_sha] = (aid, vendor, sid, ts_iso)
                aid, vendor, sid, ts_iso = commit_cache[cur_sha]
                result[cur_line] = (cur_sha, aid, vendor, sid, ts_iso)

    return result


def blame_file(
    repo_root: str,
    file_path: str,
    events: List[Event],
) -> List[BlameLine]:
    """Attribute each line of file_path to an agent, session, and timestamp."""
    rel = safe_rel_path(file_path, repo_root=repo_root)
    if not rel:
        raise ValueError(f"Unsafe or invalid repository path: {file_path}")
    full = os.path.join(repo_root, rel)
    if not os.path.isfile(full):
        raise FileNotFoundError(f"File not found: {rel}")

    with open(full, "rb") as fh:
        raw_lines = fh.read().replace(b"\x00", b"").decode("utf-8", errors="replace").splitlines()

    tx_by_line: Dict[str, Event] = {}
    git_by_line: Dict[str, Event] = {}
    for ev in sorted(events, key=lambda e: (e.ts_epoch, e.event_id)):
        if ev.file_path != rel:
            continue
        if ev.event_type not in ("file_write", "file_edit", "commit"):
            continue
        added_norm = {_norm(x) for x in ev.added_lines if _norm(x)}
        for ln in ev.removed_lines:
            n = _norm(ln)
            if n and n not in added_norm:
                tx_by_line.pop(n, None)
                git_by_line.pop(n, None)
        target = git_by_line if ev.source == "git" else tx_by_line
        for n in added_norm:
            target.setdefault(n, ev)

    gb = _git_blame_lines(repo_root, rel)

    out: List[BlameLine] = []
    for idx, text in enumerate(raw_lines, start=1):
        n = _norm(text)
        tx_ev = tx_by_line.get(n) if n else None
        git_ev = git_by_line.get(n) if n else None
        gb_entry = gb.get(idx)

        if tx_ev is not None and (git_ev is None or git_ev.ts_epoch >= tx_ev.ts_epoch - 120):
            sha = gb_entry[0] if gb_entry else (git_ev.commit_sha if git_ev else "")
            out.append(
                BlameLine(
                    line_no=idx,
                    text=text,
                    agent_id=tx_ev.agent_id,
                    vendor=tx_ev.vendor,
                    session_id=tx_ev.session_id,
                    timestamp=tx_ev.timestamp,
                    source=tx_ev.source,
                    commit_sha=sha,
                    confidence="high",
                )
            )
        elif git_ev is not None:
            out.append(
                BlameLine(
                    line_no=idx,
                    text=text,
                    agent_id=git_ev.agent_id,
                    vendor=git_ev.vendor,
                    session_id=git_ev.session_id,
                    timestamp=git_ev.timestamp,
                    source="git",
                    commit_sha=git_ev.commit_sha,
                    confidence="high" if git_ev.agent_id != UNKNOWN_AGENT else "low",
                )
            )
        elif gb_entry is not None and gb_entry[1] != UNKNOWN_AGENT:
            sha, aid, vendor, sid, ts_iso = gb_entry
            out.append(
                BlameLine(
                    line_no=idx,
                    text=text,
                    agent_id=aid,
                    vendor=vendor,
                    session_id=sid,
                    timestamp=ts_iso,
                    source="git-blame",
                    commit_sha=sha,
                    confidence="medium",
                )
            )
        else:
            out.append(
                BlameLine(
                    line_no=idx,
                    text=text,
                    agent_id=UNKNOWN_AGENT,
                    vendor=UNKNOWN_VENDOR,
                    session_id="",
                    timestamp="",
                    source="untraced",
                    commit_sha="",
                    confidence="low",
                )
            )

    return out
