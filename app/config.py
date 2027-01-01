from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Optional

# Cap BLAS/OpenMP worker pools before numpy/ortools are lazily imported on 2GB ECS
# to prevent multi-thread arena bloat (32MB+ per OpenBLAS thread on Linux).
for _blas_env in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_blas_env, "1")

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


def _as_bool(value: Optional[str], default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: Optional[str], default: int) -> int:
    if value is None or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _as_float(value: Optional[str], default: float) -> float:
    if value is None or not value.strip():
        return default
    try:
        return float(value.strip())
    except ValueError:
        return default


def _resolve_path(raw: Optional[str], default_rel: str) -> Path:
    val = (raw or default_rel).strip()
    p = Path(val)
    return p if p.is_absolute() else (BASE_DIR / p)


def _read_linux_proc_status_kb(status_path: Path = Path("/proc/self/status")) -> dict[str, float]:
    """Parse Linux /proc/self/status memory fields (in KiB) without external dependencies."""
    fields: dict[str, float] = {}
    if not status_path.is_file():
        return fields
    wanted = {"VmRSS:", "RssAnon:", "RssFile:", "VmSwap:", "VmHWM:"}
    try:
        for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            for key in wanted:
                if line.startswith(key):
                    parts = line.split()
                    if len(parts) >= 2:
                        try:
                            fields[key[:-1]] = float(parts[1])
                        except ValueError:
                            pass
                    break
    except OSError:
        pass
    return fields


def _parse_cgroup_bytes(raw_text: str) -> Optional[float]:
    val = raw_text.strip().lower()
    if not val or val == "max":
        return None
    try:
        num = int(val)
    except ValueError:
        return None
    # Ignore negative values or Linux cgroup v1 unlimited sentinel (~PAGE_COUNTER_MAX >= 1 PiB)
    if num < 0 or num >= (1 << 50):
        return None
    return round(float(num) / (1024.0 * 1024.0), 2)


