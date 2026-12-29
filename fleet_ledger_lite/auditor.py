"""Deterministic, high-precision multi-agent audit engine (FL001-FL007)."""

from __future__ import annotations

import difflib
import os
import posixpath
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set, Tuple

from fleet_ledger_lite.blame import _git_blame_lines
from fleet_ledger_lite.git_collector import _run_git, get_working_tree_modified_shared_files
from fleet_ledger_lite.ignore import (
    PathFilter,
    is_template_or_prompt_path,
    load_ignore_patterns,
    looks_like_prompt_text,
)
from fleet_ledger_lite import recall
from fleet_ledger_lite.models import (
    UNKNOWN_AGENT,
    AuditResult,
    Event,
    Finding,
    classify_shared_file,
    safe_rel_path,
)

DEFAULT_CLOBBER_WINDOW_SEC = 86400.0  # 24 hours
CORRELATION_WINDOW_SEC = 3600.0       # 1 hour between transcript edit and git commit
_CODE_FENCE = "\x60" * 3

_AI_PREFIXES = (
    "claude-code:",
    "codex:",
    "cursor-agent:",
    "copilot:",
    "devin:",
    "aider:",
    "amp:",
    "gemini:",
    "jules:",
    "bot:",
)

_TASK_ID_RE = re.compile(r"\b(?:TASK|ISSUE|TICKET|BUG|FEAT|JIRA|GH|PR)[-_#]?(\d+)\b", re.I)
_DEF_RE = re.compile(r"^\s*(?:async\s+)?(?:def|class|function)\s+([A-Za-z_][A-Za-z0-9_]*)")
_TOKEN_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_.-]{2,}")

_POS_DIRECTIVE_RE = re.compile(
    r"\b(always|must|prefer|require|enforce|enable|use|keep)\b", re.I
)
_NEG_DIRECTIVE_RE = re.compile(
    r"\b(never|do not|don't|dont|avoid|disable|forbid|ban|prohibit)\b", re.I
)
_KV_NUMBER_RE = re.compile(
    r"\b(indent|indentation|port|timeout|max[_\s-]?retries|line[_\s-]?length|tab[_\s-]?width)\b[^\d\n]{0,20}(\d+)",
    re.I,
)

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "when", "where",
    "your", "our", "all", "any", "are", "not", "can", "will", "should", "would",
    "always", "never", "must", "prefer", "avoid", "use", "using", "do", "dont",
    "enable", "disable", "forbid", "ban", "prohibit", "require", "enforce", "keep",
    "code", "file", "files", "project", "repo", "repository", "rule", "rules",
    "note", "notes", "please", "make", "sure", "only", "before", "after", "every",
}


def _is_human(agent_id: str, vendor: str) -> bool:
    return vendor == "human" or (agent_id or "").startswith("human:")


def is_ai_agent(agent_id: str, vendor: str) -> bool:
    if vendor and vendor not in ("human", "unknown"):
        return True
    low = (agent_id or "").lower()
    return any(low.startswith(p) for p in _AI_PREFIXES)


def _norm_line(line: str) -> str:
    # str.split() collapses the same whitespace as re.sub(r"\s+", " ", ...) without
    # allocating regex match objects for every line.
    return " ".join(line.split())


def _substantive_lines(lines: List[str]) -> Set[str]:
    # Not memoized: a process-wide cache keyed by list id kept every changed-line
    # list and its normalized copy alive and cost hundreds of MB on large repos.
    return _substantive_lines_uncached(lines)


def _substantive_lines_uncached(lines: List[str]) -> Set[str]:
    out: Set[str] = set()
    for ln in lines:
        n = _norm_line(ln)
        if len(n) < 4:
            continue
        if n in ("{", "}", "[", "]", "pass", "return", "---", _CODE_FENCE):
            continue
        out.add(n)
    return out


def _is_rule_line(line: str) -> bool:
    s = line.strip()
    if len(s) < 10:
        return False
    if s.startswith("#") or s.startswith(_CODE_FENCE) or s.startswith("---") or s.startswith("==="):
        return False
    if s.startswith("|") and s.endswith("|"):
        return False
    if s.startswith("<!--") and s.endswith("-->"):
        return False
    return True


def _correlate_git_and_transcripts(events: List[Event]) -> Tuple[Dict[str, Event], Set[str]]:
    transcript_writes = [
        e for e in events if e.source != "git" and e.event_type in ("file_write", "file_edit")
    ]
    git_commits = [e for e in events if e.source == "git" and e.event_type == "commit"]

    by_file: Dict[str, List[Event]] = defaultdict(list)
    for tw in transcript_writes:
        if tw.file_path:
            by_file[tw.file_path].append(tw)

    git_to_tx: Dict[str, Event] = {}
    pairs: Set[str] = set()

    for gc in git_commits:
        cands = by_file.get(gc.file_path, [])
        if not cands:
            continue
        gc_added = _substantive_lines(gc.added_lines)
        best: Optional[Event] = None
        best_score = 0.0
        for tw in cands:
            dt = gc.ts_epoch - tw.ts_epoch
            if gc.ts_epoch > 0 and tw.ts_epoch > 0:
                if dt < -120 or dt > CORRELATION_WINDOW_SEC:
                    continue
            tw_added = _substantive_lines(tw.added_lines)
            score = 0.0
            if gc.content_hash and tw.content_hash and gc.content_hash == tw.content_hash:
                score = 1.0
            elif gc_added and tw_added:
                overlap = len(gc_added & tw_added)
                if overlap > 0:
                    score = overlap / max(1, min(len(gc_added), len(tw_added)))
            if score > best_score:
                best_score = score
                best = tw
        if best is not None and best_score >= 0.5:
            git_to_tx[gc.event_id] = best
            k = "|".join(sorted([gc.event_id, best.event_id]))
            pairs.add(k)

    return git_to_tx, pairs


