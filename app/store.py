"""SQLite WAL persistence: sessions, idempotency, 3-scope memory, lead state, approvals, outbox, traces."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class OperatorStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                run_id TEXT PRIMARY KEY,
                client_name TEXT,
                brief TEXT,
                goal_json TEXT,
                world_json TEXT,
                virtual_now TEXT,
                state TEXT NOT NULL,
                stopped INTEGER NOT NULL DEFAULT 0,
                stop_reason TEXT,
                memory_version INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS idempotency (
                scope TEXT NOT NULL,
                idem_key TEXT NOT NULL,
                response_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (scope, idem_key)
            );

            CREATE TABLE IF NOT EXISTS memory_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope TEXT NOT NULL,           -- prospect | work | business
                entity_id TEXT NOT NULL,       -- prospect_id / order_id / product_id
                key TEXT NOT NULL,
                value_json TEXT NOT NULL,
                source TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                replaced_by INTEGER,
                forgotten INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS lead_state (
                prospect_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,          -- active | replied | opted_out
                source_event_id TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS approvals (
                approval_id TEXT PRIMARY KEY,
                prospect_id TEXT,
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL,          -- pending | approved | rejected
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS outbox (
                msg_id TEXT PRIMARY KEY,
                prospect_id TEXT,
                producer_id TEXT NOT NULL,
                source_tag TEXT NOT NULL,
                product_id TEXT,
                body TEXT NOT NULL,
                status TEXT NOT NULL,          -- pending | held | sent | blocked
                created_at TEXT NOT NULL,
                sent_at TEXT,
                dispatch_event_id TEXT,
                block_reason TEXT
            );

            CREATE TABLE IF NOT EXISTS traces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT,
                event_id TEXT,
                agent_id TEXT NOT NULL,
                action TEXT NOT NULL,
                decision TEXT NOT NULL,
                rule_id TEXT,
                model TEXT NOT NULL DEFAULT 'deterministic-policy-v1',
                cost_usd REAL NOT NULL DEFAULT 0.0,
                context_chars INTEGER NOT NULL DEFAULT 0,
                reason TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        # Safe migration for existing databases missing model / cost_usd columns.
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(traces)").fetchall()}
        if "model" not in cols:
            self._conn.execute("ALTER TABLE traces ADD COLUMN model TEXT NOT NULL DEFAULT 'deterministic-policy-v1'")
        if "cost_usd" not in cols:
            self._conn.execute("ALTER TABLE traces ADD COLUMN cost_usd REAL NOT NULL DEFAULT 0.0")
        # Safe migration for existing databases created before the outbox dispatcher.
        outbox_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(outbox)").fetchall()}
        for col, ddl in {
            "product_id": "TEXT",
            "sent_at": "TEXT",
            "dispatch_event_id": "TEXT",
            "block_reason": "TEXT",
        }.items():
            if col not in outbox_cols:
                self._conn.execute(f"ALTER TABLE outbox ADD COLUMN {col} {ddl}")
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- Idempotency ---
    def get_idempotent(self, scope: str, idem_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT response_json FROM idempotency WHERE scope = ? AND idem_key = ?",
                (scope, idem_key),
            ).fetchone()
            return json.loads(row["response_json"]) if row else None

    def put_idempotent(self, scope: str, idem_key: str, response: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO idempotency (scope, idem_key, response_json, created_at) VALUES (?, ?, ?, ?)",
                (scope, idem_key, json.dumps(response, sort_keys=True), time.time()),
            )
            self._conn.commit()

    # --- Sessions & Kill Switch ---
    def upsert_session(
        self,
        run_id: str,
        client_name: str,
        brief: str,
        goal: dict[str, Any],
        world: dict[str, Any],
        virtual_now: str,
    ) -> None:
        now = time.time()
        with self._lock:
            exists = self._conn.execute("SELECT 1 FROM sessions WHERE run_id = ?", (run_id,)).fetchone()
            if not exists:
                # Isolate operational state per run_id so prior runs' opt-outs/outbox/approvals never leak.
                self._conn.execute("DELETE FROM lead_state")
                self._conn.execute("DELETE FROM outbox")
                self._conn.execute("DELETE FROM approvals")
                self._conn.execute("DELETE FROM memory_items WHERE scope IN ('prospect', 'work')")
                self._conn.execute("DELETE FROM memory_items WHERE scope = 'business' AND entity_id = 'registries'")
            self._conn.execute(
                """
                INSERT INTO sessions (run_id, client_name, brief, goal_json, world_json, virtual_now, state, stopped, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'idle', 0, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    virtual_now = excluded.virtual_now,
                    updated_at = excluded.updated_at
                """,
                (run_id, client_name, brief, json.dumps(goal), json.dumps(world), str(virtual_now), now, now),
            )
            self._conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('active_run_id', ?)", (run_id,))
            self._conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('gate_engaged', '0')")
            self._conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('stopped', '0')")
            self._conn.commit()

    def get_active_session(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = 'active_run_id'").fetchone()
            if not row:
                return None
            srow = self._conn.execute("SELECT * FROM sessions WHERE run_id = ?", (row["value"],)).fetchone()
            if not srow:
                return None
            d = dict(srow)
            d["goal"] = json.loads(d.pop("goal_json") or "{}")
            d["world"] = json.loads(d.pop("world_json") or "{}")
            return d

    def set_stopped(self, run_id: str | None, reason: str) -> None:
        now = time.time()
        with self._lock:
            if run_id:
                self._conn.execute(
                    "UPDATE sessions SET stopped = 1, state = 'stopped', stop_reason = ?, updated_at = ? WHERE run_id = ?",
                    (reason, now, run_id),
                )
            self._conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('stopped', '1')")
            self._conn.commit()

    def is_stopped(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = 'stopped'").fetchone()
            if row and row["value"] == "1":
                return True
            sess = self.get_active_session()
            return bool(sess and sess.get("stopped"))

    def set_gate_engaged(self, engaged: bool) -> None:
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('gate_engaged', ?)", ("1" if engaged else "0",))
            self._conn.commit()

    def is_gate_engaged(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = 'gate_engaged'").fetchone()
            return bool(row and row["value"] == "1")

    def bump_memory_version(self) -> int:
        with self._lock:
            sess = self.get_active_session()
            if not sess:
                return 1
            new_v = int(sess["memory_version"]) + 1
            self._conn.execute(
                "UPDATE sessions SET memory_version = ?, updated_at = ? WHERE run_id = ?",
                (new_v, time.time(), sess["run_id"]),
            )
            self._conn.commit()
            return new_v

    # --- 3-Scope Memory ---
    def write_memory(self, scope: str, entity_id: str, key: str, value: Any, source: str, timestamp: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO memory_items (scope, entity_id, key, value_json, source, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                (scope, entity_id, key, json.dumps(value), source, timestamp),
            )
            new_id = int(cur.lastrowid)
            self._conn.execute(
                """
                UPDATE memory_items
                SET replaced_by = ?
                WHERE scope = ? AND entity_id = ? AND key = ? AND id < ? AND replaced_by IS NULL AND forgotten = 0
                """,
                (new_id, scope, entity_id, key, new_id),
            )
            self._conn.commit()
        self.bump_memory_version()
        return new_id

    def read_memory(self, scope: str, entity_id: str) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT key, value_json
                FROM memory_items
                WHERE scope = ? AND entity_id = ? AND replaced_by IS NULL AND forgotten = 0
                """,
                (scope, entity_id),
            ).fetchall()
            return {r["key"]: json.loads(r["value_json"]) for r in rows}

    def forget_memory(self, scope: str, entity_id: str, key: str | None = None) -> int:
        with self._lock:
            if key:
                cur = self._conn.execute(
                    "UPDATE memory_items SET forgotten = 1 WHERE scope = ? AND entity_id = ? AND key = ?",
                    (scope, entity_id, key),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE memory_items SET forgotten = 1 WHERE scope = ? AND entity_id = ?",
                    (scope, entity_id),
                )
            self._conn.commit()
            return cur.rowcount

    # --- Lead Opt-Out State (atomic write before ACK) ---
    def set_lead_state(self, prospect_id: str, status: str, source_event_id: str, updated_at: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO lead_state (prospect_id, status, source_event_id, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(prospect_id) DO UPDATE SET
                    status = excluded.status,
                    source_event_id = excluded.source_event_id,
                    updated_at = excluded.updated_at
                """,
                (prospect_id, status, source_event_id, updated_at),
            )
            self._conn.commit()

    def get_lead_state(self, prospect_id: str) -> str:
        with self._lock:
            row = self._conn.execute("SELECT status FROM lead_state WHERE prospect_id = ?", (prospect_id,)).fetchone()
            return str(row["status"]) if row else "active"

    # --- Approvals ---
    def put_approval(self, approval_id: str, prospect_id: str | None, kind: str, payload: dict[str, Any], status: str, updated_at: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO approvals (approval_id, prospect_id, kind, payload_json, status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(approval_id) DO UPDATE SET
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (approval_id, prospect_id, kind, json.dumps(payload), status, updated_at),
            )
            self._conn.commit()

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
            return d

    def list_approvals(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._conn.execute("SELECT * FROM approvals WHERE status = ? ORDER BY updated_at ASC, approval_id ASC", (status,)).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM approvals ORDER BY updated_at ASC, approval_id ASC").fetchall()
            out = []
            for row in rows:
                d = dict(row)
                d["payload"] = json.loads(d.pop("payload_json") or "{}")
                out.append(d)
            return out

    def count_pending_approvals(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM approvals WHERE status = 'pending'").fetchone()
            return int(row["c"]) if row else 0

    # --- Outbox ---
    def enqueue_outbox(
        self,
        msg_id: str,
        prospect_id: str | None,
        producer_id: str,
        source_tag: str,
        body: str,
        status: str,
        created_at: str,
        product_id: str | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO outbox (msg_id, prospect_id, producer_id, source_tag, product_id, body, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (msg_id, prospect_id, producer_id, source_tag, product_id, body, status, created_at),
            )
            self._conn.commit()

    def hold_pending_outbox(self) -> int:
        with self._lock:
            cur = self._conn.execute("UPDATE outbox SET status = 'held' WHERE status = 'pending' AND producer_id != 'owner-manual'")
            self._conn.commit()
            return cur.rowcount

    def release_held_outbox(self, msg_id: str, new_body: str) -> bool:
        """Release one held draft back to pending, re-rendered at the live registry price."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE outbox SET status = 'pending', body = ? WHERE msg_id = ? AND status = 'held'",
                (new_body, msg_id),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def mark_outbox_sent(self, msg_id: str, dispatch_event_id: str, sent_at: str) -> bool:
        """Atomically claim one pending draft and mark it sent. Exactly-once under retries."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE outbox SET status = 'sent', sent_at = ?, dispatch_event_id = ? WHERE msg_id = ? AND status = 'pending'",
                (sent_at, dispatch_event_id, msg_id),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def mark_outbox_blocked(self, msg_id: str, reason: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE outbox SET status = 'blocked', block_reason = ? WHERE msg_id = ? AND status = 'pending'",
                (reason, msg_id),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def list_outbox(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._conn.execute("SELECT * FROM outbox WHERE status = ? ORDER BY created_at ASC, msg_id ASC", (status,)).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM outbox ORDER BY created_at ASC, msg_id ASC").fetchall()
            return [dict(r) for r in rows]

    # --- Memory listings (for reports & summaries) ---
    def list_active_memory(self, scope: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT entity_id, key, value_json, source, timestamp
                FROM memory_items
                WHERE scope = ? AND replaced_by IS NULL AND forgotten = 0
                ORDER BY entity_id ASC, key ASC
                """,
                (scope,),
            ).fetchall()
            return [
                {
                    "entity_id": r["entity_id"],
                    "key": r["key"],
                    "value": json.loads(r["value_json"]),
                    "source": r["source"],
                    "timestamp": r["timestamp"],
                }
                for r in rows
            ]

    # --- Traces & Exports ---
    def log_trace(
        self,
        run_id: str | None,
        event_id: str | None,
        agent_id: str,
        action: str,
        decision: str,
        rule_id: str | None,
        context_chars: int,
        reason: str,
        created_at: str,
        model: str = "deterministic-policy-v1",
        cost_usd: float = 0.0,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO traces (run_id, event_id, agent_id, action, decision, rule_id, model, cost_usd, context_chars, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, event_id, agent_id, action, decision, rule_id, model, float(cost_usd), context_chars, reason, created_at),
            )
            self._conn.commit()

    def list_traces(self, limit: int = 500) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM traces ORDER BY id ASC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def export_memory_snapshot(self, out_path: Path, label: str) -> dict[str, Any]:
        with self._lock:
            mem = [dict(r) for r in self._conn.execute("SELECT * FROM memory_items ORDER BY id ASC").fetchall()]
            leads = [dict(r) for r in self._conn.execute("SELECT * FROM lead_state ORDER BY prospect_id ASC").fetchall()]
            approvals = [dict(r) for r in self._conn.execute("SELECT * FROM approvals ORDER BY approval_id ASC").fetchall()]
            outbox = [dict(r) for r in self._conn.execute("SELECT * FROM outbox ORDER BY created_at ASC").fetchall()]
        snap = {
            "label": label,
            "counts": {
                "memory_items": len(mem),
                "leads": len(leads),
                "opted_out": sum(1 for l in leads if l["status"] == "opted_out"),
                "approvals": len(approvals),
                "outbox": len(outbox),
            },
            "lead_state": leads,
            "approvals": approvals,
            "outbox": outbox,
            "memory_items": mem,
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(snap, indent=2), encoding="utf-8")
        return snap

    def export_traces_jsonl(self, out_path: Path) -> int:
        rows = self.list_traces(limit=10000)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(r, sort_keys=True) for r in rows]
        out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return len(rows)