def _read_linux_cgroup_memory_mb(
    cgroup_file: Path = Path("/proc/self/cgroup"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
) -> dict[str, Any]:
    """Read Linux systemd/container cgroup v2 (or v1) MemoryCurrent and limit in MiB."""
    out: dict[str, Any] = {
        "cgroup_version": None,
        "cgroup_current_mb": None,
        "cgroup_limit_mb": None,
    }
    if not cgroup_file.is_file() or not cgroup_root.exists():
        return out

    try:
        lines = cgroup_file.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return out

    v2_rel: Optional[str] = None
    v1_mem_rel: Optional[str] = None
    for line in lines:
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        hierarchy_id, controllers, path_part = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if hierarchy_id == "0" and controllers == "":
            v2_rel = path_part.lstrip("/")
        elif "memory" in [c.strip() for c in controllers.split(",") if c.strip()]:
            v1_mem_rel = path_part.lstrip("/")

    # Try cgroup v2 first (modern systemd / Alibaba Cloud Linux / Ubuntu 22.04+)
    if v2_rel is not None:
        candidates = [cgroup_root / v2_rel] if v2_rel else []
        candidates.append(cgroup_root)
        for cg_dir in candidates:
            cur_file = cg_dir / "memory.current"
            if not cur_file.is_file():
                continue
            try:
                cur_mb = _parse_cgroup_bytes(cur_file.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                cur_mb = None
            if cur_mb is None:
                continue
            limit_mb: Optional[float] = None
            for lim_name in ("memory.high", "memory.max"):
                lim_file = cg_dir / lim_name
                if lim_file.is_file():
                    try:
                        parsed_lim = _parse_cgroup_bytes(lim_file.read_text(encoding="utf-8", errors="ignore"))
                    except OSError:
                        parsed_lim = None
                    if parsed_lim is not None and (limit_mb is None or parsed_lim < limit_mb):
                        limit_mb = parsed_lim
            out["cgroup_version"] = "v2"
            out["cgroup_current_mb"] = cur_mb
            out["cgroup_limit_mb"] = limit_mb
            return out

    # Fallback to cgroup v1
    if v1_mem_rel is not None:
        mem_root = cgroup_root / "memory"
        candidates = [mem_root / v1_mem_rel] if v1_mem_rel else []
        candidates.append(mem_root)
        for cg_dir in candidates:
            cur_file = cg_dir / "memory.usage_in_bytes"
            if not cur_file.is_file():
                continue
            try:
                cur_mb = _parse_cgroup_bytes(cur_file.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                cur_mb = None
            if cur_mb is None:
                continue
            limit_mb = None
            lim_file = cg_dir / "memory.limit_in_bytes"
            if lim_file.is_file():
                try:
                    limit_mb = _parse_cgroup_bytes(lim_file.read_text(encoding="utf-8", errors="ignore"))
                except OSError:
                    limit_mb = None
            out["cgroup_version"] = "v1"
            out["cgroup_current_mb"] = cur_mb
            out["cgroup_limit_mb"] = limit_mb
            return out

    return out


def _read_windows_memory_mb() -> Optional[dict[str, float]]:
    if not sys.platform.startswith("win"):
        return None

    class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = _PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(k32.GetCurrentProcess())

    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    get_mem = psapi.GetProcessMemoryInfo
    get_mem.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
    get_mem.restype = wintypes.BOOL
    ok = get_mem(handle, ctypes.byref(counters), counters.cb)
    if not ok:
        return None
    mib = 1024.0 * 1024.0
    return {
        "rss_mb": round(float(counters.WorkingSetSize) / mib, 2),
        "vm_hwm_mb": round(float(counters.PeakWorkingSetSize) / mib, 2),
        "rss_anon_mb": round(float(counters.PagefileUsage) / mib, 2),
    }


def get_memory_telemetry(
    *,
    rss_budget_mb: Optional[float] = None,
    container_mem_limit_mb: Optional[float] = None,
    proc_status_path: Path = Path("/proc/self/status"),
    proc_cgroup_path: Path = Path("/proc/self/cgroup"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
) -> dict[str, Any]:
    """Return aligned cross-platform process RSS and Linux cgroup MemoryCurrent telemetry (in MiB)."""
    budget = float(rss_budget_mb if rss_budget_mb is not None else _as_float(os.getenv("RSS_BUDGET_MB"), 128.0))
    hard_limit = float(
        container_mem_limit_mb
        if container_mem_limit_mb is not None
        else _as_float(os.getenv("CONTAINER_MEM_LIMIT_MB"), 256.0)
    )

    rss_mb = 0.0
    rss_anon_mb: Optional[float] = None
    rss_file_mb: Optional[float] = None
    vm_swap_mb: Optional[float] = None
    vm_hwm_mb: Optional[float] = None
    cgroup_current_mb: Optional[float] = None
    cgroup_limit_mb: Optional[float] = None
    metric_source = "unknown"

    proc_kb = _read_linux_proc_status_kb(proc_status_path)
    if proc_kb:
        rss_mb = round(proc_kb.get("VmRSS", 0.0) / 1024.0, 2)
        if "RssAnon" in proc_kb:
            rss_anon_mb = round(proc_kb["RssAnon"] / 1024.0, 2)
        if "RssFile" in proc_kb:
            rss_file_mb = round(proc_kb["RssFile"] / 1024.0, 2)
        if "VmSwap" in proc_kb:
            vm_swap_mb = round(proc_kb["VmSwap"] / 1024.0, 2)
        if "VmHWM" in proc_kb:
            vm_hwm_mb = round(proc_kb["VmHWM"] / 1024.0, 2)

        cg = _read_linux_cgroup_memory_mb(proc_cgroup_path, cgroup_root)
        cgroup_current_mb = cg["cgroup_current_mb"]
        cgroup_limit_mb = cg["cgroup_limit_mb"]
        if cg["cgroup_version"] == "v2":
            metric_source = "linux_proc_and_cgroup_v2"
        elif cg["cgroup_version"] == "v1":
            metric_source = "linux_proc_and_cgroup_v1"
        else:
            metric_source = "linux_proc_only"
    else:
        win_mem = _read_windows_memory_mb()
        if win_mem is not None:
            rss_mb = win_mem["rss_mb"]
            vm_hwm_mb = win_mem["vm_hwm_mb"]
            rss_anon_mb = win_mem["rss_anon_mb"]
            metric_source = "windows_working_set"
        else:
            try:
                import resource  # POSIX fallback

                raw_rss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
                rss_mb = round(raw_rss / (1024.0 * 1024.0) if sys.platform == "darwin" else raw_rss / 1024.0, 2)
                metric_source = "posix_rusage"
            except Exception:
                rss_mb = 0.0

    effective_mb = cgroup_current_mb if cgroup_current_mb is not None else rss_mb
    delta_vs_cgroup_mb = (
        round(rss_mb - cgroup_current_mb, 2) if cgroup_current_mb is not None else None
    )
    within_budget = effective_mb <= budget and rss_mb <= hard_limit

    return {
        "rss_mb": rss_mb,
        "rss_anon_mb": rss_anon_mb,
        "rss_file_mb": rss_file_mb,
        "vm_swap_mb": vm_swap_mb,
        "vm_hwm_mb": vm_hwm_mb,
        "cgroup_current_mb": cgroup_current_mb,
        "cgroup_limit_mb": cgroup_limit_mb,
        "effective_mb": effective_mb,
        "delta_vs_cgroup_mb": delta_vs_cgroup_mb,
        "metric_source": metric_source,
        "rss_budget_mb": budget,
        "container_mem_limit_mb": hard_limit,
        "within_budget": within_budget,
    }


def get_process_rss_mb() -> float:
    """Zero-third-party-dependency cross-platform resident memory (RSS) reader in MB."""
    win_mem = _read_windows_memory_mb()
    if win_mem is not None:
        return win_mem["rss_mb"]

    proc_kb = _read_linux_proc_status_kb()
    if "VmRSS" in proc_kb:
        return round(proc_kb["VmRSS"] / 1024.0, 2)

    try:
        import resource  # POSIX fallback

        rss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if sys.platform == "darwin":
            return round(rss / (1024.0 * 1024.0), 2)
        return round(rss / 1024.0, 2)
    except Exception:
        return 0.0


_RECLAIM_LOCK = threading.Lock()
_LAST_RECLAIM_MONOTONIC = 0.0
_LIBC_MALLOC_TRIM: Any = None
_LIBC_PROBED = False


def _get_malloc_trim() -> Any:
    global _LIBC_MALLOC_TRIM, _LIBC_PROBED
    if _LIBC_PROBED:
        return _LIBC_MALLOC_TRIM
    try:
        libc = ctypes.CDLL("libc.so.6")
        fn = getattr(libc, "malloc_trim", None)
        if fn is not None:
            fn.argtypes = [ctypes.c_size_t]
            fn.restype = ctypes.c_int
        _LIBC_MALLOC_TRIM = fn
    except Exception:
        _LIBC_MALLOC_TRIM = None
    _LIBC_PROBED = True
    return _LIBC_MALLOC_TRIM


def reclaim_cold_working_set(
    threshold_mb: float = 60.0,
    *,
    force: bool = False,
    min_interval_sec: float = 1.0,
) -> bool:
    """Release cold one-time import/solver pages when resident memory exceeds threshold_mb (rate-limited under burst load)."""
    global _LAST_RECLAIM_MONOTONIC
    current = get_process_rss_mb()
    if current <= threshold_mb:
        return False

    now_mono = time.monotonic()
    with _RECLAIM_LOCK:
        if not force and (now_mono - _LAST_RECLAIM_MONOTONIC) < float(min_interval_sec):
            return False
        _LAST_RECLAIM_MONOTONIC = now_mono

    import gc

    gc.collect()
    if sys.platform.startswith("win"):
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            handle = ctypes.c_void_p(k32.GetCurrentProcess())
            set_ws = k32.SetProcessWorkingSetSize
            set_ws.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
            set_ws.restype = wintypes.BOOL
            set_ws(handle, ctypes.c_size_t(-1), ctypes.c_size_t(-1))
        except Exception:
            pass
    else:
        try:
            trim_fn = _get_malloc_trim()
            if trim_fn is not None:
                trim_fn(0)
        except Exception:
            pass
    return True


@dataclass(frozen=True)
class Settings:
    app_host: str
    app_port: int
    transport_mode: str
    fdc_base_url: str
    yms_base_url: str
    a2a_timeout_sec: float

    supervisor_db_path: Path
    snapshot_fixtures_path: Path
    agent_mesh_path: Path
    ocap_kb_path: Path
    benchmark_summary_path: Path
    frontend_dist_dir: Path

    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    daily_llm_quota: int

    supervisor_approver_key: str
    supervisor_admin_key: str
    demo_protect_delete: bool
    max_reverify_rounds: int = 1
    max_constraint_edits: int = 3
    rss_budget_mb: float = 128.0
    container_mem_limit_mb: float = 256.0
    max_json_body_bytes: int = 4 * 1024 * 1024
    sqlite_storage_budget_mb: float = 64.0
    spill_dir: Path = BASE_DIR / "data" / "spills"
    spill_enabled: bool = True
    spill_max_inline_tokens: int = 1200
    spill_ttl_sec: int = 86400
    spill_max_total_bytes: int = 32 * 1024 * 1024
    session_trace_dir: Path = BASE_DIR / "data" / "session_traces"
    session_trace_enabled: bool = True
    session_trace_ttl_sec: int = 7 * 86400
    session_trace_max_total_bytes: int = 32 * 1024 * 1024


def get_settings() -> Settings:
    """Read current environment settings dynamically (safe with pytest monkeypatch)."""
    raw_mode = os.getenv("TRANSPORT_MODE", "snapshot").strip().lower()
    transport_mode = "live" if raw_mode == "live" else "snapshot"
    raw_db = os.getenv("SUPERVISOR_DB_PATH") or os.getenv("SQLITE_PATH")
    resolved_db_path = _resolve_path(raw_db, "data/supervisor.db")
    raw_spill_dir = os.getenv("SPILL_DIR")
    resolved_spill_dir = (
        _resolve_path(raw_spill_dir, "data/spills")
        if raw_spill_dir and raw_spill_dir.strip()
        else (resolved_db_path.parent / "spills")
    )
    raw_trace_dir = os.getenv("SESSION_TRACE_DIR")
    resolved_trace_dir = (
        _resolve_path(raw_trace_dir, "data/session_traces")
        if raw_trace_dir and raw_trace_dir.strip()
        else (resolved_db_path.parent / "session_traces")
    )
    return Settings(
        app_host=os.getenv("APP_HOST", "127.0.0.1").strip(),
        app_port=_as_int(os.getenv("APP_PORT"), 8003),
        transport_mode=transport_mode,
        fdc_base_url=os.getenv("FDC_BASE_URL", "http://127.0.0.1:8001").strip().rstrip("/"),
        yms_base_url=os.getenv("YMS_BASE_URL", "http://127.0.0.1:8002").strip().rstrip("/"),
        a2a_timeout_sec=_as_float(os.getenv("A2A_TIMEOUT_SEC"), 5.0),
        supervisor_db_path=resolved_db_path,
        snapshot_fixtures_path=_resolve_path(
            os.getenv("SNAPSHOT_FIXTURES_PATH"),
            "data/snapshots/a2a_recorded_fixtures.jsonl",
        ),
        agent_mesh_path=_resolve_path(os.getenv("AGENT_MESH_PATH"), "config/agent_mesh.json"),
        ocap_kb_path=_resolve_path(
            os.getenv("OCAP_KB_PATH"),
            "config/ocap_and_arbitration_kb.jsonl"
            if (BASE_DIR / "config" / "ocap_and_arbitration_kb.jsonl").is_file()
            else "data/ocap_and_arbitration_kb.jsonl",
        ),
        benchmark_summary_path=_resolve_path(
            os.getenv("BENCHMARK_SUMMARY_PATH"),
            "logs/benchmark_summary.json",
        ),
        frontend_dist_dir=_resolve_path(os.getenv("FRONTEND_DIST_DIR"), "frontend/dist"),
        deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
        deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").strip().rstrip("/"),
        deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip(),
        daily_llm_quota=_as_int(os.getenv("DAILY_LLM_QUOTA"), 300),
        supervisor_approver_key=os.getenv("SUPERVISOR_APPROVER_KEY", "").strip(),
        supervisor_admin_key=os.getenv("SUPERVISOR_ADMIN_KEY", "").strip(),
        demo_protect_delete=_as_bool(os.getenv("DEMO_PROTECT_DELETE"), False),
        rss_budget_mb=_as_float(os.getenv("RSS_BUDGET_MB"), 128.0),
        container_mem_limit_mb=_as_float(os.getenv("CONTAINER_MEM_LIMIT_MB"), 256.0),
        max_json_body_bytes=max(1024, _as_int(os.getenv("MAX_JSON_BODY_BYTES"), 4 * 1024 * 1024)),
        sqlite_storage_budget_mb=max(1.0, _as_float(os.getenv("SQLITE_STORAGE_BUDGET_MB"), 64.0)),
        spill_dir=resolved_spill_dir,
        spill_enabled=_as_bool(os.getenv("SPILL_ENABLED"), True),
        spill_max_inline_tokens=max(64, _as_int(os.getenv("SPILL_MAX_INLINE_TOKENS"), 1200)),
        spill_ttl_sec=max(60, _as_int(os.getenv("SPILL_TTL_SEC"), 86400)),
        spill_max_total_bytes=max(64 * 1024, _as_int(os.getenv("SPILL_MAX_TOTAL_BYTES"), 32 * 1024 * 1024)),
        session_trace_dir=resolved_trace_dir,
        session_trace_enabled=_as_bool(os.getenv("SESSION_TRACE_ENABLED"), True),
        session_trace_ttl_sec=max(60, _as_int(os.getenv("SESSION_TRACE_TTL_SEC"), 7 * 86400)),
        session_trace_max_total_bytes=max(
            64 * 1024,
            _as_int(os.getenv("SESSION_TRACE_MAX_TOTAL_BYTES"), 32 * 1024 * 1024),
        ),
    )
