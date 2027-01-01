from __future__ import annotations

import copy
import functools
import json
import math
import os
import re
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

_CP_MODEL_IMPORT_LOCK = threading.Lock()
_CP_MODEL_MODULE: Any | None = None


def _build_ortools_pandas_stub() -> types.ModuleType:
    """Minimal pandas stub satisfying ortools.sat.python.cp_model import-time type annotations.

    OR-Tools 9.x unconditionally executes `import pandas as pd` at module import time solely for
    optional `*_series` helpers that Fab dispatch never invokes. Avoiding the eager ~45-85 MiB
    pandas + Cython `.so` load keeps the 2 GiB ECS 3-service mesh within its 450 MiB memory budget.
    """
    stub = types.ModuleType("pandas")

    def _raise_disabled(cls_name: str) -> Any:
        raise RuntimeError(
            f"pandas.{cls_name} is disabled by OR-Tools low-memory guard; "
            "set ORTOOLS_LOAD_PANDAS=1 if pandas Series helpers are required."
        )

    class _StubIndex:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            _raise_disabled("Index")

    class _StubSeries:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            _raise_disabled("Series")

    class _StubDataFrame:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            _raise_disabled("DataFrame")

    stub.Index = _StubIndex  # type: ignore[attr-defined]
    stub.Series = _StubSeries  # type: ignore[attr-defined]
    stub.DataFrame = _StubDataFrame  # type: ignore[attr-defined]
    stub.__ortools_low_mem_stub__ = True  # type: ignore[attr-defined]
    return stub


def _should_load_real_pandas() -> bool:
    raw = (os.getenv("ORTOOLS_LOAD_PANDAS") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _get_cp_model() -> Any:
    """Lazily import OR-Tools CP-SAT without pulling unused pandas into 2 GiB ECS RSS."""
    global _CP_MODEL_MODULE
    ready = _CP_MODEL_MODULE
    if ready is not None and sys.modules.get("ortools.sat.python.cp_model") is ready:
        return ready

    with _CP_MODEL_IMPORT_LOCK:
        ready = _CP_MODEL_MODULE
        if ready is not None and sys.modules.get("ortools.sat.python.cp_model") is ready:
            return ready

        injected_stub: types.ModuleType | None = None
        if "pandas" not in sys.modules and not _should_load_real_pandas():
            injected_stub = _build_ortools_pandas_stub()
            sys.modules["pandas"] = injected_stub
        try:
            from ortools.sat.python import cp_model
        finally:
            if injected_stub is not None and sys.modules.get("pandas") is injected_stub:
                sys.modules.pop("pandas", None)

        _CP_MODEL_MODULE = cp_model
        try:
            from app.config import reclaim_cold_working_set

            reclaim_cold_working_set(60.0)
        except Exception:
            pass
        return cp_model


CHAMBER_IDS: list[str] = [
    "ETCH-01:CH-A",
    "ETCH-01:CH-B",
    "ETCH-02:CH-A",
    "ETCH-02:CH-B",
    "ETCH-03:CH-A",
    "ETCH-03:CH-B",
]

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CLUSTER_CONFIG_PATH = _REPO_ROOT / "config" / "etch_cluster_smt2020.json"
_CANONICAL_WIP_PATH = _REPO_ROOT / "config" / "etch_wip_scenarios.json"
_LEGACY_WIP_SCENARIOS_PATH = _REPO_ROOT / "data" / "wip_queues" / "etch_wip_scenarios.json"
_WIP_SCENARIOS_PATH = _CANONICAL_WIP_PATH if _CANONICAL_WIP_PATH.is_file() else _LEGACY_WIP_SCENARIOS_PATH

_CACHE_LOCK = threading.Lock()
_SOLVE_LOCK = threading.Lock()
_CLUSTER_CACHE: dict[str, Any] | None = None
_WIP_CACHE: dict[str, Any] | None = None

_PRIORITY_ORDER = {"SuperHot": 0, "Hot": 1, "Normal": 2}
_DEFAULT_OHT_CFG: dict[str, int] = {
    "same_chamber": 0,
    "same_tool_swap": 5,
    "cross_tool_oht": 10,
}
_PRIMARY_SOLVE_TIMEOUT_S = 0.085
_FALLBACK_SOLVE_TIMEOUT_S = 0.35


def _solve_cpsat_with_bounded_retry(cp_model: Any, model: Any, solver: Any) -> tuple[int, bool]:
    """Run primary bounded solve and perform one bounded extended retry if CP-SAT returns UNKNOWN (timeout)."""
    solver.parameters.max_time_in_seconds = float(_PRIMARY_SOLVE_TIMEOUT_S)
    status_code = solver.Solve(model)
    if (
        status_code == cp_model.UNKNOWN
        and float(_FALLBACK_SOLVE_TIMEOUT_S) > float(_PRIMARY_SOLVE_TIMEOUT_S)
    ):
        solver.parameters.max_time_in_seconds = float(_FALLBACK_SOLVE_TIMEOUT_S)
        solver.parameters.relative_gap_limit = 0.08
        solver.parameters.absolute_gap_limit = 1500
        status_code = solver.Solve(model)
        return status_code, True
    return status_code, False


def load_etch_cluster_config() -> dict[str, Any]:
    global _CLUSTER_CACHE
    if _CLUSTER_CACHE is None:
        with _CACHE_LOCK:
            if _CLUSTER_CACHE is None:
                with _CLUSTER_CONFIG_PATH.open("r", encoding="utf-8") as fh:
                    _CLUSTER_CACHE = json.load(fh)
    return _CLUSTER_CACHE


def load_wip_data() -> dict[str, Any]:
    global _WIP_CACHE
    if _WIP_CACHE is None:
        with _CACHE_LOCK:
            if _WIP_CACHE is None:
                target_path = (
                    _CANONICAL_WIP_PATH
                    if _CANONICAL_WIP_PATH.is_file()
                    else _LEGACY_WIP_SCENARIOS_PATH
                )
                with target_path.open("r", encoding="utf-8") as fh:
                    _WIP_CACHE = json.load(fh)
    return _WIP_CACHE


def list_wip_scenarios() -> list[dict[str, Any]]:
    """Return metadata for available 3-tier WIP load scenarios without importing OR-Tools."""
    data = load_wip_data()
    scenarios = data.get("scenarios") or {}
    out: list[dict[str, Any]] = []
    for sid, meta in scenarios.items():
        if not isinstance(meta, dict):
            continue
        lots = meta.get("lots") or []
        q_count = sum(1 for item in lots if item.get("q_time_limit_min") is not None)
        out.append(
            {
                "scenario_id": str(meta.get("scenario_id") or sid),
                "label": str(meta.get("label") or sid),
                "description": str(meta.get("description") or ""),
                "lot_count": int(meta.get("lot_count") or len(lots)),
                "q_time_lot_count": q_count,
                "concurrent_down_candidates": list(meta.get("concurrent_down_candidates") or []),
                "concurrent_down_duration_min": int(meta.get("concurrent_down_duration_min") or 0),
            }
        )
    return out


def load_wip_scenario(wip_scenario_id: str = "default") -> list[dict[str, Any]]:
    data = load_wip_data()
    scenarios = data.get("scenarios", {})
    chosen = scenarios.get(wip_scenario_id) or scenarios.get("default")
    if not chosen:
        raise ValueError(f"WIP scenario '{wip_scenario_id}' not found.")
    return copy.deepcopy(chosen["lots"])


def normalize_chamber_id(raw: str | None) -> str | None:
    if not raw:
        return None
    text = raw.strip().upper().replace("/", ":")
    m = re.match(r"^(?:ETCH-?0?([123])|E0?([123]))\s*[:\-\s]\s*CH-?([AB])$", text)
    if m:
        tool_num = m.group(1) or m.group(2)
        sub_ch = m.group(3)
        cand = f"ETCH-0{tool_num}:CH-{sub_ch}"
        return cand if cand in CHAMBER_IDS else None
    return text if text in CHAMBER_IDS else None


def _oht_transfer_min(
    initial_chamber: str | None,
    target_chamber: str,
    oht_cfg: dict[str, int] | None = None,
) -> int:
    cfg = oht_cfg or _DEFAULT_OHT_CFG
    if not initial_chamber or initial_chamber == target_chamber:
        return int(cfg.get("same_chamber", 0))
    init_tool = initial_chamber.split(":", 1)[0]
    tgt_tool = target_chamber.split(":", 1)[0]
    if init_tool == tgt_tool:
        return int(cfg.get("same_tool_swap", 5))
    return int(cfg.get("cross_tool_oht", 10))


def _boost_priority(priority: str) -> str:
    if priority == "Normal":
        return "Hot"
    if priority == "Hot":
        return "SuperHot"
    return "SuperHot"


def _build_blocked_windows(
    quarantined_chamber: str | None,
    down_duration_min: int,
    pm_windows: list[dict[str, Any]],
    temp_banned_chambers: list[str],
    horizon_min: int,
    secondary_quarantined_chamber: str | None = None,
    secondary_down_duration_min: int = 0,
) -> list[dict[str, Any]]:
    blocked: list[dict[str, Any]] = []
    if quarantined_chamber and quarantined_chamber in CHAMBER_IDS and down_duration_min > 0:
        end_d = min(max(1, int(down_duration_min)), horizon_min)
        blocked.append(
            {
                "chamber_id": quarantined_chamber,
                "start_min": 0,
                "end_min": end_d,
                "duration_min": end_d,
                "kind": "quarantine",
                "label": f"故障停腔检修 ({end_d}m)",
            }
        )

    if (
        secondary_quarantined_chamber
        and secondary_quarantined_chamber in CHAMBER_IDS
        and secondary_quarantined_chamber != quarantined_chamber
        and secondary_down_duration_min > 0
    ):
        end_d2 = min(max(1, int(secondary_down_duration_min)), horizon_min)
        blocked.append(
            {
                "chamber_id": secondary_quarantined_chamber,
                "start_min": 0,
                "end_min": end_d2,
                "duration_min": end_d2,
                "kind": "concurrent_down",
                "label": f"并发故障停腔 ({end_d2}m)",
            }
        )

    for pm in pm_windows:
        ch = normalize_chamber_id(str(pm.get("chamber_id", "")))
        if not ch:
            continue
        s_min = max(0, min(int(pm.get("start_min", 0)), horizon_min - 1))
        e_min = max(s_min + 1, min(int(pm.get("end_min", s_min + 60)), horizon_min))
        reason = str(pm.get("reason") or "PM保养")
        blocked.append(
            {
                "chamber_id": ch,
                "start_min": s_min,
                "end_min": e_min,
                "duration_min": e_min - s_min,
                "kind": "pm",
                "label": f"{reason} ({s_min}~{e_min}m)",
            }
        )

    for ch_raw in temp_banned_chambers:
        ch = normalize_chamber_id(ch_raw)
        if not ch:
            continue
        blocked.append(
            {
                "chamber_id": ch,
                "start_min": 0,
                "end_min": horizon_min,
                "duration_min": horizon_min,
                "kind": "temp_ban",
                "label": "临时禁派封锁",
            }
        )
    return blocked


def _merge_blocked_spans_for_cpsat(
    blocked_windows: list[dict[str, Any]],
    banned_set: set[str],
    tick: int,
) -> dict[str, list[tuple[int, int]]]:
    """Merge overlapping/adjacent fixed blocked windows per chamber so AddNoOverlap never turns falsely INFEASIBLE."""
    raw_by_ch: dict[str, list[tuple[int, int]]] = {}
    for blk in blocked_windows:
        ch = blk["chamber_id"]
        if ch in banned_set:
            continue
        b_start = int(blk["start_min"]) // tick
        b_dur = int(blk["duration_min"]) // tick
        if b_dur > 0:
            raw_by_ch.setdefault(ch, []).append((b_start, b_start + b_dur))

    merged_by_ch: dict[str, list[tuple[int, int]]] = {}
    for ch, spans in raw_by_ch.items():
        spans.sort(key=lambda pair: (pair[0], pair[1]))
        merged: list[tuple[int, int]] = []
        for s_t, e_t in spans:
            if not merged or s_t > merged[-1][1]:
                merged.append((s_t, e_t))
            else:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e_t))
        merged_by_ch[ch] = merged
    return merged_by_ch