def _are_same_change(a: Event, b: Event, correlated_pairs: Set[str]) -> bool:
    if a.event_id == b.event_id:
        return True
    k = "|".join(sorted([a.event_id, b.event_id]))
    return k in correlated_pairs


def _effective_actor(ev: Event, git_to_tx: Dict[str, Event]) -> Tuple[str, str, str]:
    tx = git_to_tx.get(ev.event_id)
    if tx is not None:
        return tx.agent_id, tx.vendor, tx.session_id
    return ev.agent_id, ev.vendor, ev.session_id


def _discover_repo_shared_files(repo_root: str, path_filter: Optional[PathFilter] = None) -> List[str]:
    if not repo_root or not os.path.isdir(repo_root):
        return []
    found: List[str] = []
    skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".fleetledger"}
    for root, dirs, files in os.walk(repo_root):
        dirs.sort()
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for fname in sorted(files):
            full = os.path.join(root, fname)
            rel = safe_rel_path(full, repo_root=repo_root)
            if not rel:
                continue
            is_shared, _ = classify_shared_file(rel)
            if is_shared and not (path_filter is not None and path_filter.excluded(rel)):
                found.append(rel)
    return found


def _read_repo_lines(repo_root: str, rel_path: str) -> List[str]:
    full = os.path.join(repo_root, rel_path)
    try:
        if os.path.getsize(full) > 2 * 1024 * 1024:
            return []
        with open(full, "rb") as fh:
            raw = fh.read().replace(b"\x00", b"").decode("utf-8", errors="replace")
        return raw.splitlines()
    except OSError:
        return []


_repo_lines_cache_root: Dict[str, str] = {}



def _merge_reconciled(repo_root: str, ev_a: Event, ev_b: Event, fpath: str, lines_a: Set[str], lines_b: Set[str]) -> bool:
    """True when two git commits diverged and a later merge commit contains both sides'
    added lines for this file, i.e. the merge kept both changes and nothing was lost."""
    if not repo_root or ev_a.source != "git" or ev_b.source != "git" or not ev_a.commit_sha or not ev_b.commit_sha:
        return False
    from fleet_ledger_lite.git_collector import _run_git
    rc, out, _ = _run_git(repo_root, ["rev-list", "--merges", ev_a.commit_sha + ".." + ev_b.commit_sha])
    cands = out.split() if rc == 0 else []
    rc, out, _ = _run_git(repo_root, ["rev-list", "--merges", ev_b.commit_sha + ".." + ev_a.commit_sha])
    if rc == 0:
        cands += out.split()
    rc, out, _ = _run_git(repo_root, ["rev-list", "--merges", "--all"])
    if rc == 0:
        cands += out.split()
    for m in dict.fromkeys(cands):
        rc1, _, _ = _run_git(repo_root, ["merge-base", "--is-ancestor", ev_a.commit_sha, m])
        rc2, _, _ = _run_git(repo_root, ["merge-base", "--is-ancestor", ev_b.commit_sha, m])
        if rc1 != 0 or rc2 != 0:
            continue
        rc, text, _ = _run_git(repo_root, ["show", "%s:%s" % (m, fpath)])
        if rc != 0:
            continue
        content = _substantive_lines(text.splitlines())
        if lines_a <= content and lines_b <= content:
            return True
    return False


def _fl001_candidates(
    writes: List[Event],
    i: int,
    ev_a: Event,
    by_base: Dict[str, List[int]],
    write_idx: List[int],
    edit_times: List[Tuple[float, int]],
) -> List[int]:
    """Indices j > i that can satisfy any FL001 trigger for ev_a.

    Every trigger needs one of: the same base_hash, ev_b being a full write
    (concurrent stale write / rapid overwrite), or ev_a being a full write and
    ev_b an edit within 3600 s (stale edit). Anything else is skipped, which
    keeps the pair scan near-linear on files with many unrelated edits.
    """
    import bisect
    cand: Set[int] = set()
    if ev_a.base_hash and ev_a.base_hash != "0000000":
        cand.update(k for k in by_base.get(ev_a.base_hash, ()) if k > i)
    cand.update(k for k in write_idx if k > i)
    if ev_a.event_type == "file_write" and edit_times:
        lo = bisect.bisect_right(edit_times, (ev_a.ts_epoch, i))
        hi = bisect.bisect_right(edit_times, (ev_a.ts_epoch + 3600.0, len(writes) + 1))
        for _, k in edit_times[lo:hi]:
            if k > i:
                cand.add(k)
    return sorted(cand)


