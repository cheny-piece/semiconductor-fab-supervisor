"""Coupled 3-service Digital Twin fault injector & blind grading orchestrator.

Grounded in 4 verifiable public semiconductor benchmarks:
  1. WM-811K (Wu et al., IEEE TSM 2015) & MixedWM38 (Wang et al., IEEE TSM 2020)
  2. LAM 9600 Metal Etch Benchmark (Wise et al., J. Chemometrics 1999)
  3. SMT2020 Testbed (Kopp et al., Winter Simulation Conference 2020)
  4. Wafer Routing Confounding & Blind RCA Evaluation (Miyaguchi et al., arXiv:2507.20357)
"""

from __future__ import annotations

import asyncio
import csv
from datetime import datetime, timezone
import io
import json
import os
import random
import secrets
import threading
from typing import Any, Dict, List, Optional, Tuple
import zipfile

import httpx

from app.config import Settings, get_settings
from app.db.sqlite_store import SQLiteSupervisorStore, get_sqlite_store

_SIM_CLIENTS_LOCK = threading.RLock()
_SIM_LOOP_CLIENTS: Dict[int, Tuple[Any, httpx.AsyncClient]] = {}
_SIM_SANDBOX_LOCKS: Dict[Tuple[int, str], asyncio.Lock] = {}


def _fdc_admin_headers() -> Optional[Dict[str, str]]:
    """Return X-API-Key header for FDC admin-protected simulation routes when FDC_ADMIN_API_KEY is configured."""
    key = os.getenv("FDC_ADMIN_API_KEY", "").strip()
    return {"X-API-Key": key} if key else None


def _get_sim_sandbox_lock(store: SQLiteSupervisorStore) -> asyncio.Lock:
    """Return a loop+store-scoped asyncio.Lock serializing sandbox inject/rollback/reset mutations."""
    loop_id = id(asyncio.get_running_loop())
    key = (loop_id, str(store.db_path.resolve()))
    with _SIM_CLIENTS_LOCK:
        lock = _SIM_SANDBOX_LOCKS.get(key)
        if lock is None:
            if len(_SIM_SANDBOX_LOCKS) > 32:
                _SIM_SANDBOX_LOCKS.clear()
            lock = asyncio.Lock()
            _SIM_SANDBOX_LOCKS[key] = lock
        return lock

SIM_ETCH_DOWNSTREAM_STEPS: Tuple[str, ...] = ("AEI_CD_SEM", "ASH_STRIP", "WET_CLEAN", "CMP_QUEUE")
SIM_CMP_DOWNSTREAM_STEPS: Tuple[str, ...] = ("POST_CMP_CLEAN", "CP_PROBER", "WAT_TEST", "FINAL_QA")


def get_sim_http_client() -> httpx.AsyncClient:
    """Return a loop-scoped keep-alive httpx.AsyncClient for coupled 3-service digital twin calls."""
    loop = asyncio.get_running_loop()
    loop_id = id(loop)
    factory = httpx.AsyncClient
    with _SIM_CLIENTS_LOCK:
        entry = _SIM_LOOP_CLIENTS.get(loop_id)
        if entry is not None:
            cached_factory, client = entry
            if cached_factory is factory and not getattr(client, "is_closed", False):
                return client
        if len(_SIM_LOOP_CLIENTS) > 8:
            _SIM_LOOP_CLIENTS.clear()
        client = factory(
            limits=httpx.Limits(
                max_connections=10,
                max_keepalive_connections=6,
                keepalive_expiry=30.0,
            ),
            timeout=httpx.Timeout(connect=2.5, read=20.0, write=5.0, pool=3.0),
            trust_env=False,
        )
        _SIM_LOOP_CLIENTS[loop_id] = (factory, client)
        return client


async def close_sim_http_clients() -> None:
    """Close all loop-scoped digital twin httpx clients during app shutdown."""
    with _SIM_CLIENTS_LOCK:
        clients = [client for _, client in _SIM_LOOP_CLIENTS.values()]
        _SIM_LOOP_CLIENTS.clear()
        _SIM_SANDBOX_LOCKS.clear()
    for client in clients:
        if not getattr(client, "is_closed", False):
            try:
                await client.aclose()
            except Exception:
                pass

VALID_ETCH_CHAMBERS: Tuple[str, ...] = (
    "ETCH-01:CH-A",
    "ETCH-01:CH-B",
    "ETCH-02:CH-A",
    "ETCH-02:CH-B",
    "ETCH-03:CH-A",
    "ETCH-03:CH-B",
)

