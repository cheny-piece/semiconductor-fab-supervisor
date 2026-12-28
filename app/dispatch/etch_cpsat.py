from __future__ import annotations

import copy
import functools
import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Any


def _get_cp_model() -> Any:
    """Lazily import OR-Tools CP-SAT on first actual solve to minimize cold-start RSS."""
    from ortools.sat.python import cp_model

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
_WIP_SCENARIOS_PATH = _REPO_ROOT / "data" / "wip_queues" / "etch_wip_scenarios.json"

_CACHE_LOCK = threading.Lock()
_CLUSTER_CACHE: dict[str, Any] | None = None
_WIP_CACHE: dict[str, Any] | None = None

_PRIORITY_ORDER = {"SuperHot": 0, "Hot": 1, "Normal": 2}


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
                with _WIP_SCENARIOS_PATH.open("r", encoding="utf-8") as fh:
                    _WIP_CACHE = json.load(fh)
    return _WIP_CACHE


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


def _has_intervening_maintenance(
    chamber_blocks: list[dict[str, Any]],
    prev_end: int,
    curr_start: int,
) -> bool:
    for blk in chamber_blocks:
        if blk["start_min"] >= prev_end and blk["end_min"] <= curr_start:
            return True
    return False


def _simulate_baseline(
    lots: list[dict[str, Any]],
    blocked_windows: list[dict[str, Any]],
    setup_matrix: dict[str, dict[str, int]],
    priority_weights: dict[str, int],
) -> tuple[list[dict[str, Any]], int, int]:
    """Simulate static baseline: lots stay on initial_chamber and wait out quarantine/PM/ban windows."""
    blocks_by_ch: dict[str, list[dict[str, Any]]] = {ch: [] for ch in CHAMBER_IDS}
    for blk in blocked_windows:
        blocks_by_ch[blk["chamber_id"]].append(blk)
    for ch in CHAMBER_IDS:
        blocks_by_ch[ch].sort(key=lambda b: (b["start_min"], b["end_min"]))

    lots_by_ch: dict[str, list[dict[str, Any]]] = {ch: [] for ch in CHAMBER_IDS}
    for lot in lots:
        init_ch = lot["initial_chamber"]
        lots_by_ch[init_ch].append(lot)

    baseline_bars: list[dict[str, Any]] = []
    weighted_tardiness = 0
    hot_lot_delay = 0

    for ch in CHAMBER_IDS:
        ch_lots = sorted(
            lots_by_ch[ch],
            key=lambda item: (_PRIORITY_ORDER.get(item["priority"], 2), item["due_min"], item["release_min"]),
        )
        ch_blocks = blocks_by_ch[ch]
        cursor = 0
        prev_recipe: str | None = None
        after_maint = False

        for lot in ch_lots:
            dur = int(lot["duration_min"])
            rel = int(lot.get("release_min", 0))
            rcp = lot["recipe_id"]
            setup_req = 0 if (prev_recipe is None or after_maint) else int(setup_matrix[prev_recipe][rcp])
            cand_setup_start = max(cursor, rel - setup_req if rel > setup_req else 0)
            cand_start = max(cursor + setup_req, rel)

            # Push past any overlapping blocked windows on this chamber
            shifted = True
            while shifted:
                shifted = False
                eff_interval_start = cand_start - setup_req
                eff_interval_end = cand_start + dur
                for blk in ch_blocks:
                    b_s, b_e = blk["start_min"], blk["end_min"]
                    if eff_interval_start < b_e and eff_interval_end > b_s:
                        cand_start = max(b_e, rel)
                        setup_req = 0  # Freshly cleaned/serviced after quarantine/PM window
                        cand_setup_start = cand_start
                        shifted = True
                        break

            cand_setup_start = cand_start - setup_req
            end_min = cand_start + dur
            due_min = int(lot["due_min"])
            tard = max(0, end_min - due_min)
            prio = lot["priority"]
            is_hot = prio in {"SuperHot", "Hot"}
            weighted_tardiness += int(priority_weights.get(prio, 1)) * tard
            if is_hot:
                hot_lot_delay += tard

            baseline_bars.append(
                {
                    "lot_id": lot["lot_id"],
                    "recipe_id": rcp,
                    "priority": prio,
                    "is_hot": is_hot,
                    "chamber_id": ch,
                    "initial_chamber": ch,
                    "rerouted": False,
                    "setup_min": setup_req,
                    "setup_start_min": cand_setup_start,
                    "start_min": cand_start,
                    "end_min": end_min,
                    "duration_min": dur,
                    "due_min": due_min,
                    "tardiness_min": tard,
                    "is_late": tard > 0,
                    "wafer_count": int(lot.get("wafer_count", 25)),
                }
            )
            cursor = end_min
            prev_recipe = rcp
            after_maint = False

    baseline_bars.sort(key=lambda b: (b["chamber_id"], b["start_min"], b["lot_id"]))
    return baseline_bars, weighted_tardiness, hot_lot_delay


