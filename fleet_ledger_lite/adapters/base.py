"""Base interface and safe streaming JSONL reader for FleetLedger transcript adapters."""

from __future__ import annotations

import abc
import json
import os
from typing import Any, Dict, Iterator, List, Optional, Tuple

from fleet_ledger_lite.models import Event

MAX_FILE_BYTES = 50 * 1024 * 1024  # 50 MiB safety cap
MAX_LINE_BYTES = 4 * 1024 * 1024   # 4 MiB per JSONL line
MAX_LINES_PER_FILE = 200_000
MAX_STORED_LINES = 2000


def split_lines_capped(text: Any, cap: int = MAX_STORED_LINES) -> List[str]:
    if not isinstance(text, str) or not text:
        return []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    if len(lines) > cap:
        return lines[:cap]
    return lines


def iter_jsonl_safe(
    path: str,
    warnings: List[str],
    max_file_bytes: int = MAX_FILE_BYTES,
    max_line_bytes: int = MAX_LINE_BYTES,
    max_lines: int = MAX_LINES_PER_FILE,
) -> Iterator[Tuple[int, Dict[str, Any]]]:
    """Stream JSON objects from a JSONL file safely.

    Never raises on malformed JSON, non-UTF-8 bytes, deeply nested payloads,
    torn final lines, NUL bytes, or oversized lines. Problems go into warnings.
    """
    try:
        st = os.stat(path)
    except OSError as exc:
        warnings.append(f"{path}: cannot stat file ({exc})")
        return

    if st.st_size == 0:
        return

    if st.st_size > max_file_bytes:
        warnings.append(
            f"{path}: file size ({st.st_size} bytes) exceeds cap ({max_file_bytes}); reading prefix only"
        )

    bytes_read = 0
    bad_lines = 0
    try:
        with open(path, "rb") as fh:
            for line_no, raw in enumerate(fh, start=1):
                if line_no > max_lines:
                    warnings.append(f"{path}: reached line cap ({max_lines}); truncated")
                    break
                bytes_read += len(raw)
                if bytes_read > max_file_bytes:
                    warnings.append(f"{path}: reached byte cap ({max_file_bytes}); truncated")
                    break
                if len(raw) > max_line_bytes:
                    bad_lines += 1
                    continue
                text = raw.replace(b"\x00", b"").decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    obj = json.loads(text)
                except (json.JSONDecodeError, RecursionError, ValueError, MemoryError):
                    bad_lines += 1
                    continue
                if isinstance(obj, dict):
                    yield line_no, obj
                else:
                    bad_lines += 1
    except OSError as exc:
        warnings.append(f"{path}: read error ({exc})")

    if bad_lines:
        warnings.append(f"{path}: skipped {bad_lines} malformed or non-object JSONL line(s)")


def peek_jsonl_dicts(path: str, limit: int = 12) -> List[Dict[str, Any]]:
    """Read up to limit valid JSON dicts from the top of a JSONL file for format detection."""
    out: List[Dict[str, Any]] = []
    try:
        with open(path, "rb") as fh:
            for idx, raw in enumerate(fh):
                if idx >= 50 or len(out) >= limit:
                    break
                if len(raw) > MAX_LINE_BYTES:
                    continue
                text = raw.replace(b"\x00", b"").decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    obj = json.loads(text)
                except (json.JSONDecodeError, RecursionError, ValueError, MemoryError):
                    continue
                if isinstance(obj, dict):
                    out.append(obj)
    except OSError:
        return []
    return out


class TranscriptAdapter(abc.ABC):
    """Adapter interface for agent session transcripts."""

    name: str = "base"
    vendor: str = "unknown"

    @abc.abstractmethod
    def detect(self, path: str, sample: Optional[List[Dict[str, Any]]] = None) -> bool:
        """Return True if this adapter recognizes the transcript file."""

    @abc.abstractmethod
    def parse(self, path: str, repo_root: str) -> Tuple[List[Event], List[str]]:
        """Parse transcript into FleetLedger Events and non-fatal warnings."""