def _detect_fl001_lost_update(
    events: List[Event],
    git_to_tx: Dict[str, Event],
    correlated_pairs: Set[str],
    repo_root: str = "",
) -> Tuple[List[Finding], Set[str]]:
    _repo_lines_cache_root.clear()
    if repo_root:
        for ev in events:
            if ev.is_shared_file and ev.file_path:
                _repo_lines_cache_root[ev.file_path] = repo_root
    findings: List[Finding] = []
    reported_pairs: Set[str] = set()

    by_file: Dict[str, List[Event]] = defaultdict(list)
    for ev in events:
        if ev.is_shared_file and ev.file_path:
            by_file[ev.file_path].append(ev)

    for fpath, fevs in sorted(by_file.items()):
        fevs_sorted = sorted(fevs, key=lambda e: (e.ts_epoch, e.event_id))
        writes = [e for e in fevs_sorted if e.event_type in ("file_write", "file_edit", "commit")]
        reads = [e for e in fevs_sorted if e.event_type == "file_read"]

        reads_by_actor: Dict[str, List[float]] = defaultdict(list)
        for r in reads:
            aid, _, _ = _effective_actor(r, git_to_tx)
            reads_by_actor[aid].append(r.ts_epoch)

        by_base: Dict[str, List[int]] = defaultdict(list)
        write_idx: List[int] = []
        edit_times: List[Tuple[float, int]] = []
        for k, e in enumerate(writes):
            if e.base_hash and e.base_hash != "0000000":
                by_base[e.base_hash].append(k)
            if e.event_type == "file_write":
                write_idx.append(k)
            elif e.event_type == "file_edit":
                edit_times.append((e.ts_epoch, k))
        edit_times.sort()

        for i in range(len(writes)):
            ev_a = writes[i]
            aid_a, _, sid_a = _effective_actor(ev_a, git_to_tx)
            added_a = _substantive_lines(ev_a.added_lines)
            if not added_a:
                continue

            for j in _fl001_candidates(writes, i, ev_a, by_base, write_idx, edit_times):
                ev_b = writes[j]
                if correlated_pairs and _are_same_change(ev_a, ev_b, correlated_pairs):
                    continue
                aid_b, _, sid_b = _effective_actor(ev_b, git_to_tx)
                if aid_a != UNKNOWN_AGENT and aid_a == aid_b:
                    continue
                if sid_a and sid_a == sid_b:
                    continue
                same_base_hash = bool(
                    ev_a.base_hash and ev_b.base_hash and ev_a.base_hash == ev_b.base_hash
                    and ev_a.base_hash != "0000000"
                )
                b_reads = reads_by_actor.get(aid_b, [])
                b_read_before_a = any(t <= ev_a.ts_epoch for t in b_reads)
                b_read_after_a = any(ev_a.ts_epoch < t <= ev_b.ts_epoch for t in b_reads)
                concurrent_stale_write = (
                    ev_b.event_type == "file_write"
                    and b_read_before_a
                    and not b_read_after_a
                )
                rapid_full_overwrite = (
                    ev_a.event_type == "file_write"
                    and ev_b.event_type == "file_write"
                    and ev_b.ts_epoch - ev_a.ts_epoch <= 600.0
                    and not b_read_after_a
                )

                stale_edit_candidate = (
                    ev_b.event_type == "file_edit"
                    and ev_a.event_type == "file_write"
                    and not b_read_after_a
                    and ev_b.ts_epoch - ev_a.ts_epoch <= 3600.0
                )
                if not (same_base_hash or concurrent_stale_write or rapid_full_overwrite or stale_edit_candidate):
                    continue

                dropped: List[str] = []
                stale_edit = False
                if ev_b.event_type == "file_write":
                    b_content = _substantive_lines(ev_b.added_lines)
                    dropped = sorted(added_a - b_content)
                elif (
                    ev_b.event_type == "file_edit"
                    and ev_a.event_type == "file_write"
                    and not b_read_after_a
                    and ev_b.ts_epoch - ev_a.ts_epoch <= 3600.0
                    and fpath in _repo_lines_cache_root
                ):
                    # Lines the earlier full write added are gone from the file, yet the later
                    # edit never listed them as removed: they were lost to a stale base, not deleted.
                    current = _substantive_lines(_read_repo_lines(_repo_lines_cache_root[fpath], fpath))
                    b_added = _substantive_lines(ev_b.added_lines)
                    b_removed = _substantive_lines(ev_b.removed_lines)
                    dropped = sorted(((added_a - current) - b_added) - b_removed)
                    stale_edit = bool(dropped)
                elif same_base_hash and ev_a.event_type == "file_edit" and ev_b.event_type == "file_edit":
                    # For edits, base_hash is the hash of the replaced snippet, not of the file
                    # version. Two edits replacing the same snippet are only a lost update when the
                    # later edit actually removed lines the earlier edit added.
                    dropped = sorted(added_a & _substantive_lines(ev_b.removed_lines))
                elif same_base_hash:
                    b_added = _substantive_lines(ev_b.added_lines)
                    b_removed = _substantive_lines(ev_b.removed_lines)
                    if added_a - b_added:
                        dropped = sorted(added_a - b_added)
                    elif added_a & b_removed:
                        dropped = sorted(added_a & b_removed)

                if not dropped:
                    continue
                if _merge_reconciled(
                    _repo_lines_cache_root.get(fpath, ""), ev_a, ev_b, fpath,
                    _substantive_lines(ev_a.added_lines), _substantive_lines(ev_b.added_lines),
                ):
                    continue

                pair_key = "|".join(sorted([ev_a.event_id, ev_b.event_id]))
                if pair_key in reported_pairs:
                    continue
                reported_pairs.add(pair_key)

                confidence = "high" if (same_base_hash or concurrent_stale_write) else "medium"
                sample_dropped = "; ".join(dropped[:3])
                findings.append(
                    Finding(
                        rule_id="FL001",
                        severity="error",
                        confidence=confidence,
                        title=f"Lost update on shared {ev_a.shared_kind or 'file'} '{fpath}'",
                        message=(
                            f"{aid_b} wrote '{fpath}' from the same earlier version as {aid_a}, "
                            f"dropping {len(dropped)} line(s) added by {aid_a} (e.g. {sample_dropped!r})."
                        ),
                        file_path=fpath,
                        line=1,
                        agents=sorted({aid_a, aid_b}),
                        sessions=[s for s in sorted({sid_a, sid_b}) if s],
                        evidence=[
                            {
                                "role": "earlier_write",
                                "agent": aid_a,
                                "timestamp": ev_a.timestamp,
                                "source": ev_a.source,
                                "ref": ev_a.raw_ref,
                                "base_hash": ev_a.base_hash,
                            },
                            {
                                "role": "overwriting_write",
                                "agent": aid_b,
                                "timestamp": ev_b.timestamp,
                                "source": ev_b.source,
                                "ref": ev_b.raw_ref,
                                "base_hash": ev_b.base_hash,
                                "dropped_lines": dropped[:5],
                            },
                        ],
                        remediation="Merge both agents' additions into the shared file and re-verify downstream tasks.",
                    )
                )

    return findings, reported_pairs



