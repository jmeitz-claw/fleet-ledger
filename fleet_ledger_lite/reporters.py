"""Output formatters for FleetLedger: Markdown, JSON, SARIF 2.1.0, PR comment, and blame tables."""

from __future__ import annotations

import json
from typing import Any, Dict, List

from fleet_ledger_lite import __version__
from fleet_ledger_lite.models import RULE_METADATA, AuditResult, BlameLine


_SEV_RANK = {"error": 3, "warning": 2, "note": 1}
_BT = "\x60"
_FENCE = "\x60" * 3


def _safe_md(text: str) -> str:
    return (text or "").replace("\r", " ").replace("\n", " ").replace("|", "\\|")


def compute_exit_code(result: AuditResult, fail_on: str = "warning") -> int:
    if fail_on == "none":
        return 0
    threshold = _SEV_RANK.get(fail_on, 2)
    for f in result.findings:
        if _SEV_RANK.get(f.severity, 0) >= threshold:
            return 1
    return 0


def format_json(result: AuditResult) -> str:
    return json.dumps(result.to_dict(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def format_markdown(result: AuditResult) -> str:
    d = result.to_dict()
    s = d["summary"]
    lines: List[str] = [
        "# FleetLedger Audit Report",
        "",
        f"- **Repository:** {_BT}{result.repo_root}{_BT}",
        f"- **Events analyzed:** {s['event_count']}",
        f"- **Agents observed:** {', '.join(s['agents_seen']) if s['agents_seen'] else 'none'}",
        f"- **Vendors:** {', '.join(s['vendors_seen']) if s['vendors_seen'] else 'none'}",
        f"- **Findings:** {s['finding_count']} "
        f"(error: {s['by_severity']['error']}, warning: {s['by_severity']['warning']}, note: {s['by_severity']['note']})",
        "",
    ]

    if not result.findings:
        lines.append("No multi-agent collisions, rule drift, or attribution gaps detected.")
        lines.append("")
        return "\n".join(lines)

    lines.extend(
        [
            "## Findings",
            "",
            "| Rule | Severity | Confidence | File | Summary |",
            "| --- | --- | --- | --- | --- |",
        ]
    )
    for f in result.findings:
        loc = f"{_BT}{f.file_path}:{f.line}{_BT}" if f.file_path else "—"
        lines.append(
            f"| **{f.rule_id}** | {f.severity} | {f.confidence} | {loc} | {_safe_md(f.title)} |"
        )

    lines.append("")
    lines.append("## Details")
    lines.append("")
    for idx, f in enumerate(result.findings, start=1):
        loc = f"{f.file_path}:{f.line}" if f.file_path else "repo"
        lines.append(f"### {idx}. [{f.rule_id}] {_safe_md(f.title)}")
        lines.append(f"- **Severity:** {f.severity} | **Confidence:** {f.confidence} | **Location:** {_BT}{loc}{_BT}")
        if f.agents:
            lines.append(f"- **Agents:** {', '.join(f.agents)}")
        lines.append(f"- **Detail:** {_safe_md(f.message)}")
        if f.remediation:
            lines.append(f"- **Suggested action:** {_safe_md(f.remediation)}")
        lines.append("")

    return "\n".join(lines)


def format_blame(lines: List[BlameLine], fmt: str = "text") -> str:
    if fmt == "json":
        return json.dumps([b.to_dict() for b in lines], indent=2, ensure_ascii=False) + "\n"
    if fmt == "markdown":
        out = [
            "| Line | Agent | Session | Timestamp | Source | Content |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for b in lines:
            sid = b.session_id[:8] if b.session_id else "-"
            out.append(
                f"| {b.line_no} | {_BT}{b.agent_id}{_BT} | {_BT}{sid}{_BT} "
                f"| {b.timestamp or '-'} | {b.source} | {_safe_md(b.text[:100])} |"
            )
        return "\n".join(out) + "\n"

    out_lines: List[str] = []
    for b in lines:
        ts = b.timestamp[:19] if b.timestamp else "unknown-time       "
        sid = b.session_id[:8] if b.session_id else "-"
        out_lines.append(
            f"{b.line_no:4d} | {b.agent_id:<22} | {sid:<8} | {ts:<19} | {b.text}"
        )
    return "\n".join(out_lines) + ("\n" if out_lines else "")
