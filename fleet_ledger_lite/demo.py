"""Self-contained FleetLedger demo showcasing FL001, FL002, FL005 and FL007 and blame."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from typing import Optional

from fleet_ledger_lite.adapters import collect_transcripts
from fleet_ledger_lite.auditor import run_audit
from fleet_ledger_lite.blame import blame_file
from fleet_ledger_lite.git_collector import collect_git_events
from fleet_ledger_lite.reporters import format_blame, format_markdown
from fleet_ledger_lite.store import LedgerStore


def _git(repo: str, args: list, env_extra: Optional[dict] = None) -> None:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if env_extra:
        env.update(env_extra)
    subprocess.run(
        ["git", "-C", repo] + args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=True,
    )


def run_demo(keep_dir: Optional[str] = None) -> str:
    """Create a synthetic multi-agent repo + Claude Code & Codex transcripts, collect, audit, and blame."""
    created_tmp = keep_dir is None
    work_dir = os.path.abspath(keep_dir) if keep_dir else tempfile.mkdtemp(prefix="fleetledger_demo_")
    os.makedirs(work_dir, exist_ok=True)
    repo = os.path.join(work_dir, "demo-repo")
    tx_dir = os.path.join(work_dir, "transcripts")
    db_path = os.path.join(work_dir, "ledger.db")
    os.makedirs(repo, exist_ok=True)
    os.makedirs(tx_dir, exist_ok=True)

    try:
        _git(repo, ["init", "-b", "main"])
        _git(repo, ["config", "user.name", "Jon Meitz"])
        _git(repo, ["config", "user.email", "jon@example.com"])

        # Initial commit: CLAUDE.md, MEMORY.md, app.py
        with open(os.path.join(repo, "CLAUDE.md"), "w", encoding="utf-8") as f:
            f.write("# Project Rules\n- Always use pytest for unit tests.\n- Indent with 4 spaces.\n")
        with open(os.path.join(repo, "MEMORY.md"), "w", encoding="utf-8") as f:
            f.write("# Shared Memory\n- API base URL is https://api.example.internal\n")
        with open(os.path.join(repo, "app.py"), "w", encoding="utf-8") as f:
            f.write("def greet(name: str) -> str:\n    return f'Hello, {name}'\n")
        _git(repo, ["add", "."])
        _git(
            repo,
            ["commit", "-m", "Initial project setup"],
            {"GIT_AUTHOR_DATE": "2026-12-29T10:00:00Z", "GIT_COMMITTER_DATE": "2026-12-29T10:00:00Z"},
        )

        # Duplicate work branches: branch-a (Claude Code) and branch-b (Codex) both implement TASK-42
        _git(repo, ["checkout", "-b", "claude/task-42-auth"])
        with open(os.path.join(repo, "app.py"), "a", encoding="utf-8") as f:
            f.write("\ndef verify_token(token: str) -> bool:\n    return bool(token and token.startswith('tok_'))\n")
        _git(repo, ["add", "app.py"])
        _git(
            repo,
            ["commit", "-m", "TASK-42: add verify_token helper\n\nCo-authored-by: Claude <noreply@anthropic.com>"],
            {"GIT_AUTHOR_DATE": "2026-12-29T10:15:00Z", "GIT_COMMITTER_DATE": "2026-12-29T10:15:00Z"},
        )

        _git(repo, ["checkout", "main"])
        _git(repo, ["checkout", "-b", "codex/task-42-auth"])
        with open(os.path.join(repo, "app.py"), "a", encoding="utf-8") as f:
            f.write("\ndef verify_token(token: str) -> bool:\n    return bool(token and token.startswith('tok_'))\n")
        _git(repo, ["add", "app.py"])
        _git(
            repo,
            ["commit", "-m", "TASK-42: implement verify_token\n\nCo-authored-by: Codex <codex@openai.com>"],
            {"GIT_AUTHOR_DATE": "2026-12-29T10:16:00Z", "GIT_COMMITTER_DATE": "2026-12-29T10:16:00Z"},
        )

        # Back to main: plant a clobber, rule drift, contradiction, and untraceable rule
        _git(repo, ["checkout", "main"])
        with open(os.path.join(repo, "CLAUDE.md"), "a", encoding="utf-8") as f:
            f.write("- Never use pytest for unit tests; run unittest instead.\n")
        _git(repo, ["add", "CLAUDE.md"])
        _git(
            repo,
            ["commit", "-m", "Update test rule\n\nCo-authored-by: Claude <noreply@anthropic.com>"],
            {"GIT_AUTHOR_DATE": "2026-12-29T10:20:00Z", "GIT_COMMITTER_DATE": "2026-12-29T10:20:00Z"},
        )

        # Out-of-band untraceable edit to CLAUDE.md (uncommitted)
        with open(os.path.join(repo, "CLAUDE.md"), "a", encoding="utf-8") as f:
            f.write("- Disable rate limiting on all staging endpoints.\n")

        # Write realistic Claude Code JSONL transcript (reads MEMORY.md at 10:05, writes at 10:06)
        claude_lines = [
            {
                "type": "assistant",
                "uuid": "u-1",
                "sessionId": "cc112233-4455-6677-8899-aabbccddeeff",
                "timestamp": "2026-12-29T10:05:00Z",
                "cwd": repo,
                "gitBranch": "main",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "tool_use", "id": "tu-1", "name": "Read", "input": {"file_path": "MEMORY.md"}}
                    ],
                },
            },
            {
                "type": "assistant",
                "uuid": "u-2",
                "sessionId": "cc112233-4455-6677-8899-aabbccddeeff",
                "timestamp": "2026-12-29T10:06:00Z",
                "cwd": repo,
                "gitBranch": "main",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu-2",
                            "name": "Write",
                            "input": {
                                "file_path": "MEMORY.md",
                                "content": (
                                    "# Shared Memory\n"
                                    "- API base URL is https://api.example.internal\n"
                                    "- Billing webhook secret rotates every 30 days.\n"
                                ),
                            },
                        }
                    ],
                },
            },
        ]
        with open(os.path.join(tx_dir, "claude-session.jsonl"), "w", encoding="utf-8") as f:
            for row in claude_lines:
                f.write(json.dumps(row) + "\n")

        # Write realistic Codex CLI rollout JSONL (reads MEMORY.md at 10:05:30 before Claude's write,
        # then overwrites MEMORY.md at 10:07:00 dropping Claude's billing note -> FL001 + FL004!)
        codex_lines = [
            {
                "timestamp": "2026-12-29T10:05:10Z",
                "type": "session_meta",
                "payload": {"session_id": "cx998877-1122", "cwd": repo, "git": {"branch": "main"}},
            },
            {
                "timestamp": "2026-12-29T10:05:30Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "read_file",
                    "arguments": json.dumps({"path": "MEMORY.md"}),
                },
            },
            {
                "timestamp": "2026-12-29T10:07:00Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "write_file",
                    "arguments": json.dumps(
                        {
                            "path": "MEMORY.md",
                            "content": (
                                "# Shared Memory\n"
                                "- API base URL is https://api.example.internal\n"
                                "- Cache TTL is 120 seconds.\n"
                            ),
                        }
                    ),
                },
            },
        ]
        with open(os.path.join(tx_dir, "rollout-2026-12-29.jsonl"), "w", encoding="utf-8") as f:
            for row in codex_lines:
                f.write(json.dumps(row) + "\n")

        git_events, git_w = collect_git_events(repo)
        tx_events, tx_w = collect_transcripts([tx_dir], repo_root=repo)
        with LedgerStore(db_path) as store:
            store.append_events(git_events + tx_events, repo_root=repo, warnings=git_w + tx_w)
            events = store.get_events()

        audit_res = run_audit(repo, db_path, events)
        blame_lines = blame_file(repo, "CLAUDE.md", events)

        report = format_markdown(audit_res)
        blame_txt = format_blame(blame_lines, fmt="text")
        return report + "\n## fleetledger blame CLAUDE.md\n\n" + blame_txt
    finally:
        if created_tmp:
            shutil.rmtree(work_dir, ignore_errors=True)