def _diagnose_infeasibility(
    lots: list[dict[str, Any]],
    qual_matrix: dict[str, dict[str, bool]],
    banned_set: set[str],
    blocked_windows: list[dict[str, Any]],
    horizon_min: int,
) -> str:
    # 1. Check zero eligible qualified chambers due to temp bans
    for lot in lots:
        rcp = lot["recipe_id"]
        qual_chs = [ch for ch in CHAMBER_IDS if qual_matrix.get(rcp, {}).get(ch, False)]
        elig_chs = [ch for ch in qual_chs if ch not in banned_set]
        if not elig_chs:
            return (
                f"配方 {rcp}（涉及批次 {lot['lot_id']}）的全部已认证腔室 {qual_chs} "
                f"均已被列入临时禁派名单，受工艺资质硬矩阵限制无可用认证腔室。"
            )

    # 2. Check recipe-level available capacity vs workload within horizon_min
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


def solve_etch_schedule(
    quarantined_chamber: str | None,
    down_duration_min: int = 360,
    extra_constraints: dict[str, Any] | None = None,
    wip_scenario_id: str = "default",
) -> dict[str, Any]:
    """Solve 6-chamber Etch dispatch with OR-Tools CP-SAT against static in-place queue baseline."""
    cluster_cfg = load_etch_cluster_config()
    horizon_min = int(cluster_cfg.get("horizon_min", 720))
    qual_matrix: dict[str, dict[str, bool]] = cluster_cfg["qualification_matrix"]
    setup_matrix: dict[str, dict[str, int]] = cluster_cfg["setup_matrix_min"]
    priority_weights: dict[str, int] = cluster_cfg["priority_weights"]
    reroute_penalty_scaled = int(cluster_cfg.get("reroute_penalty_scaled", 15))

    norm_quarantined = normalize_chamber_id(quarantined_chamber)
    constraints_in = extra_constraints if isinstance(extra_constraints, dict) else {}

    if constraints_in.get("down_duration_min") is not None:
        eff_down_min = max(0, int(constraints_in["down_duration_min"]))
    else:
        eff_down_min = max(0, int(down_duration_min)) if norm_quarantined else 0

    raw_pm_windows = [pm for pm in (constraints_in.get("pm_windows") or []) if isinstance(pm, dict)]
    pm_windows: list[dict[str, Any]] = []
    for pm in raw_pm_windows:
        ch = normalize_chamber_id(str(pm.get("chamber_id", "")))
        if ch:
            s_min = max(0, min(int(pm.get("start_min", 0)), horizon_min - 1))
            e_min = max(s_min + 1, min(int(pm.get("end_min", s_min + 60)), horizon_min))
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

    applied_constraints = {
        "pm_windows": pm_windows,
        "temp_banned_chambers": temp_banned_chambers,
        "priority_boost_lots": priority_boost_lots,
    }

    lots = load_wip_scenario(wip_scenario_id)
    for lot in lots:
        if lot["lot_id"].upper() in boost_set:
            lot["priority"] = _boost_priority(lot["priority"])

    # Baseline uses quarantine + PM windows (lots wait on their initial_chamber until unblocked)
    baseline_blocks = _build_blocked_windows(
        quarantined_chamber=norm_quarantined,
        down_duration_min=eff_down_min,
        pm_windows=pm_windows,
        temp_banned_chambers=temp_banned_chambers,
        horizon_min=horizon_min,
    )
    baseline_bars, base_weighted_tard, base_hot_delay = _simulate_baseline(
        lots=lots,
        blocked_windows=baseline_blocks,
        setup_matrix=setup_matrix,
        priority_weights=priority_weights,
    )

    # Quick pre-check: if any lot has zero eligible chambers, immediately return INFEASIBLE
    t_cpsat = time.perf_counter()
    eligible_by_lot: list[list[str]] = []
    for lot in lots:
        rcp = lot["recipe_id"]
        elig = [
            ch
            for ch in CHAMBER_IDS
            if qual_matrix.get(rcp, {}).get(ch, False) and ch not in banned_set
        ]
        eligible_by_lot.append(elig)

    if any(len(elig) == 0 for elig in eligible_by_lot):
        elapsed_ms = round((time.perf_counter() - t_cpsat) * 1000.0, 2)
        reason = _diagnose_infeasibility(lots, qual_matrix, banned_set, baseline_blocks, horizon_min)
        return _build_infeasible_response(
            solve_time_ms=elapsed_ms,
            quarantined_chamber=norm_quarantined,
            down_duration_min=eff_down_min,
            horizon_min=horizon_min,
            applied_constraints=applied_constraints,
            blocked_windows=baseline_blocks,
            baseline_bars=baseline_bars,
            base_weighted_tard=base_weighted_tard,
            base_hot_delay=base_hot_delay,
            conflict_reason=reason,
        )

    # ---------------- Build OR-Tools CP-SAT Model ----------------
    cp_model = _get_cp_model()
    # Compute exact lossless time-tick GCD (e.g. 5 min when all inputs are multiples of 5; 1 min otherwise)
    gcd_candidates: list[int] = [horizon_min, eff_down_min]
    for lot in lots:
        gcd_candidates.extend([int(lot["duration_min"]), int(lot.get("release_min", 0)), int(lot["due_min"])])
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

    x_vars: dict[tuple[int, str], cp_model.IntVar] = {}
    x_not_vars: dict[tuple[int, str], Any] = {}
    chamber_intervals: dict[str, list[cp_model.IntervalVar]] = {ch: [] for ch in CHAMBER_IDS}

    # Fixed blocked intervals (quarantine & PM windows) on non-banned chambers
    for b_idx, blk in enumerate(baseline_blocks):
        ch = blk["chamber_id"]
        if ch in banned_set:
            continue
        b_start = int(blk["start_min"]) // tick
        b_dur = int(blk["duration_min"]) // tick
        if b_dur > 0:
            fixed_iv = model.NewFixedSizeIntervalVar(b_start, b_dur, f"blk_{b_idx}_{ch}")
            chamber_intervals[ch].append(fixed_iv)

    start_vars: list[cp_model.IntVar] = []
    tard_vars: list[cp_model.IntVar] = []
    dur_ticks_list: list[int] = []
    due_ticks_list: list[int] = []
    obj_terms: list[Any] = []

    for j, lot in enumerate(lots):
        dur = int(lot["duration_min"])
        rel = int(lot.get("release_min", 0))
        due = int(lot["due_min"])
        prio = lot["priority"]
        w_prio = int(priority_weights.get(prio, 1))
        elig_chs = eligible_by_lot[j]

        if rel + dur > horizon_min:
            elapsed_ms = round((time.perf_counter() - t_cpsat) * 1000.0, 2)
            return _build_infeasible_response(
                solve_time_ms=elapsed_ms,
                quarantined_chamber=norm_quarantined,
                down_duration_min=eff_down_min,
                horizon_min=horizon_min,
                applied_constraints=applied_constraints,
                blocked_windows=baseline_blocks,
                baseline_bars=baseline_bars,
                base_weighted_tard=base_weighted_tard,
                base_hot_delay=base_hot_delay,
                conflict_reason=f"批次 {lot['lot_id']} 释放时间加加工时长超出 {horizon_min}m 视野。",
            )

        d_t = dur // tick
        r_t = rel // tick
        due_t = due // tick
        dur_ticks_list.append(d_t)
        due_ticks_list.append(due_t)

        s_j = model.NewIntVar(r_t, h_ticks - d_t, f"start_{j}")
        start_vars.append(s_j)

        assign_bools: list[cp_model.IntVar] = []
        for ch in elig_chs:
            x_jm = model.NewBoolVar(f"x_{j}_{ch}")
            iv_jm = model.NewOptionalFixedSizeIntervalVar(s_j, d_t, x_jm, f"iv_{j}_{ch}")
            x_vars[(j, ch)] = x_jm
            x_not_vars[(j, ch)] = x_jm.Not()
            chamber_intervals[ch].append(iv_jm)
            assign_bools.append(x_jm)

            if ch != lot["initial_chamber"]:
                obj_terms.append(reroute_penalty_scaled * x_jm)

        # Unique assignment (unqualified & banned chambers implicitly x_{j,m} = 0)
        model.AddExactlyOne(assign_bools)

        tard_j = model.NewIntVar(0, h_ticks, f"tard_{j}")
        model.Add(tard_j >= (s_j + d_t) - due_t)
        tard_vars.append(tard_j)
        obj_terms.append((w_prio * 100 * tick) * tard_j)

    # Disjunctive NoOverlap on every chamber (lots + quarantine + PM windows)
    for ch in CHAMBER_IDS:
        if len(chamber_intervals[ch]) > 1:
            model.AddNoOverlap(chamber_intervals[ch])

    # Compact sequence-dependent recipe setup clean constraints via shared co-assignment literal
    pair_aux_vars: list[tuple[int, int, cp_model.IntVar, cp_model.IntVar]] = []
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

    # Fast greedy warm-start hint covering 100% of decision variables
    ch_ready: dict[str, int] = {ch: 0 for ch in CHAMBER_IDS}
    ch_last_rcp: dict[str, str | None] = {ch: None for ch in CHAMBER_IDS}
    blocks_by_ch_hint: dict[str, list[dict[str, Any]]] = {ch: [] for ch in CHAMBER_IDS}
    for blk in baseline_blocks:
        blocks_by_ch_hint[blk["chamber_id"]].append(blk)
    for ch in CHAMBER_IDS:
        blocks_by_ch_hint[ch].sort(key=lambda b: b["start_min"])

    hint_ch_of: dict[int, str] = {}
    hint_s_of: dict[int, int] = {}
    hint_order = sorted(
        range(num_lots),
        key=lambda idx: (_PRIORITY_ORDER.get(lots[idx]["priority"], 2), int(lots[idx]["due_min"]), idx),
    )
    for j in hint_order:
        lot = lots[j]
        rcp = lot["recipe_id"]
        dur = int(lot["duration_min"])
        rel = int(lot.get("release_min", 0))
        due = int(lot["due_min"])
        w_p = int(priority_weights.get(lot["priority"], 1))
        best_ch = eligible_by_lot[j][0]
        best_cost = 10**12
        best_s = rel
        for ch in eligible_by_lot[j]:
            prev_r = ch_last_rcp[ch]
            st_req = 0 if prev_r is None else int(setup_matrix[prev_r][rcp])
            c_s = max(ch_ready[ch] + st_req, rel)
            shifted = True
            while shifted:
                shifted = False
                for blk in blocks_by_ch_hint[ch]:
                    if (c_s - st_req) < blk["end_min"] and (c_s + dur) > blk["start_min"]:
                        c_s = max(blk["end_min"], rel)
                        st_req = 0
                        shifted = True
                        break
            c_e = c_s + dur
            if c_e > horizon_min:
                continue
            cost = (w_p * 100) * max(0, c_e - due) + (0 if ch == lot["initial_chamber"] else reroute_penalty_scaled) + c_e
            if cost < best_cost:
                best_cost = cost
                best_ch = ch
                best_s = c_s
        if best_s + dur <= horizon_min:
            s_tick = best_s // tick
            hint_ch_of[j] = best_ch
            hint_s_of[j] = s_tick
            model.AddHint(start_vars[j], s_tick)
            model.AddHint(tard_vars[j], max(0, (s_tick + dur_ticks_list[j]) - due_ticks_list[j]))
            for ch in eligible_by_lot[j]:
                model.AddHint(x_vars[(j, ch)], 1 if ch == best_ch else 0)
            ch_ready[best_ch] = best_s + dur
            ch_last_rcp[best_ch] = rcp

    if len(hint_ch_of) == num_lots:
        for i, j, same_ij, ord_ij in pair_aux_vars:
            is_same = 1 if hint_ch_of[i] == hint_ch_of[j] else 0
            is_ord = 1 if (is_same and hint_s_of[i] <= hint_s_of[j]) else 0
            model.AddHint(same_ij, is_same)
            model.AddHint(ord_ij, is_ord)

    model.Minimize(sum(obj_terms))

    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 2
    solver.parameters.max_time_in_seconds = 1.5
    solver.parameters.cp_model_probing_level = 0
    solver.parameters.linearization_level = 0

    status_code = solver.Solve(model)
    solve_time_ms = round((time.perf_counter() - t_cpsat) * 1000.0, 2)

    if status_code not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        reason = _diagnose_infeasibility(lots, qual_matrix, banned_set, baseline_blocks, horizon_min)
        return _build_infeasible_response(
            solve_time_ms=solve_time_ms,
            quarantined_chamber=norm_quarantined,
            down_duration_min=eff_down_min,
            horizon_min=horizon_min,
            applied_constraints=applied_constraints,
            blocked_windows=baseline_blocks,
            baseline_bars=baseline_bars,
            base_weighted_tard=base_weighted_tard,
            base_hot_delay=base_hot_delay,
            conflict_reason=reason,
        )

    solver_status = "OPTIMAL" if status_code == cp_model.OPTIMAL else "FEASIBLE"

    # Extract per-chamber schedules and compute exact setup clean intervals
    assigned_by_ch: dict[str, list[tuple[int, int, int]]] = {ch: [] for ch in CHAMBER_IDS}
    for j, lot in enumerate(lots):
        chosen_ch = eligible_by_lot[j][0]
        for ch in eligible_by_lot[j]:
            if solver.BooleanValue(x_vars[(j, ch)]):
                chosen_ch = ch
                break
        s_val = int(solver.Value(start_vars[j])) * tick
        e_val = s_val + int(lot["duration_min"])
        assigned_by_ch[chosen_ch].append((s_val, e_val, j))

    blocks_by_ch: dict[str, list[dict[str, Any]]] = {ch: [] for ch in CHAMBER_IDS}
    for blk in baseline_blocks:
        blocks_by_ch[blk["chamber_id"]].append(blk)

    optimized_bars: list[dict[str, Any]] = []
    opt_weighted_tard = 0
    opt_hot_delay = 0
    setup_clean_count = 0

    for ch in CHAMBER_IDS:
        # Sort assigned lots on this chamber by solver start time (tie-break by priority & due_min)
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

            # Left-shift compaction preserving exact CP-SAT chamber assignment & lot ordering
            setup_req = 0 if (idx_in_ch == 0 or prev_rcp is None) else int(setup_matrix[prev_rcp][rcp])
            cand_start = max(cursor + setup_req, rel)
            if idx_in_ch > 0 and _has_intervening_maintenance(ch_blocks, cursor, cand_start):
                setup_req = 0
                cand_start = max(cursor, rel)

            shifted = True
            while shifted:
                shifted = False
                eff_s = cand_start - setup_req
                eff_e = cand_start + dur
                for blk in ch_blocks:
                    if eff_s < blk["end_min"] and eff_e > blk["start_min"]:
                        cand_start = max(blk["end_min"], rel)
                        setup_req = 0
                        shifted = True
                        break

            s_val = cand_start
            e_val = s_val + dur
            setup_min = setup_req

            if setup_min > 0:
                setup_clean_count += 1

            tard = max(0, e_val - due)
            opt_weighted_tard += int(priority_weights.get(prio, 1)) * tard
            if is_hot:
                opt_hot_delay += tard

            init_ch = lot["initial_chamber"]
            optimized_bars.append(
                {
                    "lot_id": lot["lot_id"],
                    "recipe_id": rcp,
                    "priority": prio,
                    "is_hot": is_hot,
                    "chamber_id": ch,
                    "initial_chamber": init_ch,
                    "rerouted": ch != init_ch,
                    "setup_min": setup_min,
                    "setup_start_min": s_val - setup_min,
                    "start_min": s_val,
                    "end_min": e_val,
                    "duration_min": dur,
                    "due_min": due,
                    "tardiness_min": tard,
                    "is_late": tard > 0,
                    "wafer_count": int(lot.get("wafer_count", 25)),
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

    return {
        "ok": True,
        "evidence_id": "MCP:DISP-01",
        "solver_status": solver_status,
        "solve_time_ms": solve_time_ms,
        "quarantined_chamber": norm_quarantined,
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
    down_duration_min: int,
    horizon_min: int,
    applied_constraints: dict[str, Any],
    blocked_windows: list[dict[str, Any]],
    baseline_bars: list[dict[str, Any]],
    base_weighted_tard: int,
    base_hot_delay: int,
    conflict_reason: str,
) -> dict[str, Any]:
    return {
        "ok": False,
        "evidence_id": "MCP:DISP-01",
        "solver_status": "INFEASIBLE",
        "solve_time_ms": solve_time_ms,
        "quarantined_chamber": quarantined_chamber,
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
        },
        "chambers": list(CHAMBER_IDS),
        "blocked_windows": blocked_windows,
        "baseline_bars": baseline_bars,
        "optimized_bars": [],
        "conflict_reason": conflict_reason,
    }
