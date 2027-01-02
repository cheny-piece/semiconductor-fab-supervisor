from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

from app.config import get_settings


FINALIZED_HITL_STATUSES = frozenset({"approved", "rejected"})
VALID_INCIDENT_STATUS_FILTERS = frozenset(
    {
        "awaiting_hitl",
        "pending",
        "approved",
        "rejected",
        "fast_pass_normal",
        "escalated_human_council",
        "running",
        "cancelled",
    }
)


_SQLITE_IN_CHUNK_SIZE = 400


def _iter_chunks(items: List[str], chunk_size: int = _SQLITE_IN_CHUNK_SIZE) -> List[List[str]]:
    step = max(1, int(chunk_size))
    return [items[i : i + step] for i in range(0, len(items), step)]


def _escape_sql_like(raw: str) -> str:
    """Escape SQL LIKE wildcard characters so user input is treated literally."""
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class OptimisticLockError(Exception):
    """Raised when expected_version does not match the persisted incident version."""

    def __init__(self, incident_id: str, expected_version: int, current_version: int) -> None:
        super().__init__(
            f"Optimistic lock conflict on {incident_id}: expected v{expected_version}, actual v{current_version}"
        )
        self.incident_id = incident_id
        self.expected_version = expected_version
        self.current_version = current_version


class IncidentAlreadyFinalizedError(Exception):
    """Raised inside a write transaction when an incident is already in a terminal HITL state."""

    def __init__(self, incident_id: str, hitl_status: str) -> None:
        super().__init__(
            f"Incident {incident_id} is already finalized (hitl_status={hitl_status})"
        )
        self.incident_id = incident_id
        self.hitl_status = hitl_status


class IncidentStateNotAllowedError(Exception):
    """Raised inside a write transaction when an incident's status forbids the requested transition."""

    def __init__(self, incident_id: str, status: str, action: str = "mutate") -> None:
        super().__init__(
            f"Incident {incident_id} in status '{status}' does not allow '{action}'."
        )
        self.incident_id = incident_id
        self.status = status
        self.action = action


def is_schedule_infeasible(schedule: Any) -> bool:
    """Return True when a persisted CP-SAT schedule explicitly failed feasibility (ok=False or INFEASIBLE)."""
    if not isinstance(schedule, dict) or not schedule:
        return False
    if schedule.get("ok") is False:
        return True
    return str(schedule.get("solver_status") or "").strip().upper() == "INFEASIBLE"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _safe_rollback(conn: sqlite3.Connection) -> None:
    """Safely roll back an active SQLite transaction without masking the original exception."""
    try:
        if getattr(conn, "in_transaction", True):
            conn.execute("ROLLBACK;")
    except Exception:
        pass


