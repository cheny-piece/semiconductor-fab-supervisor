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


def get_process_rss_mb() -> float:
    """Zero-third-party-dependency cross-platform resident memory (RSS) reader in MB."""
    if sys.platform.startswith("win"):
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
        if ok:
            return round(float(counters.WorkingSetSize) / (1024.0 * 1024.0), 2)

    status_file = Path("/proc/self/status")
    if status_file.is_file():
        try:
            for line in status_file.read_text(encoding="utf-8").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return round(float(parts[1]) / 1024.0, 2)
        except OSError:
            pass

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


def get_settings() -> Settings:
    """Read current environment settings dynamically (safe with pytest monkeypatch)."""
    raw_mode = os.getenv("TRANSPORT_MODE", "snapshot").strip().lower()
    transport_mode = "live" if raw_mode == "live" else "snapshot"
    raw_db = os.getenv("SUPERVISOR_DB_PATH") or os.getenv("SQLITE_PATH")
    return Settings(
        app_host=os.getenv("APP_HOST", "127.0.0.1").strip(),
        app_port=_as_int(os.getenv("APP_PORT"), 8003),
        transport_mode=transport_mode,
        fdc_base_url=os.getenv("FDC_BASE_URL", "http://127.0.0.1:8001").strip().rstrip("/"),
        yms_base_url=os.getenv("YMS_BASE_URL", "http://127.0.0.1:8002").strip().rstrip("/"),
        a2a_timeout_sec=_as_float(os.getenv("A2A_TIMEOUT_SEC"), 5.0),
        supervisor_db_path=_resolve_path(raw_db, "data/supervisor.db"),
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
    )