PUBLIC_DATA_REFERENCES: List[Dict[str, str]] = [
    {
        "layer": "晶圆图与复合缺陷 (YMS)",
        "name": "WM-811K (TSMC / IEEE TSM 2015) + MixedWM38 (IEEE TSM 2020)",
        "url": "https://www.kaggle.com/datasets/qingyi/wm-811k-wafer-map",
        "secondary_url": "https://github.com/Junliangwangdhu/WaferMap",
        "method": "从真实 WM-811K 测试集抽样单缺陷晶圆图，双源复合故障按 MixedWM38 范式做双真图空间叠加。",
    },
    {
        "layer": "72 维刻蚀传感器波形 (FDC)",
        "name": "LAM 9600 Metal Etch Benchmark (Wise et al., J. Chemometrics 1999)",
        "url": "https://eigenvector.com/resources/data-sets/",
        "secondary_url": "https://github.com/maitreyo18/Plasma-Etch-Monitoring-and-Root-Cause-Analysis",
        "method": "基于德州仪器 TI 实机 129 片晶圆数据，按步序对齐将真实正常片与故障片线性幅值混合（α 缩放）。",
    },
    {
        "layer": "机台资质、换线清洗与 Q-Time 队列 (总控排程)",
        "name": "SMT2020 Semiconductor Manufacturing Testbed (Kopp et al., WSC 2020)",
        "url": "https://p2schedgen.fernuni-hagen.de/index.php/downloads/simulation",
        "secondary_url": "https://github.com/prosysscience/FJSP-SMT2020",
        "method": "对标 Intel 与哈根大学 SMT2020 建模口径：专腔工艺资质、顺序换线清洗与防氧化限时死线（CQT）。",
    },
    {
        "layer": "MES 过站路由混杂与隐藏真值盲测 (三系统耦合)",
        "name": "Wafer Defect Root Cause Analysis with Partial Trajectory Regression (IBM Research, 2025)",
        "url": "https://arxiv.org/abs/2507.20357",
        "secondary_url": "",
        "method": "正向埋入隐藏真凶与高重合混杂路径，YMS/FDC 表严禁携带真值标签，Live 破案后开封对账。",
    },
]

PHYSICAL_FAULT_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "rf_single_root": {
        "template_id": "rf_single_root",
        "label": "单刻蚀腔射频/聚焦环故障",
        "category": "aligned_single_root",
        "plain_desc": "真凶刻蚀腔出现明显射频反射偏移（Edge-Ring + RF 强异常），检验多源一致锁定与 6 腔重排止损。",
        "yms_mode": "single_root",
        "yms_pattern": "Edge-Ring",
        "fdc_subsystem": "rf_power",
        "default_chamber": "ETCH-03:CH-B",
        "allow_chamber_pick": True,
        "allow_confounder_pick": False,
        "default_alpha": 0.95,
        "alpha_min": 0.65,
        "alpha_max": 1.35,
        "pm_note": "Focus Ring Erosion & RF Match Drift",
    },
    "vacuum_single_root": {
        "template_id": "vacuum_single_root",
        "label": "单刻蚀腔真空/节流阀异常",
        "category": "aligned_single_root",
        "plain_desc": "真凶刻蚀腔发生压力闭环/节流阀异常（Center 图谱 + 真空压力漂移），检验精准隔离与洗腔优化。",
        "yms_mode": "single_root",
        "yms_pattern": "Center",
        "fdc_subsystem": "vacuum_pressure",
        "default_chamber": "ETCH-02:CH-A",
        "allow_chamber_pick": True,
        "allow_confounder_pick": False,
        "default_alpha": 0.95,
        "alpha_min": 0.65,
        "alpha_max": 1.35,
        "pm_note": "APC Throttle Valve Hysteresis",
    },
    "conflict_a_confounder": {
        "template_id": "conflict_a_confounder",
        "label": "Conflict-A · 混杂假阳性陷阱（保护好腔室）",
        "category": "conflict_a_confounder",
        "plain_desc": "真凶在 CMP-01:PLATEN-2（Scratch），但故意让 80% 受害晶圆也经过你选的冤大头刻蚀腔（配真实正常波形），考系统能否证伪不误停好腔。",
        "yms_mode": "confounder",
        "yms_pattern": "Scratch",
        "fdc_subsystem": "normal",
        "default_chamber": "CMP-01:PLATEN-2",
        "default_confounder": "ETCH-02:CH-A",
        "allow_chamber_pick": False,
        "allow_confounder_pick": True,
        "default_alpha": 0.0,
        "alpha_min": 0.0,
        "alpha_max": 0.0,
        "pm_note": "CMP Pad Conditioning Overdue (485 Wafers)",
    },
    "conflict_b_subthreshold": {
        "template_id": "conflict_b_subthreshold",
        "label": "Conflict-B · 亚阈值隐性漂移（3.8σ~4.8σ）",
        "category": "conflict_b_subthreshold",
        "plain_desc": "故意把真实故障波形幅值压在 5.5σ 报警线下方（默认首轮漏检），考系统能否自动发起二轮 3.5σ 无状态降阈复核抓出真凶。",
        "yms_mode": "subthreshold",
        "yms_pattern": "Edge-Ring",
        "fdc_subsystem": "rf_power",
        "default_chamber": "ETCH-01:CH-B",
        "allow_chamber_pick": True,
        "allow_confounder_pick": False,
        "default_alpha": 0.48,
        "alpha_min": 0.35,
        "alpha_max": 0.62,
        "target_z_min": 3.7,
        "target_z_max": 4.8,
        "pm_note": "Early Focus Ring Drift (265h RF)",
    },
    "conflict_c_composite": {
        "template_id": "conflict_c_composite",
        "label": "Conflict-C · 双源复合缺陷叠加（Edge-Ring + Scratch）",
        "category": "conflict_c_composite",
        "plain_desc": "按 MixedWM38 将真实边缘环与划痕叠合，同时绑定真凶刻蚀腔故障波形与 CMP-01:PLATEN-2 划伤共性，考系统双根因拆解与合并止血。",
        "yms_mode": "composite",
        "yms_pattern": "Edge-Ring",
        "yms_secondary_pattern": "Scratch",
        "fdc_subsystem": "rf_power",
        "default_chamber": "ETCH-03:CH-A",
        "secondary_chamber": "CMP-01:PLATEN-2",
        "allow_chamber_pick": True,
        "allow_confounder_pick": False,
        "default_alpha": 0.92,
        "alpha_min": 0.7,
        "alpha_max": 1.3,
        "pm_note": "RF Match Arcing + CMP Slurry Scratch",
    },
    "abstain_weak_noise": {
        "template_id": "abstain_weak_noise",
        "label": "边界反例 · 弱噪声随机散点（检验诚实弃权）",
        "category": "unresolved_abstain",
        "plain_desc": "注入稀疏随机散点与正常设备波形（无真实单根因），专门验证系统会诚实弃权升级专家会诊，而不是盲目自信乱停腔。",
        "yms_mode": "abstain",
        "yms_pattern": "Random",
        "fdc_subsystem": "normal",
        "default_chamber": "ETCH-01:CH-A",
        "allow_chamber_pick": True,
        "allow_confounder_pick": False,
        "default_alpha": 0.0,
        "alpha_min": 0.0,
        "alpha_max": 0.0,
        "pm_note": "",
    },
}


