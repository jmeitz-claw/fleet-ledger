"""Append-only SQLite event log for FleetLedger."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fleet_ledger_lite.models import Event

SCHEMA_VERSION = "1"

_DDL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    collected_at TEXT NOT NULL,
    repo_root TEXT NOT NULL,
    events_inserted INTEGER NOT NULL,
    events_skipped INTEGER NOT NULL,
    warnings_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    event_type TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    ts_epoch REAL NOT NULL,
    agent_id TEXT NOT NULL,
    vendor TEXT NOT NULL,
    session_id TEXT NOT NULL,
    branch TEXT NOT NULL,
    worktree TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    parent_shas_json TEXT NOT NULL,
    file_path TEXT NOT NULL,
    is_shared_file INTEGER NOT NULL,
    shared_kind TEXT NOT NULL,
    added_lines_json TEXT NOT NULL,
    removed_lines_json TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    base_hash TEXT NOT NULL,
    summary TEXT NOT NULL,
    raw_ref TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_file_ts ON events (file_path, ts_epoch);
CREATE INDEX IF NOT EXISTS idx_events_agent_ts ON events (agent_id, ts_epoch);
CREATE INDEX IF NOT EXISTS idx_events_shared ON events (is_shared_file, file_path);
CREATE INDEX IF NOT EXISTS idx_events_commit ON events (commit_sha);
"""


class LedgerStore:
    """Append-only SQLite store for FleetLedger events.

    Events are inserted with INSERT OR IGNORE on deterministic event_id so
    repeated collect runs are strictly append-only and idempotent.
    """

    def __init__(self, db_path: str, read_only: bool = False) -> None:
        self.db_path = db_path
        self.read_only = read_only
        if db_path != ":memory:" and not read_only:
            parent = os.path.dirname(os.path.abspath(db_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
        if read_only and db_path != ":memory:":
            if not os.path.exists(db_path):
                raise FileNotFoundError(f"Ledger database not found: {db_path}")
            uri = f"file:{db_path}?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True, timeout=15.0)
        else:
            self._conn = sqlite3.connect(db_path, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        try:
            if not read_only:
                self._conn.execute("PRAGMA journal_mode=WAL;")
                self._conn.execute("PRAGMA synchronous=NORMAL;")
                self._conn.executescript(_DDL)
                now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                self._conn.execute(
                    "INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)",
                    ("schema_version", SCHEMA_VERSION),
                )
                self._conn.execute(
                    "INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)",
                    ("created_at", now),
                )
                self._conn.commit()
        except sqlite3.Error:
            self._conn.close()
            self._conn = None  # type: ignore[assignment]
            raise

    def __enter__(self) -> "LedgerStore":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def close(self) -> None:
        if getattr(self, "_conn", None) is not None:
            self._conn.close()
            self._conn = None  # type: ignore[assignment]

    def append_events(
        self,
        events: Iterable[Event],
        repo_root: str = "",
        warnings: Optional[List[str]] = None,
    ) -> Tuple[int, int]:
        """Append events idempotently. Returns (inserted, skipped)."""
        if self.read_only:
            raise RuntimeError("Cannot append events to a read-only LedgerStore")
        inserted = 0
        skipped = 0
        cur = self._conn.cursor()
        for ev in events:
            cur.execute(
                """
                INSERT OR IGNORE INTO events (
                    event_id, source, event_type, timestamp, ts_epoch,
                    agent_id, vendor, session_id, branch, worktree,
                    commit_sha, parent_shas_json, file_path, is_shared_file,
                    shared_kind, added_lines_json, removed_lines_json,
                    content_hash, base_hash, summary, raw_ref
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ev.event_id,
                    ev.source,
                    ev.event_type,
                    ev.timestamp,
                    ev.ts_epoch,
                    ev.agent_id,
                    ev.vendor,
                    ev.session_id,
                    ev.branch,
                    ev.worktree,
                    ev.commit_sha,
                    json.dumps(ev.parent_shas, ensure_ascii=False),
                    ev.file_path,
                    1 if ev.is_shared_file else 0,
                    ev.shared_kind,
                    json.dumps(ev.added_lines, ensure_ascii=False),
                    json.dumps(ev.removed_lines, ensure_ascii=False),
                    ev.content_hash,
                    ev.base_hash,
                    ev.summary,
                    ev.raw_ref,
                ),
            )
            if cur.rowcount == 1:
                inserted += 1
            else:
                skipped += 1
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        cur.execute(
            """
            INSERT INTO collections (collected_at, repo_root, events_inserted, events_skipped, warnings_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (now, repo_root, inserted, skipped, json.dumps(warnings or [], ensure_ascii=False)),
        )
        if repo_root:
            cur.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                ("last_repo_root", repo_root),
            )
        self._conn.commit()
        return inserted, skipped

    def _row_to_event(self, row: sqlite3.Row) -> Event:
        return Event(
            event_id=row["event_id"],
            source=row["source"],
            event_type=row["event_type"],
            timestamp=row["timestamp"],
            ts_epoch=float(row["ts_epoch"]),
            agent_id=row["agent_id"],
            vendor=row["vendor"],
            session_id=row["session_id"],
            branch=row["branch"],
            worktree=row["worktree"],
            commit_sha=row["commit_sha"],
            parent_shas=json.loads(row["parent_shas_json"]),
            file_path=row["file_path"],
            is_shared_file=bool(row["is_shared_file"]),
            shared_kind=row["shared_kind"],
            added_lines=json.loads(row["added_lines_json"]),
            removed_lines=json.loads(row["removed_lines_json"]),
            content_hash=row["content_hash"],
            base_hash=row["base_hash"],
            summary=row["summary"],
            raw_ref=row["raw_ref"],
        )

    def get_events(
        self,
        file_path: Optional[str] = None,
        shared_only: bool = False,
        source: Optional[str] = None,
    ) -> List[Event]:
        clauses: List[str] = []
        params: List[Any] = []
        if file_path is not None:
            clauses.append("file_path = ?")
            params.append(file_path)
        if shared_only:
            clauses.append("is_shared_file = 1")
        if source is not None:
            clauses.append("source = ?")
            params.append(source)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM events {where} ORDER BY ts_epoch ASC, seq ASC"
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_event(r) for r in rows]

    def stats(self) -> Dict[str, Any]:
        total = self._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        by_source = {
            r[0]: r[1]
            for r in self._conn.execute("SELECT source, COUNT(*) FROM events GROUP BY source").fetchall()
        }
        by_type = {
            r[0]: r[1]
            for r in self._conn.execute("SELECT event_type, COUNT(*) FROM events GROUP BY event_type").fetchall()
        }
        agents = [
            r[0]
            for r in self._conn.execute(
                "SELECT DISTINCT agent_id FROM events WHERE agent_id != '' ORDER BY agent_id"
            ).fetchall()
        ]
        vendors = [
            r[0]
            for r in self._conn.execute(
                "SELECT DISTINCT vendor FROM events WHERE vendor != '' ORDER BY vendor"
            ).fetchall()
        ]
        shared_files = [
            r[0]
            for r in self._conn.execute(
                "SELECT DISTINCT file_path FROM events WHERE is_shared_file = 1 AND file_path != '' ORDER BY file_path"
            ).fetchall()
        ]
        collections = self._conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0]
        return {
            "total_events": total,
            "collections": collections,
            "by_source": by_source,
            "by_type": by_type,
            "agents": agents,
            "vendors": vendors,
            "shared_files": shared_files,
        }