def _has_intervening_maintenance(
    chamber_blocks: list[dict[str, Any]],
    prev_end: int,
    curr_start: int,
) -> bool:
    for blk in chamber_blocks:
        if blk["start_min"] >= prev_end and blk["end_min"] <= curr_start:
            return True
    return False


def _earliest_chamber_slot(
    ch_ready_t: int,
    prev_rcp: str | None,
    rcp: str,
    dur: int,
    earliest_arrival: int,
    ch_blocks: list[dict[str, Any]],
    setup_matrix: dict[str, dict[str, int]],
) -> tuple[int, int]:
    """Return earliest (start_min, setup_min) on a chamber honoring setup clean and blocked windows."""
    setup_req = 0 if prev_rcp is None else int(setup_matrix[prev_rcp][rcp])
    cand_start = max(ch_ready_t + setup_req, earliest_arrival)
    if prev_rcp is not None and _has_intervening_maintenance(ch_blocks, ch_ready_t, cand_start):
        setup_req = 0
        cand_start = max(ch_ready_t, earliest_arrival)

    shifted = True
    while shifted:
        shifted = False
        eff_s = cand_start - setup_req
        eff_e = cand_start + dur
        for blk in ch_blocks:
            b_s, b_e = blk["start_min"], blk["end_min"]
            if eff_s < b_e and eff_e > b_s:
                cand_start = max(b_e, earliest_arrival)
                setup_req = 0
                shifted = True
                break
    return cand_start, setup_req


def _next_unblocked_time(ready_t: int, ch_blocks: list[dict[str, Any]]) -> int:
    t = ready_t
    changed = True
    while changed:
        changed = False
        for blk in ch_blocks:
            if blk["start_min"] <= t < blk["end_min"]:
                t = blk["end_min"]
                changed = True
                break
    return t


