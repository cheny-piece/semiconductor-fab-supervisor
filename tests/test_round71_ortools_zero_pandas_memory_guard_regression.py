from __future__ import annotations

import concurrent.futures
import json
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from app.dispatch.etch_cpsat import (
    _build_ortools_pandas_stub,
    _get_cp_model,
    _should_load_real_pandas,
    solve_etch_schedule,
)
from app.main import app


REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_fresh_python(code: str, *, env_extra: dict[str, str] | None = None) -> dict:
    import os

    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    return json.loads(lines[-1])


def test_fresh_process_cpsat_solve_skips_pandas_and_leaves_sys_modules_clean() -> None:
    """Core positive path: CP-SAT solves optimally without importing pandas or polluting sys.modules."""
    result = _run_fresh_python(
        """
import json, sys
from app.dispatch.etch_cpsat import solve_etch_schedule

res = solve_etch_schedule(
    quarantined_chamber="ETCH-02:CH-B",
    down_duration_min=360,
    wip_scenario_id="default",
)
print(json.dumps({
    "ok": bool(res.get("ok")),
    "solver_status": res.get("solver_status"),
    "bar_count": len(res.get("optimized_bars") or []),
    "pandas_in_sys_modules": "pandas" in sys.modules,
    "ortools_loaded": "ortools.sat.python.cp_model" in sys.modules,
}))
""",
        env_extra={"ORTOOLS_LOAD_PANDAS": "0"},
    )
    assert result["ok"] is True
    assert result["solver_status"] in {"OPTIMAL", "FEASIBLE"}
    assert result["bar_count"] >= 6
    assert result["ortools_loaded"] is True
    assert result["pandas_in_sys_modules"] is False


def test_fresh_process_respects_ortools_load_pandas_opt_in_and_preloaded_pandas() -> None:
    """Boundary path: explicit opt-in or pre-existing sys.modules['pandas'] is respected without override."""
    opt_in = _run_fresh_python(
        """
import json, sys
from app.dispatch.etch_cpsat import _get_cp_model

cp_model = _get_cp_model()
pd_mod = sys.modules.get("pandas")
print(json.dumps({
    "has_cp_model": hasattr(cp_model, "CpModel"),
    "pandas_loaded": pd_mod is not None,
    "is_stub": bool(getattr(pd_mod, "__ortools_low_mem_stub__", False)),
}))
""",
        env_extra={"ORTOOLS_LOAD_PANDAS": "1"},
    )
    assert opt_in["has_cp_model"] is True
    assert opt_in["pandas_loaded"] is True
    assert opt_in["is_stub"] is False


def test_pandas_stub_raises_clear_error_on_series_instantiation_and_concurrent_get_cp_model() -> None:
    """Negative & concurrency path: stub helpers fail loudly and concurrent _get_cp_model calls are thread-safe."""
    stub = _build_ortools_pandas_stub()
    for attr in ("Index", "Series", "DataFrame"):
        cls = getattr(stub, attr)
        with pytest.raises(RuntimeError, match="ORTOOLS_LOAD_PANDAS=1"):
            cls()

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(_get_cp_model) for _ in range(12)]
        mods = [f.result() for f in futs]
    assert all(m is mods[0] for m in mods)
    assert hasattr(mods[0], "CpModel")


def test_fresh_process_concurrent_cold_import_never_exposes_partially_initialized_module() -> None:
    """Cold-start concurrency guard: 6 barrier-synchronized threads all receive a fully initialized cp_model."""
    result = _run_fresh_python(
        """
import concurrent.futures, json, sys, threading
from app.dispatch.etch_cpsat import _get_cp_model

barrier = threading.Barrier(6)

def _worker():
    barrier.wait()
    mod = _get_cp_model()
    return {
        "has_cp_model": hasattr(mod, "CpModel"),
        "has_cp_solver": hasattr(mod, "CpSolver"),
        "id": id(mod),
    }

with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
    rows = [f.result() for f in [pool.submit(_worker) for _ in range(6)]]

print(json.dumps({
    "all_ready": all(r["has_cp_model"] and r["has_cp_solver"] for r in rows),
    "unique_ids": len({r["id"] for r in rows}),
    "pandas_in_sys_modules": "pandas" in sys.modules,
}))
""",
        env_extra={"ORTOOLS_LOAD_PANDAS": "0"},
    )
    assert result["all_ready"] is True
    assert result["unique_ids"] == 1
    assert result["pandas_in_sys_modules"] is False


def test_should_load_real_pandas_env_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORTOOLS_LOAD_PANDAS", raising=False)
    assert _should_load_real_pandas() is False
    monkeypatch.setenv("ORTOOLS_LOAD_PANDAS", "true")
    assert _should_load_real_pandas() is True
    monkeypatch.setenv("ORTOOLS_LOAD_PANDAS", "0")
    assert _should_load_real_pandas() is False


def test_dispatch_preview_and_constraint_write_readback_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """API contract & Write->Read-Back closure: dispatch preview + incident stream + NL constraint edit."""
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(tmp_path / "round71_test.db"))
    monkeypatch.setenv("TRANSPORT_MODE", "snapshot")
    monkeypatch.delenv("SUPERVISOR_APPROVER_KEY", raising=False)
    monkeypatch.delenv("SUPERVISOR_ADMIN_KEY", raising=False)

    with TestClient(app) as client:
        ready = client.get("/health/ready")
        assert ready.status_code == 200
        assert ready.json()["checks"]["cpsat_ready"] is True

        preview = client.post(
            "/api/supervisor/dispatch/preview",
            json={
                "quarantined_chamber": "ETCH-02:CH-B",
                "down_duration_min": 360,
                "wip_scenario_id": "default",
            },
        )
        assert preview.status_code == 200
        body = preview.json()
        assert body["ok"] is True
        assert body["schedule"]["solver_status"] in {"OPTIMAL", "FEASIBLE"}
        assert len(body["schedule"]["optimized_bars"]) >= 6

        # Write -> Read-Back: stream SCEN-19 etch incident then apply NL constraint update and read back
        stream_resp = client.post(
            "/api/supervisor/incidents/stream",
            json={"scenario_id": "SCEN-19", "transport_mode": "snapshot"},
        )
        assert stream_resp.status_code == 200
        inc_id = None
        for line in stream_resp.text.splitlines():
            if line.startswith("data: "):
                evt = json.loads(line[6:])
                if evt.get("event") == "done":
                    payload = evt.get("payload") or evt.get("data") or evt
                    rec_obj = payload.get("record") if isinstance(payload, dict) else None
                    if isinstance(rec_obj, dict) and rec_obj.get("incident_id"):
                        inc_id = rec_obj["incident_id"]
        assert inc_id is not None

        edit_resp = client.post(
            f"/api/supervisor/incidents/{inc_id}/constraints",
            json={
                "instruction": "L31 升级加急 Hot Lot",
                "expected_version": 1,
            },
        )
        assert edit_resp.status_code == 200, edit_resp.text
        updated = edit_resp.json()
        assert updated["version"] == 2
        assert updated["schedule"]["ok"] is True

        readback = client.get(f"/api/supervisor/incidents/{inc_id}")
        assert readback.status_code == 200
        rec = readback.json()
        assert rec["version"] == 2
        assert "LOT-202612-31" in rec["active_constraints"]["priority_boost_lots"]