_ASSIGN_RE = re.compile(r"^\s*(?:export\s+|const\s+|let\s+|var\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=]+)?=(?![=>])\s*(.+?)\s*;?\s*$")
_TRANSIENT_RE = re.compile(
    r"\b(today|yesterday|tonight|this morning|this afternoon|for now|temporar(?:y|ily)|flak(?:y|ed|es)|retried|retry later|"
    r"one[- ]off|for this task|this session|workaround for now)\b",
    re.I,
)


def _line_similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.strip(), b.strip()).ratio()


def _sequential_overwrite_counts(
    ev_a: Event, ev_b: Event, fpath: str, aid_b: str = "", vend_b: str = ""
) -> bool:
    """A later commit on the same line of history by a different agent counts as a clobber only
    when it looks like an overwrite rather than a revision:
    - shared memory/task/rule files: the earlier agent's lines were removed and not rewritten
      (no similar replacement line), i.e. handover notes dropped;
    - code: a removed assignment keeps its name but gets a different value.
    """
    added_a = _substantive_lines(ev_a.added_lines)
    removed_b = _substantive_lines(ev_b.removed_lines)
    added_b = _substantive_lines(ev_b.added_lines)
    clobbered = (added_a & removed_b) - added_b
    if not clobbered:
        return False
    if ev_a.is_shared_file or ev_b.is_shared_file:
        # A human maintainer editing agent notes later is normal review; only a later
        # agent or unknown actor dropping another agent's handover lines counts.
        if aid_b and _is_human(aid_b, vend_b):
            return False
        for ln in clobbered:
            best = max([_line_similarity(ln, x) for x in added_b] or [0.0])
            if best < 0.6:
                return True
        return False
    for ln in clobbered:
        m = _ASSIGN_RE.match(ln)
        if not m:
            continue
        for x in added_b:
            m2 = _ASSIGN_RE.match(x)
            if m2 and m2.group(1) == m.group(1) and m2.group(2) != m.group(2):
                # A single retune of a value is normal sequential work. It counts as an overwrite
                # only when a later commit puts the earlier agent's value back (a revert ping-pong).
                if _value_restored_later(ev_b, fpath, m.group(1), m.group(2)):
                    return True
    return False


def _value_restored_later(ev_b: Event, fpath: str, name: str, value: str) -> bool:
    hist = _ASSIGN_HISTORY.get(fpath, [])
    for ts, sha, added, removed in hist:
        if ts <= ev_b.ts_epoch or sha == ev_b.commit_sha:
            continue
        adds_old = any((mm and mm.group(1) == name and mm.group(2) == value) for mm in (_ASSIGN_RE.match(x) for x in added))
        drops_new = any((mm and mm.group(1) == name) for mm in (_ASSIGN_RE.match(x) for x in removed))
        if adds_old and drops_new:
            return True
    return False