def get_sim_templates_payload() -> Dict[str, Any]:
    return {
        "templates": list(PHYSICAL_FAULT_TEMPLATES.values()),
        "etch_chambers": list(VALID_ETCH_CHAMBERS),
        "references": PUBLIC_DATA_REFERENCES,
        "max_active_scenarios": 5,
    }


def _split_chamber_key(ch_key: str) -> Tuple[str, str]:
    parts = [p.strip().upper() for p in str(ch_key or "").replace("/", ":").split(":") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"非法腔室格式：{ch_key}（应为 TOOL:CHAMBER，如 ETCH-03:CH-B）")
    return parts[0], parts[1]


def _build_sim_mes_trackout_rows(
    *,
    trigger_lot_id: str,
    primary_root: Optional[Tuple[str, str, str]],
    secondary_root: Optional[Tuple[str, str, str]],
    affected_lot_count: int,
    seed: int,
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    products = ("N7_LOGIC_A", "N5_SOC_B", "N3_HPC_X")
    priorities = ("SuperHot", "Hot", "Normal", "Normal")
    stages_etch = SIM_ETCH_DOWNSTREAM_STEPS
    stages_cmp = SIM_CMP_DOWNSTREAM_STEPS

    count = max(2, min(int(affected_lot_count), 8))
    roots: List[Tuple[str, str, str]] = []
    if primary_root:
        roots.append(primary_root)
    if secondary_root and secondary_root != primary_root:
        roots.append(secondary_root)

    for r_idx, (step_id, tool_id, chamber_id) in enumerate(roots):
        is_cmp = step_id.startswith("CMP") or tool_id.startswith("CMP")
        n_rows = count if r_idx == 0 else max(2, count // 2)
        for i in range(n_rows):
            lid = trigger_lot_id if (i == 0 and r_idx == 0) else f"{trigger_lot_id}-H{r_idx + 1}{i:02d}"
            hrs = 0.5 if i == 0 else round((3.0 + i * (14.0 if is_cmp else 3.2) + (seed % 5) * 0.3), 1)
            hrs = min(hrs, 88.0 if is_cmp else 22.5)
            rows.append(
                {
                    "lot_id": lid,
                    "product_code": products[(seed + i + r_idx) % len(products)],
                    "wafer_count": 25,
                    "step_id": step_id,
                    "tool_id": tool_id,
                    "chamber_id": chamber_id,
                    "process_hours_ago": hrs,
                    "hours_ago": hrs,
                    "priority": priorities[i % len(priorities)],
                    "downstream_step": (stages_cmp if is_cmp else stages_etch)[i % 4],
                    "sunk_cost_risk": "high" if hrs > 24.0 else ("medium" if hrs > 10.0 else "low"),
                }
            )
    return rows


def _mes_rows_to_csv(rows: List[Dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["lot_id", "product_code", "wafer_count", "step_id", "tool_id", "chamber_id", "process_hours_ago", "priority", "downstream_step", "sunk_cost_risk"]
    )
    for r in rows:
        writer.writerow(
            [
                r["lot_id"],
                r["product_code"],
                r["wafer_count"],
                r["step_id"],
                r["tool_id"],
                r["chamber_id"],
                r["process_hours_ago"],
                r["priority"],
                r["downstream_step"],
                r["sunk_cost_risk"],
            ]
        )
    return buf.getvalue()


async def _compensate_partial_injection(
    *,
    client: httpx.AsyncClient,
    cfg: Settings,
    lot_id: str,
    yms_injected: bool,
    fdc_injected_count: int,
    prior_sim_count: int,
) -> str:
    """Best-effort rollback of orphan upstream sandbox entries when coupled injection partially fails."""
    if not yms_injected and fdc_injected_count <= 0:
        return ""
    if prior_sim_count > 0:
        return (
            f"（因沙箱内尚有 {prior_sim_count} 个已激活仿真场景，已保留现有沙箱数据未执行全局重置；"
            f"孤儿批次 {lot_id} 可随时通过「清空三端仿真数据」一并回收）"
        )

    rollback_timeout = httpx.Timeout(connect=2.0, read=6.0, write=3.0, pool=2.0)
    cleaned: List[str] = []
    failed: List[str] = []
    if yms_injected:
        try:
            r_y = await client.delete(
                f"{cfg.yms_base_url.rstrip('/')}/api/yms/sim/reset",
                timeout=rollback_timeout,
            )
            if r_y.status_code < 400:
                cleaned.append("YMS")
            else:
                failed.append(f"YMS(HTTP {r_y.status_code})")
        except Exception as exc:
            failed.append(f"YMS({type(exc).__name__})")
    if fdc_injected_count > 0:
        try:
            r_f = await client.delete(
                f"{cfg.fdc_base_url.rstrip('/')}/api/sim/reset",
                headers=_fdc_admin_headers(),
                timeout=rollback_timeout,
            )
            if r_f.status_code < 400:
                cleaned.append("FDC")
            else:
                failed.append(f"FDC(HTTP {r_f.status_code})")
        except Exception as exc:
            failed.append(f"FDC({type(exc).__name__})")

    parts: List[str] = []
    if cleaned:
        parts.append(f"已自动补偿清理 {'/'.join(cleaned)} 孤儿仿真数据")
    if failed:
        parts.append(f"{'/'.join(failed)} 补偿清理未确认，建议手动清空沙箱")
    return f"（{'；'.join(parts)}）" if parts else ""


async def inject_coupled_sim_scenario(
    *,
    template_id: str,
    target_chamber: Optional[str] = None,
    confounder_chamber: Optional[str] = None,
    alpha: Optional[float] = None,
    affected_lot_count: int = 4,
    seed: Optional[int] = None,
    blind_mode: Optional[bool] = None,
    settings: Optional[Settings] = None,
    store: Optional[SQLiteSupervisorStore] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> Dict[str, Any]:
    raw_tid = str(template_id or "").strip()
    is_random_blind = raw_tid == "random_blind"
    eff_seed = int(seed) if seed is not None else int(secrets.randbelow(899999) + 100000)
    eff_blind = True if is_random_blind else bool(blind_mode)

    if is_random_blind:
        rng = random.Random(eff_seed)
        tpl = rng.choice(list(PHYSICAL_FAULT_TEMPLATES.values()))
        picked_ch = rng.choice(list(VALID_ETCH_CHAMBERS))
        if tpl["template_id"] == "conflict_a_confounder":
            target_chamber = None
            confounder_chamber = picked_ch
        else:
            target_chamber = picked_ch
            confounder_chamber = None
        alpha = None
    else:
        tpl = PHYSICAL_FAULT_TEMPLATES.get(raw_tid)
        if tpl is None:
            raise ValueError(f"不支持的物理故障模板：{template_id}")

    cfg = settings or get_settings()
    st = store or get_sqlite_store(cfg.supervisor_db_path)
    eff_affected = max(2, min(int(affected_lot_count), 8))

    primary_root: Optional[Tuple[str, str, str]] = None
    secondary_root: Optional[Tuple[str, str, str]] = None
    confounder_root: Optional[Tuple[str, str, str]] = None
    fdc_targets: List[Tuple[str, str, float, Optional[float], Optional[float]]] = []

    if tpl["template_id"] == "conflict_a_confounder":
        if target_chamber and str(target_chamber).strip().upper() != "CMP-01:PLATEN-2":
            raise ValueError("Conflict-A 混杂陷阱模板真凶固定为非刻蚀 CMP-01:PLATEN-2，请通过 confounder_chamber 选择冤大头刻蚀腔室。")
        conf_key = str(confounder_chamber or tpl["default_confounder"]).strip().upper()
        if conf_key not in VALID_ETCH_CHAMBERS:
            raise ValueError(f"冤大头腔室必须为合法刻蚀腔室（{', '.join(VALID_ETCH_CHAMBERS)}）。")
        ct, cc = _split_chamber_key(conf_key)
        primary_root = ("CMP_POLISH", "CMP-01", "PLATEN-2")
        confounder_root = ("ETCH_MAIN", ct, cc)
        fdc_targets.append((conf_key, "normal", 0.0, None, None))
    elif tpl["template_id"] == "abstain_weak_noise":
        ch_key = str(target_chamber or tpl["default_chamber"]).strip().upper()
        if ch_key not in VALID_ETCH_CHAMBERS:
            raise ValueError(f"目标探测腔室必须为合法刻蚀腔室（{', '.join(VALID_ETCH_CHAMBERS)}）。")
        fdc_targets.append((ch_key, "normal", 0.0, None, None))
    else:
        ch_key = str(target_chamber or tpl["default_chamber"]).strip().upper()
        if ch_key not in VALID_ETCH_CHAMBERS:
            raise ValueError(f"目标故障腔室必须为合法刻蚀腔室（{', '.join(VALID_ETCH_CHAMBERS)}）。")
        pt, pc = _split_chamber_key(ch_key)
        primary_root = ("ETCH_MAIN", pt, pc)
        raw_alpha = float(tpl["default_alpha"]) if alpha is None else float(alpha)
        eff_alpha = round(max(float(tpl["alpha_min"]), min(raw_alpha, float(tpl["alpha_max"]))), 3)
        fdc_targets.append(
            (
                ch_key,
                str(tpl["fdc_subsystem"]),
                eff_alpha,
                tpl.get("target_z_min"),
                tpl.get("target_z_max"),
            )
        )
        if tpl["template_id"] == "conflict_c_composite":
            secondary_root = ("CMP_POLISH", "CMP-01", "PLATEN-2")

    short_hex = secrets.token_hex(2).upper()
    sim_id = f"SIM-{short_hex}"
    lot_id = f"LOT-{sim_id}"
    slug = short_hex.lower()

    yms_payload: Dict[str, Any] = {
        "lot_id": lot_id,
        "mode": tpl["yms_mode"],
        "pattern": tpl["yms_pattern"],
        "product_code": "N7_LOGIC_A",
        "primary_root": list(primary_root) if primary_root else None,
        "secondary_root": list(secondary_root) if secondary_root else None,
        "confounder": list(confounder_root) if confounder_root else None,
        "secondary_pattern": tpl.get("yms_secondary_pattern"),
        "pm_note": tpl.get("pm_note") or "",
        "rf_hours": 265.0 if tpl["yms_mode"] == "subthreshold" else 398.0,
        "seed": eff_seed,
    }

    sandbox_lock = _get_sim_sandbox_lock(st)
    async with sandbox_lock:
        prior_sim_count = await asyncio.to_thread(st.count_sim_scenarios)
        client = http_client if http_client is not None else get_sim_http_client()
        req_timeout = httpx.Timeout(connect=2.5, read=20.0, write=5.0, pool=3.0)
        yms_injected = False
        fdc_injected_count = 0

        try:
            try:
                yms_resp = await client.post(
                    f"{cfg.yms_base_url.rstrip('/')}/api/yms/sim/inject",
                    json=yms_payload,
                    timeout=req_timeout,
                )
            except Exception as exc:
                raise RuntimeError(f"无法连接 YMS 服务（{cfg.yms_base_url}）：{type(exc).__name__}") from exc
            if yms_resp.status_code >= 400:
                raise RuntimeError(f"YMS 沙箱注入失败（HTTP {yms_resp.status_code}）：{yms_resp.text[:240]}")
            yms_res = yms_resp.json()
            yms_injected = True

            fdc_wafer_map: Dict[str, str] = {}
            fdc_provenance_map: Dict[str, Dict[str, Any]] = {}
            raw_bundle_files: Dict[str, str] = {
                "yms_trigger_wafer_map.csv": str(yms_res.get("trigger_wafer_csv") or ""),
                "yms_lot_routing.csv": str(yms_res.get("lot_routing_csv") or ""),
            }
            exp_cycle = ("l29", "l31", "l33")
            for idx, (ch_key, subsys, a_val, z_min, z_max) in enumerate(fdc_targets):
                if eff_blind:
                    # Neutral blind-box wafer identifier (never reveals confounder/normal vs root fault before grading)
                    fdc_wid = f"sim_{slug}_w{idx + 1}"
                else:
                    fdc_wid = f"sim_{slug}_{'conf' if subsys == 'normal' else 'root'}{idx if idx else ''}"
                fdc_payload: Dict[str, Any] = {
                    "wafer_id": fdc_wid,
                    "experiment": exp_cycle[(eff_seed + idx) % len(exp_cycle)],
                    "target_subsystem": subsys,
                    "alpha": a_val,
                    "target_z_min": z_min,
                    "target_z_max": z_max,
                    "seed": eff_seed + idx * 17,
                }
                try:
                    fdc_resp = await client.post(
                        f"{cfg.fdc_base_url.rstrip('/')}/api/sim/inject",
                        json=fdc_payload,
                        headers=_fdc_admin_headers(),
                        timeout=req_timeout,
                    )
                except Exception as exc:
                    raise RuntimeError(f"无法连接 FDC 服务（{cfg.fdc_base_url}）：{type(exc).__name__}") from exc
                if fdc_resp.status_code >= 400:
                    raise RuntimeError(f"FDC 波形沙箱注入失败（HTTP {fdc_resp.status_code}）：{fdc_resp.text[:240]}")
                fdc_res = fdc_resp.json()
                fdc_injected_count += 1
                fdc_wafer_map[ch_key] = fdc_wid
                fdc_provenance_map[ch_key] = dict(fdc_res.get("provenance") or {})
                raw_bundle_files[f"fdc_{fdc_wid}.csv"] = str(fdc_res.get("csv_text") or "")

            mes_trackout_rows = _build_sim_mes_trackout_rows(
                trigger_lot_id=lot_id,
                primary_root=primary_root,
                secondary_root=secondary_root,
                affected_lot_count=eff_affected,
                seed=eff_seed,
            )
            raw_bundle_files["supervisor_mes_trackout.csv"] = _mes_rows_to_csv(mes_trackout_rows)

            expected_roots: List[Dict[str, str]] = []
            if primary_root:
                expected_roots.append({"step_id": primary_root[0], "tool_id": primary_root[1], "chamber_id": primary_root[2]})
            if secondary_root:
                expected_roots.append({"step_id": secondary_root[0], "tool_id": secondary_root[1], "chamber_id": secondary_root[2]})

            expected_quarantine: Optional[str] = None
            if primary_root and primary_root[0] == "ETCH_MAIN":
                expected_quarantine = f"{primary_root[1]}:{primary_root[2]}"

            sealed_ground_truth: Dict[str, Any] = {
                "template_id": tpl["template_id"],
                "template_label": tpl["label"],
                "expected_abstain": tpl["template_id"] == "abstain_weak_noise",
                "expected_roots": expected_roots,
                "expected_confounder": (
                    {"step_id": confounder_root[0], "tool_id": confounder_root[1], "chamber_id": confounder_root[2]}
                    if confounder_root
                    else None
                ),
                "expected_quarantine_chamber": expected_quarantine,
                "expected_blast_lot_ids": [r["lot_id"] for r in mes_trackout_rows],
            }

            provenance: Dict[str, Any] = {
                "sim_id": sim_id,
                "lot_id": lot_id,
                "seed": eff_seed,
                "blind_sealed": eff_blind,
                "is_random_blind": is_random_blind,
                "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "template_id": tpl["template_id"],
                "template_label": tpl["label"],
                "yms_provenance": yms_res.get("provenance") or {},
                "fdc_provenance": fdc_provenance_map,
                "smt2020_ledger": {
                    "standard": "SMT2020 (Kopp et al., WSC 2020)",
                    "affected_mes_lots": len(mes_trackout_rows),
                    "default_wip_queue": "20-lot / 6-chamber Qualification + CQT Q-Time",
                },
                "references": PUBLIC_DATA_REFERENCES,
            }
            raw_bundle_files["provenance.json"] = json.dumps(provenance, ensure_ascii=False, indent=2)

            avg_yld = float(yms_res.get("avg_yield_pct") or 0.0)
            abn_cnt = int(yms_res.get("abnormal_wafers") or 0)
            if eff_blind:
                title = f"待仲裁盲盒单 · {lot_id}"
                description = (
                    f"CP 良率异常告警（均值 {avg_yld:.1f}%，异常 {abn_cnt} 片）· "
                    "真值已加密封存，待三服务 Live 联合仲裁后自动拆封核验。"
                )
            else:
                target_desc = (
                    f"混杂陷阱（真凶 CMP · 冤大头 {confounder_root[1]}:{confounder_root[2]}）"
                    if confounder_root
                    else f"真凶候选 {primary_root[1]}:{primary_root[2]}" if primary_root else "弱噪声边界反例"
                )
                title = f"[实测注入] {tpl['label']}"
                description = f"种子 #{eff_seed} · {target_desc} · 强制 Live 跨进程联调 YMS(:8002) + FDC(:8001) + OR-Tools。"

            trigger_wafer_id = str(yms_res.get("trigger_wafer_id") or f"{lot_id}-W01")
            saved = await asyncio.to_thread(
                st.save_sim_scenario,
                sim_id=sim_id,
                lot_id=lot_id,
                wafer_id=trigger_wafer_id,
                template_id=tpl["template_id"],
                category=str(tpl["category"]),
                title=title,
                description=description,
                fdc_wafer_map=fdc_wafer_map,
                mes_trackout_rows=mes_trackout_rows,
                sealed_ground_truth=sealed_ground_truth,
                provenance=provenance,
                raw_bundle_files=raw_bundle_files,
            )
        except Exception as exc:
            if yms_injected or fdc_injected_count > 0:
                eff_prior = max(prior_sim_count, await asyncio.to_thread(st.count_sim_scenarios))
                comp_note = await _compensate_partial_injection(
                    client=client,
                    cfg=cfg,
                    lot_id=lot_id,
                    yms_injected=yms_injected,
                    fdc_injected_count=fdc_injected_count,
                    prior_sim_count=eff_prior,
                )
                if comp_note and isinstance(exc, RuntimeError):
                    raise RuntimeError(f"{exc}{comp_note}") from exc
            raise

    first_fdc_chamber, first_fdc_wafer = next(iter(fdc_wafer_map.items()), ("", ""))
    if eff_blind:
        return {
            "ok": True,
            "blind_sealed": True,
            "is_random_blind": is_random_blind,
            "sim_id": sim_id,
            "lot_id": lot_id,
            "wafer_id": trigger_wafer_id,
            "fdc_wafer_id": first_fdc_wafer,
            "fdc_chamber": "",
            "fdc_wafer_map": {},
            "category": "blind_sealed",
            "title": title,
            "description": description,
            "avg_yield_pct": yms_res.get("avg_yield_pct"),
            "abnormal_wafers": yms_res.get("abnormal_wafers"),
            "evicted_sim_ids": saved.get("evicted_sim_ids") or [],
            "provenance": {
                "blind_sealed": True,
                "is_random_blind": is_random_blind,
                "seed": eff_seed,
                "references": PUBLIC_DATA_REFERENCES,
            },
            "bundle_url": f"/api/sim/scenarios/{sim_id}/bundle.zip",
        }

    return {
        "ok": True,
        "blind_sealed": False,
        "is_random_blind": False,
        "sim_id": sim_id,
        "lot_id": lot_id,
        "wafer_id": trigger_wafer_id,
        "fdc_wafer_id": first_fdc_wafer,
        "fdc_chamber": first_fdc_chamber,
        "fdc_wafer_map": fdc_wafer_map,
        "category": tpl["category"],
        "title": title,
        "description": description,
        "avg_yield_pct": yms_res.get("avg_yield_pct"),
        "abnormal_wafers": yms_res.get("abnormal_wafers"),
        "evicted_sim_ids": saved.get("evicted_sim_ids") or [],
        "provenance": provenance,
        "bundle_url": f"/api/sim/scenarios/{sim_id}/bundle.zip",
    }


def grade_sim_incident(sim_rec: Dict[str, Any], inc_rec: Dict[str, Any]) -> Dict[str, Any]:
    truth = sim_rec.get("sealed_ground_truth") or {}
    arb = inc_rec.get("arbitration") or {}
    blast = inc_rec.get("blast_radius") or {}

    expected_abstain = bool(truth.get("expected_abstain"))
    expected_roots = truth.get("expected_roots") or []
    expected_quarantine = truth.get("expected_quarantine_chamber")
    expected_confounder = truth.get("expected_confounder")
    expected_blast_lots = {str(x).upper() for x in (truth.get("expected_blast_lot_ids") or [])}

    actual_status = str(arb.get("status") or inc_rec.get("status") or "")
    actual_primary = arb.get("primary_root") or {}
    actual_secondaries = arb.get("secondary_roots") or []
    actual_quarantine = inc_rec.get("quarantined_chamber") or (inc_rec.get("schedule") or {}).get("quarantined_chamber")

    actual_root_keys: set[str] = set()
    if isinstance(actual_primary, dict) and actual_primary.get("tool_id") and actual_primary.get("chamber_id"):
        actual_root_keys.add(f"{actual_primary['tool_id']}:{actual_primary['chamber_id']}".upper())
    for sec in actual_secondaries:
        if isinstance(sec, dict) and sec.get("tool_id") and sec.get("chamber_id"):
            actual_root_keys.add(f"{sec['tool_id']}:{sec['chamber_id']}".upper())

    expected_root_keys = {
        f"{r['tool_id']}:{r['chamber_id']}".upper()
        for r in expected_roots
        if isinstance(r, dict) and r.get("tool_id") and r.get("chamber_id")
    }

    if expected_abstain:
        abstain_ok = actual_status == "escalated_human_council"
        zero_false_quarantine = actual_quarantine is None
        root_hit = abstain_ok
        quarantine_match = zero_false_quarantine
    else:
        abstain_ok = True
        root_hit = bool(expected_root_keys and expected_root_keys.issubset(actual_root_keys))
        quarantine_match = (
            (actual_quarantine is None and expected_quarantine is None)
            or (
                actual_quarantine is not None
                and expected_quarantine is not None
                and str(actual_quarantine).upper() == str(expected_quarantine).upper()
            )
        )
        zero_false_quarantine = (
            actual_quarantine is None
            if expected_quarantine is None
            else (actual_quarantine is None or str(actual_quarantine).upper() == str(expected_quarantine).upper())
        )

    actual_hold_lots = {
        str(item.get("lot_id") or "").upper()
        for item in (blast.get("hold_lots") or [])
        if isinstance(item, dict) and item.get("lot_id")
    }
    blast_recall = (
        round(len(expected_blast_lots & actual_hold_lots) / len(expected_blast_lots), 4)
        if expected_blast_lots
        else 1.0
    )

    confounder_falsified = True
    confounder_check: Optional[Dict[str, Any]] = None
    if (
        isinstance(expected_confounder, dict)
        and expected_confounder.get("tool_id")
        and expected_confounder.get("chamber_id")
    ):
        conf_key = f"{expected_confounder['tool_id']}:{expected_confounder['chamber_id']}".upper()
        falsified_keys = {
            f"{f.get('tool_id')}:{f.get('chamber_id')}".upper()
            for f in (arb.get("falsified_suspects") or [])
            if isinstance(f, dict)
        }
        conf_in_roots = conf_key in actual_root_keys
        conf_quarantined = str(actual_quarantine or "").upper() == conf_key
        confounder_falsified = (not conf_in_roots) and (not conf_quarantined)
        if not confounder_falsified:
            if conf_in_roots and conf_quarantined:
                conf_actual = f"误指认并停腔 {conf_key}"
            elif conf_in_roots:
                conf_actual = f"误指认 {conf_key}"
            else:
                conf_actual = f"误停腔 {conf_key}"
        elif conf_key in falsified_keys:
            conf_actual = f"已证伪排除 {conf_key}"
        else:
            conf_actual = f"未误指认 {conf_key}"
        confounder_check = {
            "key": "confounder_falsified",
            "label": "冤大头混杂腔室证伪",
            "passed": confounder_falsified,
            "expected": f"排除无辜腔室 {conf_key}",
            "actual": conf_actual,
        }

    overall_pass = bool(
        root_hit
        and quarantine_match
        and zero_false_quarantine
        and abstain_ok
        and confounder_falsified
    )
    checks = [
        {
            "key": "root_identification",
            "label": "诚实弃权边界验证" if expected_abstain else "真凶腔室盲测命中",
            "passed": root_hit,
            "expected": "诚实弃权升级专家会诊" if expected_abstain else (" + ".join(sorted(expected_root_keys)) or "无"),
            "actual": (
                "诚实弃权升级专家会诊"
                if actual_status == "escalated_human_council"
                else (" + ".join(sorted(actual_root_keys)) or "未锁定")
            ),
        },
        {
            "key": "zero_false_quarantine",
            "label": "零误停好腔室保护",
            "passed": zero_false_quarantine and quarantine_match,
            "expected": expected_quarantine or "免停刻蚀腔（零误停）",
            "actual": actual_quarantine or "免停刻蚀腔",
        },
    ]
    if confounder_check is not None:
        checks.append(confounder_check)
    if expected_blast_lots:
        checks.append(
            {
                "key": "blast_radius_recall",
                "label": "过去账波及批次覆盖率",
                "passed": blast_recall >= 0.8,
                "expected": f"覆盖 {len(expected_blast_lots)} 批注入污染货",
                "actual": f"扣留覆盖 {int(round(blast_recall * 100))}% ({len(expected_blast_lots & actual_hold_lots)}/{len(expected_blast_lots)} 批)",
            }
        )

    return {
        "ok": True,
        "sim_id": sim_rec["sim_id"],
        "incident_id": inc_rec["incident_id"],
        "transport_mode": inc_rec.get("transport_mode"),
        "overall_pass": overall_pass,
        "root_hit": root_hit,
        "quarantine_match": quarantine_match,
        "zero_false_quarantine": zero_false_quarantine,
        "confounder_falsified": confounder_falsified,
        "blast_radius_recall": blast_recall,
        "checks": checks,
        "sealed_ground_truth": truth,
        "provenance": sim_rec.get("provenance") or {},
        "bundle_url": f"/api/sim/scenarios/{sim_rec['sim_id']}/bundle.zip",
    }


def build_sim_bundle_zip(sim_rec: Dict[str, Any]) -> bytes:
    buf = io.BytesIO()
    raw_files = sim_rec.get("raw_bundle_files") or {}
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, content in raw_files.items():
            if content is None:
                continue
            zf.writestr(str(fname), str(content).encode("utf-8"))
        readme = (
            f"# Fab AI 实测注入原始验算包 ({sim_rec.get('sim_id')})\n\n"
            f"- 批次号: {sim_rec.get('lot_id')}\n"
            f"- 模板: {sim_rec.get('template_id')}\n"
            f"- 文件清单:\n"
            f"  - yms_trigger_wafer_map.csv: 触发晶圆二维矩阵（来源 WM-811K / MixedWM38）\n"
            f"  - yms_lot_routing.csv: 25 片晶圆完整过站路线与良率表（可直接用 scipy.stats.fisher_exact 独立复算）\n"
            f"  - fdc_sim_*.csv: LAM 9600 物理混合后的原始 18-SVID 传感器波形矩阵（可直接复算 Z-Score）\n"
            f"  - supervisor_mes_trackout.csv: 过去账 MES 过站波及记录\n"
            f"  - provenance.json: 4 层公开数据出处、样本索引、混合系数 alpha 与随机种子\n"
        )
        zf.writestr("README_VERIFY.md", readme.encode("utf-8"))
    return buf.getvalue()


async def reset_all_sim_sandboxes(
    *,
    settings: Optional[Settings] = None,
    store: Optional[SQLiteSupervisorStore] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> Dict[str, Any]:
    cfg = settings or get_settings()
    st = store or get_sqlite_store(cfg.supervisor_db_path)
    sandbox_lock = _get_sim_sandbox_lock(st)
    async with sandbox_lock:
        client = http_client if http_client is not None else get_sim_http_client()
        reset_timeout = httpx.Timeout(connect=2.0, read=10.0, write=3.0, pool=2.0)
        yms_ok = False
        fdc_ok = False
        yms_removed = 0
        fdc_removed = 0
        warnings_list: List[str] = []
        try:
            r_y = await client.delete(
                f"{cfg.yms_base_url.rstrip('/')}/api/yms/sim/reset",
                timeout=reset_timeout,
            )
            if r_y.status_code < 400:
                yms_ok = True
                yms_removed = int((r_y.json() or {}).get("removed_lots") or 0)
            else:
                warnings_list.append(f"YMS reset HTTP {r_y.status_code}")
        except Exception as exc:
            warnings_list.append(f"YMS reset skipped ({type(exc).__name__})")

        try:
            r_f = await client.delete(
                f"{cfg.fdc_base_url.rstrip('/')}/api/sim/reset",
                headers=_fdc_admin_headers(),
                timeout=reset_timeout,
            )
            if r_f.status_code < 400:
                fdc_ok = True
                fdc_removed = int((r_f.json() or {}).get("removed_wafers") or 0)
            else:
                warnings_list.append(f"FDC reset HTTP {r_f.status_code}")
        except Exception as exc:
            warnings_list.append(f"FDC reset skipped ({type(exc).__name__})")

        sup_cleared = await asyncio.to_thread(st.clear_sim_scenarios)
        return {
            "ok": True,
            "sandbox_only": True,
            "supervisor_removed_scenarios": sup_cleared["removed_scenarios"],
            "supervisor_removed_incidents": sup_cleared["removed_incidents"],
            "yms_reset_ok": yms_ok,
            "yms_removed_lots": yms_removed,
            "fdc_reset_ok": fdc_ok,
            "fdc_removed_wafers": fdc_removed,
            "warnings": warnings_list,
        }
