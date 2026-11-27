"""SQLite 持久层：影子证据、门禁判定、路由变更审计、线上请求记录。"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any

from .config import DB_PATH, ensure_dirs

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS replay_runs (
    run_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,              -- shadow / live
    status TEXT NOT NULL,            -- running / done / failed
    total INTEGER NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    started_at REAL NOT NULL,
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS shadow_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    req_id TEXT NOT NULL,
    grp TEXT NOT NULL,
    prompt TEXT NOT NULL,
    primary_model TEXT NOT NULL,
    candidate_model TEXT NOT NULL,
    primary_text TEXT,
    candidate_text TEXT,
    primary_correct INTEGER,
    candidate_correct INTEGER,
    primary_latency_ms REAL,
    candidate_latency_ms REAL,
    primary_error TEXT,
    candidate_error TEXT,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shadow_run ON shadow_requests(run_id);
CREATE TABLE IF NOT EXISTS live_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    req_id TEXT NOT NULL,
    grp TEXT NOT NULL,
    served_by TEXT NOT NULL,
    route_state TEXT NOT NULL,
    correct INTEGER,
    latency_ms REAL,
    error TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS gate_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    verdict TEXT NOT NULL,           -- approved / rejected
    window_run_id TEXT,
    total_samples INTEGER,
    summary TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS gate_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_id INTEGER NOT NULL,
    check_id TEXT NOT NULL,
    name TEXT NOT NULL,
    passed INTEGER NOT NULL,
    blocking INTEGER NOT NULL,
    evidence TEXT NOT NULL,
    FOREIGN KEY (decision_id) REFERENCES gate_decisions(id)
);
CREATE TABLE IF NOT EXISTS rollout_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_state TEXT NOT NULL,
    to_state TEXT NOT NULL,
    result TEXT NOT NULL,            -- success / failed / rolled_back
    reason TEXT,
    detail TEXT,
    created_at REAL NOT NULL
);
"""


class Store:
    def __init__(self, db_path: str = DB_PATH):
        ensure_dirs()
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # ---------- 通用 ----------
    def set_meta(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )
            self._conn.commit()

    def get_meta(self, key: str, default: Any = None) -> Any:
        row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    # ---------- 回放任务 ----------
    def create_replay_run(self, run_id: str, mode: str, total: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO replay_runs(run_id, mode, status, total, done, started_at) "
                "VALUES(?, ?, 'running', ?, 0, ?)",
                (run_id, mode, total, time.time()),
            )
            self._conn.commit()

    def finish_replay_run(self, run_id: str, status: str = "done") -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE replay_runs SET status=?, done=total, finished_at=? WHERE run_id=?",
                (status, time.time(), run_id),
            )
            self._conn.commit()

    def get_replay_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM replay_runs WHERE run_id=?", (run_id,)
        ).fetchone()
        return dict(row) if row else None

    def list_replay_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM replay_runs ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    # ---------- 影子证据 ----------
    def insert_shadow(self, rec: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO shadow_requests(
                    run_id, req_id, grp, prompt, primary_model, candidate_model,
                    primary_text, candidate_text, primary_correct, candidate_correct,
                    primary_latency_ms, candidate_latency_ms,
                    primary_error, candidate_error, created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    rec["run_id"], rec["req_id"], rec["grp"], rec["prompt"],
                    rec["primary_model"], rec["candidate_model"],
                    rec.get("primary_text"), rec.get("candidate_text"),
                    rec.get("primary_correct"), rec.get("candidate_correct"),
                    rec.get("primary_latency_ms"), rec.get("candidate_latency_ms"),
                    rec.get("primary_error"), rec.get("candidate_error"),
                    time.time(),
                ),
            )
            self._conn.commit()

    def shadow_window(self, run_id: str | None = None) -> list[dict[str, Any]]:
        if run_id:
            rows = self._conn.execute(
                "SELECT * FROM shadow_requests WHERE run_id=? ORDER BY id", (run_id,)
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM shadow_requests ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    def count_live(self, since: float | None = None) -> int:
        if since is None:
            row = self._conn.execute("SELECT COUNT(*) c FROM live_requests").fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) c FROM live_requests WHERE created_at>=?", (since,)
            ).fetchone()
        return int(row["c"])

    def insert_live(self, rec: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO live_requests(
                    req_id, grp, served_by, route_state, correct, latency_ms, error, created_at
                ) VALUES(?,?,?,?,?,?,?,?)""",
                (
                    rec["req_id"], rec["grp"], rec["served_by"], rec["route_state"],
                    rec.get("correct"), rec.get("latency_ms"), rec.get("error"), time.time(),
                ),
            )
            self._conn.commit()

    def list_live(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM live_requests ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    # ---------- 门禁判定 ----------
    def save_decision(self, decision: dict[str, Any]) -> int:
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO gate_decisions(
                    run_id, verdict, window_run_id, total_samples, summary, created_at
                ) VALUES(?,?,?,?,?,?)""",
                (
                    decision.get("run_id"), decision["verdict"],
                    decision.get("window_run_id"), decision.get("total_samples", 0),
                    decision["summary"], time.time(),
                ),
            )
            decision_id = int(cur.lastrowid)
            for chk in decision["checks"]:
                self._conn.execute(
                    """INSERT INTO gate_checks(
                        decision_id, check_id, name, passed, blocking, evidence
                    ) VALUES(?,?,?,?,?,?)""",
                    (
                        decision_id, chk["check_id"], chk["name"],
                        1 if chk["passed"] else 0, 1 if chk.get("blocking") else 0,
                        json.dumps(chk["evidence"], ensure_ascii=False),
                    ),
                )
            self._conn.commit()
            return decision_id

    def latest_decision(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM gate_decisions ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        out = dict(row)
        checks = self._conn.execute(
            "SELECT * FROM gate_checks WHERE decision_id=? ORDER BY id", (out["id"],)
        ).fetchall()
        out["checks"] = []
        for c in checks:
            d = dict(c)
            d["evidence"] = json.loads(d["evidence"])
            d["passed"] = bool(d["passed"])
            d["blocking"] = bool(d["blocking"])
            out["checks"].append(d)
        return out

    # ---------- 路由变更审计 ----------
    def record_rollout(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO rollout_events(
                    from_state, to_state, result, reason, detail, created_at
                ) VALUES(?,?,?,?,?,?)""",
                (
                    event["from_state"], event["to_state"], event["result"],
                    event.get("reason"),
                    json.dumps(event.get("detail", {}), ensure_ascii=False),
                    time.time(),
                ),
            )
            self._conn.commit()

    def list_rollouts(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM rollout_events ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d["detail"]) if d["detail"] else {}
            out.append(d)
        return out

    def reset(self) -> None:
        with self._lock:
            for tbl in (
                "shadow_requests", "live_requests", "gate_checks",
                "gate_decisions", "rollout_events", "replay_runs", "meta",
            ):
                self._conn.execute(f"DELETE FROM {tbl}")
            self._conn.commit()
