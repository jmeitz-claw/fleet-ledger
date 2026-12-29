"""v1.2 recall rules: branch-level conflicts and external temp-path collisions.

All git access is read-only (for-each-ref, merge-base, diff, merge-tree --write-tree).
"""

from __future__ import annotations

import os
from collections import defaultdict
from typing import Dict, List, Optional, Set, Tuple

from fleet_ledger_lite.git_collector import _run_git
from fleet_ledger_lite.models import UNKNOWN_AGENT, Event, Finding

_MAIN = ("main", "master")


def _git(repo: str, args: List[str]) -> Tuple[int, str]:
    rc, out, _ = _run_git(repo, args)
    return rc, out


def _local_branches(repo: str) -> Dict[str, str]:
    rc, out = _git(repo, ["for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads"])
    res: Dict[str, str] = {}
    if rc != 0:
        return res
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            res[parts[0]] = parts[1]
    return res


def _show(repo: str, rev: str, path: str) -> Optional[str]:
    rc, out = _git(repo, ["show", "%s:%s" % (rev, path)])
    return out if rc == 0 else None


def _diff_lines(repo: str, a: str, b: str, path: str) -> Tuple[List[str], List[str]]:
    rc, out = _git(repo, ["diff", "--no-color", "-U0", a, b, "--", path])
    added: List[str] = []
    removed: List[str] = []
    if rc != 0:
        return added, removed
    for ln in out.splitlines():
        if ln.startswith("+++") or ln.startswith("---"):
            continue
        if ln.startswith("+"):
            added.append(ln[1:])
        elif ln.startswith("-"):
            removed.append(ln[1:])
    return added, removed


def _changed_files(repo: str, a: str, b: str) -> List[str]:
    rc, out = _git(repo, ["diff", "--name-only", a, b])
    return [x for x in out.splitlines() if x.strip()] if rc == 0 else []


def _merge_conflicts(repo: str, a: str, b: str) -> List[str]:
    rc, out, _ = _run_git(repo, ["merge-tree", "--write-tree", "--name-only", a, b])
    if rc == 0:
        return []
    if rc != 1:
        return []
    lines = out.splitlines()
    files: List[str] = []
    for ln in lines[1:]:
        if not ln.strip():
            break
        files.append(ln.strip())
    return files


def _commit_agents(events: List[Event], git_to_tx: Dict[str, Event]) -> Dict[str, Set[str]]:
    m: Dict[str, Set[str]] = defaultdict(set)
    for ev in events:
        if ev.source == "git" and ev.commit_sha:
            tx = git_to_tx.get(ev.event_id)
            m[ev.commit_sha].add(tx.agent_id if tx is not None else ev.agent_id)
    return m


def _side_commits(repo: str, base: str, tip: str) -> List[str]:
    rc, out = _git(repo, ["rev-list", "%s..%s" % (base, tip)])
    return out.split() if rc == 0 else []


def _is_human_id(a: str) -> bool:
    return a.startswith("human:")


class BranchSide:
    def __init__(self, repo: str, name: str, tip: str, base: str, agents: Set[str]) -> None:
        self.name = name
        self.tip = tip
        self.base = base
        self.agents = agents
        self.files = _changed_files(repo, base, tip)
        self.subjects: List[str] = []
        rc, out = _git(repo, ["log", "--format=%s", "%s..%s" % (base, tip)])
        if rc == 0:
            self.subjects = out.splitlines()


def _branch_sides(repo: str, events: List[Event], git_to_tx: Dict[str, Event]) -> List[BranchSide]:
    branches = _local_branches(repo)
    mains = [b for b in branches if b in _MAIN]
    if not mains:
        return []
    main = mains[0]
    agents_by_commit = _commit_agents(events, git_to_tx)
    sides: List[BranchSide] = []
    for name, tip in sorted(branches.items()):
        if name == main:
            continue
        rc, base = _git(repo, ["merge-base", main, tip])
        base = base.strip()
        if rc != 0 or not base or base == tip:
            continue
        commits = _side_commits(repo, base, tip)
        agents: Set[str] = set()
        for c in commits:
            agents |= agents_by_commit.get(c, set())
        sides.append(BranchSide(repo, name, tip, base, agents or {UNKNOWN_AGENT}))
    return sides


def _agents_ok(a: Set[str], b: Set[str], include_human: bool) -> bool:
    if a == b and a and not (a & {UNKNOWN_AGENT}):
        # same single actor on both branches is usually one person stacking work
        if len(a) == 1:
            return False
    if not include_human and all(_is_human_id(x) for x in a) and all(_is_human_id(x) for x in b):
        return False
    return True


