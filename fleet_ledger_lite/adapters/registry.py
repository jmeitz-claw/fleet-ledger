"""Adapter registry and transcript discovery for FleetLedger."""

from __future__ import annotations

import os
from typing import List, Optional, Sequence, Tuple

from fleet_ledger_lite.adapters.base import TranscriptAdapter, peek_jsonl_dicts
from fleet_ledger_lite.adapters.claude_code import ClaudeCodeAdapter
from fleet_ledger_lite.adapters.codex import CodexAdapter
from fleet_ledger_lite.adapters.generic_trace import GenericTraceAdapter
from fleet_ledger_lite.models import Event

ADAPTERS: List[TranscriptAdapter] = [
    ClaudeCodeAdapter(),
    CodexAdapter(),
    GenericTraceAdapter(),
]

MAX_DISCOVERED_FILES = 2000


def register_adapter(adapter: TranscriptAdapter) -> None:
    """Register an additional transcript adapter."""
    ADAPTERS.append(adapter)


def discover_transcript_files(paths: Sequence[str]) -> Tuple[List[str], List[str]]:
    """Expand files and directories into sorted candidate transcript paths."""
    found: List[str] = []
    warnings: List[str] = []
    seen = set()

    for p in paths:
        if not p:
            continue
        expanded = os.path.expanduser(p)
        if not os.path.exists(expanded):
            warnings.append(f"Transcript path does not exist: {p}")
            continue
        if os.path.isfile(expanded):
            real = os.path.realpath(expanded)
            if real not in seen:
                seen.add(real)
                found.append(expanded)
        elif os.path.isdir(expanded):
            for root, dirs, files in os.walk(expanded):
                dirs.sort()
                dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "__pycache__")]
                for fname in sorted(files):
                    if not (fname.endswith(".jsonl") or fname.endswith(".json")):
                        continue
                    full = os.path.join(root, fname)
                    real = os.path.realpath(full)
                    if real not in seen:
                        seen.add(real)
                        found.append(full)
                    if len(found) >= MAX_DISCOVERED_FILES:
                        warnings.append(f"Reached transcript file cap ({MAX_DISCOVERED_FILES})")
                        return found, warnings
    return found, warnings


def collect_transcripts(
    paths: Sequence[str],
    repo_root: str,
    adapters: Optional[Sequence[TranscriptAdapter]] = None,
) -> Tuple[List[Event], List[str]]:
    """Discover and parse all transcripts using registered adapters."""
    active_adapters = list(adapters) if adapters is not None else list(ADAPTERS)
    files, warnings = discover_transcript_files(paths)
    all_events: List[Event] = []

    for fpath in files:
        sample = peek_jsonl_dicts(fpath) if fpath.lower().endswith(".jsonl") else None
        matched = False
        for adapter in active_adapters:
            try:
                if adapter.detect(fpath, sample=sample):
                    evs, warns = adapter.parse(fpath, repo_root=repo_root)
                    all_events.extend(evs)
                    warnings.extend(warns)
                    matched = True
                    break
            except Exception as exc:  # pragma: no cover - defensive guard
                warnings.append(f"{fpath}: adapter {adapter.name} error ({exc})")
        if not matched:
            warnings.append(f"{fpath}: unrecognized transcript format (skipped)")

    return all_events, warnings
