"""Core data models, shared-file classification, and safe path handling for FleetLedger."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

UNKNOWN_AGENT = "unknown"
UNKNOWN_VENDOR = "unknown"

RULE_METADATA: Dict[str, Dict[str, str]] = {
    "FL001": {
        "id": "FL001",
        "name": "LostUpdate",
        "short": "Lost update on shared non-code file",
        "severity": "error",
        "description": (
            "Two agents wrote the same shared non-code file (memory, rules, or task list) "
            "from the same earlier version, and one write dropped the other's content."
        ),
    },
    "FL002": {
        "id": "FL002",
        "name": "Clobber",
        "short": "Recent agent lines removed by another agent",
        "severity": "error",
        "description": (
            "An agent's write removed lines that a different agent had added shortly before."
        ),
    },
    "FL005": {
        "id": "FL005",
        "name": "RuleDrift",
        "short": "Agent-authored rule drift or untraceable rule line",
        "severity": "warning",
        "description": (
            "A rule or memory line was added by an AI agent (drift) or cannot be traced "
            "to any collected commit or transcript."
        ),
    },
    "FL007": {
        "id": "FL007",
        "name": "UnattributedChange",
        "short": "Change to a shared file not explained by any transcript",
        "severity": "warning",
        "description": (
            "A change to a shared file (rules, memory, or task list) has no matching "
            "session transcript explaining who made it."
        ),
    },
}

_RULE_BASENAMES = {
    "claude.md",
    "agents.md",
    "agent.md",
    "cursor.md",
    "codex.md",
    ".cursorrules",
    ".clinerules",
    ".windsurfrules",
    "copilot-instructions.md",
}

_MEMORY_BASENAMES = {
    "memory.md",
    "handoff.md",
    "context.md",
    "scratchpad.md",
    "lessons.md",
    "decisions.md",
}

_TASK_BASENAMES = {
    "tasks.md",
    "todo.md",
    "plan.md",
    "roadmap.md",
    "backlog.md",
    "tasks.json",
    "todo.json",
}


_WIN_ABS_RE = re.compile(r"^[A-Za-z]:/")

_TEMP_PREFIXES = ("/tmp/", "/var/tmp/", "/private/tmp/", "/dev/shm/")


def external_temp_path(raw_path, repo_root=None):
    """Return 'external:<normpath>' for an absolute path in a shared temp directory
    outside the repository, else None. The file itself is never opened."""
    if not raw_path or not isinstance(raw_path, str) or "\x00" in raw_path:
        return None
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned.startswith("/"):
        return None
    norm = posixpath.normpath(cleaned)
    if not norm.startswith(_TEMP_PREFIXES):
        return None
    if repo_root:
        root = posixpath.normpath(os.path.abspath(repo_root))
        if norm == root or norm.startswith(root.rstrip("/") + "/"):
            return None
    return "external:" + norm


def classify_shared_file(rel_path: str) -> Tuple[bool, str]:
    """Classify whether a normalized repo-relative path is a shared non-code file.

    Returns (is_shared, kind) where kind is 'rules', 'memory', 'tasks', or ''.
    """
    if not rel_path:
        return False, ""
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    low = norm.lower()
    base = posixpath.basename(low)
    parts = [p for p in low.split("/") if p]

    if base in _RULE_BASENAMES:
        parts_dirs = parts[:-1]
        if "docs" in parts_dirs and not any(p in (".claude", ".cursor", ".codex", ".github") for p in parts_dirs):
            return False, ""
        return True, "rules"
    if len(parts) >= 2 and parts[0] in (".cursor", ".claude", ".codex", ".github"):
        if "rules" in parts or base.endswith(".mdc") or base in _RULE_BASENAMES:
            return True, "rules"
        if "memory" in parts or base in _MEMORY_BASENAMES:
            return True, "memory"
    _, ext = posixpath.splitext(base)
    is_prose_ext = ext in ("", ".md", ".markdown", ".txt", ".mdc", ".rst")
    if base.startswith(("changelog", "history", "license", "contributing")):
        return False, ""
    if base in _MEMORY_BASENAMES or (is_prose_ext and any(p in ("memory", ".agent-memory", "memories") for p in parts[:-1])):
        return True, "memory"
    if base in _TASK_BASENAMES or (is_prose_ext and any(p in ("tasks", ".tasks") for p in parts[:-1])):
        return True, "tasks"
    return False, ""


def safe_rel_path(raw_path: str, repo_root: Optional[str] = None) -> Optional[str]:
    """Normalize a file path to a safe repo-relative POSIX path.

    Rejects NUL bytes, path traversal escaping repo_root, and absolute paths
    outside repo_root. Returns None if the path is unsafe or empty.
    """
    if not raw_path or not isinstance(raw_path, str):
        return None
    if "\x00" in raw_path:
        return None
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        return None

    # Strip surrounding quotes if present
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    if not cleaned:
        return None

    # Windows drive-letter (C:/...) and UNC (//server/share/...) paths are absolute even on POSIX.
    win_abs = bool(_WIN_ABS_RE.match(cleaned)) or cleaned.startswith("//")
    if win_abs and (cleaned.startswith("//") or not os.path.isabs(cleaned)):
        if not repo_root:
            return None
        root_norm = posixpath.normpath(repo_root.replace("\\", "/"))
        if _WIN_ABS_RE.match(root_norm) or root_norm.startswith("//"):
            if cleaned.lower().startswith(root_norm.rstrip("/").lower() + "/"):
                cleaned = cleaned[len(root_norm.rstrip("/")) + 1:]
            else:
                return None
        else:
            # Transcript recorded on Windows, audited on POSIX: keep the part below the
            # repository directory name, if that name appears in the path.
            base = posixpath.basename(root_norm.rstrip("/"))
            marker = "/" + base.lower() + "/"
            idx = cleaned.lower().rfind(marker)
            if not base or idx < 0:
                return None
            cleaned = cleaned[idx + len(marker):]
        win_abs = False
        if not cleaned:
            return None

    if os.path.isabs(cleaned):
        if not repo_root:
            return None
        try:
            root_real = os.path.realpath(repo_root)
            # Do not blindly follow symlinks outside repo_root; use normpath + realpath check
            target_norm = os.path.normpath(cleaned)
            target_real = os.path.realpath(target_norm) if os.path.exists(target_norm) else target_norm
            root_prefix = root_real.rstrip(os.sep) + os.sep
            if target_real == root_real:
                return None
            if target_real.startswith(root_prefix):
                rel = os.path.relpath(target_real, root_real)
            elif target_norm.startswith(os.path.normpath(repo_root).rstrip(os.sep) + os.sep):
                rel = os.path.relpath(target_norm, os.path.normpath(repo_root))
            else:
                return None
        except (ValueError, OSError):
            return None
        cleaned = rel.replace("\\", "/")

    # Normalize POSIX path and reject traversal
    norm = posixpath.normpath(cleaned)
    if norm in ("", ".", "..") or norm.startswith("../") or norm.startswith("/"):
        return None
    if any(seg == ".." for seg in norm.split("/")):
        return None
    if repo_root:
        try:
            root_real = os.path.realpath(repo_root)
            cand = os.path.join(root_real, norm)
            if os.path.lexists(cand):
                cand_real = os.path.realpath(cand)
                if cand_real != root_real and not cand_real.startswith(root_real.rstrip(os.sep) + os.sep):
                    return None
        except OSError:
            return None
    return norm


def parse_timestamp(value: Any) -> Tuple[str, float]:
    """Parse RFC 3339 / ISO 8601 / Unix seconds / Unix milliseconds into (iso_utc, epoch)."""
    if value is None or value == "":
        return "", 0.0
    if isinstance(value, (int, float)):
        num = float(value)
        if num != num or num == float("inf") or num == float("-inf"):
            return "", 0.0
        # Heuristic: > 1e12 is milliseconds
        if num > 1e12:
            num = num / 1000.0
        if num < 0 or num > 4.1e9:
            return "", 0.0
        dt = datetime.fromtimestamp(num, tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), num
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return "", 0.0
        # Numeric string
        if re.fullmatch(r"\d+(?:\.\d+)?", s):
            return parse_timestamp(float(s))
        # ISO 8601
        iso = s
        if iso.endswith("Z"):
            iso = iso[:-1] + "+00:00"
        # Trim sub-microsecond nanoseconds if present (Python 3.9 fromisoformat only accepts up to 6 digits)
        iso = re.sub(r"(\.\d{6})\d+", r"\1", iso)
        # Python 3.9 fromisoformat doesn't like space+Z or missing colon in tz offset
        iso = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", iso)
        try:
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), dt.timestamp()
        except ValueError:
            return "", 0.0
    return "", 0.0


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def make_event_id(
    source: str,
    event_type: str,
    timestamp: str,
    agent_id: str,
    session_id: str,
    commit_sha: str,
    file_path: str,
    raw_ref: str,
    content_hash: str,
) -> str:
    """Deterministic event ID for idempotent append-only ingestion."""
    key = "|".join(
        [
            source,
            event_type,
            timestamp,
            agent_id,
            session_id,
            commit_sha,
            file_path,
            raw_ref,
            content_hash,
        ]
    )
    return hashlib.sha256(key.encode("utf-8", errors="replace")).hexdigest()[:32]


@dataclass
class Event:
    event_id: str
    source: str  # "git" | "claude_code" | "codex" | "generic_trace"
    event_type: str  # "commit" | "file_write" | "file_edit" | "file_read" | "tool_call" | "session_start" | "branch_tip"
    timestamp: str  # UTC ISO-8601
    ts_epoch: float
    agent_id: str = UNKNOWN_AGENT
    vendor: str = UNKNOWN_VENDOR
    session_id: str = ""
    branch: str = ""
    worktree: str = ""
    commit_sha: str = ""
    parent_shas: List[str] = field(default_factory=list)
    file_path: str = ""
    is_shared_file: bool = False
    shared_kind: str = ""
    added_lines: List[str] = field(default_factory=list)
    removed_lines: List[str] = field(default_factory=list)
    content_hash: str = ""
    base_hash: str = ""
    summary: str = ""
    raw_ref: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Finding:
    rule_id: str
    severity: str  # "error" | "warning" | "note"
    confidence: str  # "high" | "medium" | "low"
    title: str
    message: str
    file_path: str = ""
    line: int = 1
    agents: List[str] = field(default_factory=list)
    sessions: List[str] = field(default_factory=list)
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    remediation: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BlameLine:
    line_no: int
    text: str
    agent_id: str
    vendor: str
    session_id: str
    timestamp: str
    source: str
    commit_sha: str
    confidence: str  # "high" | "medium" | "low"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class AuditResult:
    repo_root: str
    db_path: str
    generated_at: str
    event_count: int
    agents_seen: List[str]
    vendors_seen: List[str]
    shared_files_seen: List[str]
    findings: List[Finding]
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        counts = {"error": 0, "warning": 0, "note": 0}
        by_rule: Dict[str, int] = {}
        for f in self.findings:
            counts[f.severity] = counts.get(f.severity, 0) + 1
            by_rule[f.rule_id] = by_rule.get(f.rule_id, 0) + 1
        return {
            "schema": "fleet-ledger.audit",
            "version": "1.0",
            "repo_root": self.repo_root,
            "db_path": self.db_path,
            "generated_at": self.generated_at,
            "summary": {
                "event_count": self.event_count,
                "finding_count": len(self.findings),
                "by_severity": counts,
                "by_rule": by_rule,
                "agents_seen": self.agents_seen,
                "vendors_seen": self.vendors_seen,
                "shared_files_seen": self.shared_files_seen,
            },
            "findings": [f.to_dict() for f in self.findings],
            "warnings": self.warnings,
        }
