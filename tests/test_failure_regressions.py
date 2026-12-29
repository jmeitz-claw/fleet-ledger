"""Regression tests for the v1.2.1 pre-launch failure-testing fixes (Lite edition)."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

import fleet_ledger_lite.auditor as auditor
from fleet_ledger_lite.adapters import collect_transcripts
from fleet_ledger_lite.auditor import run_audit
from fleet_ledger_lite.cli import main as cli_main
from fleet_ledger_lite.git_collector import collect_git_events, drop_unreachable_git_events
from fleet_ledger_lite.models import safe_rel_path
from fleet_ledger_lite.store import LedgerStore

CLAUDE = "\n\nCo-authored-by: Claude <noreply@anthropic.com>"
CODEX = "\n\nCo-authored-by: Codex <codex@openai.com>"
CURSOR = "\n\nCo-authored-by: Cursor Agent <cursoragent@cursor.com>"


def _git(repo, args, date=None):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_NAME="Dev", GIT_AUTHOR_EMAIL="dev@example.com",
               GIT_COMMITTER_NAME="Dev", GIT_COMMITTER_EMAIL="dev@example.com")
    if date:
        env["GIT_AUTHOR_DATE"] = date
        env["GIT_COMMITTER_DATE"] = date
    return subprocess.run(["git", "-C", repo] + args, check=True, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True).stdout


def _init(repo):
    os.makedirs(repo, exist_ok=True)
    _git(repo, ["init", "-q", "-b", "main"])


def _write(repo, rel, text):
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p) or repo, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def _commit(repo, msg, date="2026-12-01T10:00:00Z"):
    _git(repo, ["add", "-A"])
    _git(repo, ["commit", "-q", "-m", msg], date)


def _cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli_main(argv)
    return code, out.getvalue(), err.getvalue()


def _cc_edit(tx, sid, ts, path, old, new):
    with open(os.path.join(tx, sid + ".jsonl"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "assistant", "sessionId": sid, "timestamp": ts, "message": {"role": "assistant",
                "content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": path, "old_string": old,
                                                                        "new_string": new}}]}}) + "\n")


def _cx_edit(tx, sid, ts, path, old, new):
    minus = "".join("-%s\n" % l for l in old.split("\n"))
    plus = "".join("+%s\n" % l for l in new.split("\n"))
    patch = "*** Begin Patch\n*** Update File: %s\n@@\n%s%s*** End Patch\n" % (path, minus, plus)
    with open(os.path.join(tx, sid + ".jsonl"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"timestamp": ts, "type": "session_meta", "payload": {"session_id": sid}}) + "\n")
        f.write(json.dumps({"timestamp": ts, "type": "response_item", "payload": {"type": "custom_tool_call",
                                                                                "name": "apply_patch", "input": patch}}) + "\n")


class TestRewrittenHistory(unittest.TestCase):
    def test_rebase_between_collects_drops_unreachable_commits(self):
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "r")
            _init(repo)
            _write(repo, "a.py", "x = 1\n")
            _commit(repo, "init")
            _git(repo, ["checkout", "-q", "-b", "feat"])
            _write(repo, "MEMORY.md", "- Claude wrote this memory line\n")
            _commit(repo, "claude" + CLAUDE, "2026-12-01T11:00:00Z")
            old_sha = _git(repo, ["rev-parse", "HEAD"]).strip()
            _git(repo, ["checkout", "-q", "main"])
            _write(repo, "b.py", "y = 2\n")
            _commit(repo, "main work", "2026-12-01T11:30:00Z")
            db = os.path.join(td, "l.db")
            self.assertEqual(_cli(["collect", "--repo", repo, "--db", db])[0], 0)
            _git(repo, ["checkout", "-q", "feat"])
            _git(repo, ["rebase", "-q", "main"])
            _git(repo, ["checkout", "-q", "main"])
            self.assertEqual(_cli(["collect", "--repo", repo, "--db", db])[0], 0)
            with LedgerStore(db) as s:
                stored = s.get_events()
            self.assertIn(old_sha, {e.commit_sha for e in stored})  # append-only ledger keeps it
            kept, dropped = drop_unreachable_git_events(repo, stored)
            self.assertGreaterEqual(dropped, 1)
            self.assertNotIn(old_sha, {e.commit_sha for e in kept})
            code, out, err = _cli(["audit", "--repo", repo, "--db", db, "--format", "json"])
            self.assertIn(code, (0, 1), err)
            rules = {f["rule_id"] for f in json.loads(out)["findings"] if f["severity"] != "note"}
            self.assertFalse(rules & {"FL001", "FL002"}, rules)

    def test_corrupted_repository_exits_2(self):
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "r")
            _init(repo)
            _write(repo, "a.py", "x = 1\n")
            _commit(repo, "init")
            _write(repo, "MEMORY.md", "- one memory line\n")
            _commit(repo, "c1" + CLAUDE, "2026-12-01T11:00:00Z")
            sha = _git(repo, ["rev-parse", "HEAD"]).strip()
            obj = os.path.join(repo, ".git", "objects", sha[:2], sha[2:])
            os.chmod(obj, 0o644)
            with open(obj, "wb") as f:
                f.write(b"garbage")
            code, out, err = _cli(["collect", "--repo", repo, "--db", os.path.join(td, "l.db")])
            self.assertEqual(code, 2, err)
            self.assertIn("git history could not be read", err)


class TestBadDatabases(unittest.TestCase):
    def test_truncated_garbage_and_readonly_db_fail_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "r")
            _init(repo)
            _write(repo, "a.py", "x = 1\n")
            _commit(repo, "init")
            good = os.path.join(td, "good.db")
            self.assertEqual(_cli(["collect", "--repo", repo, "--db", good])[0], 0)
            with open(good, "rb") as f:
                data = f.read()
            for name, blob in (("truncated", data[: len(data) // 3]), ("garbage", b"not sqlite" * 200)):
                p = os.path.join(td, name + ".db")
                with open(p, "wb") as f:
                    f.write(blob)
                for cmd in ("audit", "stats", "collect"):
                    code, out, err = _cli([cmd, "--repo", repo, "--db", p])
                    self.assertEqual(code, 2, (name, cmd, err))
                    self.assertNotIn("Traceback", err)
            if os.geteuid() != 0:
                os.chmod(good, 0o444)
                try:
                    code, out, err = _cli(["collect", "--repo", repo, "--db", good])
                    self.assertEqual(code, 2, err)
                    self.assertNotIn("Traceback", err)
                finally:
                    os.chmod(good, 0o644)


class TestWindowsPaths(unittest.TestCase):
    def test_drive_letter_unc_and_backslash_paths(self):
        repo = "/home/dev/proj"
        self.assertEqual(safe_rel_path("C:\\Users\\jon\\proj\\MEMORY.md", "C:\\Users\\jon\\proj"), "MEMORY.md")
        self.assertEqual(safe_rel_path("tasks\\todo.md", repo), "tasks/todo.md")
        unc = safe_rel_path("\\\\server\\share\\proj\\MEMORY.md", "\\\\server\\share\\proj")
        self.assertEqual(unc, "MEMORY.md")


class TestFL001UnrelatedEdits(unittest.TestCase):
    def test_two_sessions_replacing_same_snippet_with_unrelated_text_not_lost_update(self):
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "r")
            tx = os.path.join(td, "tx")
            os.makedirs(tx)
            _init(repo)
            _write(repo, "MEMORY.md", "# Memory\n- shared anchor line\n")
            _commit(repo, "init")
            _cc_edit(tx, "cc000001", "2026-12-01T11:00:00Z", "MEMORY.md", "- shared anchor line",
                     "- claude adds retries note")
            _cx_edit(tx, "cx000002", "2026-12-01T11:02:00Z", "MEMORY.md", "- shared anchor line",
                     "- codex adds timeout note")
            evs, _ = collect_git_events(repo)
            tev, _ = collect_transcripts([tx], repo_root=repo)
            res = run_audit(repo, ":memory:", evs + tev)
            self.assertEqual([f for f in res.findings if f.rule_id == "FL001"], [])


class TestMemory(unittest.TestCase):
    def test_substantive_line_cache_is_not_kept_between_calls(self):
        self.assertFalse(hasattr(auditor, "_SUBSTANTIVE_CACHE"))
        lines = ["alpha beta gamma", "}", "delta epsilon"]
        a = auditor._substantive_lines(lines)
        b = auditor._substantive_lines(lines)
        self.assertEqual(a, b)
        self.assertIsNot(a, b)


if __name__ == "__main__":
    unittest.main()
