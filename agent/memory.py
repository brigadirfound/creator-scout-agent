from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .models import AgentRunResult, ScoredCreator


class AgentMemory:
    """Persistent SQLite memory for creators, contacts, blocklists, rate cards, and runs."""

    def __init__(self, db_path: str | Path = "data/agent_memory.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS creators (
                    creator_id TEXT PRIMARY KEY,
                    handle TEXT NOT NULL,
                    name TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    url TEXT NOT NULL,
                    geo TEXT,
                    subscribers INTEGER,
                    median_views INTEGER,
                    last_fit_score REAL,
                    last_decision TEXT NOT NULL,
                    fraud_risk REAL,
                    fraud_flags TEXT,
                    quoted_cpm_usd REAL,
                    contact_tg TEXT DEFAULT '',
                    contact_email TEXT DEFAULT '',
                    human_status TEXT DEFAULT 'pending',
                    notes TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS blocklist (
                    creator_id TEXT PRIMARY KEY,
                    handle TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    added_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS campaign_runs (
                    run_id TEXT PRIMARY KEY,
                    niche TEXT NOT NULL,
                    brief_json TEXT NOT NULL,
                    shortlist_count INTEGER NOT NULL,
                    rejected_count INTEGER NOT NULL,
                    blocklisted_count INTEGER NOT NULL,
                    iterations_run INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            # Schema migration for existing DBs created before contact columns existed
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(creators)").fetchall()
            }
            if "contact_tg" not in cols:
                conn.execute("ALTER TABLE creators ADD COLUMN contact_tg TEXT DEFAULT ''")
            if "contact_email" not in cols:
                conn.execute("ALTER TABLE creators ADD COLUMN contact_email TEXT DEFAULT ''")

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def is_blocklisted(self, creator_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM blocklist WHERE creator_id = ?", (creator_id,)
            ).fetchone()
            return row is not None

    def get_blocklist_ids(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT creator_id FROM blocklist").fetchall()
            return {r["creator_id"] for r in rows}

    def get_seen_creator_ids(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT creator_id FROM creators").fetchall()
            return {r["creator_id"] for r in rows}

    def add_to_blocklist(self, creator_id: str, handle: str, reason: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO blocklist (creator_id, handle, reason, added_at)
                VALUES (?, ?, ?, ?)
                """,
                (creator_id, handle, reason, self._now()),
            )

    def remove_from_blocklist(self, creator_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM blocklist WHERE creator_id = ?", (creator_id,))
            conn.execute(
                "UPDATE creators SET human_status = 'pending', updated_at = ? WHERE creator_id = ?",
                (self._now(), creator_id),
            )

    def upsert_scored_creator(self, scored: ScoredCreator) -> None:
        c = scored.candidate
        a = scored.audit
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT human_status FROM creators WHERE creator_id = ?", (c.creator_id,)
            ).fetchone()
            preserved_status = (
                existing["human_status"]
                if existing and existing["human_status"] in {"approved", "rejected", "blocklisted"}
                else ("pending" if scored.decision == "shortlist" else "auto_filtered")
            )
            scored.human_status = preserved_status
            conn.execute(
                """
                INSERT OR REPLACE INTO creators (
                    creator_id, handle, name, platform, url, geo,
                    subscribers, median_views, last_fit_score, last_decision,
                    fraud_risk, fraud_flags, quoted_cpm_usd,
                    contact_tg, contact_email, human_status,
                    notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    c.creator_id,
                    c.handle,
                    c.name,
                    c.platform,
                    c.url,
                    c.geo_guess,
                    c.subscribers,
                    int(round(a.median_views)),
                    scored.fit_score,
                    scored.decision,
                    a.fraud_risk,
                    "; ".join(a.fraud_flags),
                    a.estimated_cpm_usd,
                    c.contact_tg,
                    c.contact_email,
                    preserved_status,
                    scored.rationale,
                    self._now(),
                ),
            )
            if scored.decision == "blocklist":
                conn.execute(
                    """
                    INSERT OR REPLACE INTO blocklist (creator_id, handle, reason, added_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        c.creator_id,
                        c.handle,
                        "; ".join(a.fraud_flags) or scored.rationale,
                        self._now(),
                    ),
                )

    def record_human_decision(
        self, creator_id: str, human_status: str, note: str = ""
    ) -> None:
        """Persist human approval/rejection ('approved' | 'rejected' | 'blocklisted' | 'pending')."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT handle FROM creators WHERE creator_id = ?", (creator_id,)
            ).fetchone()
            conn.execute(
                """
                UPDATE creators
                SET human_status = ?, notes = CASE WHEN ? != '' THEN ? ELSE notes END, updated_at = ?
                WHERE creator_id = ?
                """,
                (human_status, note, note, self._now(), creator_id),
            )
            if human_status == "blocklisted" and row:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO blocklist (creator_id, handle, reason, added_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        creator_id,
                        row["handle"],
                        note or "Human-marked blocklist",
                        self._now(),
                    ),
                )
            elif human_status in {"approved", "pending"}:
                conn.execute("DELETE FROM blocklist WHERE creator_id = ?", (creator_id,))

    def save_run(self, result: AgentRunResult) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO campaign_runs (
                    run_id, niche, brief_json, shortlist_count, rejected_count,
                    blocklisted_count, iterations_run, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result.run_id,
                    result.brief.niche,
                    json.dumps(result.summary_dict()["brief"], ensure_ascii=False),
                    len(result.shortlist),
                    len(result.rejected),
                    len(result.newly_blocklisted),
                    result.iterations_run,
                    result.status,
                    self._now(),
                ),
            )

    def list_creators(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM creators ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def list_blocklist(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM blocklist ORDER BY added_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM campaign_runs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) AS n FROM creators").fetchone()["n"]
            blocked = conn.execute("SELECT COUNT(*) AS n FROM blocklist").fetchone()["n"]
            runs = conn.execute("SELECT COUNT(*) AS n FROM campaign_runs").fetchone()["n"]
            approved = conn.execute(
                "SELECT COUNT(*) AS n FROM creators WHERE human_status = 'approved'"
            ).fetchone()["n"]
            return {
                "total_creators_seen": total,
                "blocklisted": blocked,
                "human_approved": approved,
                "total_runs": runs,
            }