def detect_branch_conflicts(
    repo: str,
    events: List[Event],
    git_to_tx: Dict[str, Event],
    include_human: bool = False,
    path_excluded=None,
) -> List[Finding]:
    """FL002 for concurrent branches whose changes to the same file conflict."""
    fl002: List[Finding] = []
    if not repo or not os.path.isdir(os.path.join(repo, ".git")) and not os.path.isfile(os.path.join(repo, ".git")):
        return fl002
    sides = _branch_sides(repo, events, git_to_tx)
    branches = _local_branches(repo)
    main = next((b for b in branches if b in _MAIN), None)
    pairs: List[Tuple[BranchSide, str, str, Set[str]]] = []
    # branch vs branch
    for i in range(len(sides)):
        for j in range(i + 1, len(sides)):
            a, b = sides[i], sides[j]
            if a.base != b.base:
                rc, mb = _git(repo, ["merge-base", a.tip, b.tip])
                if rc != 0:
                    continue
            pairs.append((a, b.tip, b.name, b.agents))
    # branch vs main commits made after the branch point
    if main:
        for a in sides:
            if branches[main] != a.base:
                rc, mb = _git(repo, ["merge-base", branches[main], a.tip])
                if rc == 0 and mb.strip() == a.base:
                    agents_by_commit = _commit_agents(events, git_to_tx)
                    ag: Set[str] = set()
                    for c in _side_commits(repo, a.base, branches[main]):
                        ag |= agents_by_commit.get(c, set())
                    pairs.append((a, branches[main], main, ag or {UNKNOWN_AGENT}))

    seen: Set[Tuple[str, str, str]] = set()
    for a, other_tip, other_name, other_agents in pairs:
        if not _agents_ok(a.agents, other_agents, include_human):
            continue
        conflicts = _merge_conflicts(repo, a.tip, other_tip)
        rc, mb = _git(repo, ["merge-base", a.tip, other_tip])
        base = mb.strip()
        for f in sorted(set(conflicts)):
            if path_excluded and path_excluded(f):
                continue
            key = (f, *sorted([a.tip, other_tip]))
            if key in seen:
                continue
            seen.add(key)
            a_added, a_removed = _diff_lines(repo, base, a.tip, f)
            b_added, b_removed = _diff_lines(repo, base, other_tip, f)
            lost_from_a = sorted({x.strip() for x in a_added if x.strip()} - {x.strip() for x in (_show(repo, other_tip, f) or "").splitlines()})
            lost_from_b = sorted({x.strip() for x in b_added if x.strip()} - {x.strip() for x in (_show(repo, a.tip, f) or "").splitlines()})
            fl002.append(
                Finding(
                    rule_id="FL002",
                    severity="error",
                    confidence="high",
                    title="Concurrent-branch clobber in '%s': %s and %s conflict" % (f, a.name, other_name),
                    message=(
                        "Branches %s (%s) and %s (%s) both changed '%s' since their common base, and the changes "
                        "conflict: merging them requires one side to overwrite or abandon the other."
                        % (a.name, ", ".join(sorted(a.agents)), other_name, ", ".join(sorted(other_agents)), f)
                    ),
                    file_path=f,
                    line=1,
                    agents=sorted(a.agents | other_agents),
                    sessions=[],
                    evidence=[
                        {"branch": a.name, "tip": a.tip[:12], "added": [x for x in a_added if x.strip()][:5],
                         "lines_absent_from_other_branch": lost_from_a[:5]},
                        {"branch": other_name, "tip": other_tip[:12], "added": [x for x in b_added if x.strip()][:5],
                         "lines_absent_from_other_branch": lost_from_b[:5]},
                    ],
                    remediation="Reconcile the two branches explicitly before merging; decide which change wins.",
                )
            )
    return fl002


def detect_external_path_collisions(events: List[Event], git_to_tx: Dict[str, Event], window_sec: float = 86400.0) -> List[Finding]:
    findings: List[Finding] = []
    by_path: Dict[str, List[Event]] = defaultdict(list)
    for ev in events:
        if ev.file_path.startswith("external:/tmp/") or ev.file_path.startswith("external:/var/tmp/") or ev.file_path.startswith("external:/dev/shm/"):
            if ev.event_type in ("file_write", "file_edit"):
                by_path[ev.file_path].append(ev)
    for path, evs in sorted(by_path.items()):
        evs = sorted(evs, key=lambda e: e.ts_epoch)
        sessions: Dict[str, Event] = {}
        for e in evs:
            key = e.session_id or e.agent_id
            sessions.setdefault(key, e)
        if len(sessions) < 2:
            continue
        first = evs[0]
        last = evs[-1]
        if last.ts_epoch - first.ts_epoch > window_sec:
            continue
        agents = sorted({e.agent_id for e in evs})
        findings.append(
            Finding(
                rule_id="FL002",
                severity="error",
                confidence="medium",
                title="Shared temp-path collision on '%s'" % path[len("external:"):],
                message=(
                    "%d different sessions wrote the same path outside the repository, '%s'. "
                    "Concurrent agents sharing a temp directory can silently overwrite each other's file."
                    % (len(sessions), path[len("external:"):])
                ),
                file_path=path,
                line=1,
                agents=agents,
                sessions=sorted(s for s in sessions if s),
                evidence=[{"agent": e.agent_id, "session": e.session_id, "timestamp": e.timestamp, "type": e.event_type} for e in list(sessions.values())[:5]],
                remediation="Give each session its own temp file (for example with mktemp) instead of a fixed shared path.",
            )
        )
    return findings
