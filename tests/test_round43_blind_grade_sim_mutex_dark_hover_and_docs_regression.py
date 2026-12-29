"""Persistent 5-category regression tests for Round 43 (FAB-67, FAB-68).

Covers:
1. Happy Path: grade_sim_incident evaluates confounder_falsified before overall_pass and passes
   with confounder_falsified=True & overall_pass=True when the expected confounder is excluded.
2. Boundary & Hygiene:
   - grade_sim_incident safely handles missing/incomplete expected_confounder dicts and clean
     non-listed exclusion without raising KeyError.
   - README.md and docs/eval_benchmark.md stay synced to >=319 passed with zero stale 299 counts
     and document Round 41-43 fixes.
3. Negative & Misuse: When an expected confounder is erroneously listed in secondary_roots or
   mistakenly quarantined, confounder_falsified=False forces overall_pass=False with accurate
   diagnostic text (never falsely returning overall_pass=True or "已证伪排除").
4. Frontend-Backend Contract:
   - SimInjectorModal mutually excludes inject/reset via `busy || resetBusy` and resets loading
     flags on modal close.
   - All frontend JSX components pair every light-shade `hover:bg-{color}-{50|100|200}` class
     with a companion `dark:hover:bg-*` class so default dark theme never suffers zero-contrast
     light-on-light hover flashes.
5. Write -> Read-Back Closure: End-to-end HTTP `/api/sim/inject` -> SQLite incident persist ->
   `/api/sim/scenarios/{sim_id}/grade/{incident_id}` verifies both failing confounder-as-secondary
   (`overall_pass=False`) and passing confounder-falsified (`overall_pass=True`), followed by
   `/api/sim/reset` read-back cleanup.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import pytest

from app.db.sqlite_store import get_sqlite_store
from app.sim import coupled_injector
from tests.test_coupled_sim_injector_regression import _MockThreeServiceHttpClient

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_confounder_sim_rec(sim_id: str = "SIM-R43-CONF") -> Dict[str, Any]:
    return {
        "sim_id": sim_id,
        "lot_id": f"LOT-{sim_id}",
        "sealed_ground_truth": {
            "expected_abstain": False,
            "expected_roots": [
                {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
            ],
            "expected_quarantine_chamber": None,
            "expected_confounder": {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-02",
                "chamber_id": "CH-A",
            },
            "expected_blast_lot_ids": [f"LOT-{sim_id}"],
        },
        "provenance": {"seed": 20261229},
    }


# ---------------- Category 1: Happy Path — Confounder Properly Falsified -> overall_pass=True ----------------


def test_round43_happy_path_blind_grade_confounder_falsified_and_overall_pass() -> None:
    sim_rec = _make_confounder_sim_rec()
    inc_rec = {
        "incident_id": "INC-R43-PASS",
        "transport_mode": "live",
        "status": "awaiting_hitl",
        "quarantined_chamber": None,
        "arbitration": {
            "status": "resolved",
            "primary_root": {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
            "secondary_roots": [],
            "falsified_suspects": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-A"}],
        },
        "blast_radius": {"hold_lots": [{"lot_id": "LOT-SIM-R43-CONF"}]},
    }

    grade = coupled_injector.grade_sim_incident(sim_rec, inc_rec)
    assert grade["ok"] is True
    assert grade["root_hit"] is True
    assert grade["quarantine_match"] is True
    assert grade["zero_false_quarantine"] is True
    assert grade["confounder_falsified"] is True
    assert grade["overall_pass"] is True

    conf_chk = next((c for c in grade["checks"] if c["key"] == "confounder_falsified"), None)
    assert conf_chk is not None
    assert conf_chk["passed"] is True
    assert "已证伪排除 ETCH-02:CH-A" in conf_chk["actual"]


# ---------------- Category 2: Boundary & Hygiene — Edge Inputs & 319 Docs Baseline Sync ----------------


def test_round43_boundary_confounder_edge_cases() -> None:
    # 1) Missing or malformed expected_confounder must not raise KeyError and defaults confounder_falsified=True
    for bad_conf in (None, {}, {"tool_id": "ETCH-02"}):
        sim_rec = _make_confounder_sim_rec("SIM-R43-EDGE")
        sim_rec["sealed_ground_truth"]["expected_confounder"] = bad_conf
        inc_rec = {
            "incident_id": "INC-R43-EDGE",
            "transport_mode": "live",
            "status": "awaiting_hitl",
            "quarantined_chamber": None,
            "arbitration": {
                "status": "resolved",
                "primary_root": {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
                "secondary_roots": [],
            },
            "blast_radius": {"hold_lots": [{"lot_id": "LOT-SIM-R43-EDGE"}]},
        }
        grade = coupled_injector.grade_sim_incident(sim_rec, inc_rec)
        assert grade["confounder_falsified"] is True
        assert grade["overall_pass"] is True
        assert all(c["key"] != "confounder_falsified" for c in grade["checks"])

    # 2) Confounder absent from both actual_root_keys and falsified_suspects still passes with "未误指认"
    sim_rec2 = _make_confounder_sim_rec("SIM-R43-CLEAN")
    inc_rec2 = {
        "incident_id": "INC-R43-CLEAN",
        "transport_mode": "live",
        "status": "awaiting_hitl",
        "quarantined_chamber": None,
        "arbitration": {
            "status": "resolved",
            "primary_root": {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
            "secondary_roots": [],
            "falsified_suspects": [],
        },
        "blast_radius": {"hold_lots": [{"lot_id": "LOT-SIM-R43-CLEAN"}]},
    }
    grade2 = coupled_injector.grade_sim_incident(sim_rec2, inc_rec2)
    assert grade2["confounder_falsified"] is True
    assert grade2["overall_pass"] is True
    conf_chk = next(c for c in grade2["checks"] if c["key"] == "confounder_falsified")
    assert conf_chk["passed"] is True
    assert conf_chk["actual"] == "未误指认 ETCH-02:CH-A"


def test_round43_docs_baseline_319_sync_and_hygiene() -> None:
    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")

    m_rm = re.search(r"(\d+)\s*项", readme_doc)
    m_ev = re.search(r"`(\d+)\s+passed`", eval_doc)
    assert m_rm is not None and m_ev is not None
    rm_cnt = int(m_rm.group(1))
    ev_cnt = int(m_ev.group(1))
    assert rm_cnt >= 319, f"README.md baseline {rm_cnt} lags behind 319"
    assert ev_cnt >= 319, f"docs/eval_benchmark.md baseline {ev_cnt} lags behind 319"
    assert rm_cnt == ev_cnt, f"README ({rm_cnt}) != eval_benchmark ({ev_cnt})"
    assert "299 项" not in readme_doc
    assert "299 passed" not in eval_doc

    for token in (
        "_node_normal_finish",
        "_secure_str_equal()",
        "_build_warm_start_hints()",
        "_safe_rollback()",
        "confounder_falsified",
        "dark:hover:bg-",
    ):
        assert token in readme_doc, f"README.md missing Round 41-43 token '{token}'"
        assert token in eval_doc, f"docs/eval_benchmark.md missing Round 41-43 token '{token}'"


# ---------------- Category 3: Negative & Misuse — Confounder Misidentified Fails overall_pass ----------------


def test_round43_negative_confounder_in_secondary_or_quarantined_fails_overall_pass() -> None:
    sim_rec = _make_confounder_sim_rec("SIM-R43-NEG")

    # Case A: Primary root matches & quarantine is None, BUT confounder leaked into secondary_roots
    inc_secondary_leak = {
        "incident_id": "INC-R43-SEC-LEAK",
        "transport_mode": "live",
        "status": "awaiting_hitl",
        "quarantined_chamber": None,
        "arbitration": {
            "status": "resolved",
            "primary_root": {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
            "secondary_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-A"}],
            "falsified_suspects": [],
        },
        "blast_radius": {"hold_lots": [{"lot_id": "LOT-SIM-R43-NEG"}]},
    }
    g_sec = coupled_injector.grade_sim_incident(sim_rec, inc_secondary_leak)
    assert g_sec["root_hit"] is True
    assert g_sec["quarantine_match"] is True
    assert g_sec["zero_false_quarantine"] is True
    assert g_sec["confounder_falsified"] is False
    assert g_sec["overall_pass"] is False, "overall_pass MUST be False when confounder_falsified fails"
    chk_sec = next(c for c in g_sec["checks"] if c["key"] == "confounder_falsified")
    assert chk_sec["passed"] is False
    assert "误指认 ETCH-02:CH-A" in chk_sec["actual"]

    # Case B: Confounder was mistakenly quarantined (even though listed in falsified_suspects)
    inc_quar_leak = {
        "incident_id": "INC-R43-QUAR-LEAK",
        "transport_mode": "live",
        "status": "awaiting_hitl",
        "quarantined_chamber": "ETCH-02:CH-A",
        "arbitration": {
            "status": "resolved",
            "primary_root": {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
            "secondary_roots": [],
            "falsified_suspects": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-A"}],
        },
        "blast_radius": {"hold_lots": [{"lot_id": "LOT-SIM-R43-NEG"}]},
    }
    g_quar = coupled_injector.grade_sim_incident(sim_rec, inc_quar_leak)
    assert g_quar["confounder_falsified"] is False
    assert g_quar["overall_pass"] is False
    chk_quar = next(c for c in g_quar["checks"] if c["key"] == "confounder_falsified")
    assert chk_quar["passed"] is False
    assert "误停腔 ETCH-02:CH-A" in chk_quar["actual"]
    assert "已证伪排除" not in chk_quar["actual"]

    # Case C: Confounder both misidentified in secondary_roots AND quarantined
    inc_both = {
        "incident_id": "INC-R43-BOTH",
        "transport_mode": "live",
        "status": "awaiting_hitl",
        "quarantined_chamber": "ETCH-02:CH-A",
        "arbitration": {
            "status": "resolved",
            "primary_root": {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
            "secondary_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-A"}],
            "falsified_suspects": [],
        },
        "blast_radius": {"hold_lots": [{"lot_id": "LOT-SIM-R43-NEG"}]},
    }
    g_both = coupled_injector.grade_sim_incident(sim_rec, inc_both)
    assert g_both["confounder_falsified"] is False
    assert g_both["overall_pass"] is False
    chk_both = next(c for c in g_both["checks"] if c["key"] == "confounder_falsified")
    assert chk_both["passed"] is False
    assert "误指认并停腔 ETCH-02:CH-A" in chk_both["actual"]


# ---------------- Category 4: Frontend Contract — Sim Modal Mutex & Zero Light-Hover Dark Gaps ----------------


_LIGHT_HOVER_BG_RE = re.compile(
    r"(?<![A-Za-z0-9_:-])hover:bg-(?:white|slate|gray|zinc|neutral|stone|red|rose|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink)-(?:50|100|200)(?:/\d+)?\b"
)


def _find_missing_dark_hover_classes(jsx_path: Path) -> List[str]:
    """Find quoted class strings that use a light-shade `hover:bg-*-50/100/200` without `dark:hover:bg-`."""
    offenders: List[str] = []
    for lineno, line in enumerate(jsx_path.read_text(encoding="utf-8").splitlines(), start=1):
        # Scan each double-quoted or template string segment on the line
        for m in re.finditer(r'"([^"]*)"|`([^`]*)`', line):
            seg = m.group(1) if m.group(1) is not None else (m.group(2) or "")
            if _LIGHT_HOVER_BG_RE.search(seg) and "dark:hover:bg-" not in seg:
                offenders.append(f"{jsx_path.name}:L{lineno}: {seg.strip()[:120]}")
    return offenders


def test_round43_frontend_contract_sim_modal_mutex_and_zero_missing_dark_hover() -> None:
    comp_dir = REPO_ROOT / "frontend" / "src" / "components"
    modal_src = (comp_dir / "SimInjectorModal.jsx").read_text(encoding="utf-8")

    # FAB-67: SimInjectorModal enforces busy || resetBusy mutual exclusion on both handlers & buttons + close reset
    assert modal_src.count("if (busy || resetBusy) return;") >= 2
    assert "disabled={busy || resetBusy}" in modal_src
    assert 'disabled={busy || resetBusy || (injectMode === "custom" && !activeTpl)}' in modal_src
    assert "setBusy(false);" in modal_src and "setResetBusy(false);" in modal_src

    # FAB-68: Zero missing dark:hover:bg-* across all JSX components and App.jsx
    jsx_files = sorted(comp_dir.glob("*.jsx")) + [REPO_ROOT / "frontend" / "src" / "App.jsx"]
    assert len(jsx_files) >= 8
    all_offenders: List[str] = []
    for jsx in jsx_files:
        all_offenders.extend(_find_missing_dark_hover_classes(jsx))
    assert all_offenders == [], f"Found light hover:bg-* without dark:hover:bg-*:\n" + "\n".join(all_offenders)


# ---------------- Category 5: Write -> Read-Back Closure — HTTP Inject -> Grade Fail/Pass -> Reset ----------------


def test_round43_write_readback_sim_inject_grade_confounder_fail_vs_pass_closure(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_http = _MockThreeServiceHttpClient()
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: mock_http)

    r_inj = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={
            "template_id": "conflict_a_confounder",
            "confounder_chamber": "ETCH-02:CH-A",
            "affected_lot_count": 3,
            "seed": 430043,
        },
    )
    assert r_inj.status_code == 200, r_inj.text
    inj = r_inj.json()
    sim_id = inj["sim_id"]
    lot_id = inj["lot_id"]

    store = get_sqlite_store()

    # 1) Persist an incident that hits primary CMP-01:PLATEN-2 but leaks confounder ETCH-02:CH-A into secondary_roots
    store.create_or_replace_incident(
        {
            "incident_id": "INC-R43-HTTP-FAIL",
            "scenario_id": sim_id,
            "lot_id": lot_id,
            "wafer_id": inj["wafer_id"],
            "defect_pattern": "Scratch",
            "transport_mode": "live",
            "version": 1,
            "status": "awaiting_hitl",
            "hitl_status": "pending",
            "joint_confidence": 0.91,
            "quarantined_chamber": None,
            "is_simulated": True,
            "arbitration": {
                "status": "resolved",
                "primary_root": {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
                "secondary_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-A"}],
                "falsified_suspects": [],
            },
            "blast_radius": {"hold_lots": [{"lot_id": lot_id}]},
        }
    )
    r_grade_fail = api_client.get(f"/api/sim/scenarios/{sim_id}/grade/INC-R43-HTTP-FAIL")
    assert r_grade_fail.status_code == 200, r_grade_fail.text
    g_fail = r_grade_fail.json()
    assert g_fail["root_hit"] is True
    assert g_fail["confounder_falsified"] is False
    assert g_fail["overall_pass"] is False

    # 2) Persist an incident that cleanly falsifies ETCH-02:CH-A -> read-back grade passes
    store.create_or_replace_incident(
        {
            "incident_id": "INC-R43-HTTP-PASS",
            "scenario_id": sim_id,
            "lot_id": lot_id,
            "wafer_id": inj["wafer_id"],
            "defect_pattern": "Scratch",
            "transport_mode": "live",
            "version": 1,
            "status": "awaiting_hitl",
            "hitl_status": "pending",
            "joint_confidence": 0.96,
            "quarantined_chamber": None,
            "is_simulated": True,
            "arbitration": {
                "status": "resolved",
                "primary_root": {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
                "secondary_roots": [],
                "falsified_suspects": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-A"}],
            },
            "blast_radius": {"hold_lots": [{"lot_id": lot_id}]},
        }
    )
    r_grade_pass = api_client.get(f"/api/sim/scenarios/{sim_id}/grade/INC-R43-HTTP-PASS")
    assert r_grade_pass.status_code == 200, r_grade_pass.text
    g_pass = r_grade_pass.json()
    assert g_pass["root_hit"] is True
    assert g_pass["confounder_falsified"] is True
    assert g_pass["overall_pass"] is True

    # 3) Reset sandbox & read-back empty state
    r_reset = api_client.delete("/api/sim/reset", headers={"X-Role": "approver"})
    assert r_reset.status_code == 200
    assert api_client.get("/api/sim/scenarios").json()["count"] == 0
