from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def is_valid_spill_identifier(value: Optional[str]) -> bool:
    """Validate session_id / spill_id against strict path-safe whitelist."""
    raw = str(value or "").strip()
    if not raw or ".." in raw or "/" in raw or "\\" in raw:
        return False
    return bool(_SAFE_ID_RE.match(raw))


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class LocalSpillStore:
    """Session-scoped local file store for oversized tool results with TTL and byte-budget pruning."""

    def __init__(
        self,
        root_dir: Path,
        *,
        ttl_seconds: int = 86400,
        max_total_bytes: int = 32 * 1024 * 1024,
    ) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.ttl_seconds = max(60, int(ttl_seconds))
        self.max_total_bytes = max(64 * 1024, int(max_total_bytes))
        self._lock = threading.RLock()
        self._last_prune_mono: float = 0.0

    def _safe_session_dir(self, session_id: str) -> Path:
        if not is_valid_spill_identifier(session_id):
            raise ValueError(f"Invalid session_id for spill store: {session_id!r}")
        candidate = (self.root_dir / session_id).resolve()
        if not candidate.is_relative_to(self.root_dir):
            raise ValueError("Resolved spill session directory escapes root_dir")
        return candidate

    def _safe_spill_path(self, session_id: str, spill_id: str) -> Path:
        if not is_valid_spill_identifier(spill_id):
            raise ValueError(f"Invalid spill_id for spill store: {spill_id!r}")
        s_dir = self._safe_session_dir(session_id)
        candidate = (s_dir / f"{spill_id}.json").resolve()
        if not candidate.is_relative_to(s_dir):
            raise ValueError("Resolved spill file escapes session directory")
        return candidate

    def write_spill(
        self,
        *,
        session_id: str,
        incident_id: str,
        tool_name: str,
        round_no: int,
        payload_text: str,
        summary: str,
        estimated_tokens: int,
        ttl_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Atomically persist oversized tool output into a session-scoped JSON envelope."""
        now_ts = time.time()
        eff_ttl = max(60, int(ttl_seconds if ttl_seconds is not None else self.ttl_seconds))
        expires_ts = now_ts + eff_ttl
        raw_bytes = payload_text.encode("utf-8")
        sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
        spill_id = f"spill-{uuid.uuid4().hex[:12]}"
        target = self._safe_spill_path(session_id, spill_id)

        envelope = {
            "meta": {
                "spill_id": spill_id,
                "session_id": session_id,
                "incident_id": str(incident_id or ""),
                "tool_name": str(tool_name or "tool"),
                "round": int(round_no),
                "summary": str(summary or ""),
                "estimated_tokens": int(estimated_tokens),
                "byte_size": len(raw_bytes),
                "sha256": sha256_hex,
                "created_at": _utc_iso(now_ts),
                "expires_at": _utc_iso(expires_ts),
                "expires_at_ts": expires_ts,
                "file_name": target.name,
            },
            "payload_text": payload_text,
        }
        encoded = json.dumps(envelope, ensure_ascii=False).encode("utf-8")

        with self._lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                tmp_path.write_bytes(encoded)
                os.replace(tmp_path, target)
            except Exception:
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                except OSError:
                    pass
                raise

        return {
            "spill_id": spill_id,
            "session_id": session_id,
            "incident_id": str(incident_id or ""),
            "tool_name": str(tool_name or "tool"),
            "round": int(round_no),
            "summary": str(summary or ""),
            "estimated_tokens": int(estimated_tokens),
            "byte_size": len(raw_bytes),
            "sha256": sha256_hex,
            "created_at": _utc_iso(now_ts),
            "expires_at": _utc_iso(expires_ts),
            "file_name": target.name,
        }

    def read_spill(
        self,
        session_id: str,
        spill_id: str,
        *,
        offset: int = 0,
        limit: int = 4000,
        now_ts: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """Read a slice of a spilled tool payload; lazily removes and returns None if expired."""
        target = self._safe_spill_path(session_id, spill_id)
        if not target.is_file():
            return None

        check_ts = time.time() if now_ts is None else float(now_ts)
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

        if not isinstance(data, dict):
            return None
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        expires_at_ts = float(meta.get("expires_at_ts") or 0.0)
        if expires_at_ts > 0.0 and check_ts >= expires_at_ts:
            with self._lock:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            return None

        payload_text = str(data.get("payload_text") or "")
        safe_offset = max(0, int(offset))
        safe_limit = max(1, min(65536, int(limit)))
        chunk = payload_text[safe_offset : safe_offset + safe_limit]
        total_chars = len(payload_text)
        has_more = (safe_offset + len(chunk)) < total_chars

        public_meta = {k: v for k, v in meta.items() if k != "expires_at_ts"}
        return {
            "meta": public_meta,
            "offset": safe_offset,
            "limit": safe_limit,
            "total_chars": total_chars,
            "returned_chars": len(chunk),
            "has_more": has_more,
            "content": chunk,
        }

    def list_session_spills(
        self,
        session_id: str,
        *,
        now_ts: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """List non-expired spill metadata records for a single session."""
        s_dir = self._safe_session_dir(session_id)
        if not s_dir.is_dir():
            return []

        check_ts = time.time() if now_ts is None else float(now_ts)
        items: List[Dict[str, Any]] = []
        for fpath in sorted(s_dir.glob("*.json")):
            try:
                data = json.loads(fpath.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            meta = data.get("meta") if isinstance(data, dict) and isinstance(data.get("meta"), dict) else None
            if not meta:
                continue
            expires_at_ts = float(meta.get("expires_at_ts") or 0.0)
            if expires_at_ts > 0.0 and check_ts >= expires_at_ts:
                continue
            items.append({k: v for k, v in meta.items() if k != "expires_at_ts"})
        return items

    def prune_expired(
        self,
        *,
        now_ts: Optional[float] = None,
        dry_run: bool = False,
        min_interval_sec: float = 0.0,
    ) -> Dict[str, Any]:
        """Remove expired spill files and enforce max_total_bytes by evicting oldest files first."""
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
            expired_removed = 0
            budget_evicted = 0
            bytes_reclaimed = 0
            survivors: List[Tuple[float, int, Path]] = []

            for fpath in list(self.root_dir.rglob("*.json")):
                if not fpath.is_file():
                    continue
                try:
                    st = fpath.stat()
                except OSError:
                    continue
                is_expired = False
                try:
                    data = json.loads(fpath.read_text(encoding="utf-8"))
                    meta = data.get("meta") if isinstance(data, dict) and isinstance(data.get("meta"), dict) else {}
                    exp_ts = float(meta.get("expires_at_ts") or 0.0)
                    if exp_ts > 0.0:
                        is_expired = check_ts >= exp_ts
                    else:
                        is_expired = (check_ts - st.st_mtime) >= self.ttl_seconds
                except (OSError, json.JSONDecodeError, ValueError):
                    is_expired = (check_ts - st.st_mtime) >= self.ttl_seconds

                if is_expired:
                    expired_removed += 1
                    bytes_reclaimed += int(st.st_size)
                    if not dry_run:
                        try:
                            fpath.unlink(missing_ok=True)
                        except OSError:
                            pass
                else:
                    survivors.append((float(st.st_mtime), int(st.st_size), fpath))

            # Evict oldest surviving files if total disk usage exceeds max_total_bytes
            survivors.sort(key=lambda item: item[0])
            remaining_bytes = sum(item[1] for item in survivors)
            kept: List[Tuple[float, int, Path]] = []
            for mtime, sz, fpath in survivors:
                if remaining_bytes > self.max_total_bytes:
                    budget_evicted += 1
                    bytes_reclaimed += sz
                    remaining_bytes -= sz
                    if not dry_run:
                        try:
                            fpath.unlink(missing_ok=True)
                        except OSError:
                            pass
                else:
                    kept.append((mtime, sz, fpath))

            # Clean up empty session subdirectories
            if not dry_run:
                for child in list(self.root_dir.iterdir()):
                    if child.is_dir():
                        try:
                            if not any(child.iterdir()):
                                child.rmdir()
                        except OSError:
                            pass

            return {
                "skipped": False,
                "dry_run": bool(dry_run),
                "expired_removed": expired_removed,
                "budget_evicted": budget_evicted,
                "bytes_reclaimed": bytes_reclaimed,
                "remaining_files": len(kept),
                "remaining_bytes": remaining_bytes,
            }

    def delete_session(self, session_id: str) -> Dict[str, Any]:
        """Remove all spill files and empty directory for a single session (e.g., cancelled/orphan runs)."""
        deleted_files = 0
        bytes_reclaimed = 0
        with self._lock:
            try:
                s_dir = self._safe_session_dir(session_id)
            except ValueError:
                return {"deleted_files": 0, "bytes_reclaimed": 0}
            if not s_dir.is_dir():
                return {"deleted_files": 0, "bytes_reclaimed": 0}
            for fpath in list(s_dir.iterdir()):
                if not fpath.is_file():
                    continue
                try:
                    sz = int(fpath.stat().st_size)
                except OSError:
                    sz = 0
                try:
                    fpath.unlink(missing_ok=True)
                    deleted_files += 1
                    bytes_reclaimed += sz
                except OSError:
                    pass
            try:
                if not any(s_dir.iterdir()):
                    s_dir.rmdir()
            except OSError:
                pass
        return {"deleted_files": deleted_files, "bytes_reclaimed": bytes_reclaimed}

    def get_storage_stats(self) -> Dict[str, Any]:
        """Return lightweight spill directory utilization telemetry without exposing host paths."""
        file_count = 0
        total_bytes = 0
        sessions: set[str] = set()
        if self.root_dir.is_dir():
            for fpath in self.root_dir.rglob("*.json"):
                if not fpath.is_file():
                    continue
                try:
                    total_bytes += int(fpath.stat().st_size)
                    file_count += 1
                    if fpath.parent != self.root_dir:
                        sessions.add(fpath.parent.name)
                except OSError:
                    continue
        return {
            "file_count": file_count,
            "session_count": len(sessions),
            "total_bytes": total_bytes,
            "budget_bytes": self.max_total_bytes,
            "ttl_seconds": self.ttl_seconds,
            "within_budget": total_bytes <= self.max_total_bytes,
        }


_STORE_CACHE_LOCK = threading.RLock()
_STORE_CACHE: Dict[Tuple[str, int, int], LocalSpillStore] = {}


def get_spill_store(
    root_dir: Path,
    *,
    ttl_seconds: int = 86400,
    max_total_bytes: int = 32 * 1024 * 1024,
) -> LocalSpillStore:
    key = (str(Path(root_dir).resolve()), max(60, int(ttl_seconds)), max(64 * 1024, int(max_total_bytes)))
    with _STORE_CACHE_LOCK:
        store = _STORE_CACHE.get(key)
        if store is None:
            store = LocalSpillStore(
                Path(key[0]),
                ttl_seconds=key[1],
                max_total_bytes=key[2],
            )
            _STORE_CACHE[key] = store
        return store