class SQLiteSupervisorStore:
    """WAL-mode SQLite store for incidents, SSE checkpoints, approval tokens, case memory, pitfalls, and quota."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA cache_size=-2000;")
        conn.execute("PRAGMA journal_size_limit=4194304;")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA foreign_keys=ON;")
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS incidents (
                        incident_id TEXT PRIMARY KEY,
                        scenario_id TEXT,
                        lot_id TEXT,
                        wafer_id TEXT,
                        defect_pattern TEXT,
                        transport_mode TEXT NOT NULL,
                        version INTEGER NOT NULL DEFAULT 1,
                        status TEXT NOT NULL,
                        hitl_status TEXT NOT NULL DEFAULT 'pending',
                        conflict_type TEXT,
                        reverify_rounds INTEGER NOT NULL DEFAULT 0,
                        joint_confidence REAL NOT NULL DEFAULT 0.0,
                        quarantined_chamber TEXT,
                        wip_scenario_id TEXT NOT NULL DEFAULT 'default',
                        detection_source TEXT NOT NULL DEFAULT 'auto',
                        is_simulated INTEGER NOT NULL DEFAULT 0,
                        has_pitfall_warnings INTEGER NOT NULL DEFAULT 0,
                        pitfall_warning_ids_json TEXT NOT NULL DEFAULT '[]',
                        active_constraints_json TEXT NOT NULL DEFAULT '{}',
                        constraint_edit_count INTEGER NOT NULL DEFAULT 0,
                        swimlane_events_json TEXT NOT NULL DEFAULT '[]',
                        arbitration_json TEXT NOT NULL DEFAULT '{}',
                        blast_radius_json TEXT NOT NULL DEFAULT '{}',
                        schedule_json TEXT NOT NULL DEFAULT '{}',
                        committed_order_json TEXT,
                        latency_ms REAL NOT NULL DEFAULT 0.0,
                        token_usage_json TEXT NOT NULL DEFAULT '{}',
                        blast_affected_lots INTEGER NOT NULL DEFAULT 0,
                        blast_affected_wafers INTEGER NOT NULL DEFAULT 0,
                        schedule_rescued_wafers INTEGER NOT NULL DEFAULT 0,
                        schedule_rescued_lots INTEGER NOT NULL DEFAULT 0,
                        total_tokens INTEGER NOT NULL DEFAULT 0,
                        trace_id TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS incident_events (
                        incident_id TEXT NOT NULL,
                        seq_id INTEGER NOT NULL,
                        event_type TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY (incident_id, seq_id)
                    );

                    CREATE TABLE IF NOT EXISTS approval_tokens (
                        token_hash TEXT PRIMARY KEY,
                        incident_id TEXT NOT NULL,
                        expected_version INTEGER NOT NULL,
                        issued_by_role TEXT NOT NULL,
                        issued_at TEXT NOT NULL,
                        expires_at REAL NOT NULL,
                        consumed INTEGER NOT NULL DEFAULT 0,
                        consumed_at TEXT
                    );

                    CREATE TABLE IF NOT EXISTS verified_arbitration_cases (
                        case_memory_id TEXT PRIMARY KEY,
                        incident_id TEXT NOT NULL UNIQUE,
                        scenario_id TEXT,
                        lot_id TEXT,
                        defect_pattern TEXT,
                        conflict_type TEXT,
                        primary_root_json TEXT NOT NULL,
                        secondary_roots_json TEXT NOT NULL DEFAULT '[]',
                        falsified_suspects_json TEXT NOT NULL DEFAULT '[]',
                        joint_confidence REAL NOT NULL,
                        executive_summary TEXT NOT NULL,
                        reviewer_note TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS pitfall_cases (
                        pitfall_id TEXT PRIMARY KEY,
                        incident_id TEXT NOT NULL,
                        scenario_id TEXT,
                        lot_id TEXT,
                        defect_pattern TEXT,
                        conflict_type TEXT,
                        reject_category TEXT NOT NULL,
                        reviewer_note TEXT NOT NULL,
                        rejected_arbitration_json TEXT NOT NULL,
                        rejected_schedule_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS audit_events (
                        audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        incident_id TEXT,
                        actor_role TEXT NOT NULL,
                        action TEXT NOT NULL,
                        expected_version INTEGER,
                        new_version INTEGER,
                        detail_json TEXT NOT NULL,
                        trace_id TEXT,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS daily_llm_quota (
                        quota_date TEXT PRIMARY KEY,
                        used_calls INTEGER NOT NULL DEFAULT 0,
                        prompt_tokens INTEGER NOT NULL DEFAULT 0,
                        completion_tokens INTEGER NOT NULL DEFAULT 0,
                        blocked_calls INTEGER NOT NULL DEFAULT 0,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS sim_scenarios (
                        sim_id TEXT PRIMARY KEY,
                        lot_id TEXT NOT NULL,
                        wafer_id TEXT NOT NULL,
                        template_id TEXT NOT NULL,
                        category TEXT NOT NULL,
                        title TEXT NOT NULL,
                        description TEXT NOT NULL,
                        fdc_wafer_map_json TEXT NOT NULL DEFAULT '{}',
                        mes_trackout_json TEXT NOT NULL DEFAULT '[]',
                        sealed_ground_truth_json TEXT NOT NULL DEFAULT '{}',
                        provenance_json TEXT NOT NULL DEFAULT '{}',
                        raw_bundle_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL
                    );
                    """
                )
                existing_cols = {
                    str(r["name"]) for r in conn.execute("PRAGMA table_info(incidents);").fetchall()
                }
                if "wip_scenario_id" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE incidents ADD COLUMN wip_scenario_id TEXT NOT NULL DEFAULT 'default';"
                    )
                if "detection_source" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE incidents ADD COLUMN detection_source TEXT NOT NULL DEFAULT 'auto';"
                    )
                if "is_simulated" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE incidents ADD COLUMN is_simulated INTEGER NOT NULL DEFAULT 0;"
                    )
                need_pitfall_backfill = False
                if "has_pitfall_warnings" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE incidents ADD COLUMN has_pitfall_warnings INTEGER NOT NULL DEFAULT 0;"
                    )
                    need_pitfall_backfill = True
                if "pitfall_warning_ids_json" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE incidents ADD COLUMN pitfall_warning_ids_json TEXT NOT NULL DEFAULT '[]';"
                    )
                    need_pitfall_backfill = True
                need_metrics_backfill = False
                for col_name in (
                    "blast_affected_lots",
                    "blast_affected_wafers",
                    "schedule_rescued_wafers",
                    "schedule_rescued_lots",
                    "total_tokens",
                ):
                    if col_name not in existing_cols:
                        conn.execute(
                            f"ALTER TABLE incidents ADD COLUMN {col_name} INTEGER NOT NULL DEFAULT 0;"
                        )
                        need_metrics_backfill = True

                # Idempotent backfill for legacy simulated incidents so indexed is_simulated filter is exact
                conn.execute(
                    """
                    UPDATE incidents
                    SET is_simulated = 0
                    WHERE is_simulated IS NULL;
                    """
                )
                conn.execute(
                    """
                    UPDATE incidents
                    SET is_simulated = 1
                    WHERE is_simulated = 0
                      AND UPPER(COALESCE(scenario_id, '')) LIKE 'SIM-%';
                    """
                )
                if need_metrics_backfill:
                    metric_rows = conn.execute(
                        """
                        SELECT incident_id, blast_radius_json, schedule_json, token_usage_json
                        FROM incidents;
                        """
                    ).fetchall()
                    metric_updates = []
                    for r in metric_rows:
                        b_lots, b_wafers = self._extract_blast_metrics(r["blast_radius_json"])
                        s_wafers, s_lots = self._extract_schedule_metrics(r["schedule_json"])
                        tok = self._extract_total_tokens(r["token_usage_json"])
                        if b_lots or b_wafers or s_wafers or s_lots or tok:
                            metric_updates.append((b_lots, b_wafers, s_wafers, s_lots, tok, r["incident_id"]))
                    if metric_updates:
                        conn.executemany(
                            """
                            UPDATE incidents
                            SET blast_affected_lots = ?,
                                blast_affected_wafers = ?,
                                schedule_rescued_wafers = ?,
                                schedule_rescued_lots = ?,
                                total_tokens = ?
                            WHERE incident_id = ?;
                            """,
                            metric_updates,
                        )
                if need_pitfall_backfill:
                    legacy_rows = conn.execute(
                        """
                        SELECT incident_id, arbitration_json
                        FROM incidents
                        WHERE arbitration_json LIKE '%pitfall_warnings%';
                        """
                    ).fetchall()
                    updates = []
                    for r in legacy_rows:
                        pids = self._extract_pitfall_warning_ids(r["arbitration_json"])
                        if pids:
                            updates.append((1, json.dumps(pids, ensure_ascii=False), r["incident_id"]))
                    if updates:
                        conn.executemany(
                            """
                            UPDATE incidents
                            SET has_pitfall_warnings = ?,
                                pitfall_warning_ids_json = ?
                            WHERE incident_id = ?;
                            """,
                            updates,
                        )

                conn.executescript(
                    """
                    CREATE INDEX IF NOT EXISTS idx_incidents_created_at
                        ON incidents (created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_incidents_scenario_created
                        ON incidents (scenario_id COLLATE NOCASE, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_incidents_hitl_status_created
                        ON incidents (hitl_status, status, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_incidents_status_hitl_created
                        ON incidents (status, hitl_status, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_incidents_sim_created
                        ON incidents (is_simulated, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_incidents_pitfall_hits
                        ON incidents (created_at DESC)
                        WHERE has_pitfall_warnings = 1;
                    CREATE INDEX IF NOT EXISTS idx_audit_events_incident
                        ON audit_events (incident_id, audit_id);
                    CREATE INDEX IF NOT EXISTS idx_approval_tokens_expires
                        ON approval_tokens (expires_at);
                    CREATE INDEX IF NOT EXISTS idx_approval_tokens_incident
                        ON approval_tokens (incident_id);
                    """
                )
            finally:
                conn.close()

    def ping(self) -> bool:
        try:
            conn = self._connect()
            try:
                row = conn.execute("SELECT 1 AS ok;").fetchone()
                return bool(row and row["ok"] == 1)
            finally:
                conn.close()
        except Exception:
            return False

    # ---------------- Incident Lifecycle & Event Buffer ----------------

    @staticmethod
    def _extract_pitfall_warning_ids(arbitration: Any) -> List[str]:
        """Extract non-empty PITFALL-* warning IDs from an arbitration dict or serialized JSON blob."""
        arb_obj = arbitration
        if isinstance(arb_obj, str):
            try:
                arb_obj = json.loads(arb_obj or "{}")
            except Exception:
                return []
        if not isinstance(arb_obj, dict):
            return []
        warnings_list = arb_obj.get("pitfall_warnings")
        if not isinstance(warnings_list, list) or not warnings_list:
            return []
        pids: List[str] = []
        for w in warnings_list:
            if not isinstance(w, dict):
                continue
            pid = str(w.get("pitfall_id") or "").strip()
            if pid:
                pids.append(pid)
        return pids

    @staticmethod
    def _extract_blast_metrics(blast_radius: Any) -> tuple[int, int]:
        obj = blast_radius
        if isinstance(obj, str):
            try:
                obj = json.loads(obj or "{}")
            except Exception:
                return 0, 0
        if not isinstance(obj, dict):
            return 0, 0
        try:
            lots = int(obj.get("affected_lot_count") or 0)
        except (TypeError, ValueError):
            lots = 0
        try:
            wafers = int(obj.get("affected_wafer_count") or 0)
        except (TypeError, ValueError):
            wafers = 0
        return max(0, lots), max(0, wafers)

    @staticmethod
    def _extract_schedule_metrics(schedule: Any) -> tuple[int, int]:
        obj = schedule
        if isinstance(obj, str):
            try:
                obj = json.loads(obj or "{}")
            except Exception:
                return 0, 0
        if not isinstance(obj, dict):
            return 0, 0
        kpis = obj.get("kpis")
        if not isinstance(kpis, dict):
            return 0, 0
        try:
            wafers = int(kpis.get("q_time_rescued_wafers") or 0)
        except (TypeError, ValueError):
            wafers = 0
        try:
            lots = int(kpis.get("q_time_rescued_lots") or 0)
        except (TypeError, ValueError):
            lots = 0
        return max(0, wafers), max(0, lots)

    @staticmethod
    def _extract_total_tokens(token_usage: Any) -> int:
        obj = token_usage
        if isinstance(obj, str):
            try:
                obj = json.loads(obj or "{}")
            except Exception:
                return 0
        if not isinstance(obj, dict):
            return 0
        try:
            return max(0, int(obj.get("total_tokens") or 0))
        except (TypeError, ValueError):
            return 0

    def create_or_replace_incident(
        self,
        record: Dict[str, Any],
        events: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        now = _utc_now_iso()
        created_at = str(record.get("created_at") or now)
        updated_at = str(record.get("updated_at") or now)
        arb_obj = record.get("arbitration") or {}
        pitfall_ids = self._extract_pitfall_warning_ids(arb_obj)
        blast_obj = record.get("blast_radius") or {}
        sched_obj = record.get("schedule") or {}
        token_obj = record.get("token_usage") or {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "llm_calls": 0,
        }
        blast_lots, blast_wafers = self._extract_blast_metrics(blast_obj)
        sched_wafers, sched_lots = self._extract_schedule_metrics(sched_obj)
        total_tokens = self._extract_total_tokens(token_obj)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO incidents (
                        incident_id, scenario_id, lot_id, wafer_id, defect_pattern,
                        transport_mode, version, status, hitl_status, conflict_type,
                        reverify_rounds, joint_confidence, quarantined_chamber,
                        wip_scenario_id, detection_source, is_simulated,
                        has_pitfall_warnings, pitfall_warning_ids_json,
                        active_constraints_json, constraint_edit_count,
                        swimlane_events_json, arbitration_json, blast_radius_json,
                        schedule_json, committed_order_json, latency_ms,
                        token_usage_json, blast_affected_lots, blast_affected_wafers,
                        schedule_rescued_wafers, schedule_rescued_lots, total_tokens,
                        trace_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        record["incident_id"],
                        record.get("scenario_id"),
                        record.get("lot_id"),
                        record.get("wafer_id"),
                        record.get("defect_pattern"),
                        record.get("transport_mode", "snapshot"),
                        int(record.get("version", 1)),
                        record.get("status", "running"),
                        record.get("hitl_status", "pending"),
                        record.get("conflict_type"),
                        int(record.get("reverify_rounds", 0)),
                        float(record.get("joint_confidence", 0.0)),
                        record.get("quarantined_chamber"),
                        str(record.get("wip_scenario_id") or "default"),
                        str(record.get("detection_source") or "auto"),
                        1 if (record.get("is_simulated") or str(record.get("scenario_id") or "").upper().startswith("SIM-")) else 0,
                        1 if pitfall_ids else 0,
                        json.dumps(pitfall_ids, ensure_ascii=False),
                        json.dumps(record.get("active_constraints") or {}, ensure_ascii=False),
                        int(record.get("constraint_edit_count", 0)),
                        json.dumps(record.get("swimlane_events") or [], ensure_ascii=False),
                        json.dumps(arb_obj, ensure_ascii=False),
                        json.dumps(blast_obj, ensure_ascii=False),
                        json.dumps(sched_obj, ensure_ascii=False),
                        json.dumps(record["committed_order"], ensure_ascii=False)
                        if record.get("committed_order") is not None
                        else None,
                        float(record.get("latency_ms", 0.0)),
                        json.dumps(token_obj, ensure_ascii=False),
                        blast_lots,
                        blast_wafers,
                        sched_wafers,
                        sched_lots,
                        total_tokens,
                        record.get("trace_id"),
                        created_at,
                        updated_at,
                    ),
                )
                if events:
                    conn.executemany(
                        """
                        INSERT OR REPLACE INTO incident_events (incident_id, seq_id, event_type, payload_json, created_at)
                        VALUES (?, ?, ?, ?, ?);
                        """,
                        [
                            (
                                record["incident_id"],
                                int(ev["seq_id"]),
                                str(ev["event"]),
                                json.dumps(ev, ensure_ascii=False),
                                now,
                            )
                            for ev in events
                        ],
                    )
                conn.execute("COMMIT;")
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()
        return self.get_incident(record["incident_id"]) or record

    def append_incident_event(self, incident_id: str, seq_id: int, event_type: str, payload: Dict[str, Any]) -> None:
        now = _utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO incident_events (incident_id, seq_id, event_type, payload_json, created_at)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (incident_id, int(seq_id), event_type, json.dumps(payload, ensure_ascii=False), now),
                )
                conn.execute("COMMIT;")
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()

    def list_incident_events(self, incident_id: str, after_seq: int = 0) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT seq_id, event_type, payload_json, created_at
                FROM incident_events
                WHERE incident_id = ? AND seq_id > ?
                ORDER BY seq_id ASC;
                """,
                (incident_id, int(after_seq)),
            ).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]
        finally:
            conn.close()

    @staticmethod
    def _row_to_incident(row: sqlite3.Row) -> Dict[str, Any]:
        keys = set(row.keys())
        return {
            "incident_id": row["incident_id"],
            "scenario_id": row["scenario_id"],
            "lot_id": row["lot_id"],
            "wafer_id": row["wafer_id"],
            "defect_pattern": row["defect_pattern"],
            "transport_mode": row["transport_mode"],
            "version": int(row["version"]),
            "status": row["status"],
            "hitl_status": row["hitl_status"],
            "conflict_type": row["conflict_type"],
            "reverify_rounds": int(row["reverify_rounds"]),
            "joint_confidence": float(row["joint_confidence"]),
            "quarantined_chamber": row["quarantined_chamber"],
            "wip_scenario_id": str(row["wip_scenario_id"] or "default") if "wip_scenario_id" in keys else "default",
            "detection_source": str(row["detection_source"] or "auto") if "detection_source" in keys else "auto",
            "is_simulated": bool(int(row["is_simulated"])) if "is_simulated" in keys and row["is_simulated"] is not None else False,
            "active_constraints": json.loads(row["active_constraints_json"] or "{}"),
            "constraint_edit_count": int(row["constraint_edit_count"]),
            "swimlane_events": json.loads(row["swimlane_events_json"] or "[]"),
            "arbitration": json.loads(row["arbitration_json"] or "{}"),
            "blast_radius": json.loads(row["blast_radius_json"] or "{}"),
            "schedule": json.loads(row["schedule_json"] or "{}"),
            "committed_order": json.loads(row["committed_order_json"]) if row["committed_order_json"] else None,
            "latency_ms": float(row["latency_ms"]),
            "token_usage": json.loads(row["token_usage_json"] or "{}"),
            "trace_id": row["trace_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_incident(self, incident_id: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            conn.execute("BEGIN;")
            row = conn.execute("SELECT * FROM incidents WHERE incident_id = ?;", (incident_id,)).fetchone()
            if not row:
                return None
            inc = self._row_to_incident(row)
            hitl_st = str(inc.get("hitl_status") or "").strip().lower()
            case_memory_id: Optional[str] = None
            pitfall_id: Optional[str] = None
            if hitl_st == "approved":
                c_row = conn.execute(
                    """
                    SELECT case_memory_id FROM verified_arbitration_cases
                    WHERE incident_id = ?
                    ORDER BY created_at DESC, rowid DESC LIMIT 1;
                    """,
                    (incident_id,),
                ).fetchone()
                if c_row:
                    case_memory_id = str(c_row["case_memory_id"] or "") or None
            elif hitl_st == "rejected":
                p_row = conn.execute(
                    """
                    SELECT pitfall_id FROM pitfall_cases
                    WHERE incident_id = ?
                    ORDER BY created_at DESC, rowid DESC LIMIT 1;
                    """,
                    (incident_id,),
                ).fetchone()
                if p_row:
                    pitfall_id = str(p_row["pitfall_id"] or "") or None
            inc["case_memory_id"] = case_memory_id
            inc["pitfall_id"] = pitfall_id
            inc["sandbox_isolated"] = bool(inc.get("is_simulated")) or str(
                inc.get("scenario_id") or ""
            ).upper().startswith("SIM-")
            return inc
        finally:
            _safe_rollback(conn)
            conn.close()

    @staticmethod
    def _build_incident_filter_clause(
        *,
        status: Optional[str] = None,
        scenario_id: Optional[str] = None,
        is_simulated: Optional[bool] = None,
        transport_mode: Optional[str] = None,
        q: Optional[str] = None,
    ) -> tuple[str, List[Any]]:
        clauses: List[str] = []
        params: List[Any] = []

        norm_status = str(status or "").strip().lower()
        if norm_status and norm_status != "all":
            if norm_status in {"awaiting_hitl", "pending"}:
                clauses.append("status IN ('awaiting_hitl', 'resolved') AND hitl_status NOT IN ('approved', 'rejected')")
            elif norm_status == "approved":
                clauses.append("hitl_status = 'approved'")
            elif norm_status == "rejected":
                clauses.append("hitl_status = 'rejected'")
            elif norm_status in {"fast_pass_normal", "escalated_human_council", "running", "cancelled"}:
                clauses.append("status = ?")
                params.append(norm_status)
            else:
                raise ValueError(f"Unsupported incident status filter: {norm_status}")

        norm_scen = str(scenario_id or "").strip().upper()
        if norm_scen:
            clauses.append("scenario_id = ? COLLATE NOCASE")
            params.append(norm_scen)

        if is_simulated is True:
            clauses.append("(is_simulated = 1 OR UPPER(COALESCE(scenario_id, '')) LIKE 'SIM-%')")
        elif is_simulated is False:
            clauses.append("(is_simulated = 0 AND UPPER(COALESCE(scenario_id, '')) NOT LIKE 'SIM-%')")

        norm_tm = str(transport_mode or "").strip().lower()
        if norm_tm:
            clauses.append("LOWER(COALESCE(transport_mode, '')) = ?")
            params.append(norm_tm)

        norm_q = str(q or "").strip()
        if norm_q:
            like_pat = f"%{_escape_sql_like(norm_q.upper())}%"
            clauses.append(
                "(UPPER(COALESCE(incident_id, '')) LIKE ? ESCAPE '\\' "
                "OR UPPER(COALESCE(scenario_id, '')) LIKE ? ESCAPE '\\' "
                "OR UPPER(COALESCE(lot_id, '')) LIKE ? ESCAPE '\\')"
            )
            params.extend([like_pat, like_pat, like_pat])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where_sql, params

    @staticmethod
    def is_non_degraded_live_incident(record: Optional[Dict[str, Any]]) -> bool:
        """Return True iff an incident is a completed Live arbitration with neither YMS nor FDC degraded."""
        if not isinstance(record, dict):
            return False
        if str(record.get("transport_mode") or "").strip().lower() != "live":
            return False
        st = str(record.get("status") or "").strip().lower()
        if st in {"", "running", "cancelled", "failed", "error"}:
            return False
        arb = record.get("arbitration") if isinstance(record.get("arbitration"), dict) else {}
        if bool(arb.get("yms_degraded")) or bool(arb.get("fdc_degraded")):
            return False
        return True

    def has_non_degraded_live_incident(self, scenario_id: str) -> bool:
        """Check whether a scenario has at least one completed non-degraded Live incident."""
        norm_scen = str(scenario_id or "").strip().upper()
        if not norm_scen:
            return False
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT status, transport_mode, arbitration_json
                FROM incidents
                WHERE scenario_id = ? COLLATE NOCASE
                  AND LOWER(COALESCE(transport_mode, '')) = 'live';
                """,
                (norm_scen,),
            ).fetchall()
            for row in rows:
                st = str(row["status"] or "").strip().lower()
                if st in {"", "running", "cancelled", "failed", "error"}:
                    continue
                try:
                    arb = json.loads(row["arbitration_json"] or "{}")
                except (TypeError, json.JSONDecodeError):
                    arb = {}
                if not isinstance(arb, dict):
                    arb = {}
                if not bool(arb.get("yms_degraded")) and not bool(arb.get("fdc_degraded")):
                    return True
            return False
        finally:
            conn.close()

    def count_incidents(
        self,
        *,
        status: Optional[str] = None,
        scenario_id: Optional[str] = None,
        is_simulated: Optional[bool] = None,
        transport_mode: Optional[str] = None,
        q: Optional[str] = None,
    ) -> int:
        where_sql, params = self._build_incident_filter_clause(
            status=status,
            scenario_id=scenario_id,
            is_simulated=is_simulated,
            transport_mode=transport_mode,
            q=q,
        )
        conn = self._connect()
        try:
            row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM incidents {where_sql};",
                tuple(params),
            ).fetchone()
            return int(row["cnt"] or 0) if row else 0
        finally:
            conn.close()

    def list_incidents(
        self,
        limit: int = 50,
        *,
        status: Optional[str] = None,
        scenario_id: Optional[str] = None,
        is_simulated: Optional[bool] = None,
        q: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        where_sql, params = self._build_incident_filter_clause(
            status=status,
            scenario_id=scenario_id,
            is_simulated=is_simulated,
            q=q,
        )
        safe_limit = max(1, min(int(limit), 200))
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM incidents {where_sql} ORDER BY created_at DESC, rowid DESC LIMIT ?;",
                (*params, safe_limit),
            ).fetchall()
            return [self._row_to_incident(r) for r in rows]
        finally:
            conn.close()

    def get_incidents_ledger_summary(self) -> Dict[str, Any]:
        """Compute real-time aggregate disposition KPIs across persisted production (non-simulated) incidents."""
        conn = self._connect()
        try:
            conn.execute("BEGIN;")
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_incidents,
                    SUM(CASE WHEN hitl_status = 'approved' THEN 1 ELSE 0 END) AS approved_count,
                    SUM(CASE WHEN hitl_status = 'rejected' THEN 1 ELSE 0 END) AS rejected_count,
                    SUM(CASE WHEN status IN ('awaiting_hitl', 'resolved') AND hitl_status NOT IN ('approved', 'rejected') THEN 1 ELSE 0 END) AS awaiting_hitl_count,
                    SUM(CASE WHEN status = 'fast_pass_normal' THEN 1 ELSE 0 END) AS fast_pass_count,
                    SUM(CASE WHEN status = 'escalated_human_council' THEN 1 ELSE 0 END) AS escalated_count,
                    SUM(CASE WHEN hitl_status = 'approved' THEN blast_affected_lots ELSE 0 END) AS approved_hold_lots,
                    SUM(CASE WHEN hitl_status = 'approved' THEN blast_affected_wafers ELSE 0 END) AS approved_hold_wafers,
                    SUM(CASE WHEN hitl_status = 'approved' THEN schedule_rescued_wafers ELSE 0 END) AS approved_rescued_wafers,
                    SUM(CASE WHEN hitl_status = 'approved' THEN schedule_rescued_lots ELSE 0 END) AS approved_rescued_lots
                FROM incidents
                WHERE is_simulated = 0
                  AND UPPER(COALESCE(scenario_id, '')) NOT LIKE 'SIM-%';
                """
            ).fetchone()
            sim_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM incidents
                WHERE is_simulated = 1
                   OR UPPER(COALESCE(scenario_id, '')) LIKE 'SIM-%';
                """
            ).fetchone()
            v_row = conn.execute("SELECT COUNT(*) AS cnt FROM verified_arbitration_cases;").fetchone()
            p_row = conn.execute("SELECT COUNT(*) AS cnt FROM pitfall_cases;").fetchone()
            return {
                "total_incidents": int((row["total_incidents"] if row else 0) or 0),
                "simulated_incidents_count": int((sim_row["cnt"] if sim_row else 0) or 0),
                "approved_count": int((row["approved_count"] if row else 0) or 0),
                "rejected_count": int((row["rejected_count"] if row else 0) or 0),
                "awaiting_hitl_count": int((row["awaiting_hitl_count"] if row else 0) or 0),
                "fast_pass_count": int((row["fast_pass_count"] if row else 0) or 0),
                "escalated_count": int((row["escalated_count"] if row else 0) or 0),
                "approved_hold_lots": int((row["approved_hold_lots"] if row else 0) or 0),
                "approved_hold_wafers": int((row["approved_hold_wafers"] if row else 0) or 0),
                "approved_rescued_wafers": int((row["approved_rescued_wafers"] if row else 0) or 0),
                "approved_rescued_lots": int((row["approved_rescued_lots"] if row else 0) or 0),
                "verified_cases_count": int((v_row["cnt"] if v_row else 0) or 0),
                "pitfall_cases_count": int((p_row["cnt"] if p_row else 0) or 0),
            }
        finally:
            _safe_rollback(conn)
            conn.close()

    def list_incidents_summary(
        self,
        limit: int = 50,
        *,
        status: Optional[str] = None,
        scenario_id: Optional[str] = None,
        is_simulated: Optional[bool] = None,
        q: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Lightweight sidebar & ledger listing avoiding heavy JSON blob deserialization."""
        where_sql, params = self._build_incident_filter_clause(
            status=status,
            scenario_id=scenario_id,
            is_simulated=is_simulated,
            q=q,
        )
        safe_limit = max(1, min(int(limit), 200))
        conn = self._connect()
        try:
            rows = conn.execute(
                f"""
                SELECT incident_id, scenario_id, lot_id, wafer_id, defect_pattern,
                       transport_mode, version, status, hitl_status, conflict_type,
                       reverify_rounds, joint_confidence, quarantined_chamber,
                       wip_scenario_id, detection_source, is_simulated,
                       constraint_edit_count, latency_ms, trace_id, created_at, updated_at,
                       blast_affected_lots AS affected_lot_count,
                       blast_affected_wafers AS affected_wafer_count,
                       schedule_rescued_wafers AS rescued_wafers,
                       CASE WHEN json_valid(committed_order_json) THEN json_extract(committed_order_json, '$.order_id') ELSE NULL END AS committed_order_id,
                       CASE WHEN json_valid(arbitration_json) THEN json_extract(arbitration_json, '$.primary_root.tool_id') ELSE NULL END AS primary_tool_id,
                       CASE WHEN json_valid(arbitration_json) THEN json_extract(arbitration_json, '$.primary_root.chamber_id') ELSE NULL END AS primary_chamber_id
                FROM incidents
                {where_sql}
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?;
                """,
                (*params, safe_limit),
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                p_tool = str(r["primary_tool_id"] or "").strip()
                p_ch = str(r["primary_chamber_id"] or "").strip()
                if p_tool and p_ch:
                    root_label = f"{p_tool}:{p_ch}"
                elif p_tool:
                    root_label = p_tool
                else:
                    root_label = str(r["quarantined_chamber"] or "")
                out.append(
                    {
                        "incident_id": r["incident_id"],
                        "scenario_id": r["scenario_id"],
                        "lot_id": r["lot_id"],
                        "wafer_id": r["wafer_id"],
                        "defect_pattern": r["defect_pattern"],
                        "transport_mode": r["transport_mode"],
                        "version": int(r["version"]),
                        "status": r["status"],
                        "hitl_status": r["hitl_status"],
                        "conflict_type": r["conflict_type"],
                        "reverify_rounds": int(r["reverify_rounds"]),
                        "joint_confidence": float(r["joint_confidence"]),
                        "quarantined_chamber": r["quarantined_chamber"],
                        "primary_root_label": root_label,
                        "affected_lot_count": int(r["affected_lot_count"] or 0),
                        "affected_wafer_count": int(r["affected_wafer_count"] or 0),
                        "rescued_wafers": int(r["rescued_wafers"] or 0),
                        "committed_order_id": str(r["committed_order_id"] or "") or None,
                        "wip_scenario_id": str(r["wip_scenario_id"] or "default"),
                        "detection_source": str(r["detection_source"] or "auto"),
                        "is_simulated": (
                            bool(int(r["is_simulated"]))
                            if r["is_simulated"] is not None
                            else str(r["scenario_id"] or "").upper().startswith("SIM-")
                        ),
                        "constraint_edit_count": int(r["constraint_edit_count"]),
                        "latency_ms": float(r["latency_ms"]),
                        "trace_id": r["trace_id"],
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                    }
                )
            return out
        finally:
            conn.close()

    def delete_incident(self, incident_id: str, actor_role: str = "admin", trace_id: str = "") -> bool:
        now = _utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute("DELETE FROM incident_events WHERE incident_id = ?;", (incident_id,))
                deleted_tokens = int(
                    conn.execute("DELETE FROM approval_tokens WHERE incident_id = ?;", (incident_id,)).rowcount or 0
                )
                cur = conn.execute("DELETE FROM incidents WHERE incident_id = ?;", (incident_id,))
                deleted = cur.rowcount > 0
                conn.execute(
                    """
                    INSERT INTO audit_events (incident_id, actor_role, action, expected_version, new_version, detail_json, trace_id, created_at)
                    VALUES (?, ?, 'delete_incident', NULL, NULL, ?, ?, ?);
                    """,
                    (
                        incident_id,
                        actor_role,
                        json.dumps({"deleted": deleted, "deleted_approval_tokens": deleted_tokens}, ensure_ascii=False),
                        trace_id,
                        now,
                    ),
                )
                conn.execute("COMMIT;")
                return deleted
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()

    # ---------------- Optimistic Locking Updates ----------------

    def update_incident_constraints_atomic(
        self,
        incident_id: str,
        expected_version: int,
        new_constraints: Dict[str, Any],
        new_schedule: Dict[str, Any],
        parsed_summary: str,
        actor_role: str,
        trace_id: str = "",
        new_wip_scenario_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = _utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                row = conn.execute(
                    "SELECT version, status, hitl_status, constraint_edit_count, wip_scenario_id, quarantined_chamber FROM incidents WHERE incident_id = ?;",
                    (incident_id,),
                ).fetchone()
                if row is None:
                    _safe_rollback(conn)
                    raise KeyError(incident_id)
                cur_ver = int(row["version"])
                if cur_ver != int(expected_version):
                    _safe_rollback(conn)
                    raise OptimisticLockError(incident_id, int(expected_version), cur_ver)
                cur_hitl = str(row["hitl_status"] or "").strip().lower()
                if cur_hitl in FINALIZED_HITL_STATUSES:
                    _safe_rollback(conn)
                    raise IncidentAlreadyFinalizedError(incident_id, cur_hitl)
                cur_status = str(row["status"] or "").strip().lower()
                if cur_status in {"escalated_human_council", "fast_pass_normal", "running", "cancelled"}:
                    _safe_rollback(conn)
                    raise IncidentStateNotAllowedError(incident_id, cur_status, "update_constraints")
                if not str(row["quarantined_chamber"] or "").strip():
                    _safe_rollback(conn)
                    raise IncidentStateNotAllowedError(incident_id, cur_status, "update_constraints")

                new_ver = cur_ver + 1
                new_edit_count = int(row["constraint_edit_count"]) + 1
                eff_wip = str(new_wip_scenario_id or row["wip_scenario_id"] or "default")
                new_rescued_wafers, new_rescued_lots = self._extract_schedule_metrics(new_schedule)
                cur = conn.execute(
                    """
                    UPDATE incidents
                    SET version = ?,
                        wip_scenario_id = ?,
                        active_constraints_json = ?,
                        schedule_json = ?,
                        schedule_rescued_wafers = ?,
                        schedule_rescued_lots = ?,
                        constraint_edit_count = ?,
                        updated_at = ?
                    WHERE incident_id = ? AND version = ? AND hitl_status NOT IN ('approved', 'rejected');
                    """,
                    (
                        new_ver,
                        eff_wip,
                        json.dumps(new_constraints, ensure_ascii=False),
                        json.dumps(new_schedule, ensure_ascii=False),
                        new_rescued_wafers,
                        new_rescued_lots,
                        new_edit_count,
                        now,
                        incident_id,
                        cur_ver,
                    ),
                )
                if cur.rowcount != 1:
                    _safe_rollback(conn)
                    raise OptimisticLockError(incident_id, int(expected_version), cur_ver)

                conn.execute(
                    """
                    INSERT INTO audit_events (incident_id, actor_role, action, expected_version, new_version, detail_json, trace_id, created_at)
                    VALUES (?, ?, 'update_nl_constraints', ?, ?, ?, ?, ?);
                    """,
                    (
                        incident_id,
                        actor_role,
                        cur_ver,
                        new_ver,
                        json.dumps(
                            {
                                "parsed_summary": parsed_summary,
                                "constraints": new_constraints,
                                "wip_scenario_id": eff_wip,
                            },
                            ensure_ascii=False,
                        ),
                        trace_id,
                        now,
                    ),
                )
                conn.execute("COMMIT;")
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()
        updated = self.get_incident(incident_id)
        if updated is None:
            raise KeyError(incident_id)
        return updated

    # ---------------- Single-Use HITL Approval Tokens ----------------

    def issue_approval_token(
        self,
        incident_id: str,
        expected_version: int,
        issued_by_role: str,
        ttl_seconds: float = 120.0,
    ) -> str:
        """Issue a cryptographic one-time HITL approval token bound to (incident_id, expected_version)."""
        raw_token = f"APPR-{secrets.token_urlsafe(24)}"
        token_hash = _hash_token(raw_token)
        now_iso = _utc_now_iso()
        expires_at = time.time() + float(ttl_seconds)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                # Prune stale expired/consumed approval tokens (> 1h old) to keep SQLite compact
                conn.execute(
                    "DELETE FROM approval_tokens WHERE expires_at < ?;",
                    (time.time() - 3600.0,),
                )
                conn.execute(
                    """
                    INSERT INTO approval_tokens (
                        token_hash, incident_id, expected_version, issued_by_role,
                        issued_at, expires_at, consumed, consumed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, NULL);
                    """,
                    (token_hash, incident_id, int(expected_version), issued_by_role, now_iso, expires_at),
                )
                conn.execute("COMMIT;")
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()
        return raw_token

    def verify_and_consume_approval_token(
        self,
        incident_id: str,
        approval_token: str,
        expected_version: int,
    ) -> bool:
        """Atomically verify and consume a single-use approval_token. Returns False on forgery, mismatch, expiry, or replay."""
        if not approval_token or not isinstance(approval_token, str) or not incident_id:
            return False
        token_hash = _hash_token(approval_token.strip())
        now_ts = time.time()
        now_iso = _utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                cur = conn.execute(
                    """
                    UPDATE approval_tokens
                    SET consumed = 1,
                        consumed_at = ?
                    WHERE token_hash = ?
                      AND incident_id = ?
                      AND expected_version = ?
                      AND consumed = 0
                      AND expires_at >= ?;
                    """,
                    (now_iso, token_hash, incident_id, int(expected_version), now_ts),
                )
                ok = cur.rowcount == 1
                conn.execute("COMMIT;")
                return ok
            except Exception:
                _safe_rollback(conn)
                return False
            finally:
                conn.close()

    # ---------------- HITL Approval / Rejection & Memory Flywheel ----------------

    def hitl_write_guard(self) -> threading.RLock:
        """Return the store re-entrant lock to serialize HITL token issuance, disposition commit, and finalization."""
        return self._lock

    def finalize_approval_atomic(
        self,
        incident_id: str,
        expected_version: int,
        committed_order: Dict[str, Any],
        reviewer_note: str,
        actor_role: str,
        trace_id: str = "",
    ) -> Dict[str, Any]:
        """Atomically commit HITL approval, increment version, store verified long-term case memory, and write audit log."""
        now = _utc_now_iso()
        case_memory_id = f"CASE-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                row = conn.execute("SELECT * FROM incidents WHERE incident_id = ?;", (incident_id,)).fetchone()
                if row is None:
                    _safe_rollback(conn)
                    raise KeyError(incident_id)
                cur_ver = int(row["version"])
                if cur_ver != int(expected_version):
                    _safe_rollback(conn)
                    raise OptimisticLockError(incident_id, int(expected_version), cur_ver)
                cur_hitl = str(row["hitl_status"] or "").strip().lower()
                if cur_hitl in FINALIZED_HITL_STATUSES:
                    _safe_rollback(conn)
                    raise IncidentAlreadyFinalizedError(incident_id, cur_hitl)
                cur_status = str(row["status"] or "").strip().lower()
                if cur_status in {"escalated_human_council", "fast_pass_normal", "running", "cancelled"}:
                    _safe_rollback(conn)
                    raise IncidentStateNotAllowedError(incident_id, cur_status, "approve")
                sched = json.loads(row["schedule_json"] or "{}")
                if is_schedule_infeasible(sched):
                    _safe_rollback(conn)
                    raise IncidentStateNotAllowedError(incident_id, "infeasible_schedule", "approve")

                arb = json.loads(row["arbitration_json"] or "{}")
                new_ver = cur_ver + 1
                cur = conn.execute(
                    """
                    UPDATE incidents
                    SET version = ?,
                        status = 'approved',
                        hitl_status = 'approved',
                        committed_order_json = ?,
                        updated_at = ?
                    WHERE incident_id = ? AND version = ? AND hitl_status NOT IN ('approved', 'rejected');
                    """,
                    (new_ver, json.dumps(committed_order, ensure_ascii=False), now, incident_id, cur_ver),
                )
                if cur.rowcount != 1:
                    _safe_rollback(conn)
                    raise OptimisticLockError(incident_id, int(expected_version), cur_ver)

                is_sim_inc = bool(
                    int(row["is_simulated"]) if "is_simulated" in row.keys() and row["is_simulated"] is not None else 0
                ) or str(row["scenario_id"] or "").upper().startswith("SIM-")
                effective_case_id: Optional[str] = None if is_sim_inc else case_memory_id
                if not is_sim_inc:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO verified_arbitration_cases (
                            case_memory_id, incident_id, scenario_id, lot_id, defect_pattern,
                            conflict_type, primary_root_json, secondary_roots_json,
                            falsified_suspects_json, joint_confidence, executive_summary,
                            reviewer_note, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            case_memory_id,
                            incident_id,
                            row["scenario_id"],
                            row["lot_id"],
                            row["defect_pattern"],
                            row["conflict_type"],
                            json.dumps(arb.get("primary_root") or {}, ensure_ascii=False),
                            json.dumps(arb.get("secondary_roots") or [], ensure_ascii=False),
                            json.dumps(arb.get("falsified_suspects") or [], ensure_ascii=False),
                            float(arb.get("joint_confidence") or row["joint_confidence"] or 0.0),
                            str(arb.get("executive_summary") or ""),
                            reviewer_note,
                            now,
                        ),
                    )

                conn.execute(
                    """
                    INSERT INTO audit_events (incident_id, actor_role, action, expected_version, new_version, detail_json, trace_id, created_at)
                    VALUES (?, ?, 'hitl_approved', ?, ?, ?, ?, ?);
                    """,
                    (
                        incident_id,
                        actor_role,
                        cur_ver,
                        new_ver,
                        json.dumps(
                            {
                                "case_memory_id": effective_case_id,
                                "sandbox_isolated": is_sim_inc,
                                "reviewer_note": reviewer_note,
                                "committed_order": committed_order,
                            },
                            ensure_ascii=False,
                        ),
                        trace_id,
                        now,
                    ),
                )
                conn.execute("COMMIT;")
                return {
                    "ok": True,
                    "incident_id": incident_id,
                    "version": new_ver,
                    "hitl_status": "approved",
                    "committed_order": committed_order,
                    "case_memory_id": effective_case_id,
                    "sandbox_isolated": is_sim_inc,
                    "pitfall_id": None,
                }
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()

    def finalize_rejection_atomic(
        self,
        incident_id: str,
        expected_version: int,
        reject_category: str,
        reviewer_note: str,
        actor_role: str,
        trace_id: str = "",
    ) -> Dict[str, Any]:
        """Atomically reject HITL proposal, NEVER pollute verified_arbitration_cases, and record PITFALL-* bad case."""
        now = _utc_now_iso()
        pitfall_id = f"PITFALL-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                row = conn.execute("SELECT * FROM incidents WHERE incident_id = ?;", (incident_id,)).fetchone()
                if row is None:
                    _safe_rollback(conn)
                    raise KeyError(incident_id)
                cur_ver = int(row["version"])
                if cur_ver != int(expected_version):
                    _safe_rollback(conn)
                    raise OptimisticLockError(incident_id, int(expected_version), cur_ver)
                cur_hitl = str(row["hitl_status"] or "").strip().lower()
                if cur_hitl in FINALIZED_HITL_STATUSES:
                    _safe_rollback(conn)
                    raise IncidentAlreadyFinalizedError(incident_id, cur_hitl)
                cur_status = str(row["status"] or "").strip().lower()
                if cur_status in {"fast_pass_normal", "running", "cancelled"}:
                    _safe_rollback(conn)
                    raise IncidentStateNotAllowedError(incident_id, cur_status, "reject")

                new_ver = cur_ver + 1
                cur = conn.execute(
                    """
                    UPDATE incidents
                    SET version = ?,
                        status = 'rejected',
                        hitl_status = 'rejected',
                        updated_at = ?
                    WHERE incident_id = ? AND version = ? AND hitl_status NOT IN ('approved', 'rejected');
                    """,
                    (new_ver, now, incident_id, cur_ver),
                )
                if cur.rowcount != 1:
                    _safe_rollback(conn)
                    raise OptimisticLockError(incident_id, int(expected_version), cur_ver)

                is_sim_inc = bool(
                    int(row["is_simulated"]) if "is_simulated" in row.keys() and row["is_simulated"] is not None else 0
                ) or str(row["scenario_id"] or "").upper().startswith("SIM-")
                effective_pitfall_id: Optional[str] = None if is_sim_inc else pitfall_id
                if not is_sim_inc:
                    conn.execute(
                        """
                        INSERT INTO pitfall_cases (
                            pitfall_id, incident_id, scenario_id, lot_id, defect_pattern,
                            conflict_type, reject_category, reviewer_note,
                            rejected_arbitration_json, rejected_schedule_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            pitfall_id,
                            incident_id,
                            row["scenario_id"],
                            row["lot_id"],
                            row["defect_pattern"],
                            row["conflict_type"],
                            reject_category,
                            reviewer_note,
                            row["arbitration_json"] or "{}",
                            row["schedule_json"] or "{}",
                            now,
                        ),
                    )

                conn.execute(
                    """
                    INSERT INTO audit_events (incident_id, actor_role, action, expected_version, new_version, detail_json, trace_id, created_at)
                    VALUES (?, ?, 'hitl_rejected', ?, ?, ?, ?, ?);
                    """,
                    (
                        incident_id,
                        actor_role,
                        cur_ver,
                        new_ver,
                        json.dumps(
                            {
                                "pitfall_id": effective_pitfall_id,
                                "sandbox_isolated": is_sim_inc,
                                "reject_category": reject_category,
                                "reviewer_note": reviewer_note,
                            },
                            ensure_ascii=False,
                        ),
                        trace_id,
                        now,
                    ),
                )
                conn.execute("COMMIT;")
                return {
                    "ok": True,
                    "incident_id": incident_id,
                    "version": new_ver,
                    "hitl_status": "rejected",
                    "committed_order": None,
                    "case_memory_id": None,
                    "sandbox_isolated": is_sim_inc,
                    "pitfall_id": effective_pitfall_id,
                }
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()

    def get_matching_pitfalls(
        self,
        scenario_id: Optional[str] = None,
        defect_pattern: Optional[str] = None,
        conflict_type: Optional[str] = None,
        limit: int = 3,
    ) -> List[Dict[str, Any]]:
        """Retrieve relevant PITFALL-* warnings ranked by exact match relevance (scenario > conflict > pattern) then recency."""
        clauses: List[str] = []
        where_params: List[Any] = []
        score_terms: List[str] = []
        score_params: List[Any] = []

        if scenario_id:
            clauses.append("scenario_id = ?")
            where_params.append(scenario_id)
            score_terms.append("CASE WHEN scenario_id = ? THEN 4 ELSE 0 END")
            score_params.append(scenario_id)
        if conflict_type:
            clauses.append("conflict_type = ?")
            where_params.append(conflict_type)
            score_terms.append("CASE WHEN conflict_type = ? THEN 2 ELSE 0 END")
            score_params.append(conflict_type)
        if defect_pattern and defect_pattern.lower() not in {"none", "normal", ""}:
            clauses.append("defect_pattern = ?")
            where_params.append(defect_pattern)
            score_terms.append("CASE WHEN defect_pattern = ? THEN 1 ELSE 0 END")
            score_params.append(defect_pattern)
        if not clauses:
            return []

        where_sql = " OR ".join(clauses)
        score_sql = " + ".join(score_terms) if score_terms else "0"
        query_params = [*score_params, *where_params, max(1, int(limit))]
        conn = self._connect()
        try:
            rows = conn.execute(
                f"""
                SELECT pitfall_id, incident_id, scenario_id, lot_id, defect_pattern,
                       conflict_type, reject_category, reviewer_note, created_at,
                       ({score_sql}) AS match_score
                FROM pitfall_cases
                WHERE {where_sql}
                ORDER BY match_score DESC, created_at DESC, rowid DESC
                LIMIT ?;
                """,
                tuple(query_params),
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                item = dict(r)
                item.pop("match_score", None)
                out.append(item)
            return out
        finally:
            conn.close()

    def get_matching_verified_cases(
        self,
        defect_pattern: Optional[str] = None,
        conflict_type: Optional[str] = None,
        limit: int = 2,
    ) -> List[Dict[str, Any]]:
        """Retrieve human-approved historical arbitration cases (strictly excluding rejected/unapproved drafts)."""
        clauses: List[str] = []
        params: List[Any] = []
        if defect_pattern and defect_pattern.lower() not in {"none", "normal", ""}:
            clauses.append("defect_pattern = ?")
            params.append(defect_pattern)
        if conflict_type:
            clauses.append("conflict_type = ?")
            params.append(conflict_type)
        if not clauses:
            return []

        where_sql = " OR ".join(clauses)
        params.append(max(1, int(limit)))
        conn = self._connect()
        try:
            rows = conn.execute(
                f"""
                SELECT case_memory_id, incident_id, scenario_id, defect_pattern, conflict_type,
                       primary_root_json, joint_confidence, executive_summary, reviewer_note, created_at
                FROM verified_arbitration_cases
                WHERE {where_sql}
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?;
                """,
                tuple(params),
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["primary_root"] = json.loads(d.pop("primary_root_json") or "{}")
                out.append(d)
            return out
        finally:
            conn.close()

    def list_verified_cases(self) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM verified_arbitration_cases ORDER BY created_at DESC, rowid DESC;"
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["primary_root"] = json.loads(d.pop("primary_root_json") or "{}")
                d["secondary_roots"] = json.loads(d.pop("secondary_roots_json") or "[]")
                d["falsified_suspects"] = json.loads(d.pop("falsified_suspects_json") or "[]")
                out.append(d)
            return out
        finally:
            conn.close()

    def export_bad_cases(self) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM pitfall_cases ORDER BY created_at ASC, rowid ASC;"
            ).fetchall()
            items: List[Dict[str, Any]] = []
            for r in rows:
                items.append(
                    {
                        "pitfall_id": r["pitfall_id"],
                        "incident_id": r["incident_id"],
                        "scenario_id": r["scenario_id"],
                        "lot_id": r["lot_id"],
                        "defect_pattern": r["defect_pattern"],
                        "conflict_type": r["conflict_type"],
                        "reject_category": r["reject_category"],
                        "reviewer_note": r["reviewer_note"],
                        "rejected_arbitration": json.loads(r["rejected_arbitration_json"] or "{}"),
                        "rejected_schedule": json.loads(r["rejected_schedule_json"] or "{}"),
                        "created_at": r["created_at"],
                    }
                )
            return items
        finally:
            conn.close()

    def record_audit_event(
        self,
        actor_role: str,
        action: str,
        detail: Dict[str, Any],
        incident_id: Optional[str] = None,
        expected_version: Optional[int] = None,
        new_version: Optional[int] = None,
        trace_id: str = "",
    ) -> None:
        now = _utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT INTO audit_events (incident_id, actor_role, action, expected_version, new_version, detail_json, trace_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        incident_id,
                        actor_role,
                        action,
                        expected_version,
                        new_version,
                        json.dumps(detail, ensure_ascii=False),
                        trace_id,
                        now,
                    ),
                )
                conn.execute("COMMIT;")
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()

    def list_audit_events(self, incident_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            if incident_id:
                rows = conn.execute(
                    "SELECT * FROM audit_events WHERE incident_id = ? ORDER BY audit_id ASC LIMIT ?;",
                    (incident_id, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM audit_events ORDER BY audit_id DESC LIMIT ?;",
                    (int(limit),),
                ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["detail"] = json.loads(d.pop("detail_json") or "{}")
                out.append(d)
            return out
        finally:
            conn.close()

    # ---------------- Atomic Daily LLM Quota ----------------

    def try_consume_llm_quota(self, daily_limit: int, quota_date: Optional[str] = None) -> bool:
        """Atomically increment today's LLM call counter if below daily_limit; otherwise increment blocked_calls."""
        q_date = quota_date or _today_utc()
        now = _utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT INTO daily_llm_quota (quota_date, used_calls, prompt_tokens, completion_tokens, blocked_calls, updated_at)
                    VALUES (?, 0, 0, 0, 0, ?)
                    ON CONFLICT(quota_date) DO NOTHING;
                    """,
                    (q_date, now),
                )
                if int(daily_limit) <= 0:
                    conn.execute(
                        "UPDATE daily_llm_quota SET blocked_calls = blocked_calls + 1, updated_at = ? WHERE quota_date = ?;",
                        (now, q_date),
                    )
                    conn.execute("COMMIT;")
                    return False

                cur = conn.execute(
                    """
                    UPDATE daily_llm_quota
                    SET used_calls = used_calls + 1,
                        updated_at = ?
                    WHERE quota_date = ? AND used_calls < ?;
                    """,
                    (now, q_date, int(daily_limit)),
                )
                if cur.rowcount == 1:
                    conn.execute("COMMIT;")
                    return True

                conn.execute(
                    "UPDATE daily_llm_quota SET blocked_calls = blocked_calls + 1, updated_at = ? WHERE quota_date = ?;",
                    (now, q_date),
                )
                conn.execute("COMMIT;")
                return False
            except Exception:
                _safe_rollback(conn)
                return False
            finally:
                conn.close()

    def record_llm_tokens(self, prompt_tokens: int, completion_tokens: int, quota_date: Optional[str] = None) -> None:
        q_date = quota_date or _today_utc()
        now = _utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT INTO daily_llm_quota (quota_date, used_calls, prompt_tokens, completion_tokens, blocked_calls, updated_at)
                    VALUES (?, 0, ?, ?, 0, ?)
                    ON CONFLICT(quota_date) DO UPDATE SET
                        prompt_tokens = prompt_tokens + excluded.prompt_tokens,
                        completion_tokens = completion_tokens + excluded.completion_tokens,
                        updated_at = excluded.updated_at;
                    """,
                    (q_date, max(0, int(prompt_tokens)), max(0, int(completion_tokens)), now),
                )
                conn.execute("COMMIT;")
            except Exception:
                _safe_rollback(conn)
            finally:
                conn.close()

    def reset_daily_quota(self, actor_role: str = "admin", quota_date: Optional[str] = None) -> Dict[str, Any]:
        q_date = quota_date or _today_utc()
        now = _utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT INTO daily_llm_quota (quota_date, used_calls, prompt_tokens, completion_tokens, blocked_calls, updated_at)
                    VALUES (?, 0, 0, 0, 0, ?)
                    ON CONFLICT(quota_date) DO UPDATE SET
                        used_calls = 0,
                        blocked_calls = 0,
                        updated_at = excluded.updated_at;
                    """,
                    (q_date, now),
                )
                conn.execute(
                    """
                    INSERT INTO audit_events (incident_id, actor_role, action, expected_version, new_version, detail_json, trace_id, created_at)
                    VALUES (NULL, ?, 'reset_daily_quota', NULL, NULL, ?, '', ?);
                    """,
                    (actor_role, json.dumps({"quota_date": q_date}, ensure_ascii=False), now),
                )
                conn.execute("COMMIT;")
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()
        return self.get_quota_status(daily_limit=get_settings().daily_llm_quota, quota_date=q_date)

    def _get_quota_status_on_conn(
        self,
        conn: sqlite3.Connection,
        daily_limit: int,
        quota_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        q_date = quota_date or _today_utc()
        row = conn.execute("SELECT * FROM daily_llm_quota WHERE quota_date = ?;", (q_date,)).fetchone()
        used = int(row["used_calls"]) if row else 0
        p_tok = int(row["prompt_tokens"]) if row else 0
        c_tok = int(row["completion_tokens"]) if row else 0
        blocked = int(row["blocked_calls"]) if row else 0
        limit = max(0, int(daily_limit))
        return {
            "quota_date": q_date,
            "daily_limit": limit,
            "used_calls": used,
            "remaining_calls": max(0, limit - used),
            "blocked_calls": blocked,
            "prompt_tokens": p_tok,
            "completion_tokens": c_tok,
            "total_tokens": p_tok + c_tok,
            "circuit_open": used >= limit,
        }

    def get_quota_status(self, daily_limit: int, quota_date: Optional[str] = None) -> Dict[str, Any]:
        conn = self._connect()
        try:
            return self._get_quota_status_on_conn(conn, daily_limit=daily_limit, quota_date=quota_date)
        finally:
            conn.close()

    def _get_flywheel_observability_summary_on_conn(self, conn: sqlite3.Connection) -> Dict[str, Any]:
        v_row = conn.execute(
            "SELECT COUNT(*) AS c, MAX(created_at) AS latest_at FROM verified_arbitration_cases;"
        ).fetchone()
        p_row = conn.execute(
            "SELECT COUNT(*) AS c, MAX(created_at) AS latest_at FROM pitfall_cases;"
        ).fetchone()
        a_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM audit_events;").fetchone()["c"])

        cat_rows = conn.execute(
            "SELECT reject_category, COUNT(*) AS cnt FROM pitfall_cases GROUP BY reject_category;"
        ).fetchall()
        reject_category_breakdown = {
            str(r["reject_category"]): int(r["cnt"])
            for r in cat_rows
            if r["reject_category"]
        }

        pollution_cnt = int(
            conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM pitfall_cases p
                INNER JOIN verified_arbitration_cases v
                  ON p.incident_id = v.incident_id;
                """
            ).fetchone()["c"]
        )

        hit_rows = conn.execute(
            """
            SELECT incident_id, pitfall_warning_ids_json, created_at
            FROM incidents
            WHERE has_pitfall_warnings = 1
              AND is_simulated = 0
              AND UPPER(COALESCE(scenario_id, '')) NOT LIKE 'SIM-%';
            """
        ).fetchall()
        pitfall_injected_incidents_count = 0
        total_pitfall_hits = 0
        per_pitfall_hits: Dict[str, Dict[str, Any]] = {}
        for r in hit_rows:
            try:
                raw_pids = json.loads(r["pitfall_warning_ids_json"] or "[]")
            except Exception:
                continue
            if not isinstance(raw_pids, list) or not raw_pids:
                continue
            valid_pids = [str(p or "").strip() for p in raw_pids if str(p or "").strip()]
            if not valid_pids:
                continue
            pitfall_injected_incidents_count += 1
            ts = str(r["created_at"] or "")
            for pid in valid_pids:
                total_pitfall_hits += 1
                entry = per_pitfall_hits.get(pid)
                if entry is None:
                    per_pitfall_hits[pid] = {"hit_count": 1, "last_hit_at": ts}
                else:
                    entry["hit_count"] += 1
                    if ts and (not entry["last_hit_at"] or ts > entry["last_hit_at"]):
                        entry["last_hit_at"] = ts

        return {
            "verified_cases_count": int(v_row["c"]) if v_row else 0,
            "pitfall_cases_count": int(p_row["c"]) if p_row else 0,
            "audit_events_count": a_cnt,
            "pitfall_injected_incidents_count": pitfall_injected_incidents_count,
            "total_pitfall_hits": total_pitfall_hits,
            "per_pitfall_hits": per_pitfall_hits,
            "reject_category_breakdown": reject_category_breakdown,
            "zero_verified_pollution": pollution_cnt == 0,
            "latest_verified_at": v_row["latest_at"] if v_row else None,
            "latest_pitfall_at": p_row["latest_at"] if p_row else None,
        }

    def get_flywheel_observability_summary(self) -> Dict[str, Any]:
        """Compute M2 bad-case flywheel metrics: verified/pitfall counts, pitfall injection hits, category breakdown, and zero-pollution check."""
        conn = self._connect()
        try:
            conn.execute("BEGIN;")
            return self._get_flywheel_observability_summary_on_conn(conn)
        finally:
            _safe_rollback(conn)
            conn.close()

    @staticmethod
    def _row_to_sim_scenario(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "sim_id": row["sim_id"],
            "scenario_id": row["sim_id"],
            "lot_id": row["lot_id"],
            "wafer_id": row["wafer_id"],
            "template_id": row["template_id"],
            "category": row["category"],
            "title": row["title"],
            "description": row["description"],
            "fdc_wafer_map": json.loads(row["fdc_wafer_map_json"] or "{}"),
            "mes_trackout_rows": json.loads(row["mes_trackout_json"] or "[]"),
            "sealed_ground_truth": json.loads(row["sealed_ground_truth_json"] or "{}"),
            "provenance": json.loads(row["provenance_json"] or "{}"),
            "raw_bundle_files": json.loads(row["raw_bundle_json"] or "{}"),
            "created_at": row["created_at"],
            "is_simulated": True,
        }

    def save_sim_scenario(
        self,
        *,
        sim_id: str,
        lot_id: str,
        wafer_id: str,
        template_id: str,
        category: str,
        title: str,
        description: str,
        fdc_wafer_map: Dict[str, str],
        mes_trackout_rows: List[Dict[str, Any]],
        sealed_ground_truth: Dict[str, Any],
        provenance: Dict[str, Any],
        raw_bundle_files: Dict[str, str],
        max_scenarios: int = 5,
    ) -> Dict[str, Any]:
        now = _utc_now_iso()
        evicted: List[str] = []
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute("DELETE FROM sim_scenarios WHERE sim_id = ?;", (sim_id,))
                rows = conn.execute(
                    "SELECT sim_id FROM sim_scenarios ORDER BY created_at ASC, rowid ASC;"
                ).fetchall()
                existing_ids = [str(r["sim_id"]) for r in rows]
                while len(existing_ids) >= max(1, int(max_scenarios)):
                    old_id = existing_ids.pop(0)
                    conn.execute("DELETE FROM sim_scenarios WHERE sim_id = ?;", (old_id,))
                    evicted.append(old_id)
                conn.execute(
                    """
                    INSERT INTO sim_scenarios (
                        sim_id, lot_id, wafer_id, template_id, category, title, description,
                        fdc_wafer_map_json, mes_trackout_json, sealed_ground_truth_json,
                        provenance_json, raw_bundle_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        sim_id,
                        lot_id,
                        wafer_id,
                        template_id,
                        category,
                        title,
                        description,
                        json.dumps(fdc_wafer_map, ensure_ascii=False),
                        json.dumps(mes_trackout_rows, ensure_ascii=False),
                        json.dumps(sealed_ground_truth, ensure_ascii=False),
                        json.dumps(provenance, ensure_ascii=False),
                        json.dumps(raw_bundle_files, ensure_ascii=False),
                        now,
                    ),
                )
                conn.execute("COMMIT;")
                return {"sim_id": sim_id, "evicted_sim_ids": evicted, "created_at": now}
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()

    def list_sim_scenarios(self) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM sim_scenarios ORDER BY created_at DESC, rowid DESC;"
            ).fetchall()
            return [self._row_to_sim_scenario(r) for r in rows]
        finally:
            conn.close()

    def list_sim_scenarios_summary(self) -> List[Dict[str, Any]]:
        """Project lightweight sim metadata only (skips raw_bundle_json, mes_trackout_json, and sealed_ground_truth_json)."""
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT sim_id, lot_id, wafer_id, template_id, category, title, description,
                       fdc_wafer_map_json, provenance_json, created_at
                FROM sim_scenarios
                ORDER BY created_at DESC, rowid DESC;
                """
            ).fetchall()
            return [
                {
                    "sim_id": r["sim_id"],
                    "scenario_id": r["sim_id"],
                    "lot_id": r["lot_id"],
                    "wafer_id": r["wafer_id"],
                    "template_id": r["template_id"],
                    "category": r["category"],
                    "title": r["title"],
                    "description": r["description"],
                    "fdc_wafer_map": json.loads(r["fdc_wafer_map_json"] or "{}"),
                    "provenance": json.loads(r["provenance_json"] or "{}"),
                    "created_at": r["created_at"],
                    "is_simulated": True,
                }
                for r in rows
            ]
        finally:
            conn.close()

    def count_sim_scenarios(self) -> int:
        """O(1) count of active simulation scenarios without reading or parsing multi-MB CSV bundle blobs."""
        conn = self._connect()
        try:
            return int(conn.execute("SELECT COUNT(*) AS c FROM sim_scenarios;").fetchone()["c"])
        finally:
            conn.close()

    def get_sim_scenario(self, sim_id: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM sim_scenarios WHERE UPPER(sim_id) = UPPER(?);",
                (sim_id,),
            ).fetchone()
            return self._row_to_sim_scenario(row) if row else None
        finally:
            conn.close()

    def get_sim_scenario_by_lot(self, lot_id: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM sim_scenarios WHERE UPPER(lot_id) = UPPER(?);",
                (lot_id,),
            ).fetchone()
            return self._row_to_sim_scenario(row) if row else None
        finally:
            conn.close()

    def clear_sim_scenarios(self) -> Dict[str, int]:
        """Clear ONLY isolated simulation sandbox scenarios/incidents; never touch production or case-memory rows."""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                c1 = conn.execute("DELETE FROM sim_scenarios;").rowcount
                sim_inc_rows = conn.execute(
                    """
                    SELECT incident_id FROM incidents
                    WHERE (is_simulated = 1 OR UPPER(COALESCE(scenario_id, '')) LIKE 'SIM-%')
                      AND incident_id NOT IN (SELECT incident_id FROM verified_arbitration_cases)
                      AND incident_id NOT IN (SELECT incident_id FROM pitfall_cases);
                    """
                ).fetchall()
                sim_inc_ids = [str(r["incident_id"]) for r in sim_inc_rows]
                c2 = 0
                for chunk in _iter_chunks(sim_inc_ids, _SQLITE_IN_CHUNK_SIZE):
                    placeholders = ",".join("?" for _ in chunk)
                    chunk_tuple = tuple(chunk)
                    conn.execute(f"DELETE FROM incident_events WHERE incident_id IN ({placeholders});", chunk_tuple)
                    conn.execute(f"DELETE FROM approval_tokens WHERE incident_id IN ({placeholders});", chunk_tuple)
                    c2 += int(
                        conn.execute(f"DELETE FROM incidents WHERE incident_id IN ({placeholders});", chunk_tuple).rowcount
                        or 0
                    )
                conn.execute("COMMIT;")
                return {"removed_scenarios": int(c1 or 0), "removed_incidents": c2}
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()

    def _file_size_bytes(self, path: Path) -> int:
        try:
            return int(path.stat().st_size) if path.is_file() else 0
        except OSError:
            return 0

    def _get_storage_telemetry_on_conn(
        self,
        conn: sqlite3.Connection,
        storage_budget_mb: float = 64.0,
    ) -> Dict[str, Any]:
        mib = 1024.0 * 1024.0
        table_names = (
            "incidents",
            "incident_events",
            "audit_events",
            "approval_tokens",
            "verified_arbitration_cases",
            "pitfall_cases",
            "sim_scenarios",
        )
        tables: Dict[str, int] = {}
        for tbl in table_names:
            tables[tbl] = int(conn.execute(f"SELECT COUNT(*) AS c FROM {tbl};").fetchone()["c"])
        span = conn.execute(
            "SELECT MIN(created_at) AS oldest_at, MAX(created_at) AS newest_at FROM incidents;"
        ).fetchone()
        oldest_at = span["oldest_at"] if span else None
        newest_at = span["newest_at"] if span else None

        db_bytes = self._file_size_bytes(self.db_path)
        wal_bytes = self._file_size_bytes(Path(f"{self.db_path}-wal"))
        shm_bytes = self._file_size_bytes(Path(f"{self.db_path}-shm"))
        total_bytes = db_bytes + wal_bytes + shm_bytes
        total_mb = round(total_bytes / mib, 3)
        budget = max(1.0, float(storage_budget_mb))
        return {
            "db_path": str(self.db_path.name),
            "db_size_bytes": db_bytes,
            "wal_size_bytes": wal_bytes,
            "shm_size_bytes": shm_bytes,
            "total_size_bytes": total_bytes,
            "db_size_mb": round(db_bytes / mib, 3),
            "wal_size_mb": round(wal_bytes / mib, 3),
            "total_size_mb": total_mb,
            "storage_budget_mb": budget,
            "within_budget": total_mb <= budget,
            "tables": tables,
            "oldest_incident_at": oldest_at,
            "newest_incident_at": newest_at,
        }

    def get_storage_telemetry(self, storage_budget_mb: float = 64.0) -> Dict[str, Any]:
        """Return SQLite on-disk size (db + wal + shm) and per-table row counts for 2GB ECS 7x24 governance."""
        conn = self._connect()
        try:
            conn.execute("BEGIN;")
            return self._get_storage_telemetry_on_conn(conn, storage_budget_mb=storage_budget_mb)
        finally:
            _safe_rollback(conn)
            conn.close()

    def prune_old_records(
        self,
        *,
        keep_recent_incidents: int = 100,
        max_audit_events: int = 1000,
        dry_run: bool = False,
        actor_role: str = "admin",
        trace_id: str = "",
        storage_budget_mb: float = 64.0,
        chunk_size: int = _SQLITE_IN_CHUNK_SIZE,
    ) -> Dict[str, Any]:
        """Prune old unprotected incidents, their SSE events, stale tokens, and excess audit events while preserving verified/pitfall case memory.

        Uses bounded IN (...) chunks (<= chunk_size, default 400) to stay safely below SQLITE_MAX_VARIABLE_NUMBER (999)
        and executes post-commit WAL truncation outside self._lock so concurrent readers/writers are not stalled.
        """
        keep_inc = max(1, int(keep_recent_incidents))
        keep_audit = max(10, int(max_audit_events))
        eff_chunk = max(1, min(int(chunk_size), 900))
        now_iso = _utc_now_iso()
        now_ts = time.time()

        with self._lock:
            conn = self._connect()
            try:
                storage_before = self._get_storage_telemetry_on_conn(conn, storage_budget_mb=storage_budget_mb)
                conn.execute("BEGIN IMMEDIATE;")
                protected_rows = conn.execute(
                    """
                    SELECT incident_id FROM verified_arbitration_cases
                    UNION
                    SELECT incident_id FROM pitfall_cases;
                    """
                ).fetchall()
                protected_ids = {str(r["incident_id"]) for r in protected_rows if r["incident_id"]}

                all_inc_rows = conn.execute(
                    "SELECT incident_id FROM incidents ORDER BY created_at DESC, rowid DESC;"
                ).fetchall()
                all_inc_ids = [str(r["incident_id"]) for r in all_inc_rows]
                recent_keep = set(all_inc_ids[:keep_inc])
                prune_inc_ids = [
                    iid for iid in all_inc_ids if iid not in recent_keep and iid not in protected_ids
                ]
                old_protected_ids = [
                    iid for iid in all_inc_ids if iid not in recent_keep and iid in protected_ids
                ]
                prune_chunks = _iter_chunks(prune_inc_ids, eff_chunk)
                old_protected_chunks = _iter_chunks(old_protected_ids, eff_chunk)

                prune_events_cnt = 0
                compacted_protected_events_cnt = 0
                stale_tokens_cnt = int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM approval_tokens WHERE consumed = 1 OR expires_at < ?;",
                        (now_ts,),
                    ).fetchone()["c"]
                )
                active_pruned_tokens_cnt = 0
                for chunk in prune_chunks:
                    ph = ",".join("?" for _ in chunk)
                    chunk_tuple = tuple(chunk)
                    prune_events_cnt += int(
                        conn.execute(
                            f"SELECT COUNT(*) AS c FROM incident_events WHERE incident_id IN ({ph});",
                            chunk_tuple,
                        ).fetchone()["c"]
                    )
                    # Disjoint from stale_tokens_cnt (consumed = 0 AND expires_at >= now_ts) to prevent double-counting
                    active_pruned_tokens_cnt += int(
                        conn.execute(
                            f"SELECT COUNT(*) AS c FROM approval_tokens WHERE consumed = 0 AND expires_at >= ? AND incident_id IN ({ph});",
                            (now_ts, *chunk),
                        ).fetchone()["c"]
                    )
                for chunk in old_protected_chunks:
                    ph = ",".join("?" for _ in chunk)
                    compacted_protected_events_cnt += int(
                        conn.execute(
                            f"SELECT COUNT(*) AS c FROM incident_events WHERE incident_id IN ({ph});",
                            tuple(chunk),
                        ).fetchone()["c"]
                    )
                prune_tokens_cnt = stale_tokens_cnt + active_pruned_tokens_cnt

                audit_total = int(conn.execute("SELECT COUNT(*) AS c FROM audit_events;").fetchone()["c"])
                prune_audit_cnt = max(0, audit_total - keep_audit)

                if dry_run:
                    _safe_rollback(conn)
                    return {
                        "ok": True,
                        "dry_run": True,
                        "keep_recent_incidents": keep_inc,
                        "max_audit_events": keep_audit,
                        "pruned_incidents": len(prune_inc_ids),
                        "pruned_incident_events": prune_events_cnt,
                        "compacted_protected_events": compacted_protected_events_cnt,
                        "pruned_audit_events": prune_audit_cnt,
                        "pruned_approval_tokens": prune_tokens_cnt,
                        "protected_case_incidents": len(protected_ids),
                        "storage_before": storage_before,
                        "storage_after": storage_before,
                    }

                deleted_events = 0
                deleted_protected_events = 0
                deleted_incidents = 0
                deleted_tokens = int(
                    conn.execute(
                        "DELETE FROM approval_tokens WHERE consumed = 1 OR expires_at < ?;",
                        (now_ts,),
                    ).rowcount
                    or 0
                )
                for chunk in prune_chunks:
                    ph = ",".join("?" for _ in chunk)
                    chunk_tuple = tuple(chunk)
                    deleted_events += int(
                        conn.execute(
                            f"DELETE FROM incident_events WHERE incident_id IN ({ph});",
                            chunk_tuple,
                        ).rowcount
                        or 0
                    )
                    deleted_incidents += int(
                        conn.execute(
                            f"DELETE FROM incidents WHERE incident_id IN ({ph});",
                            chunk_tuple,
                        ).rowcount
                        or 0
                    )
                    deleted_tokens += int(
                        conn.execute(
                            f"DELETE FROM approval_tokens WHERE incident_id IN ({ph});",
                            chunk_tuple,
                        ).rowcount
                        or 0
                    )
                for chunk in old_protected_chunks:
                    ph = ",".join("?" for _ in chunk)
                    deleted_protected_events += int(
                        conn.execute(
                            f"DELETE FROM incident_events WHERE incident_id IN ({ph});",
                            tuple(chunk),
                        ).rowcount
                        or 0
                    )

                deleted_audits = 0
                if prune_audit_cnt > 0:
                    deleted_audits = int(
                        conn.execute(
                            """
                            DELETE FROM audit_events
                            WHERE audit_id NOT IN (
                                SELECT audit_id FROM audit_events ORDER BY audit_id DESC LIMIT ?
                            );
                            """,
                            (keep_audit,),
                        ).rowcount
                        or 0
                    )

                conn.execute(
                    """
                    INSERT INTO audit_events (incident_id, actor_role, action, expected_version, new_version, detail_json, trace_id, created_at)
                    VALUES (NULL, ?, 'storage_retention_prune', NULL, NULL, ?, ?, ?);
                    """,
                    (
                        actor_role,
                        json.dumps(
                            {
                                "keep_recent_incidents": keep_inc,
                                "max_audit_events": keep_audit,
                                "pruned_incidents": deleted_incidents,
                                "pruned_incident_events": deleted_events,
                                "compacted_protected_events": deleted_protected_events,
                                "pruned_audit_events": deleted_audits,
                                "pruned_approval_tokens": deleted_tokens,
                                "protected_case_incidents": len(protected_ids),
                            },
                            ensure_ascii=False,
                        ),
                        trace_id,
                        now_iso,
                    ),
                )
                conn.execute("COMMIT;")
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()

        # Run WAL truncation outside self._lock so concurrent read/write queries are never blocked during checkpointing
        ckpt_conn = self._connect()
        try:
            ckpt_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except Exception:
            pass
        finally:
            ckpt_conn.close()

        storage_after = self.get_storage_telemetry(storage_budget_mb=storage_budget_mb)
        return {
            "ok": True,
            "dry_run": False,
            "keep_recent_incidents": keep_inc,
            "max_audit_events": keep_audit,
            "pruned_incidents": deleted_incidents,
            "pruned_incident_events": deleted_events,
            "compacted_protected_events": deleted_protected_events,
            "pruned_audit_events": deleted_audits,
            "pruned_approval_tokens": deleted_tokens,
            "protected_case_incidents": len(protected_ids),
            "storage_before": storage_before,
            "storage_after": storage_after,
        }

    def get_observability_stats(self, daily_limit: int, storage_budget_mb: float = 64.0) -> Dict[str, Any]:
        """Collect all observability, flywheel, quota, and storage stats over a single WAL read snapshot."""
        conn = self._connect()
        try:
            conn.execute("BEGIN;")
            status_rows = conn.execute(
                """
                SELECT status, COUNT(*) AS cnt FROM incidents
                WHERE is_simulated = 0
                  AND UPPER(COALESCE(scenario_id, '')) NOT LIKE 'SIM-%'
                GROUP BY status;
                """
            ).fetchall()
            routing_breakdown = {r["status"]: int(r["cnt"]) for r in status_rows}

            conflict_rows = conn.execute(
                """
                SELECT COALESCE(conflict_type, 'NONE_OR_ALIGNED') AS ctype, COUNT(*) AS cnt FROM incidents
                WHERE is_simulated = 0
                  AND UPPER(COALESCE(scenario_id, '')) NOT LIKE 'SIM-%'
                GROUP BY ctype;
                """
            ).fetchall()
            conflict_stats = {r["ctype"]: int(r["cnt"]) for r in conflict_rows}

            sim_inc_cnt = int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS c FROM incidents
                    WHERE is_simulated = 1
                       OR UPPER(COALESCE(scenario_id, '')) LIKE 'SIM-%';
                    """
                ).fetchone()["c"]
            )
            sim_scen_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM sim_scenarios;").fetchone()["c"])

            flywheel = self._get_flywheel_observability_summary_on_conn(conn)
            flywheel["simulated_incidents_count"] = sim_inc_cnt
            flywheel["active_sim_scenarios_count"] = sim_scen_cnt

            recent_rows = conn.execute(
                """
                SELECT incident_id, scenario_id, status, conflict_type, joint_confidence,
                       latency_ms, total_tokens, created_at
                FROM incidents
                WHERE is_simulated = 0
                  AND UPPER(COALESCE(scenario_id, '')) NOT LIKE 'SIM-%'
                ORDER BY created_at DESC, rowid DESC
                LIMIT 30;
                """
            ).fetchall()
            trends: List[Dict[str, Any]] = []
            latencies: List[float] = []
            for r in recent_rows:
                lat = float(r["latency_ms"])
                latencies.append(lat)
                trends.append(
                    {
                        "incident_id": r["incident_id"],
                        "scenario_id": r["scenario_id"],
                        "status": r["status"],
                        "conflict_type": r["conflict_type"],
                        "joint_confidence": float(r["joint_confidence"]),
                        "latency_ms": round(lat, 2),
                        "total_tokens": int(r["total_tokens"] or 0),
                        "created_at": r["created_at"],
                    }
                )
            s_lat = sorted(latencies)
            avg_lat = round(sum(s_lat) / len(s_lat), 2) if s_lat else 0.0
            p95_lat = (
                round(s_lat[min(len(s_lat) - 1, int(round(0.95 * (len(s_lat) - 1))))], 2)
                if s_lat
                else 0.0
            )
            quota = self._get_quota_status_on_conn(conn, daily_limit=daily_limit)
            all_quota_row = conn.execute(
                """
                SELECT COALESCE(SUM(used_calls), 0) AS all_calls,
                       COALESCE(SUM(prompt_tokens), 0) AS all_prompt_tokens,
                       COALESCE(SUM(completion_tokens), 0) AS all_completion_tokens
                FROM daily_llm_quota;
                """
            ).fetchone()
            all_quota_calls = int(all_quota_row["all_calls"]) if all_quota_row else 0
            all_quota_tokens = (
                int(all_quota_row["all_prompt_tokens"]) + int(all_quota_row["all_completion_tokens"])
                if all_quota_row
                else 0
            )

            token_agg = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN total_tokens > 0 THEN total_tokens ELSE 0 END), 0) AS incident_total_tokens,
                    SUM(CASE WHEN total_tokens > 0 THEN 1 ELSE 0 END) AS llm_invoked_incidents
                FROM incidents
                WHERE is_simulated = 0
                  AND UPPER(COALESCE(scenario_id, '')) NOT LIKE 'SIM-%';
                """
            ).fetchone()
            incident_total_tokens = int((token_agg["incident_total_tokens"] if token_agg else 0) or 0)
            llm_invoked_incidents = int((token_agg["llm_invoked_incidents"] if token_agg else 0) or 0)

            prod_total_incidents = sum(routing_breakdown.values())
            quota["all_time_calls"] = all_quota_calls
            quota["all_time_tokens"] = max(all_quota_tokens, incident_total_tokens)
            quota["llm_invoked_incidents"] = llm_invoked_incidents
            quota["deterministic_incidents"] = max(0, prod_total_incidents - llm_invoked_incidents)

            storage = self._get_storage_telemetry_on_conn(conn, storage_budget_mb=storage_budget_mb)
            return {
                "quota": quota,
                "routing_breakdown": routing_breakdown,
                "conflict_stats": conflict_stats,
                "memory_flywheel": {
                    "verified_cases_count": flywheel["verified_cases_count"],
                    "pitfall_cases_count": flywheel["pitfall_cases_count"],
                    "audit_events_count": flywheel["audit_events_count"],
                    "pitfall_injected_incidents_count": flywheel["pitfall_injected_incidents_count"],
                    "total_pitfall_hits": flywheel["total_pitfall_hits"],
                    "reject_category_breakdown": flywheel["reject_category_breakdown"],
                    "zero_verified_pollution": flywheel["zero_verified_pollution"],
                    "latest_verified_at": flywheel["latest_verified_at"],
                    "latest_pitfall_at": flywheel["latest_pitfall_at"],
                    "simulated_incidents_count": flywheel["simulated_incidents_count"],
                    "active_sim_scenarios_count": flywheel["active_sim_scenarios_count"],
                },
                "latency_summary": {
                    "sample_count": len(s_lat),
                    "avg_latency_ms": avg_lat,
                    "p95_latency_ms": p95_lat,
                },
                "storage": storage,
                "recent_incidents": trends,
            }
        finally:
            _safe_rollback(conn)
            conn.close()


_STORE_CACHE_LOCK = threading.RLock()
_STORE_CACHE: Dict[str, SQLiteSupervisorStore] = {}


def get_sqlite_store(db_path: Optional[Path] = None) -> SQLiteSupervisorStore:
    """Return a thread-safe SQLite store keyed by resolved db_path (auto-adapts when SUPERVISOR_DB_PATH changes)."""
    resolved = str((db_path or get_settings().supervisor_db_path).resolve())
    with _STORE_CACHE_LOCK:
        store = _STORE_CACHE.get(resolved)
        if store is None:
            store = SQLiteSupervisorStore(Path(resolved))
            _STORE_CACHE[resolved] = store
        return store


def verify_approval_token(incident_id: str, approval_token: str, expected_version: int) -> bool:
    """Module-level helper for FastMCP commit_disposition_order token verification."""
    return get_sqlite_store().verify_and_consume_approval_token(
        incident_id=incident_id,
        approval_token=approval_token,
        expected_version=expected_version,
    )