_ASSIGN_HISTORY: Dict[str, List[Tuple[float, str, List[str], List[str]]]] = {}


def _index_assignment_history(events: List[Event]) -> None:
    _ASSIGN_HISTORY.clear()
    for ev in events:
        if ev.source == "git" and ev.event_type == "commit" and ev.file_path:
            _ASSIGN_HISTORY.setdefault(ev.file_path, []).append(
                (ev.ts_epoch, ev.commit_sha, list(ev.added_lines), list(ev.removed_lines))
            )


_LOCKFILE_RE = re.compile(
    r"(^|/)(package-lock\.json|pnpm-lock\.yaml|yarn\.lock|cargo\.lock|poetry\.lock|uv\.lock|gemfile\.lock|go\.sum|composer\.lock|pdm\.lock)$|\.lock$",
    re.I,
)



def _load_commit_parents(repo_root: str) -> Dict[str, List[str]]:
    """Parent map for every commit reachable from any ref (read-only, local)."""
    parents: Dict[str, List[str]] = {}
    if not repo_root or not os.path.isdir(repo_root):
        return parents
    rc, out, _ = _run_git(repo_root, ["rev-list", "--parents", "--all"])
    if rc != 0:
        return parents
    for line in out.splitlines():
        parts = line.split()
        if parts:
            parents[parts[0]] = parts[1:]
    return parents


class _Ancestry:
    def __init__(self, parents: Dict[str, List[str]]) -> None:
        self.parents = parents
        self.cache: Dict[Tuple[str, str], bool] = {}
        self.short: Dict[str, str] = {}
        for sha in parents:
            self.short.setdefault(sha[:12], sha)

    def full(self, sha: str) -> str:
        if sha in self.parents:
            return sha
        return self.short.get(sha[:12], sha) if sha else ""

    def is_ancestor(self, a: str, b: str) -> Optional[bool]:
        """True if commit a is an ancestor of commit b. None if either commit is unknown."""
        a, b = self.full(a), self.full(b)
        if not a or not b or a not in self.parents or b not in self.parents:
            return None
        key = (a, b)
        if key in self.cache:
            return self.cache[key]
        seen: Set[str] = set()
        stack = list(self.parents.get(b, []))
        found = False
        while stack:
            cur = stack.pop()
            if cur == a:
                found = True
                break
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(self.parents.get(cur, []))
        self.cache[key] = found
        return found


