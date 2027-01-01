from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from app.session_trace.schema import (
    DEFAULT_SERVICE_NAME,
    SCHEMA_VERSION,
    VALID_EVENT_TYPES,
    HarnessTraceEvent,
    is_valid_trace_identifier,
    utc_now_iso,
)


class JsonlSessionTraceStore:
    """Lightweight append-only JSONL Event-Sourced session trace store with TTL & byte-budget pruning.

    Designed to be portable across all 4 services (Supervisor / YMS / FDC / Brief) on 2GB ECS
    with zero heavy dependencies.
    """

    def __init__(
        self,
        root_dir: Path,
        *,
        service_name: str = DEFAULT_SERVICE_NAME,
        ttl_seconds: int = 7 * 86400,
        max_total_bytes: int = 32 * 1024 * 1024,
    ) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.service_name = str(service_name or DEFAULT_SERVICE_NAME)
        self.ttl_seconds = max(60, int(ttl_seconds))
        self.max_total_bytes = max(64 * 1024, int(max_total_bytes))
        self._lock = threading.RLock()
        self._last_prune_mono: float = 0.0

    def _safe_trace_path(self, incident_id: str) -> Path:
        if not is_valid_trace_identifier(incident_id):
            raise ValueError(f"Invalid incident_id for session trace store: {incident_id!r}")
        candidate = (self.root_dir / f"{incident_id}.jsonl").resolve()
        if not candidate.is_relative_to(self.root_dir):
            raise ValueError("Resolved session trace path escapes root_dir")
        return candidate

    def _next_seq_unlocked(self, path: Path) -> int:
        if not path.is_file():
            return 1
        last_seq = 0
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        obj = json.loads(stripped)
                        if isinstance(obj, dict):
                            seq_val = int(obj.get("seq") or 0)
                            if seq_val > last_seq:
                                last_seq = seq_val
                    except (json.JSONDecodeError, ValueError, TypeError):
                        continue
        except OSError:
            return 1
        return last_seq + 1

    def _needs_leading_newline_unlocked(self, path: Path) -> bool:
        """Check if an existing non-empty trace file lacks a trailing newline (e.g. after crash truncation)."""
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                return False
            with path.open("rb") as fh:
                fh.seek(-1, os.SEEK_END)
                return fh.read(1) != b"\n"
        except OSError:
            return False

    def append_event(
        self,
        *,
        incident_id: str,
        event_type: str,
        payload: Optional[Dict[str, Any]] = None,
        session_id: str = "",
        trace_id: str = "",
        ts: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Append a single Event-Sourced record atomically (under lock) to <incident_id>.jsonl."""
        ev_type = str(event_type or "").strip()
        if ev_type not in VALID_EVENT_TYPES:
            raise ValueError(f"Unsupported session trace event_type: {ev_type!r}")
        target = self._safe_trace_path(incident_id)
        with self._lock:
            self.root_dir.mkdir(parents=True, exist_ok=True)
            seq = self._next_seq_unlocked(target)
            record = HarnessTraceEvent(
                schema_version=SCHEMA_VERSION,
                service=self.service_name,
                session_id=str(session_id or ""),
                incident_id=str(incident_id),
                trace_id=str(trace_id or ""),
                seq=seq,
                ts=ts or utc_now_iso(),
                event_type=ev_type,
                payload=dict(payload or {}),
            ).to_dict()
            line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            prefix = "\n" if self._needs_leading_newline_unlocked(target) else ""
            with target.open("a", encoding="utf-8") as fh:
                if prefix:
                    fh.write(prefix)
                fh.write(line)
                fh.flush()
            return record

    def append_batch(
        self,
        *,
        incident_id: str,
        events: List[Dict[str, Any]],
        session_id: str = "",
        trace_id: str = "",
    ) -> List[Dict[str, Any]]:
        """Append multiple events in one locked write pass (preserving strict monotonic seq)."""
        if not events:
            return []
        target = self._safe_trace_path(incident_id)
        written: List[Dict[str, Any]] = []
        with self._lock:
            self.root_dir.mkdir(parents=True, exist_ok=True)
            seq = self._next_seq_unlocked(target)
            lines: List[str] = []
            for item in events:
                ev_type = str(item.get("event_type") or "").strip()
                if ev_type not in VALID_EVENT_TYPES:
                    raise ValueError(f"Unsupported session trace event_type: {ev_type!r}")
                record = HarnessTraceEvent(
                    schema_version=SCHEMA_VERSION,
                    service=str(item.get("service") or self.service_name),
                    session_id=str(item.get("session_id") or session_id or ""),
                    incident_id=str(incident_id),
                    trace_id=str(item.get("trace_id") or trace_id or ""),
                    seq=seq,
                    ts=str(item.get("ts") or utc_now_iso()),
                    event_type=ev_type,
                    payload=dict(item.get("payload") or {}) if isinstance(item.get("payload"), dict) else {},
                ).to_dict()
                seq += 1
                written.append(record)
                lines.append(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
            prefix = "\n" if self._needs_leading_newline_unlocked(target) else ""
            with target.open("a", encoding="utf-8") as fh:
                if prefix:
                    fh.write(prefix)
                fh.writelines(lines)
                fh.flush()
        return written

    def read_events(
        self,
        incident_id: str,
        *,
        after_seq: int = 0,
        limit: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], int, bool]:
        """Read events for incident_id.

        Returns (events, corrupted_lines_skipped, file_exists).
        Tolerates partial/corrupted trailing lines from unexpected process termination.
        """
        target = self._safe_trace_path(incident_id)
        if not target.is_file():
            return [], 0, False

        events: List[Dict[str, Any]] = []
        corrupted = 0
        min_seq = max(0, int(after_seq))
        with self._lock:
            try:
                raw_lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                return [], 0, False

        for line in raw_lines:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                corrupted += 1
                continue
            ev = HarnessTraceEvent.from_dict(parsed)
            if ev is None:
                corrupted += 1
                continue
            if ev.seq <= min_seq:
                continue
            events.append(ev.to_dict())
            if limit is not None and len(events) >= int(limit):
                break
        return events, corrupted, True

    def read_raw_jsonl(self, incident_id: str, *, after_seq: int = 0) -> Tuple[str, bool]:
        """Return sanitized NDJSON string (re-serialized from valid events) for download/export."""
        events, _, exists = self.read_events(incident_id, after_seq=after_seq)
        if not exists:
            return "", False
        lines = [json.dumps(ev, ensure_ascii=False, separators=(",", ":")) for ev in events]
        return ("\n".join(lines) + ("\n" if lines else "")), True

    def delete_trace(self, incident_id: str) -> bool:
        """Delete a single incident's trace file if present."""
        if not is_valid_trace_identifier(incident_id):
            return False
        target = self._safe_trace_path(incident_id)
        with self._lock:
            if not target.is_file():
                return False
            try:
                target.unlink()
                return True
            except OSError:
                return False

    def get_storage_stats(self) -> Dict[str, Any]:
        """Return non-sensitive trace storage footprint metrics for /api/observability."""
        with self._lock:
            if not self.root_dir.is_dir():
                return {
                    "schema_version": SCHEMA_VERSION,
                    "trace_files": 0,
                    "total_bytes": 0,
                    "total_mb": 0.0,
                    "max_total_bytes": self.max_total_bytes,
                    "ttl_seconds": self.ttl_seconds,
                    "within_budget": True,
                }
            file_count = 0
            total_bytes = 0
            for fpath in self.root_dir.glob("*.jsonl"):
                if not fpath.is_file():
                    continue
                try:
                    total_bytes += int(fpath.stat().st_size)
                    file_count += 1
                except OSError:
                    continue
            return {
                "schema_version": SCHEMA_VERSION,
                "trace_files": file_count,
                "total_bytes": total_bytes,
                "total_mb": round(total_bytes / (1024.0 * 1024.0), 4),
                "max_total_bytes": self.max_total_bytes,
                "ttl_seconds": self.ttl_seconds,
                "within_budget": total_bytes <= self.max_total_bytes,
            }

    def prune_expired(
        self,
        *,
        now_ts: Optional[float] = None,
        dry_run: bool = False,
        min_interval_sec: float = 0.0,
    ) -> Dict[str, Any]:
        """Prune expired trace files (by mtime TTL) and enforce max_total_bytes by evicting oldest first."""
        now_mono = time.monotonic()
        with self._lock:
            if min_interval_sec > 0.0 and (now_mono - self._last_prune_mono) < float(min_interval_sec):
                return {
                    "skipped": True,
                    "dry_run": bool(dry_run),
                    "expired_removed": 0,
                    "budget_evicted": 0,
                    "bytes_reclaimed": 0,
                }
            if not dry_run:
                self._last_prune_mono = now_mono

            if not self.root_dir.is_dir():
                return {
                    "skipped": False,
                    "dry_run": bool(dry_run),
                    "expired_removed": 0,
                    "budget_evicted": 0,
                    "bytes_reclaimed": 0,
                    "remaining_files": 0,
                    "remaining_bytes": 0,
                }

            check_ts = time.time() if now_ts is None else float(now_ts)
            cutoff_ts = check_ts - float(self.ttl_seconds)
            expired_removed = 0
            budget_evicted = 0
            bytes_reclaimed = 0
            survivors: List[Tuple[float, int, Path]] = []

            for fpath in list(self.root_dir.glob("*.jsonl")):
                if not fpath.is_file():
                    continue
                try:
                    st = fpath.stat()
                    fsize = int(st.st_size)
                    mtime = float(st.st_mtime)
                except OSError:
                    continue
                if mtime < cutoff_ts:
                    expired_removed += 1
                    bytes_reclaimed += fsize
                    if not dry_run:
                        try:
                            fpath.unlink(missing_ok=True)
                        except OSError:
                            pass
                else:
                    survivors.append((mtime, fsize, fpath))

            survivors.sort(key=lambda item: item[0])
            remaining_bytes = sum(item[1] for item in survivors)
            while survivors and remaining_bytes > self.max_total_bytes:
                _, fsize, fpath = survivors.pop(0)
                budget_evicted += 1
                bytes_reclaimed += fsize
                remaining_bytes -= fsize
                if not dry_run:
                    try:
                        fpath.unlink(missing_ok=True)
                    except OSError:
                        pass

            return {
                "skipped": False,
                "dry_run": bool(dry_run),
                "expired_removed": expired_removed,
                "budget_evicted": budget_evicted,
                "bytes_reclaimed": bytes_reclaimed,
                "remaining_files": len(survivors),
                "remaining_bytes": remaining_bytes,
            }


_STORE_LOCK = threading.RLock()
_STORE_CACHE: Dict[Tuple[str, int, int, str], JsonlSessionTraceStore] = {}


def get_session_trace_store(
    root_dir: Path,
    *,
    service_name: str = DEFAULT_SERVICE_NAME,
    ttl_seconds: int = 7 * 86400,
    max_total_bytes: int = 32 * 1024 * 1024,
) -> JsonlSessionTraceStore:
    resolved = str(Path(root_dir).resolve())
    key = (resolved, int(ttl_seconds), int(max_total_bytes), str(service_name))
    with _STORE_LOCK:
        cached = _STORE_CACHE.get(key)
        if cached is not None:
            return cached
        store = JsonlSessionTraceStore(
            Path(resolved),
            service_name=service_name,
            ttl_seconds=ttl_seconds,
            max_total_bytes=max_total_bytes,
        )
        _STORE_CACHE[key] = store
        return store
