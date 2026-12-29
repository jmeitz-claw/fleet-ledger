"""Command-line interface for FleetLedger."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List, Optional

from fleet_ledger_lite import __version__
from fleet_ledger_lite.adapters import collect_transcripts
from fleet_ledger_lite.auditor import DEFAULT_CLOBBER_WINDOW_SEC, run_audit
from fleet_ledger_lite.blame import blame_file
from fleet_ledger_lite.demo import run_demo
from fleet_ledger_lite.git_collector import collect_git_events, drop_unreachable_git_events
from fleet_ledger_lite.reporters import (
    compute_exit_code,
    format_blame,
    format_json,
    format_markdown,
)
from fleet_ledger_lite.store import LedgerStore


def _default_db(repo_root: str) -> str:
    return os.path.join(os.path.abspath(repo_root), ".fleetledger", "ledger.db")


def _cmd_collect(args: argparse.Namespace) -> int:
    repo_root = os.path.abspath(args.repo)
    db_path = args.db or _default_db(repo_root)
    git_events, git_warns = collect_git_events(
        repo_root, max_commits=args.max_commits, since=args.since
    )
    tx_events, tx_warns = collect_transcripts(args.transcripts or [], repo_root=repo_root)
    all_events = git_events + tx_events
    all_warns = git_warns + tx_warns
    git_failed = any(w.startswith("git log failed") for w in git_warns)

    with LedgerStore(db_path) as store:
        inserted, skipped = store.append_events(all_events, repo_root=repo_root, warnings=all_warns)
        st = store.stats()

    if args.json:
        print(
            json.dumps(
                {
                    "db_path": db_path,
                    "events_collected": len(all_events),
                    "events_inserted": inserted,
                    "events_skipped": skipped,
                    "warnings": all_warns,
                    "stats": st,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print(
            f"Collected {len(all_events)} event(s) into {db_path} "
            f"(inserted={inserted}, skipped={skipped}, total={st['total_events']})."
        )
        if all_warns:
            for w in all_warns[:10]:
                print(f"warning: {w}", file=sys.stderr)
            if len(all_warns) > 10:
                print(f"warning: ... and {len(all_warns) - 10} more warning(s)", file=sys.stderr)
    if git_failed:
        print("error: git history could not be read (corrupt or unreadable repository); "
              "collected transcript events only.", file=sys.stderr)
        return 2
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    repo_root = os.path.abspath(args.repo)
    db_path = args.db or _default_db(repo_root)
    if not os.path.exists(db_path):
        print(
            f"error: ledger database not found at {db_path}. Run 'fleetledger collect' first.",
            file=sys.stderr,
        )
        return 2

    with LedgerStore(db_path, read_only=True) as store:
        events = store.get_events()
    events, _dropped = drop_unreachable_git_events(repo_root, events)

    res = run_audit(
        repo_root=repo_root,
        db_path=db_path,
        events=events,
        clobber_window_sec=args.clobber_window_hours * 3600.0,
        require_transcripts=args.require_transcripts,
        include_human=args.include_human,
        exclude=list(args.exclude or []),
        include_templates=args.include_templates,
    )

    fmt = args.format
    if fmt == "json":
        out = format_json(res)
    else:
        out = format_markdown(res)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(out)
    else:
        sys.stdout.write(out)

    return compute_exit_code(res, fail_on=args.fail_on)


def _cmd_blame(args: argparse.Namespace) -> int:
    repo_root = os.path.abspath(args.repo)
    db_path = args.db or _default_db(repo_root)
    events = []
    if os.path.exists(db_path):
        with LedgerStore(db_path, read_only=True) as store:
            events = store.get_events()
    try:
        blamed = blame_file(repo_root, args.file, events)
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(format_blame(blamed, fmt=args.format))
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    repo_root = os.path.abspath(args.repo)
    db_path = args.db or _default_db(repo_root)
    if not os.path.exists(db_path):
        print(f"error: ledger database not found at {db_path}.", file=sys.stderr)
        return 2
    with LedgerStore(db_path, read_only=True) as store:
        st = store.stats()
    print(json.dumps(st, indent=2, ensure_ascii=False))
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    sys.stdout.write(run_demo(keep_dir=args.dir))
    return 0


GUMROAD_URL = "https://meitzcraft7.gumroad.com/l/aaqvbw"
LITE_DESCRIPTION = (
    "FleetLedger Lite (free, MIT): local-first multi-agent timeline, collision audit "
    "(FL001 lost update, FL002 clobber, FL005 rule drift, FL007 unattributed change) and rule blame, "
    "with Markdown and JSON output.\n"
    "The paid FleetLedger edition adds FL003 duplicate work, FL004 stale basis, FL006 contradiction review, "
    "SARIF and PR-comment output, and a local MCP server: " + GUMROAD_URL
)
PAID_COMMANDS = {"mcp": "local MCP server"}
PAID_FORMATS = {"sarif": "SARIF output", "pr-comment": "PR-comment output"}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="fleet-ledger",
        description=LITE_DESCRIPTION,
    )
    p.add_argument("--version", action="version", version=f"fleet-ledger {__version__}")
    sub = p.add_subparsers(dest="command")

    c = sub.add_parser("collect", help="Collect git history and agent transcripts into SQLite ledger")
    c.add_argument("--repo", default=".", help="Repository root (default: .)")
    c.add_argument("--db", default=None, help="SQLite ledger path (default: <repo>/.fleetledger/ledger.db)")
    c.add_argument(
        "--transcripts",
        "-t",
        action="append",
        default=[],
        help="Transcript file or directory path (repeatable)",
    )
    c.add_argument("--max-commits", type=int, default=300, help="Max git commits to inspect (default: 300)")
    c.add_argument("--since", default=None, help="Optional git --since filter (e.g. '7 days ago')")
    c.add_argument("--json", action="store_true", help="Output collection summary as JSON")
    c.set_defaults(func=_cmd_collect)

    a = sub.add_parser("audit", help="Run deterministic multi-agent audit (FL001, FL002, FL005, FL007)")
    a.add_argument("--repo", default=".", help="Repository root (default: .)")
    a.add_argument("--db", default=None, help="SQLite ledger path")
    a.add_argument(
        "--format",
        "-f",
        choices=["markdown", "json"],
        default="markdown",
        help="Output format (default: markdown)",
    )
    a.add_argument("--output", "-o", default=None, help="Optional output file path")
    a.add_argument(
        "--fail-on",
        choices=["error", "warning", "note", "none"],
        default="warning",
        help="Exit with code 1 when findings meet/exceed this severity (default: warning)",
    )
    a.add_argument(
        "--clobber-window-hours",
        type=float,
        default=DEFAULT_CLOBBER_WINDOW_SEC / 3600.0,
        help="Window in hours for FL002 clobber detection (default: 24)",
    )
    a.add_argument(
        "--require-transcripts",
        action="store_true",
        help="Flag even human-authored shared-file commits without transcripts as FL007",
    )
    a.add_argument(
        "--include-human",
        action="store_true",
        help="Also report FL002 clobbers where both sides are human authors (default: only when a side is an agent or unknown)",
    )
    a.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude paths matching GLOB, in addition to .fleetledgerignore (repeatable)",
    )
    a.add_argument(
        "--include-templates",
        action="store_true",
        help="Also run FL006 on template, prompt and fixture files (skipped by default)",
    )
    a.set_defaults(func=_cmd_audit)

    b = sub.add_parser("blame", help="Show agent, session, and time per line of a file")
    b.add_argument("file", help="Repo-relative path to file (e.g. CLAUDE.md)")
    b.add_argument("--repo", default=".", help="Repository root (default: .)")
    b.add_argument("--db", default=None, help="SQLite ledger path")
    b.add_argument(
        "--format",
        "-f",
        choices=["text", "markdown", "json"],
        default="text",
        help="Output format (default: text)",
    )
    b.set_defaults(func=_cmd_blame)

    s = sub.add_parser("stats", help="Show SQLite ledger statistics")
    s.add_argument("--repo", default=".", help="Repository root (default: .)")
    s.add_argument("--db", default=None, help="SQLite ledger path")
    s.set_defaults(func=_cmd_stats)

    d = sub.add_parser("demo", help="Run a self-contained multi-agent collision demo")
    d.add_argument("--dir", default=None, help="Optional directory to keep demo artifacts")
    d.set_defaults(func=_cmd_demo)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] in PAID_COMMANDS:
        print("'%s' (%s) is part of the paid FleetLedger edition: %s"
              % (args_list[0], PAID_COMMANDS[args_list[0]], GUMROAD_URL), file=sys.stderr)
        return 2
    for i, a in enumerate(args_list):
        fmt = None
        if a in ("--format", "-f") and i + 1 < len(args_list):
            fmt = args_list[i + 1]
        elif a.startswith("--format="):
            fmt = a.split("=", 1)[1]
        elif a.startswith("-f") and len(a) > 2 and not a.startswith("--"):
            fmt = a[2:]
        if fmt in PAID_FORMATS:
            print("'%s' (%s) is part of the paid FleetLedger edition: %s"
                  % (fmt, PAID_FORMATS[fmt], GUMROAD_URL), file=sys.stderr)
            return 2
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
