"""Read-only Git history, branch, and worktree collector for FleetLedger."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Dict, List, Optional, Tuple

from fleet_ledger_lite.models import (
    UNKNOWN_AGENT,
    UNKNOWN_VENDOR,
    Event,
    classify_shared_file,
    make_event_id,
    parse_timestamp,
    safe_rel_path,
    sha256_text,
)

GIT_TIMEOUT_SEC = 30
MAX_DIFF_LINES_PER_FILE = 1500

_AGENT_PATTERNS: List[Tuple[re.Pattern, str, str]] = [
    (re.compile(r"claude[-\s_]?code|anthropic|noreply@anthropic\.com|\bclaude\b.*\[bot\]|co-authored-by:.*claude", re.I), "claude-code", "anthropic"),
    (re.compile(r"\bcodex\b|codex@openai\.com|openai[-\s_]?codex|co-authored-by:.*codex", re.I), "codex", "openai"),
    (re.compile(r"cursoragent|cursor[-\s_]?agent|co-authored-by:.*cursor", re.I), "cursor-agent", "cursor"),
    (re.compile(r"copilot[-\s_]?swe[-\s_]?agent|github-copilot|co-authored-by:.*copilot", re.I), "copilot", "github"),
    (re.compile(r"devin-ai-integration|\bdevin\b\[bot\]|co-authored-by:.*devin", re.I), "devin", "cognition"),
    (re.compile(r"\baider\b|co-authored-by:.*aider", re.I), "aider", "aider"),
    # Devin commits authored under Cognition addresses (no [bot] suffix).
    (re.compile(r"\bdevin@cognition(?:-labs)?\.(?:ai|com)\b", re.I), "devin", "cognition"),
    # Amp (Sourcegraph): author or co-author Amp <amp@ampcode.com>.
    (re.compile(r"\bamp@ampcode\.com\b|co-authored-by:\s*amp\s*<", re.I), "amp", "amp"),
    # Gemini Code Assist bot co-author trailer.
    (re.compile(r"gemini-code-assist", re.I), "gemini", "google"),
    # Google Jules bot author.
    (re.compile(r"google-labs-jules\[bot\]", re.I), "jules", "google"),
]

_EXPLICIT_AGENT_TRAILER = re.compile(r"^(?:Agent|X-Agent|AI-Agent):\s*(.+)$", re.I | re.M)
_SESSION_TRAILER = re.compile(r"^(?:Session-Id|X-Session-Id|Agent-Session):\s*(.+)$", re.I | re.M)
_DIFF_FILE_RE = re.compile(r"^diff --git a/(.+?) b/(.+?)$")
_INDEX_RE = re.compile(r"^index ([0-9a-f]+)\.\.([0-9a-f]+)")


def _run_git(repo_root: str, args: List[str], timeout: int = GIT_TIMEOUT_SEC) -> Tuple[int, str, str]:
    """Run a strictly read-only git command safely."""
    if not shutil.which("git"):
        return 127, "", "git executable not found in PATH"
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        proc = subprocess.run(
            ["git", "--no-pager", "-c", "core.quotepath=false", "-C", repo_root] + args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"git {' '.join(args[:3])} timed out after {timeout}s"
    except OSError as exc:
        return 126, "", str(exc)
    out = proc.stdout.decode("utf-8", errors="replace")
    err = proc.stderr.decode("utf-8", errors="replace")
    return proc.returncode, out, err


def is_git_repo(repo_root: str) -> bool:
    rc, out, _ = _run_git(repo_root, ["rev-parse", "--is-inside-work-tree"])
    return rc == 0 and out.strip() == "true"


def infer_commit_identity(
    author_name: str,
    author_email: str,
    message: str,
) -> Tuple[str, str, str]:
    """Infer (agent_id, vendor, session_id) strictly from commit metadata & trailers.

    Never guesses: returns ('unknown', 'unknown', '') if identity cannot be established.
    """
    session_id = ""
    sm = _SESSION_TRAILER.search(message or "")
    if sm:
        session_id = sm.group(1).strip()

    am = _EXPLICIT_AGENT_TRAILER.search(message or "")
    if am:
        raw_agent = am.group(1).strip()
        low = raw_agent.lower()
        vendor = UNKNOWN_VENDOR
        for pat, _, v in _AGENT_PATTERNS:
            if pat.search(low):
                vendor = v
                break
        return raw_agent, vendor, session_id

    trailer_lines = [
        ln for ln in (message or "").splitlines()
        if re.match(r"^(?:co-authored-by|signed-off-by|generated-by|authored-by|agent|x-agent|ai-agent):\s*", ln.strip(), re.I)
    ]
    identity_surface = f"{author_name} <{author_email}>\n" + "\n".join(trailer_lines)
    for pat, agent_label, vendor in _AGENT_PATTERNS:
        if pat.search(identity_surface):
            aid = f"{agent_label}:{session_id[:8]}" if session_id else f"{agent_label}:git"
            return aid, vendor, session_id

    if "[bot]" in author_name.lower() or "[bot]" in author_email.lower():
        bot_name = author_name.strip() or author_email.strip()
        return f"bot:{bot_name}", UNKNOWN_VENDOR, session_id

    clean_email = (author_email or "").strip()
    clean_name = (author_name or "").strip()
    if clean_email:
        return f"human:{clean_email}", "human", session_id
    if clean_name:
        return f"human:{clean_name}", "human", session_id
    return UNKNOWN_AGENT, UNKNOWN_VENDOR, session_id


def _list_worktrees(repo_root: str) -> Dict[str, str]:
    rc, out, _ = _run_git(repo_root, ["worktree", "list", "--porcelain"])
    if rc != 0:
        return {}
    mapping: Dict[str, str] = {}
    cur_wt = ""
    for line in out.splitlines():
        if line.startswith("worktree "):
            cur_wt = line[len("worktree "):].strip()
        elif line.startswith("branch "):
            ref = line[len("branch "):].strip()
            branch = ref.replace("refs/heads/", "", 1)
            if cur_wt and branch:
                mapping[branch] = cur_wt
    return mapping


def _commit_branch_map(repo_root: str) -> Dict[str, str]:
    rc, out, _ = _run_git(
        repo_root,
        ["for-each-ref", "--format=%(refname:short)", "refs/heads"],
    )
    if rc != 0:
        return {}
    branches = [b.strip() for b in out.splitlines() if b.strip()]
    branches.sort(key=lambda b: (0 if b in ("main", "master") else 1, b))
    sha_to_branch: Dict[str, str] = {}
    main_shas = set()
    for b in branches:
        rc2, log_out, _ = _run_git(repo_root, ["rev-list", "--max-count=500", b])
        if rc2 != 0:
            continue
        shas = [s.strip() for s in log_out.splitlines() if s.strip()]
        if b in ("main", "master"):
            main_shas.update(shas)
            for s in shas:
                sha_to_branch.setdefault(s, b)
        else:
            for s in shas:
                if s not in main_shas:
                    sha_to_branch[s] = b
                else:
                    sha_to_branch.setdefault(s, b)
    return sha_to_branch


def _parse_commit_diff(diff_text: str, repo_root: str) -> List[Tuple[str, str, str, List[str], List[str]]]:
    results: List[Tuple[str, str, str, List[str], List[str]]] = []
    cur_path: Optional[str] = None
    base_hash = ""
    content_hash = ""
    added: List[str] = []
    removed: List[str] = []

    def flush() -> None:
        if cur_path:
            results.append((cur_path, base_hash, content_hash, added[:MAX_DIFF_LINES_PER_FILE], removed[:MAX_DIFF_LINES_PER_FILE]))

    for line in diff_text.splitlines():
        m = _DIFF_FILE_RE.match(line)
        if m:
            flush()
            raw_b = m.group(2).strip().strip('"')
            cur_path = safe_rel_path(raw_b, repo_root=repo_root)
            base_hash = ""
            content_hash = ""
            added = []
            removed = []
            continue
        if cur_path is None:
            continue
        im = _INDEX_RE.match(line)
        if im:
            base_hash = im.group(1)
            content_hash = im.group(2)
            continue
        if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
            continue
        if line.startswith("+"):
            if len(added) < MAX_DIFF_LINES_PER_FILE:
                added.append(line[1:])
        elif line.startswith("-"):
            if len(removed) < MAX_DIFF_LINES_PER_FILE:
                removed.append(line[1:])
    flush()
    return results


def collect_git_events(
    repo_root: str,
    max_commits: int = 300,
    since: Optional[str] = None,
) -> Tuple[List[Event], List[str]]:
    """Collect commit and file-change events from git history (all branches & worktrees)."""
    events: List[Event] = []
    warnings: List[str] = []

    if not os.path.isdir(repo_root):
        warnings.append(f"Repository path does not exist: {repo_root}")
        return events, warnings

    if not shutil.which("git"):
        warnings.append("git binary not found; skipping git collection")
        return events, warnings

    if not is_git_repo(repo_root):
        warnings.append(f"{repo_root}: not a git repository; skipping git collection")
        return events, warnings

    rc_head, _, _ = _run_git(repo_root, ["rev-parse", "--verify", "HEAD"])
    if rc_head != 0:
        warnings.append(f"{repo_root}: repository has no commits yet")
        return events, warnings

    worktrees = _list_worktrees(repo_root)
    sha_to_branch = _commit_branch_map(repo_root)

    sep_rec = "\x1e"
    sep_fld = "\x1f"
    fmt = f"{sep_rec}%H{sep_fld}%P{sep_fld}%aI{sep_fld}%an{sep_fld}%ae{sep_fld}%s{sep_fld}%b"
    log_args = ["log", "--all", f"--max-count={max_commits}", f"--format={fmt}"]
    if since:
        log_args.append(f"--since={since}")

    rc, out, err = _run_git(repo_root, log_args)
    if rc != 0:
        warnings.append(f"git log failed: {err.strip()}")
        return events, warnings

    commits: List[Dict[str, str]] = []
    for chunk in out.split(sep_rec):
        chunk = chunk.strip("\n\r")
        if not chunk:
            continue
        parts = chunk.split(sep_fld)
        if len(parts) < 6:
            continue
        sha = parts[0].strip()
        parents = parts[1].strip()
        date_iso = parts[2].strip()
        aname = parts[3].strip()
        aemail = parts[4].strip()
        subj = parts[5].strip()
        body = parts[6].strip() if len(parts) > 6 else ""
        commits.append(
            {
                "sha": sha,
                "parents": parents,
                "date": date_iso,
                "aname": aname,
                "aemail": aemail,
                "subject": subj,
                "message": f"{subj}\n{body}".strip(),
            }
        )

    for c in commits:
        sha = c["sha"]
        parent_shas = [p for p in c["parents"].split() if p]
        ts_iso, ts_epoch = parse_timestamp(c["date"])
        agent_id, vendor, session_id = infer_commit_identity(c["aname"], c["aemail"], c["message"])
        branch = sha_to_branch.get(sha, "")
        wt = worktrees.get(branch, repo_root)

        rc_d, diff_out, _ = _run_git(
            repo_root,
            ["diff-tree", "--no-commit-id", "-r", "--root", "-M", "-U0", "-p", sha],
        )
        if rc_d != 0:
            continue
        file_diffs = _parse_commit_diff(diff_out, repo_root=repo_root)
        for rel_path, base_hash, content_hash, added, removed in file_diffs:
            is_shared, shared_kind = classify_shared_file(rel_path)
            if not content_hash and added:
                content_hash = sha256_text("\n".join(added))
            ev_id = make_event_id(
                "git", "commit", ts_iso, agent_id, session_id, sha, rel_path, sha[:12], content_hash
            )
            events.append(
                Event(
                    event_id=ev_id,
                    source="git",
                    event_type="commit",
                    timestamp=ts_iso,
                    ts_epoch=ts_epoch,
                    agent_id=agent_id,
                    vendor=vendor,
                    session_id=session_id,
                    branch=branch,
                    worktree=wt,
                    commit_sha=sha,
                    parent_shas=parent_shas,
                    file_path=rel_path,
                    is_shared_file=is_shared,
                    shared_kind=shared_kind,
                    added_lines=added,
                    removed_lines=removed,
                    content_hash=content_hash,
                    base_hash=base_hash,
                    summary=c["subject"][:200],
                    raw_ref=sha[:12],
                )
            )

    return events, warnings


def get_working_tree_modified_shared_files(repo_root: str) -> List[str]:
    """Return repo-relative paths of shared files with uncommitted modifications (read-only)."""
    if not is_git_repo(repo_root):
        return []
    rc, out, _ = _run_git(repo_root, ["status", "--porcelain"])
    if rc != 0:
        return []
    modified: List[str] = []
    for line in out.splitlines():
        if len(line) < 4:
            continue
        raw_fp = line[3:].strip()
        if " -> " in raw_fp:
            raw_fp = raw_fp.split(" -> ", 1)[1].strip()
        rel = safe_rel_path(raw_fp.strip('"'), repo_root=repo_root)
        if rel:
            is_shared, _ = classify_shared_file(rel)
            if is_shared:
                modified.append(rel)
    return sorted(set(modified))


def drop_unreachable_git_events(repo_root: str, events: List[Event]) -> Tuple[List[Event], int]:
    """Drop stored git events whose commit is no longer reachable from any ref.

    The ledger is append-only, so commits rewritten by a rebase, amend, or force-push stay
    stored. Auditing them alongside their replacements would compare a change with its own
    rewritten copy. Returns (kept_events, dropped_count). If git cannot list refs, nothing is dropped.
    """
    git_shas = {e.commit_sha for e in events if e.source == "git" and e.commit_sha}
    if not git_shas or not is_git_repo(repo_root):
        return events, 0
    rc, out, _ = _run_git(repo_root, ["rev-list", "--all"], timeout=120)
    if rc != 0:
        return events, 0
    reachable = set(out.split())
    if not reachable:
        return events, 0
    kept = [e for e in events if not (e.source == "git" and e.commit_sha and e.commit_sha not in reachable)]
    return kept, len(events) - len(kept)
