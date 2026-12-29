"""Path exclusion for FleetLedger: .fleetledgerignore, --exclude globs, and auto-skipped template/prompt files.

Patterns follow a gitignore-like subset:
  - blank lines and lines starting with '#' are ignored
  - a leading '!' negates an earlier match
  - a trailing '/' matches a directory and everything under it
  - a pattern without '/' matches that name in any directory
  - a pattern containing '/' is matched against the repo-relative path
  - '*' and '?' do not cross '/', '**' does
"""

from __future__ import annotations

import os
import posixpath
import re
from typing import Iterable, List, Optional, Sequence, Tuple

IGNORE_FILENAME = ".fleetledgerignore"
MAX_IGNORE_BYTES = 256 * 1024
MAX_PATTERNS = 2000

# Directory names that hold prompt/template/fixture text rather than agent rules.
TEMPLATE_DIR_NAMES = {
    "template", "templates", "prompt", "prompts", "fixture", "fixtures",
    "testdata", "test_data", "snapshots", "__snapshots__", "examples",
}
_TEMPLATE_DIR_SUFFIXES = ("-templates", "_templates", "-prompts", "_prompts", "-fixtures", "_fixtures")
_TEMPLATE_FILE_RE = re.compile(r"(^|[._-])(prompt|prompts|template|templates|fixture|fixtures)([._-]|$)", re.I)
_RULE_BASENAMES = {
    "claude.md", "agents.md", "agent.md", "cursor.md", "codex.md", ".cursorrules",
    ".clinerules", ".windsurfrules", "copilot-instructions.md",
}
# Content markers typical of prompt text addressed to a model.
_PROMPT_MARKERS = (
    "you are ", "your task", "you will ", "you should ", "you must ", "{{", "{%",
    "<instructions>", "</instructions>", "system prompt", "respond with", "output format",
)


def _glob_to_regex(pattern: str) -> "re.Pattern[str]":
    out = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 2] == "**":
                out.append(".*")
                i += 2
                if i < len(pattern) and pattern[i] == "/":
                    i += 1
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


class PathFilter:
    """Compiled exclusion patterns."""

    def __init__(self, patterns: Optional[Sequence[str]] = None) -> None:
        self._rules: List[Tuple["re.Pattern[str]", bool, bool]] = []  # (regex, negate, basename_only)
        for raw in list(patterns or [])[:MAX_PATTERNS]:
            self.add(raw)

    def add(self, raw: str) -> None:
        if not isinstance(raw, str):
            return
        p = raw.strip()
        if not p or p.startswith("#"):
            return
        negate = p.startswith("!")
        if negate:
            p = p[1:].strip()
        if p.startswith("/"):
            p = p[1:]
        if p.endswith("/"):
            p = p[:-1]
        if not p or len(p) > 512:
            return
        basename_only = "/" not in p
        try:
            rx = _glob_to_regex(p)
        except re.error:
            return
        self._rules.append((rx, negate, basename_only))

    def excluded(self, rel_path: str) -> bool:
        if not rel_path or not self._rules:
            return False
        path = rel_path.replace("\\", "/")
        while path.startswith("./"):
            path = path[2:]
        parts = [x for x in path.split("/") if x]
        # Candidate strings: the path itself and every ancestor directory.
        candidates = ["/".join(parts[: k + 1]) for k in range(len(parts))]
        result = False
        for rx, negate, basename_only in self._rules:
            hit = False
            if basename_only:
                hit = any(rx.match(seg) for seg in parts)
            else:
                hit = any(rx.match(c) for c in candidates)
            if hit:
                result = not negate
        return result


def load_ignore_patterns(repo_root: str, extra: Optional[Iterable[str]] = None) -> Tuple[List[str], List[str]]:
    """Read <repo>/.fleetledgerignore (if present) and append extra --exclude globs."""
    patterns: List[str] = []
    warnings: List[str] = []
    path = os.path.join(repo_root, IGNORE_FILENAME)
    try:
        if os.path.isfile(path) and not os.path.islink(path):
            with open(path, "rb") as fh:
                raw = fh.read(MAX_IGNORE_BYTES)
            text = raw.replace(b"\x00", b"").decode("utf-8", errors="replace")
            patterns.extend(text.splitlines())
    except OSError as exc:
        warnings.append(f"{IGNORE_FILENAME}: cannot read ({exc})")
    for e in extra or []:
        if isinstance(e, str):
            patterns.append(e)
    return patterns, warnings


def is_template_or_prompt_path(rel_path: str) -> bool:
    """True when the path sits in an obvious template/prompt/fixture directory or is named like one."""
    low = rel_path.replace("\\", "/").lower()
    parts = [p for p in low.split("/") if p]
    if not parts:
        return False
    for seg in parts[:-1]:
        if seg in TEMPLATE_DIR_NAMES or seg.endswith(_TEMPLATE_DIR_SUFFIXES):
            return True
    base = parts[-1]
    if base in _RULE_BASENAMES:
        return False
    stem = posixpath.splitext(base)[0]
    return bool(_TEMPLATE_FILE_RE.search(stem))


def looks_like_prompt_text(text: str) -> bool:
    """True when markdown content reads as prompt text addressed to a model rather than agent rules."""
    if not text:
        return False
    low = text[:20000].lower()
    hits = sum(low.count(m) for m in _PROMPT_MARKERS)
    return hits >= 3
