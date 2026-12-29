"""Transcript adapters for FleetLedger."""

from __future__ import annotations

from fleet_ledger_lite.adapters.base import TranscriptAdapter
from fleet_ledger_lite.adapters.claude_code import ClaudeCodeAdapter
from fleet_ledger_lite.adapters.codex import CodexAdapter
from fleet_ledger_lite.adapters.generic_trace import GenericTraceAdapter
from fleet_ledger_lite.adapters.registry import (
    ADAPTERS,
    collect_transcripts,
    discover_transcript_files,
    register_adapter,
)

__all__ = [
    "ADAPTERS",
    "ClaudeCodeAdapter",
    "CodexAdapter",
    "GenericTraceAdapter",
    "TranscriptAdapter",
    "collect_transcripts",
    "discover_transcript_files",
    "register_adapter",
]