def _simulate_greedy_edd_baseline(
    lots: list[dict[str, Any]],
    eligible_by_lot: list[list[str]],
    blocked_windows: list[dict[str, Any]],
    setup_matrix: dict[str, dict[str, int]],
    priority_weights: dict[str, int],
    oht_cfg: dict[str, int],
) -> dict[str, Any]:
    """Event-driven industrial Greedy EDD rule-based fab dispatcher (myopic, zero lookahead)."""
    blocks_by_ch: dict[str, list[dict[str, Any]]] = {ch: [] for ch in CHAMBER_IDS}
    for blk in blocked_windows:
        blocks_by_ch[blk["chamber_id"]].append(blk)
    for ch in CHAMBER_IDS:
        blocks_by_ch[ch].sort(key=lambda b: (b["start_min"], b["end_min"]))

    ch_ready: dict[str, int] = {ch: 0 for ch in CHAMBER_IDS}
    ch_last_rcp: dict[str, str | None] = {ch: None for ch in CHAMBER_IDS}
    remaining = set(range(len(lots)))

    baseline_bars: list[dict[str, Any]] = []
    weighted_tardiness = 0
    hot_lot_delay = 0
    setup_clean_count = 0
    q_time_violations = 0
    q_time_scrap_wafers = 0

    while remaining:
        ch_avail = {ch: _next_unblocked_time(ch_ready[ch], blocks_by_ch[ch]) for ch in CHAMBER_IDS}

        # Determine earliest decision epoch across remaining lots & their eligible chambers
        t_now = 10**9
        for idx in remaining:
            rel = int(lots[idx].get("release_min", 0))
            eligs = eligible_by_lot[idx] or [lots[idx]["initial_chamber"]]
            min_ch_t = min(ch_avail[ch] for ch in eligs)
            epoch = max(rel, min_ch_t)
            if epoch < t_now:
                t_now = epoch

        # Collect all currently released lots that have a free qualified chamber at t_now (or minimum epoch)
        ready_candidates: list[int] = []
        for idx in remaining:
            rel = int(lots[idx].get("release_min", 0))
            eligs = eligible_by_lot[idx] or [lots[idx]["initial_chamber"]]
            if rel <= t_now and any(ch_avail[ch] <= t_now for ch in eligs):
                ready_candidates.append(idx)
        if not ready_candidates:
            ready_candidates = list(remaining)

        # Pure factory Priority + Earliest Due Date (EDD) selection among currently available lots
        chosen_idx = min(
            ready_candidates,
            key=lambda i: (
                _PRIORITY_ORDER.get(lots[i]["priority"], 2),
                int(lots[i]["due_min"]),
                int(lots[i].get("release_min", 0)),
                lots[i]["lot_id"],
            ),
        )
        lot = lots[chosen_idx]
        rcp = lot["recipe_id"]
        dur = int(lot["duration_min"])
        rel = int(lot.get("release_min", 0))
        due = int(lot["due_min"])
        init_ch = lot["initial_chamber"]
        eligs = eligible_by_lot[chosen_idx] or [init_ch]

        # Dispatch onto qualified chamber yielding earliest completion (tie-break by lower OHT / home chamber)
        best_tuple: tuple[int, int, int, str, int, int] | None = None
        for ch in eligs:
            oht_m = _oht_transfer_min(init_ch, ch, oht_cfg)
            c_s, st_req = _earliest_chamber_slot(
                ch_ready_t=ch_ready[ch],
                prev_rcp=ch_last_rcp[ch],
                rcp=rcp,
                dur=dur,
                earliest_arrival=rel + oht_m,
                ch_blocks=blocks_by_ch[ch],
                setup_matrix=setup_matrix,
            )
            c_e = c_s + dur
            cand_key = (c_e, oht_m, 0 if ch == init_ch else 1, ch, c_s, st_req)
            if best_tuple is None or cand_key[:4] < best_tuple[:4]:
                best_tuple = cand_key

        assert best_tuple is not None
        end_min, oht_m, _, chosen_ch, start_min, setup_req = best_tuple
        if setup_req > 0:
            setup_clean_count += 1

        tard = max(0, end_min - due)
        prio = lot["priority"]
        is_hot = prio in {"SuperHot", "Hot"}
        wafer_count = int(lot.get("wafer_count", 25))
        weighted_tardiness += int(priority_weights.get(prio, 1)) * tard
        if is_hot:
            hot_lot_delay += tard

        raw_qlim = lot.get("q_time_limit_min")
        q_limit = int(raw_qlim) if raw_qlim is not None else None
        q_wait = max(0, start_min - rel)
        q_violated = bool(q_limit is not None and q_wait > q_limit)
        if q_violated:
            q_time_violations += 1
            q_time_scrap_wafers += wafer_count

        baseline_bars.append(
            {
                "lot_id": lot["lot_id"],
                "product": str(lot.get("product") or "N7_LOGIC_A"),
                "recipe_id": rcp,
                "priority": prio,
                "is_hot": is_hot,
                "chamber_id": chosen_ch,
                "initial_chamber": init_ch,
                "rerouted": chosen_ch != init_ch,
                "oht_min": oht_m,
                "setup_min": setup_req,
                "setup_start_min": start_min - setup_req,
                "start_min": start_min,
                "end_min": end_min,
                "duration_min": dur,
                "due_min": due,
                "tardiness_min": tard,
                "is_late": tard > 0,
                "q_time_limit_min": q_limit,
                "q_time_wait_min": q_wait,
                "q_time_violated": q_violated,
                "wafer_count": wafer_count,
            }
        )
        ch_ready[chosen_ch] = end_min
        ch_last_rcp[chosen_ch] = rcp
        remaining.remove(chosen_idx)

    baseline_bars.sort(key=lambda b: (b["chamber_id"], b["start_min"], b["lot_id"]))
    return {
        "bars": baseline_bars,
        "weighted_tardiness": weighted_tardiness,
        "hot_lot_delay": hot_lot_delay,
        "setup_clean_count": setup_clean_count,
        "q_time_violations": q_time_violations,
        "q_time_scrap_wafers": q_time_scrap_wafers,
    }


def _diagnose_infeasibility(
    lots: list[dict[str, Any]],
    qual_matrix: dict[str, dict[str, bool]],
    banned_set: set[str],
    blocked_windows: list[dict[str, Any]],
    horizon_min: int,
) -> str:
    for lot in lots:
        rcp = lot["recipe_id"]
        qual_chs = [ch for ch in CHAMBER_IDS if qual_matrix.get(rcp, {}).get(ch, False)]
        elig_chs = [ch for ch in qual_chs if ch not in banned_set]
        if not elig_chs:
            return (
                f"配方 {rcp}（涉及批次 {lot['lot_id']}）的全部已认证腔室 {qual_chs} "
                f"均已被列入临时禁派名单，受工艺资质硬矩阵限制无可用认证腔室。"
            )

    avail_by_ch: dict[str, int] = {}
    for ch in CHAMBER_IDS:
        if ch in banned_set:
            avail_by_ch[ch] = 0
            continue
        intervals = sorted(
            [(b["start_min"], b["end_min"]) for b in blocked_windows if b["chamber_id"] == ch]
        )
        merged: list[list[int]] = []
        for s_val, e_val in intervals:
            if not merged or s_val > merged[-1][1]:
                merged.append([s_val, e_val])
            else:
                merged[-1][1] = max(merged[-1][1], e_val)
        blocked_sum = sum(e_val - s_val for s_val, e_val in merged)
        avail_by_ch[ch] = max(0, horizon_min - blocked_sum)

    recipes_present = sorted({lot["recipe_id"] for lot in lots})
    for rcp in recipes_present:
        rcp_work = sum(int(lot["duration_min"]) for lot in lots if lot["recipe_id"] == rcp)
        qual_chs = [ch for ch in CHAMBER_IDS if qual_matrix.get(rcp, {}).get(ch, False) and ch not in banned_set]
        rcp_cap = sum(avail_by_ch[ch] for ch in qual_chs)
        if rcp_work > rcp_cap:
            return (
                f"在 {horizon_min} 分钟规划视野内，配方 {rcp} 所需总工时（{rcp_work}m）超过其已认证腔室 "
                f"{qual_chs} 扣除停腔/PM 后的剩余可用产能（{rcp_cap}m），建议顺延例行 PM 窗口或解除备腔禁派。"
            )

    total_work = sum(int(lot["duration_min"]) for lot in lots)
    total_cap = sum(avail_by_ch.values())
    if total_work > total_cap:
        return (
            f"刻蚀集群在 {horizon_min} 分钟视野内剩余总可用产能（{total_cap}m）低于待排批次总加工时长（{total_work}m），"
            f"请缩短停腔/PM 锁定时长或解除临时禁派腔室。"
        )

    return (
        f"叠加停腔检修、PM 保养窗口及换线清腔约束后，在 {horizon_min} 分钟视野内无满足工艺资质矩阵的可行整数规划解，"
        f"请放宽非紧急腔室 PM 时间窗或解除临时禁派。"
    )