def _detect_fl002_clobber(
    events: List[Event],
    git_to_tx: Dict[str, Event],
    correlated_pairs: Set[str],
    fl001_pairs: Set[str],
    window_sec: float = DEFAULT_CLOBBER_WINDOW_SEC,
    include_human: bool = False,
    ancestry: Optional["_Ancestry"] = None,
) -> List[Finding]:
    findings: List[Finding] = []
    seen_keys: Set[str] = set()

    by_file: Dict[str, List[Event]] = defaultdict(list)
    for ev in events:
        if ev.file_path and ev.event_type in ("file_write", "file_edit", "commit"):
            by_file[ev.file_path].append(ev)

    grouped: Dict[Tuple[str, str, str], Dict[str, object]] = {}
    for fpath, fevs in sorted(by_file.items()):
        if _LOCKFILE_RE.search(fpath):
            continue
        fevs_sorted = sorted(fevs, key=lambda e: (e.ts_epoch, e.event_id))
        # A clobber needs a line that ev_a added and ev_b removed, so only later events that
        # removed one of ev_a's added lines can qualify. Indexing them avoids scanning every pair.
        removers: Dict[str, List[int]] = defaultdict(list)
        for j, ev_r in enumerate(fevs_sorted):
            for ln in _substantive_lines(ev_r.removed_lines):
                removers[ln].append(j)
        for i, ev_a in enumerate(fevs_sorted):
            added_a = _substantive_lines(ev_a.added_lines)
            if not added_a:
                continue
            aid_a, _, sid_a = _effective_actor(ev_a, git_to_tx)
            cand: Set[int] = set()
            for ln in added_a:
                for j in removers.get(ln, ()):
                    if j > i:
                        cand.add(j)

            for j in sorted(cand):
                ev_b = fevs_sorted[j]
                if _are_same_change(ev_a, ev_b, correlated_pairs):
                    continue
                pair_key = "|".join(sorted([ev_a.event_id, ev_b.event_id]))
                if pair_key in fl001_pairs or pair_key in seen_keys:
                    continue
                if ev_a.ts_epoch > 0 and ev_b.ts_epoch > 0:
                    dt = ev_b.ts_epoch - ev_a.ts_epoch
                    if dt > window_sec:
                        break  # sorted by time: every later event is outside the window too
                    if dt < 0:
                        continue
                aid_b, vend_b, sid_b = _effective_actor(ev_b, git_to_tx)
                vend_a = _effective_actor(ev_a, git_to_tx)[1]
                if aid_a != UNKNOWN_AGENT and aid_a == aid_b:
                    continue
                if sid_a and sid_a == sid_b:
                    continue
                # By default a clobber counts only when at least one side is an AI agent or unknown.
                if not include_human and _is_human(aid_a, vend_a) and _is_human(aid_b, vend_b):
                    continue
                # Two commits on one line of history are sequential edits: the later author
                # started from the earlier commit and changed it on purpose. A clobber needs
                # concurrent histories (neither commit contains the other), e.g. two branches
                # or worktrees, or transcript writes that were never committed together.
                if (
                    ancestry is not None
                    and ev_a.source == "git"
                    and ev_b.source == "git"
                    and ev_a.commit_sha
                    and ev_b.commit_sha
                ):
                    if ev_a.commit_sha == ev_b.commit_sha:
                        continue
                    sequential = ancestry.is_ancestor(ev_a.commit_sha, ev_b.commit_sha) or ancestry.is_ancestor(
                        ev_b.commit_sha, ev_a.commit_sha
                    )
                    if sequential and not _sequential_overwrite_counts(ev_a, ev_b, fpath, aid_b, vend_b):
                        continue


                removed_b = _substantive_lines(ev_b.removed_lines)
                added_b = _substantive_lines(ev_b.added_lines)
                clobbered = sorted((added_a & removed_b) - added_b)
                if not clobbered:
                    continue

                seen_keys.add(pair_key)
                gkey = (fpath, ev_a.commit_sha or ev_a.event_id, ev_b.commit_sha or ev_b.event_id)
                g = grouped.get(gkey)
                if g is None:
                    grouped[gkey] = {
                        "a": ev_a, "b": ev_b, "aid_a": aid_a, "aid_b": aid_b,
                        "sid_a": sid_a, "sid_b": sid_b, "lines": list(clobbered),
                    }
                else:
                    for ln in clobbered:
                        if ln not in g["lines"]:  # type: ignore[operator]
                            g["lines"].append(ln)  # type: ignore[attr-defined]

    for (fpath, _, _), g in grouped.items():
        ev_a = g["a"]  # type: ignore[assignment]
        ev_b = g["b"]  # type: ignore[assignment]
        aid_a, aid_b = str(g["aid_a"]), str(g["aid_b"])
        sid_a, sid_b = str(g["sid_a"]), str(g["sid_b"])
        clobbered = sorted(g["lines"])  # type: ignore[arg-type]
        conf = "high" if (aid_a != UNKNOWN_AGENT and aid_b != UNKNOWN_AGENT) else "medium"
        sample = "; ".join(clobbered[:3])
        findings.append(
            Finding(
                rule_id="FL002",
                severity="error",
                confidence=conf,
                title=f"Clobber in '{fpath}': {aid_b} removed recent lines from {aid_a}",
                message=(
                    f"{aid_b} removed {len(clobbered)} line(s) in '{fpath}' that {aid_a} "
                    f"had added shortly before (e.g. {sample!r})."
                ),
                file_path=fpath,
                line=1,
                agents=sorted({aid_a, aid_b}),
                sessions=[x for x in sorted({sid_a, sid_b}) if x],
                evidence=[
                    {
                        "role": "original_addition",
                        "agent": aid_a,
                        "timestamp": ev_a.timestamp,
                        "ref": ev_a.raw_ref,
                    },
                    {
                        "role": "clobbering_removal",
                        "agent": aid_b,
                        "timestamp": ev_b.timestamp,
                        "ref": ev_b.raw_ref,
                        "removed_lines": clobbered[:5],
                    },
                ],
                remediation="Confirm whether the removal was intentional or restore the clobbered lines.",
            )
        )

    return findings