def _build_warm_start_hints(
    *,
    lots: list[dict[str, Any]],
    eligible_by_lot: list[list[str]],
    baseline_blocks: list[dict[str, Any]],
    baseline_bars: list[dict[str, Any]],
    q_deadline_ticks: dict[int, int],
    priority_weights: dict[str, int],
    setup_matrix: dict[str, dict[str, int]],
    oht_cfg: dict[str, int],
    setup_clean_penalty_scaled: int,
    reroute_penalty_scaled: int,
    horizon_min: int,
    tick: int,
) -> tuple[dict[int, str], dict[int, int]]:
    """Build feasible CP-SAT warm-start hints without ever fabricating infeasible chamber assignments.

    1) Priority-first + Q-Time-aware + recipe-affinity heuristic. Only records a lot if at least one
       eligible chamber fits within horizon_min (never pre-seeding a fallback chamber/start that
       rewinds ch_ready_h).
    2) If priority-first fails to pack all lots within horizon_min, fall back to Greedy EDD baseline_bars
       whenever all baseline bars fit within horizon_min and satisfy eligibility.
    3) If neither heuristic packs all lots, return empty dicts so CP-SAT solves cleanly without bad hints.
    """
    num_lots = len(lots)
    hint_ch_of: dict[int, str] = {}
    hint_s_of: dict[int, int] = {}

    ch_ready_h: dict[str, int] = {ch: 0 for ch in CHAMBER_IDS}
    ch_last_h: dict[str, str | None] = {ch: None for ch in CHAMBER_IDS}
    blocks_by_ch_h: dict[str, list[dict[str, Any]]] = {ch: [] for ch in CHAMBER_IDS}
    for blk in baseline_blocks:
        blocks_by_ch_h[blk["chamber_id"]].append(blk)
    for ch in CHAMBER_IDS:
        blocks_by_ch_h[ch].sort(key=lambda b: b["start_min"])

    hint_order = sorted(
        range(num_lots),
        key=lambda idx: (
            _PRIORITY_ORDER.get(lots[idx]["priority"], 2),
            0 if lots[idx].get("q_time_limit_min") is not None else 1,
            int(lots[idx]["due_min"]),
            int(lots[idx].get("release_min", 0)),
            idx,
        ),
    )
    for j in hint_order:
        lot = lots[j]
        rcp = lot["recipe_id"]
        dur = int(lot["duration_min"])
        rel = int(lot.get("release_min", 0))
        due = int(lot["due_min"])
        w_p = int(priority_weights.get(lot["priority"], 1))
        best_ch: str | None = None
        best_cost: int | None = None
        best_s: int | None = None
        for ch in eligible_by_lot[j]:
            oht_m = _oht_transfer_min(lot["initial_chamber"], ch, oht_cfg)
            c_s, st_req = _earliest_chamber_slot(
                ch_ready_t=ch_ready_h[ch],
                prev_rcp=ch_last_h[ch],
                rcp=rcp,
                dur=dur,
                earliest_arrival=rel + oht_m,
                ch_blocks=blocks_by_ch_h[ch],
                setup_matrix=setup_matrix,
            )
            c_e = c_s + dur
            if c_e > horizon_min:
                continue
            q_pen = 0
            if j in q_deadline_ticks:
                exc_t = max(0, (c_s // tick) - q_deadline_ticks[j])
                if exc_t > 0:
                    q_pen = (25_000 * w_p) + (125 * w_p * tick * exc_t)
            setup_pen = setup_clean_penalty_scaled if st_req > 0 else 0
            cost = (
                q_pen
                + (w_p * 25) * max(0, c_e - due)
                + setup_pen
                + (0 if ch == lot["initial_chamber"] else reroute_penalty_scaled)
                + c_e
            )
            if best_cost is None or cost < best_cost:
                best_cost = cost
                best_ch = ch
                best_s = c_s
        if best_ch is not None and best_s is not None and best_s + dur <= horizon_min:
            hint_ch_of[j] = best_ch
            hint_s_of[j] = best_s // tick
            ch_ready_h[best_ch] = best_s + dur
            ch_last_h[best_ch] = rcp

    # Fallback to Greedy EDD hint only if priority-first failed to pack all lots within horizon
    if len(hint_ch_of) < num_lots:
        lot_id_to_idx = {lot["lot_id"]: idx for idx, lot in enumerate(lots)}
        if len(baseline_bars) == num_lots and all(
            bar.get("lot_id") in lot_id_to_idx
            and int(bar["end_min"]) <= horizon_min
            and bar["chamber_id"] in eligible_by_lot[lot_id_to_idx[bar["lot_id"]]]
            for bar in baseline_bars
        ):
            hint_ch_of = {lot_id_to_idx[b["lot_id"]]: b["chamber_id"] for b in baseline_bars}
            hint_s_of = {lot_id_to_idx[b["lot_id"]]: int(b["start_min"]) // tick for b in baseline_bars}
        else:
            hint_ch_of.clear()
            hint_s_of.clear()

    return hint_ch_of, hint_s_of


def solve_etch_schedule(
    quarantined_chamber: str | None,
    down_duration_min: int = 360,
    extra_constraints: dict[str, Any] | None = None,
    wip_scenario_id: str = "default",
) -> dict[str, Any]:
    """Solve 6-chamber LAM 9600 conductor Etch dispatch with OR-Tools CP-SAT vs industrial Greedy EDD baseline."""
    cluster_cfg = load_etch_cluster_config()
    horizon_min = int(cluster_cfg.get("horizon_min", 720))
    qual_matrix: dict[str, dict[str, bool]] = cluster_cfg["qualification_matrix"]
    setup_matrix: dict[str, dict[str, int]] = cluster_cfg["setup_matrix_min"]
    priority_weights: dict[str, int] = cluster_cfg["priority_weights"]
    reroute_penalty_scaled = int(cluster_cfg.get("reroute_penalty_scaled", 15))
    setup_clean_penalty_scaled = int(cluster_cfg.get("setup_clean_penalty_scaled", 30))
    oht_cfg: dict[str, int] = dict(cluster_cfg.get("oht_transfer_min") or _DEFAULT_OHT_CFG)

    norm_quarantined = normalize_chamber_id(quarantined_chamber)
    constraints_in = extra_constraints if isinstance(extra_constraints, dict) else {}

    if not norm_quarantined:
        eff_down_min = 0
    elif constraints_in.get("down_duration_min") is not None:
        eff_down_min = max(0, int(constraints_in["down_duration_min"]))
    else:
        eff_down_min = max(0, int(down_duration_min))

    raw_pm_windows = [pm for pm in (constraints_in.get("pm_windows") or []) if isinstance(pm, dict)]
    pm_windows: list[dict[str, Any]] = []
    for pm in raw_pm_windows:
        ch = normalize_chamber_id(str(pm.get("chamber_id", "")))
        if ch:
            raw_start = pm.get("start_min")
            s_min = max(0, min(int(0 if raw_start is None else raw_start), horizon_min - 1))
            raw_end = pm.get("end_min")
            raw_dur = pm.get("duration_min")
            default_end = s_min + max(1, int(raw_dur)) if raw_dur is not None else s_min + 60
            e_min = max(s_min + 1, min(int(default_end if raw_end is None else raw_end), horizon_min))
            pm_windows.append(
                {
                    "chamber_id": ch,
                    "start_min": s_min,
                    "end_min": e_min,
                    "reason": str(pm.get("reason") or "PM保养"),
                }
            )

    temp_banned_chambers: list[str] = []
    for ch_raw in constraints_in.get("temp_banned_chambers") or []:
        ch = normalize_chamber_id(str(ch_raw))
        if ch and ch not in temp_banned_chambers:
            temp_banned_chambers.append(ch)
    banned_set = set(temp_banned_chambers)

    priority_boost_lots: list[str] = []
    for lot_raw in constraints_in.get("priority_boost_lots") or []:
        lid = str(lot_raw).strip().upper()
        if lid and lid not in priority_boost_lots:
            priority_boost_lots.append(lid)
    boost_set = set(priority_boost_lots)

    applied_constraints: dict[str, Any] = {
        "pm_windows": pm_windows,
        "temp_banned_chambers": temp_banned_chambers,
        "priority_boost_lots": priority_boost_lots,
    }
    if norm_quarantined and constraints_in.get("down_duration_min") is not None:
        applied_constraints["down_duration_min"] = eff_down_min

    wip_data = load_wip_data()
    scenarios = wip_data.get("scenarios", {})
    resolved_wip_id = wip_scenario_id if wip_scenario_id in scenarios else "default"
    scenario_meta = scenarios[resolved_wip_id]
    wip_scenario_label = str(scenario_meta.get("label") or resolved_wip_id)

    # Resolve secondary concurrent down chamber for dual_chamber_down stress tier
    secondary_quarantined: str | None = None
    concurrent_down_dur = int(scenario_meta.get("concurrent_down_duration_min") or 0)
    if norm_quarantined and concurrent_down_dur > 0:
        for cand_raw in scenario_meta.get("concurrent_down_candidates") or []:
            cand = normalize_chamber_id(str(cand_raw))
            if cand and cand != norm_quarantined and cand not in banned_set:
                secondary_quarantined = cand
                break

    lots = copy.deepcopy(scenario_meta["lots"])
    for lot in lots:
        if lot["lot_id"].upper() in boost_set:
            lot["priority"] = _boost_priority(lot["priority"])

    eligible_by_lot: list[list[str]] = []
    for lot in lots:
        rcp = lot["recipe_id"]
        elig = [
            ch
            for ch in CHAMBER_IDS
            if qual_matrix.get(rcp, {}).get(ch, False) and ch not in banned_set
        ]
        eligible_by_lot.append(elig)

    baseline_blocks = _build_blocked_windows(
        quarantined_chamber=norm_quarantined,
        down_duration_min=eff_down_min,
        pm_windows=pm_windows,
        temp_banned_chambers=temp_banned_chambers,
        horizon_min=horizon_min,
        secondary_quarantined_chamber=secondary_quarantined,
        secondary_down_duration_min=concurrent_down_dur,
    )
    baseline_res = _simulate_greedy_edd_baseline(
        lots=lots,
        eligible_by_lot=eligible_by_lot,
        blocked_windows=baseline_blocks,
        setup_matrix=setup_matrix,
        priority_weights=priority_weights,
        oht_cfg=oht_cfg,
    )
    baseline_bars = baseline_res["bars"]
    base_weighted_tard = baseline_res["weighted_tardiness"]
    base_hot_delay = baseline_res["hot_lot_delay"]
    base_setup_cleans = baseline_res["setup_clean_count"]
    base_q_viols = baseline_res["q_time_violations"]
    base_q_scrap = baseline_res["q_time_scrap_wafers"]

    # Quick pre-check: if any lot has zero eligible chambers, immediately return INFEASIBLE
    t_cpsat = time.perf_counter()
    if any(len(elig) == 0 for elig in eligible_by_lot):
        elapsed_ms = round((time.perf_counter() - t_cpsat) * 1000.0, 2)
        reason = _diagnose_infeasibility(lots, qual_matrix, banned_set, baseline_blocks, horizon_min)
        return _build_infeasible_response(
            solve_time_ms=elapsed_ms,
            quarantined_chamber=norm_quarantined,
            secondary_quarantined_chamber=secondary_quarantined,
            down_duration_min=eff_down_min,
            horizon_min=horizon_min,
            wip_scenario_id=resolved_wip_id,
            wip_scenario_label=wip_scenario_label,
            applied_constraints=applied_constraints,
            blocked_windows=baseline_blocks,
            baseline_bars=baseline_bars,
            base_weighted_tard=base_weighted_tard,
            base_hot_delay=base_hot_delay,
            base_setup_cleans=base_setup_cleans,
            base_q_viols=base_q_viols,
            base_q_scrap=base_q_scrap,
            conflict_reason=reason,
        )

    # ---------------- Build OR-Tools CP-SAT Model ----------------
    cp_model = _get_cp_model()
    gcd_candidates: list[int] = [horizon_min, eff_down_min, concurrent_down_dur]
    for v in oht_cfg.values():
        if int(v) > 0:
            gcd_candidates.append(int(v))
    for lot in lots:
        gcd_candidates.extend(
            [int(lot["duration_min"]), int(lot.get("release_min", 0)), int(lot["due_min"])]
        )
        if lot.get("q_time_limit_min") is not None:
            gcd_candidates.append(int(lot["q_time_limit_min"]))
    for blk in baseline_blocks:
        gcd_candidates.extend([int(blk["start_min"]), int(blk["end_min"]), int(blk["duration_min"])])
    for r_row in setup_matrix.values():
        for s_v in r_row.values():
            if int(s_v) > 0:
                gcd_candidates.append(int(s_v))
    tick = functools.reduce(math.gcd, [v for v in gcd_candidates if v > 0], horizon_min)
    tick = max(1, int(tick))
    h_ticks = horizon_min // tick

    model = cp_model.CpModel()
    num_lots = len(lots)

    x_vars: dict[tuple[int, str], Any] = {}
    x_not_vars: dict[tuple[int, str], Any] = {}
    chamber_intervals: dict[str, list[Any]] = {ch: [] for ch in CHAMBER_IDS}

    merged_fixed_spans = _merge_blocked_spans_for_cpsat(baseline_blocks, banned_set, tick)
    for ch, spans in merged_fixed_spans.items():
        for b_idx, (b_start, b_end) in enumerate(spans):
            b_dur = b_end - b_start
            if b_dur > 0:
                fixed_iv = model.NewFixedSizeIntervalVar(b_start, b_dur, f"blk_{b_idx}_{ch}")
                chamber_intervals[ch].append(fixed_iv)

    start_vars: list[Any] = []
    tard_vars: list[Any] = []
    q_viol_vars: dict[int, Any] = {}
    q_exc_vars: dict[int, Any] = {}
    q_deadline_ticks: dict[int, int] = {}
    dur_ticks_list: list[int] = []
    due_ticks_list: list[int] = []
    obj_terms: list[Any] = []
    ch_rcp_assigns: dict[tuple[str, str], list[Any]] = {}

    for j, lot in enumerate(lots):
        dur = int(lot["duration_min"])
        rel = int(lot.get("release_min", 0))
        due = int(lot["due_min"])
        rcp = lot["recipe_id"]
        prio = lot["priority"]
        w_prio = int(priority_weights.get(prio, 1))
        elig_chs = eligible_by_lot[j]
        min_oht = min(_oht_transfer_min(lot["initial_chamber"], ch, oht_cfg) for ch in elig_chs)

        if rel + min_oht + dur > horizon_min:
            elapsed_ms = round((time.perf_counter() - t_cpsat) * 1000.0, 2)
            return _build_infeasible_response(
                solve_time_ms=elapsed_ms,
                quarantined_chamber=norm_quarantined,
                secondary_quarantined_chamber=secondary_quarantined,
                down_duration_min=eff_down_min,
                horizon_min=horizon_min,
                wip_scenario_id=resolved_wip_id,
                wip_scenario_label=wip_scenario_label,
                applied_constraints=applied_constraints,
                blocked_windows=baseline_blocks,
                baseline_bars=baseline_bars,
                base_weighted_tard=base_weighted_tard,
                base_hot_delay=base_hot_delay,
                base_setup_cleans=base_setup_cleans,
                base_q_viols=base_q_viols,
                base_q_scrap=base_q_scrap,
                conflict_reason=f"批次 {lot['lot_id']} 释放与 OHT 搬运叠加加工时长超出 {horizon_min}m 视野。",
            )

        d_t = dur // tick
        r_t = (rel + min_oht) // tick
        due_t = due // tick
        dur_ticks_list.append(d_t)
        due_ticks_list.append(due_t)

        s_j = model.NewIntVar(r_t, h_ticks - d_t, f"start_{j}")
        start_vars.append(s_j)

        assign_bools: list[Any] = []
        for ch in elig_chs:
            x_jm = model.NewBoolVar(f"x_{j}_{ch}")
            iv_jm = model.NewOptionalFixedSizeIntervalVar(s_j, d_t, x_jm, f"iv_{j}_{ch}")
            x_vars[(j, ch)] = x_jm
            x_not_vars[(j, ch)] = x_jm.Not()
            chamber_intervals[ch].append(iv_jm)
            assign_bools.append(x_jm)
            ch_rcp_assigns.setdefault((ch, rcp), []).append(x_jm)

            oht_m = _oht_transfer_min(lot["initial_chamber"], ch, oht_cfg)
            arr_t = (rel + oht_m) // tick
            if arr_t > r_t:
                model.Add(s_j >= arr_t).OnlyEnforceIf(x_jm)

            if ch != lot["initial_chamber"]:
                obj_terms.append(reroute_penalty_scaled * x_jm)

        model.AddExactlyOne(assign_bools)

        tard_j = model.NewIntVar(0, h_ticks, f"tard_{j}")
        model.Add(tard_j >= (s_j + d_t) - due_t)
        tard_vars.append(tard_j)
        obj_terms.append((w_prio * 25 * tick) * tard_j)

        # Big-M-free soft-penalty Q-Time constraint: strong scrap penalty prevents unnecessary Q-Time breaches
        # while allowing graceful priority-preserving degradation under dual_chamber_down
        raw_qlim = lot.get("q_time_limit_min")
        if raw_qlim is not None:
            q_lim = int(raw_qlim)
            q_dl_t = (rel + q_lim) // tick
            q_deadline_ticks[j] = q_dl_t
            qv = model.NewBoolVar(f"qviol_{j}")
            qe = model.NewIntVar(0, h_ticks, f"qexc_{j}")
            model.Add(s_j <= q_dl_t).OnlyEnforceIf(qv.Not())
            model.Add(s_j >= q_dl_t + 1).OnlyEnforceIf(qv)
            model.Add(qe == 0).OnlyEnforceIf(qv.Not())
            model.Add(qe >= s_j - q_dl_t)
            q_viol_vars[j] = qv
            q_exc_vars[j] = qe
            obj_terms.append((25_000 * w_prio) * qv)
            obj_terms.append((125 * w_prio * tick) * qe)

    # Compact linear per-chamber recipe-diversity indicators (at most 18 booleans) to reward same-chemistry batching
    use_rcp_vars: dict[tuple[str, str], Any] = {}
    if setup_clean_penalty_scaled > 0:
        for (ch, rcp), x_list in ch_rcp_assigns.items():
            u_var = model.NewBoolVar(f"use_{ch}_{rcp}")
            for x_jm in x_list:
                model.AddImplication(x_jm, u_var)
            use_rcp_vars[(ch, rcp)] = u_var
            obj_terms.append(setup_clean_penalty_scaled * u_var)

    # Disjunctive NoOverlap on every chamber (lots + quarantine + concurrent_down + PM windows)
    for ch in CHAMBER_IDS:
        if len(chamber_intervals[ch]) > 1:
            model.AddNoOverlap(chamber_intervals[ch])

    # Sequence-dependent Seasoning / chemistry setup feasibility constraints
    pair_aux_vars: list[tuple[int, int, Any, Any]] = []
    for i in range(num_lots):
        rcp_i = lots[i]["recipe_id"]
        set_i = set(eligible_by_lot[i])
        d_i = dur_ticks_list[i]
        for j in range(i + 1, num_lots):
            rcp_j = lots[j]["recipe_id"]
            if rcp_i == rcp_j:
                continue
            common_chs = [ch for ch in eligible_by_lot[j] if ch in set_i]
            if not common_chs:
                continue
            setup_ij = int(setup_matrix[rcp_i][rcp_j]) // tick
            setup_ji = int(setup_matrix[rcp_j][rcp_i]) // tick
            if setup_ij == 0 and setup_ji == 0:
                continue
            d_j = dur_ticks_list[j]
            same_ij = model.NewBoolVar(f"same_{i}_{j}")
            for ch in common_chs:
                model.AddBoolOr([x_not_vars[(i, ch)], x_not_vars[(j, ch)], same_ij])
            ord_ij = model.NewBoolVar(f"ord_{i}_{j}")
            ord_not = ord_ij.Not()
            model.AddBoolOr([same_ij, ord_not])
            model.Add(start_vars[i] + d_i + setup_ij <= start_vars[j]).OnlyEnforceIf([same_ij, ord_ij])
            model.Add(start_vars[j] + d_j + setup_ji <= start_vars[i]).OnlyEnforceIf([same_ij, ord_not])
            pair_aux_vars.append((i, j, same_ij, ord_ij))

    # High-quality priority-first + Q-Time-aware + recipe-affinity warm-start hint (with lookahead)
    hint_ch_of, hint_s_of = _build_warm_start_hints(
        lots=lots,
        eligible_by_lot=eligible_by_lot,
        baseline_blocks=baseline_blocks,
        baseline_bars=baseline_bars,
        q_deadline_ticks=q_deadline_ticks,
        priority_weights=priority_weights,
        setup_matrix=setup_matrix,
        oht_cfg=oht_cfg,
        setup_clean_penalty_scaled=setup_clean_penalty_scaled,
        reroute_penalty_scaled=reroute_penalty_scaled,
        horizon_min=horizon_min,
        tick=tick,
    )

    if len(hint_ch_of) == num_lots:
        used_ch_rcp: set[tuple[str, str]] = set()
        for j in range(num_lots):
            s_tick = hint_s_of[j]
            chosen_ch = hint_ch_of[j]
            used_ch_rcp.add((chosen_ch, lots[j]["recipe_id"]))
            model.AddHint(start_vars[j], s_tick)
            model.AddHint(tard_vars[j], max(0, (s_tick + dur_ticks_list[j]) - due_ticks_list[j]))
            for ch in eligible_by_lot[j]:
                model.AddHint(x_vars[(j, ch)], 1 if ch == chosen_ch else 0)
            if j in q_viol_vars:
                exc_t = max(0, s_tick - q_deadline_ticks[j])
                model.AddHint(q_exc_vars[j], exc_t)
                model.AddHint(q_viol_vars[j], 1 if exc_t > 0 else 0)
        for key, u_var in use_rcp_vars.items():
            model.AddHint(u_var, 1 if key in used_ch_rcp else 0)
        for i, j, same_ij, ord_ij in pair_aux_vars:
            is_same = 1 if hint_ch_of[i] == hint_ch_of[j] else 0
            is_ord = 1 if (is_same and hint_s_of[i] <= hint_s_of[j]) else 0
            model.AddHint(same_ij, is_same)
            model.AddHint(ord_ij, is_ord)

    model.Minimize(sum(obj_terms))

    solver = cp_model.CpSolver()
    # Single-worker CP-SAT prevents Linux glibc per-thread malloc arena bloat on 2GB ECS
    # while remaining 100% deterministic and sub-150ms thanks to warm-start hints.
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 20261228
    solver.parameters.max_time_in_seconds = float(_PRIMARY_SOLVE_TIMEOUT_S)
    solver.parameters.relative_gap_limit = 0.03
    solver.parameters.absolute_gap_limit = 600
    solver.parameters.cp_model_probing_level = 0
    solver.parameters.linearization_level = 0

    assigned_by_ch: dict[str, list[tuple[int, int, int]]] = {ch: [] for ch in CHAMBER_IDS}
    used_fallback_timeout = False
    try:
        with _SOLVE_LOCK:
            status_code, used_fallback_timeout = _solve_cpsat_with_bounded_retry(cp_model, model, solver)
            solve_time_ms = round((time.perf_counter() - t_cpsat) * 1000.0, 2)
            if status_code in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                for j, lot in enumerate(lots):
                    chosen_ch = eligible_by_lot[j][0]
                    for ch in eligible_by_lot[j]:
                        if solver.BooleanValue(x_vars[(j, ch)]):
                            chosen_ch = ch
                            break
                    s_val = int(solver.Value(start_vars[j])) * tick
                    e_val = s_val + int(lot["duration_min"])
                    assigned_by_ch[chosen_ch].append((s_val, e_val, j))
    finally:
        # Release C++ solver & proto buffers immediately so glibc malloc_trim can reclaim pages
        del solver
        del model

    if status_code not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        is_timeout = status_code == cp_model.UNKNOWN
        if is_timeout:
            reason = (
                f"OR-Tools CP-SAT 求解超时（SOLVER_TIMEOUT，已完成二次有界回退，耗时 {solve_time_ms:.1f}ms，"
                f"时间刻度 tick={tick}m），限定预算内暂未收敛出可行排程（不代表物理无解）。"
                "建议将 PM 窗口对齐 5 分钟整点或适当放宽次要约束后重试。"
            )
        else:
            reason = _diagnose_infeasibility(lots, qual_matrix, banned_set, baseline_blocks, horizon_min)
        return _build_infeasible_response(
            solve_time_ms=solve_time_ms,
            quarantined_chamber=norm_quarantined,
            secondary_quarantined_chamber=secondary_quarantined,
            down_duration_min=eff_down_min,
            horizon_min=horizon_min,
            wip_scenario_id=resolved_wip_id,
            wip_scenario_label=wip_scenario_label,
            applied_constraints=applied_constraints,
            blocked_windows=baseline_blocks,
            baseline_bars=baseline_bars,
            base_weighted_tard=base_weighted_tard,
            base_hot_delay=base_hot_delay,
            base_setup_cleans=base_setup_cleans,
            base_q_viols=base_q_viols,
            base_q_scrap=base_q_scrap,
            conflict_reason=reason,
            solver_status="SOLVER_TIMEOUT" if is_timeout else "INFEASIBLE",
            used_fallback_timeout=used_fallback_timeout,
            time_tick_min=tick,
        )

    solver_status = "OPTIMAL" if status_code == cp_model.OPTIMAL else "FEASIBLE"

    blocks_by_ch: dict[str, list[dict[str, Any]]] = {ch: [] for ch in CHAMBER_IDS}
    for blk in baseline_blocks:
        blocks_by_ch[blk["chamber_id"]].append(blk)

    optimized_bars: list[dict[str, Any]] = []
    opt_weighted_tard = 0
    opt_hot_delay = 0
    setup_clean_count = 0
    opt_q_viols = 0
    opt_q_scrap = 0

    for ch in CHAMBER_IDS:
        seq = sorted(
            assigned_by_ch[ch],
            key=lambda tup: (
                tup[0],
                _PRIORITY_ORDER.get(lots[tup[2]]["priority"], 2),
                int(lots[tup[2]]["due_min"]),
                tup[2],
            ),
        )
        ch_blocks = sorted(blocks_by_ch[ch], key=lambda b: (b["start_min"], b["end_min"]))
        prev_rcp: str | None = None
        cursor = 0
        for idx_in_ch, (_raw_s, _raw_e, lot_idx) in enumerate(seq):
            lot = lots[lot_idx]
            rcp = lot["recipe_id"]
            dur = int(lot["duration_min"])
            rel = int(lot.get("release_min", 0))
            due = int(lot["due_min"])
            prio = lot["priority"]
            is_hot = prio in {"SuperHot", "Hot"}
            init_ch = lot["initial_chamber"]
            oht_m = _oht_transfer_min(init_ch, ch, oht_cfg)
            earliest_arr = rel + oht_m

            s_val, setup_min = _earliest_chamber_slot(
                ch_ready_t=cursor,
                prev_rcp=None if idx_in_ch == 0 else prev_rcp,
                rcp=rcp,
                dur=dur,
                earliest_arrival=earliest_arr,
                ch_blocks=ch_blocks,
                setup_matrix=setup_matrix,
            )
            e_val = s_val + dur

            if setup_min > 0:
                setup_clean_count += 1

            tard = max(0, e_val - due)
            wafer_count = int(lot.get("wafer_count", 25))
            opt_weighted_tard += int(priority_weights.get(prio, 1)) * tard
            if is_hot:
                opt_hot_delay += tard

            raw_qlim = lot.get("q_time_limit_min")
            q_limit = int(raw_qlim) if raw_qlim is not None else None
            q_wait = max(0, s_val - rel)
            q_violated = bool(q_limit is not None and q_wait > q_limit)
            if q_violated:
                opt_q_viols += 1
                opt_q_scrap += wafer_count

            optimized_bars.append(
                {
                    "lot_id": lot["lot_id"],
                    "product": str(lot.get("product") or "N7_LOGIC_A"),
                    "recipe_id": rcp,
                    "priority": prio,
                    "is_hot": is_hot,
                    "chamber_id": ch,
                    "initial_chamber": init_ch,
                    "rerouted": ch != init_ch,
                    "oht_min": oht_m,
                    "setup_min": setup_min,
                    "setup_start_min": s_val - setup_min,
                    "start_min": s_val,
                    "end_min": e_val,
                    "duration_min": dur,
                    "due_min": due,
                    "tardiness_min": tard,
                    "is_late": tard > 0,
                    "q_time_limit_min": q_limit,
                    "q_time_wait_min": q_wait,
                    "q_time_violated": q_violated,
                    "wafer_count": wafer_count,
                }
            )
            prev_rcp = rcp
            cursor = e_val

    optimized_bars.sort(key=lambda b: (b["chamber_id"], b["start_min"], b["lot_id"]))

    saved_tard_hours = round((base_weighted_tard - opt_weighted_tard) / 60.0, 2)
    hot_saved_hours = round((base_hot_delay - opt_hot_delay) / 60.0, 2)
    if base_hot_delay > 0:
        hot_reduction_pct = round(((base_hot_delay - opt_hot_delay) / base_hot_delay) * 100.0, 2)
    else:
        hot_reduction_pct = 0.0

    oht_rerouted_lots = sum(1 for b in optimized_bars if b["rerouted"])
    avg_oht_min = round(
        sum(int(b["oht_min"]) for b in optimized_bars) / max(1, len(optimized_bars)),
        2,
    )

    return {
        "ok": True,
        "evidence_id": "MCP:DISP-01",
        "solver_status": solver_status,
        "timed_out": False,
        "used_fallback_timeout": used_fallback_timeout,
        "time_tick_min": tick,
        "solve_time_ms": solve_time_ms,
        "wip_scenario_id": resolved_wip_id,
        "wip_scenario_label": wip_scenario_label,
        "baseline_type": "greedy_edd",
        "quarantined_chamber": norm_quarantined,
        "secondary_quarantined_chamber": secondary_quarantined,
        "down_duration_min": eff_down_min,
        "horizon_min": horizon_min,
        "applied_constraints": applied_constraints,
        "kpis": {
            "baseline_weighted_tardiness_min": base_weighted_tard,
            "optimized_weighted_tardiness_min": opt_weighted_tard,
            "saved_tardiness_hours": saved_tard_hours,
            "baseline_hot_lot_delay_min": base_hot_delay,
            "optimized_hot_lot_delay_min": opt_hot_delay,
            "hot_lot_saved_hours": hot_saved_hours,
            "hot_lot_delay_reduction_pct": hot_reduction_pct,
            "setup_clean_count": setup_clean_count,
            "baseline_setup_clean_count": base_setup_cleans,
            "setup_clean_saved": base_setup_cleans - setup_clean_count,
            "baseline_q_time_violations": base_q_viols,
            "optimized_q_time_violations": opt_q_viols,
            "q_time_rescued_lots": max(0, base_q_viols - opt_q_viols),
            "q_time_rescued_wafers": max(0, base_q_scrap - opt_q_scrap),
            "baseline_q_time_scrap_wafers": base_q_scrap,
            "optimized_q_time_scrap_wafers": opt_q_scrap,
            "oht_rerouted_lots": oht_rerouted_lots,
            "avg_oht_min": avg_oht_min,
        },
        "chambers": list(CHAMBER_IDS),
        "blocked_windows": baseline_blocks,
        "baseline_bars": baseline_bars,
        "optimized_bars": optimized_bars,
        "conflict_reason": None,
    }


def _build_infeasible_response(
    solve_time_ms: float,
    quarantined_chamber: str | None,
    secondary_quarantined_chamber: str | None,
    down_duration_min: int,
    horizon_min: int,
    wip_scenario_id: str,
    wip_scenario_label: str,
    applied_constraints: dict[str, Any],
    blocked_windows: list[dict[str, Any]],
    baseline_bars: list[dict[str, Any]],
    base_weighted_tard: int,
    base_hot_delay: int,
    base_setup_cleans: int,
    base_q_viols: int,
    base_q_scrap: int,
    conflict_reason: str,
    solver_status: str = "INFEASIBLE",
    used_fallback_timeout: bool = False,
    time_tick_min: int | None = None,
) -> dict[str, Any]:
    norm_status = str(solver_status or "INFEASIBLE").strip().upper()
    return {
        "ok": False,
        "evidence_id": "MCP:DISP-01",
        "solver_status": norm_status,
        "timed_out": norm_status == "SOLVER_TIMEOUT",
        "used_fallback_timeout": bool(used_fallback_timeout),
        "time_tick_min": time_tick_min,
        "solve_time_ms": solve_time_ms,
        "wip_scenario_id": wip_scenario_id,
        "wip_scenario_label": wip_scenario_label,
        "baseline_type": "greedy_edd",
        "quarantined_chamber": quarantined_chamber,
        "secondary_quarantined_chamber": secondary_quarantined_chamber,
        "down_duration_min": down_duration_min,
        "horizon_min": horizon_min,
        "applied_constraints": applied_constraints,
        "kpis": {
            "baseline_weighted_tardiness_min": base_weighted_tard,
            "optimized_weighted_tardiness_min": base_weighted_tard,
            "saved_tardiness_hours": 0.0,
            "baseline_hot_lot_delay_min": base_hot_delay,
            "optimized_hot_lot_delay_min": base_hot_delay,
            "hot_lot_saved_hours": 0.0,
            "hot_lot_delay_reduction_pct": 0.0,
            "setup_clean_count": 0,
            "baseline_setup_clean_count": base_setup_cleans,
            "setup_clean_saved": 0,
            "baseline_q_time_violations": base_q_viols,
            "optimized_q_time_violations": base_q_viols,
            "q_time_rescued_lots": 0,
            "q_time_rescued_wafers": 0,
            "baseline_q_time_scrap_wafers": base_q_scrap,
            "optimized_q_time_scrap_wafers": base_q_scrap,
            "oht_rerouted_lots": 0,
            "avg_oht_min": 0.0,
        },
        "chambers": list(CHAMBER_IDS),
        "blocked_windows": blocked_windows,
        "baseline_bars": baseline_bars,
        "optimized_bars": [],
        "conflict_reason": conflict_reason,
    }