def _detect_fl005_rule_drift(
    repo_root: str,
    events: List[Event],
    git_to_tx: Dict[str, Event],
    path_filter: Optional[PathFilter] = None,
) -> List[Finding]:
    findings: List[Finding] = []
    notes: List[Finding] = []
    shared_files = _discover_repo_shared_files(repo_root, path_filter)

    line_origin: Dict[Tuple[str, str], Event] = {}
    for ev in sorted(events, key=lambda e: (e.ts_epoch, e.event_id)):
        if not ev.is_shared_file or ev.event_type not in ("file_write", "file_edit", "commit"):
            continue
        added_norm = {_norm_line(x) for x in ev.added_lines if _norm_line(x)}
        for ln in ev.removed_lines:
            n = _norm_line(ln)
            if n and (ev.file_path, n) in line_origin and n not in added_norm:
                del line_origin[(ev.file_path, n)]
        for n in added_norm:
            line_origin.setdefault((ev.file_path, n), ev)

    for rel_path in shared_files:
        _, kind = classify_shared_file(rel_path)
        if kind not in ("rules", "memory"):
            continue
        lines = _read_repo_lines(repo_root, rel_path)
        gb_map = _git_blame_lines(repo_root, rel_path)
        for idx, raw_line in enumerate(lines, start=1):
            if not _is_rule_line(raw_line):
                continue
            n = _norm_line(raw_line)
            origin = line_origin.get((rel_path, n))
            if origin is None:
                gb_entry = gb_map.get(idx)
                if gb_entry is not None and gb_entry[1] != UNKNOWN_AGENT:
                    sha, aid, vendor, sid, ts_iso = gb_entry
                    if is_ai_agent(aid, vendor):
                        notes.append(
                            Finding(
                                rule_id="FL005",
                                severity="note",
                                confidence="medium",
                                title=f"Agent-authored rule drift in '{rel_path}:{idx}'",
                                message=(
                                    f"Line {idx} of '{rel_path}' was added by {aid} ({vendor}) at "
                                    f"{ts_iso or 'unknown time'}: {n[:100]!r}."
                                ),
                                file_path=rel_path,
                                line=idx,
                                agents=[aid],
                                sessions=[sid] if sid else [],
                                evidence=[{"line": idx, "text": n[:200], "agent": aid, "commit": sha}],
                                remediation="Review this agent-added rule to ensure it reflects team policy.",
                            )
                        )
                    continue
                findings.append(
                    Finding(
                        rule_id="FL005",
                        severity="warning",
                        confidence="high",
                        title=f"Untraceable rule/memory line in '{rel_path}:{idx}'",
                        message=(
                            f"Line {idx} of '{rel_path}' ({n[:100]!r}) cannot be traced to any "
                            "collected git commit or agent transcript."
                        ),
                        file_path=rel_path,
                        line=idx,
                        agents=[UNKNOWN_AGENT],
                        sessions=[],
                        evidence=[{"line": idx, "text": n[:200]}],
                        remediation="Verify who added this rule and commit or remove it explicitly.",
                    )
                )
            else:
                aid, vendor, sid = _effective_actor(origin, git_to_tx)
                if kind == "memory" and is_ai_agent(aid, vendor) and _TRANSIENT_RE.search(n):
                    findings.append(
                        Finding(
                            rule_id="FL005",
                            severity="warning",
                            confidence="medium",
                            title=f"Transient one-off note stored in memory '{rel_path}:{idx}'",
                            message=(
                                f"Line {idx} of memory file '{rel_path}' was added by {aid} and describes a "
                                f"one-off or temporary situation rather than a durable rule: {n[:100]!r}."
                            ),
                            file_path=rel_path,
                            line=idx,
                            agents=[aid],
                            sessions=[sid] if sid else [],
                            evidence=[{"line": idx, "text": n[:200], "agent": aid, "timestamp": origin.timestamp}],
                            remediation="Move one-off status notes out of long-term memory, or rewrite them as a durable rule.",
                        )
                    )
                    continue
                if is_ai_agent(aid, vendor):
                    notes.append(
                        Finding(
                            rule_id="FL005",
                            severity="note",
                            confidence="high",
                            title=f"Agent-authored rule drift in '{rel_path}:{idx}'",
                            message=(
                                f"Line {idx} of '{rel_path}' was added by {aid} ({vendor}) at "
                                f"{origin.timestamp or 'unknown time'}: {n[:100]!r}."
                            ),
                            file_path=rel_path,
                            line=idx,
                            agents=[aid],
                            sessions=[sid] if sid else [],
                            evidence=[
                                {
                                    "line": idx,
                                    "text": n[:200],
                                    "agent": aid,
                                    "vendor": vendor,
                                    "timestamp": origin.timestamp,
                                    "ref": origin.raw_ref,
                                }
                            ],
                            remediation="Review this agent-added rule to ensure it reflects team policy.",
                        )
                    )

    findings.extend(_group_notes_per_file(notes))
    return findings


def _group_notes_per_file(notes: List[Finding]) -> List[Finding]:
    """One FL005 note per file, listing every agent-authored line in it."""
    by_file: Dict[str, List[Finding]] = {}
    for n in notes:
        by_file.setdefault(n.file_path, []).append(n)
    grouped: List[Finding] = []
    for fpath, items in by_file.items():
        items = sorted(items, key=lambda f: f.line)
        if len(items) == 1:
            grouped.append(items[0])
            continue
        agents = sorted({a for f in items for a in f.agents})
        lines = [f.line for f in items]
        evidence = []
        for f in items:
            evidence.extend(f.evidence)
        grouped.append(
            Finding(
                rule_id="FL005",
                severity="note",
                confidence="medium",
                title=f"Agent-authored rule drift in '{fpath}' ({len(items)} lines)",
                message=(
                    f"{len(items)} lines of '{fpath}' (lines {', '.join(str(x) for x in lines[:12])}"
                    f"{', ...' if len(lines) > 12 else ''}) were added by agents ({', '.join(agents)})."
                ),
                file_path=fpath,
                line=lines[0],
                agents=agents,
                sessions=sorted({x for f in items for x in f.sessions}),
                evidence=evidence[:50],
                remediation="Review these agent-added rules to ensure they reflect team policy.",
            )
        )
    return grouped


def _detect_fl007_unattributed(
    repo_root: str,
    events: List[Event],
    git_to_tx: Dict[str, Event],
    require_transcripts: bool = False,
    path_filter: Optional[PathFilter] = None,
) -> List[Finding]:
    findings: List[Finding] = []
    tx_files = {
        e.file_path
        for e in events
        if e.source != "git" and e.event_type in ("file_write", "file_edit") and e.file_path
    }
    transcripts_collected = any(e.source != "git" for e in events)

    for ev in events:
        if ev.source != "git" or ev.event_type != "commit" or not ev.is_shared_file:
            continue
        if ev.event_id in git_to_tx:
            continue
        # Without any collected transcript, "no transcript explains it" is true of every commit
        # and says nothing; only commits whose author is unknown stay flagged.
        if not transcripts_collected and ev.agent_id != UNKNOWN_AGENT:
            continue
        needs_flag = (
            require_transcripts
            or ev.agent_id == UNKNOWN_AGENT
            or is_ai_agent(ev.agent_id, ev.vendor)
        )
        if not needs_flag:
            continue
        conf = "high" if (ev.agent_id == UNKNOWN_AGENT or is_ai_agent(ev.agent_id, ev.vendor)) else "medium"
        findings.append(
            Finding(
                rule_id="FL007",
                severity="warning",
                confidence=conf,
                title=f"Unattributed shared-file commit on '{ev.file_path}'",
                message=(
                    f"Commit {ev.commit_sha[:12]} ({ev.agent_id}) modified shared file '{ev.file_path}' "
                    "with no matching session transcript explaining the change."
                ),
                file_path=ev.file_path,
                line=1,
                agents=[ev.agent_id],
                sessions=[ev.session_id] if ev.session_id else [],
                evidence=[
                    {
                        "commit": ev.commit_sha,
                        "agent": ev.agent_id,
                        "timestamp": ev.timestamp,
                        "summary": ev.summary,
                    }
                ],
                remediation="Collect the missing agent transcript or confirm this edit was intentional.",
            )
        )

    for rel_path in get_working_tree_modified_shared_files(repo_root):
        if path_filter is not None and path_filter.excluded(rel_path):
            continue
        if rel_path in tx_files:
            continue
        findings.append(
            Finding(
                rule_id="FL007",
                severity="warning",
                confidence="high",
                title=f"Unattributed uncommitted change to shared file '{rel_path}'",
                message=(
                    f"Shared file '{rel_path}' has uncommitted working-tree changes "
                    "with no collected session transcript explaining them."
                ),
                file_path=rel_path,
                line=1,
                agents=[UNKNOWN_AGENT],
                sessions=[],
                evidence=[{"file": rel_path, "state": "working_tree_modified"}],
                remediation="Inspect git diff on this shared file and attribute or revert the change.",
            )
        )

    return findings


def run_audit(
    repo_root: str,
    db_path: str,
    events: List[Event],
    clobber_window_sec: float = DEFAULT_CLOBBER_WINDOW_SEC,
    require_transcripts: bool = False,
    warnings: Optional[List[str]] = None,
    include_human: bool = False,
    exclude: Optional[List[str]] = None,
    include_templates: bool = False,
) -> AuditResult:
    """Run all deterministic FleetLedger audit checks (FL001-FL007)."""
    patterns, ignore_warns = load_ignore_patterns(repo_root, exclude)
    path_filter = PathFilter(patterns)
    events = [e for e in events if not (e.file_path and path_filter.excluded(e.file_path))]
    git_to_tx, correlated_pairs = _correlate_git_and_transcripts(events)

    fl001, fl001_pairs = _detect_fl001_lost_update(events, git_to_tx, correlated_pairs, repo_root)
    _index_assignment_history(events)
    fl002 = _detect_fl002_clobber(
        events,
        git_to_tx,
        correlated_pairs,
        fl001_pairs,
        window_sec=clobber_window_sec,
        include_human=include_human,
        ancestry=_Ancestry(_load_commit_parents(repo_root)),
    )
    excl = (lambda p: path_filter.excluded(p)) if path_filter is not None else None
    br_fl002 = recall.detect_branch_conflicts(repo_root, events, git_to_tx, include_human=include_human, path_excluded=excl)
    fl002 = fl002 + br_fl002 + recall.detect_external_path_collisions(events, git_to_tx)
    fl005 = _detect_fl005_rule_drift(repo_root, events, git_to_tx, path_filter)
    fl007 = _detect_fl007_unattributed(
        repo_root, events, git_to_tx, require_transcripts=require_transcripts, path_filter=path_filter
    )

    # FL003, FL004, FL006, FL008 and FL009 are part of the paid FleetLedger edition.
    all_findings = fl001 + fl002 + fl005 + fl007
    sev_order = {"error": 0, "warning": 1, "note": 2}
    all_findings.sort(key=lambda f: (sev_order.get(f.severity, 9), f.rule_id, f.file_path, f.line))

    agents_seen = sorted({e.agent_id for e in events if e.agent_id})
    vendors_seen = sorted({e.vendor for e in events if e.vendor})
    shared_seen = sorted({e.file_path for e in events if e.is_shared_file and e.file_path})

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return AuditResult(
        repo_root=repo_root,
        db_path=db_path,
        generated_at=now,
        event_count=len(events),
        agents_seen=agents_seen,
        vendors_seen=vendors_seen,
        shared_files_seen=shared_seen,
        findings=all_findings,
        warnings=list(warnings or []) + ignore_warns,
    )
