"""Offline recorder generating 24 real A2A evaluation scenarios from LAM 9600 & WM-811K + DuckDB."""

from __future__ import annotations

import __future__
from contextlib import contextmanager
from hashlib import sha256
import importlib
import importlib.abc
import importlib.machinery
import json
from pathlib import Path
import sys
import tempfile
from typing import Any, Iterator

from fastapi.testclient import TestClient

SUPERVISOR_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = SUPERVISOR_ROOT.parent
FDC_ROOT = WORKSPACE_ROOT / "semiconductor-fdc-agent"
YMS_ROOT = WORKSPACE_ROOT / "semiconductor-yms-agent"
OUTPUT_PATH = SUPERVISOR_ROOT / "data" / "snapshots" / "a2a_recorded_fixtures.jsonl"

# Verified normal LAM 9600 calibration wafers (max_abs_z < 2.2, is_anomaly=False at both Z=5.5 and Z=3.5)
NORMAL_FDC_POOL: tuple[str, ...] = (
    "l2901",
    "l2902",
    "l2906",
    "l2907",
    "l2908",
    "l2911",
    "l2912",
)

SCENARIO_DEFINITIONS: list[dict[str, Any]] = [
    # ==================== 1. normal_fast_pass (4) ====================
    {
        "scenario_id": "SCEN-01",
        "featured": True,
        "category": "normal_fast_pass",
        "title": "N7 逻辑批次高良率正常放行（0-Token 快路径）",
        "description": "CP 实测良率 >=97%，ONNX 高置信度判定无空间缺陷（none），零大模型开销秒级直接放行。",
        "lot_id": "LOT-202612-06",
        "wafer_id": "LOT-202612-06-W01",
        "fdc_wafer_map": {"ETCH-03:CH-A": "l2901", "ETCH-02:CH-A": "l2902"},
        "ground_truth_roots": [],
        "should_quarantine_etch_chamber": None,
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-02",
        "featured": False,
        "category": "normal_fast_pass",
        "title": "N5 SoC 量产基线批次正常放行",
        "description": "N5 主力产品批次良率处于控制线内，刻蚀与薄膜腔室均处于平稳状态，走确定性快路径放行。",
        "lot_id": "LOT-202612-07",
        "wafer_id": "LOT-202612-07-W01",
        "fdc_wafer_map": {"ETCH-01:CH-A": "l2902", "ETCH-01:CH-B": "l2906"},
        "ground_truth_roots": [],
        "should_quarantine_etch_chamber": None,
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-03",
        "featured": False,
        "category": "normal_fast_pass",
        "title": "PM 保养暖机后首检批次合格放行",
        "description": "预防性维护（PM）与 Seasoning 暖机完成后首检晶圆无异常图案，传感器基线平稳。",
        "lot_id": "LOT-202612-08",
        "wafer_id": "LOT-202612-08-W01",
        "fdc_wafer_map": {"ETCH-02:CH-B": "l2907", "ETCH-03:CH-B": "l2908"},
        "ground_truth_roots": [],
        "should_quarantine_etch_chamber": None,
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-04",
        "featured": False,
        "category": "normal_fast_pass",
        "title": "SuperHot 重点客户批次 CP 正常放行",
        "description": "高优客户急件 CP 终测良率优秀，ONNX 0-Token 快速放行进入下一工段。",
        "lot_id": "LOT-202612-09",
        "wafer_id": "LOT-202612-09-W01",
        "fdc_wafer_map": {"ETCH-01:CH-A": "l2911", "ETCH-03:CH-A": "l2912"},
        "ground_truth_roots": [],
        "should_quarantine_etch_chamber": None,
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    # ==================== 2. aligned_single_root (5) ====================
    {
        "scenario_id": "SCEN-05",
        "featured": True,
        "category": "aligned_single_root",
        "title": "刻蚀单根因一致：ETCH-03:CH-B 腔压与聚焦环异常",
        "description": "YMS 检出 Edge-Ring 良率暴跌并显著指向 ETCH-03:CH-B；FDC 首轮即检出该腔室腔压与节流阀强物理异常，双侧证据一步闭环。",
        "lot_id": "LOT-202612-01",
        "wafer_id": "LOT-202612-01-W01",
        "fdc_wafer_map": {"ETCH-03:CH-B": "l2918", "ETCH-03:CH-A": "l2901"},
        "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"}],
        "should_quarantine_etch_chamber": "ETCH-03:CH-B",
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-06",
        "featured": False,
        "category": "aligned_single_root",
        "title": "刻蚀单根因一致：ETCH-02:CH-B 下电极射频反射失配",
        "description": "YMS Fisher 共性锁定 ETCH-02:CH-B 边缘环失效；FDC 首轮证实 RF Btm Rfl Pwr 剧烈偏离基线（>7σ），直接触发停腔重排。",
        "lot_id": "LOT-202612-10",
        "wafer_id": "LOT-202612-10-W01",
        "fdc_wafer_map": {"ETCH-02:CH-B": "l3101", "ETCH-02:CH-A": "l2902"},
        "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-B"}],
        "should_quarantine_etch_chamber": "ETCH-02:CH-B",
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-07",
        "featured": False,
        "category": "aligned_single_root",
        "title": "薄膜 CVD 单根因：CVD-02:CH-A 喷淋头中心缺陷（不误停刻蚀）",
        "description": "YMS 识别 Center 缺陷并结合 WAT Vt 偏移锁定 CVD-02:CH-A；途经刻蚀腔室 FDC 全部正常，精准定责非刻蚀工段。",
        "lot_id": "LOT-202612-02",
        "wafer_id": "LOT-202612-02-W01",
        "fdc_wafer_map": {"ETCH-03:CH-A": "l2906", "ETCH-02:CH-A": "l2907"},
        "ground_truth_roots": [{"step_id": "CVD_OXIDE", "tool_id": "CVD-02", "chamber_id": "CH-A"}],
        "should_quarantine_etch_chamber": None,
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-08",
        "featured": False,
        "category": "aligned_single_root",
        "title": "研磨 CMP 单根因：CMP-01:PLATEN-2 机械划伤（不误停刻蚀）",
        "description": "YMS 检出 Scratch 划痕并锁定 CMP-01:PLATEN-2 研磨垫超期；刻蚀集群无需隔离停机。",
        "lot_id": "LOT-202612-03",
        "wafer_id": "LOT-202612-03-W01",
        "fdc_wafer_map": {"ETCH-03:CH-B": "l2908", "ETCH-02:CH-B": "l2911"},
        "ground_truth_roots": [{"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"}],
        "should_quarantine_etch_chamber": None,
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-09",
        "featured": False,
        "category": "aligned_single_root",
        "title": "光刻 LITHO 单根因：SCAN-04:STAGE-1 卡盘焦深 Donut 缺陷",
        "description": "YMS 检出 Donut 环形缺陷并结合栅氧击穿电压偏低锁定光刻机 SCAN-04:STAGE-1，刻蚀腔室健康免停。",
        "lot_id": "LOT-202612-04",
        "wafer_id": "LOT-202612-04-W01",
        "fdc_wafer_map": {"ETCH-03:CH-A": "l2912", "ETCH-02:CH-A": "l2901"},
        "ground_truth_roots": [{"step_id": "LITHO_DUV", "tool_id": "SCAN-04", "chamber_id": "STAGE-1"}],
        "should_quarantine_etch_chamber": None,
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    # ==================== 3. conflict_a_confounder (5) ====================
    {
        "scenario_id": "SCEN-10",
        "featured": True,
        "category": "conflict_a_confounder",
        "title": "冲突 A（路由混杂证伪）：排除无辜 ETCH-02:CH-A，锁定真凶 ETCH-03:CH-B",
        "description": "首轮 YMS 因并批派工混杂将 ETCH-02:CH-A 排在第一嫌疑，但 FDC 两轮实测证明其完全平稳（max|Z|<2.0）；二轮剔除混杂后锁定真凶 ETCH-03:CH-B，避免误停好腔室！",
        "lot_id": "LOT-202612-11",
        "wafer_id": "LOT-202612-11-W01",
        "fdc_wafer_map": {"ETCH-02:CH-A": "l2902", "ETCH-03:CH-B": "l2917"},
        "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"}],
        "should_quarantine_etch_chamber": "ETCH-03:CH-B",
        "exclude_tools_r2": ["ETCH-02"],
        "exclude_chambers_r2": ["ETCH-02:CH-A"],
    },
    {
        "scenario_id": "SCEN-11",
        "featured": False,
        "category": "conflict_a_confounder",
        "title": "冲突 A（跨工序混杂）：证伪 ETCH-02:CH-A，WAT 锁定真凶 CVD-02:CH-A",
        "description": "首轮 YMS 头号嫌疑落在刻蚀 ETCH-02:CH-A，FDC 物理波形证伪刻蚀异常；二轮排除混杂后由 DuckDB WAT Vt 漂移锁定 CVD-02:CH-A，成功挽回刻蚀产能。",
        "lot_id": "LOT-202612-12",
        "wafer_id": "LOT-202612-12-W01",
        "fdc_wafer_map": {"ETCH-02:CH-A": "l2901"},
        "ground_truth_roots": [{"step_id": "CVD_OXIDE", "tool_id": "CVD-02", "chamber_id": "CH-A"}],
        "should_quarantine_etch_chamber": None,
        "exclude_tools_r2": ["ETCH-02"],
        "exclude_chambers_r2": ["ETCH-02:CH-A"],
    },
    {
        "scenario_id": "SCEN-12",
        "featured": False,
        "category": "conflict_a_confounder",
        "title": "冲突 A（前道 BARC 混杂）：排除 ETCH-01:CH-A，锁定真凶 ETCH-02:CH-B",
        "description": "前道 BARC 刻蚀腔 ETCH-01:CH-A 因同槽流片抢占统计头名，FDC 证伪后二轮反查锁定主刻蚀腔 ETCH-02:CH-B 射频故障。",
        "lot_id": "LOT-202612-13",
        "wafer_id": "LOT-202612-13-W01",
        "fdc_wafer_map": {"ETCH-01:CH-A": "l2906", "ETCH-02:CH-B": "l3106"},
        "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-B"}],
        "should_quarantine_etch_chamber": "ETCH-02:CH-B",
        "exclude_tools_r2": ["ETCH-01"],
        "exclude_chambers_r2": ["ETCH-01:CH-A"],
    },
    {
        "scenario_id": "SCEN-13",
        "featured": False,
        "category": "conflict_a_confounder",
        "title": "冲突 A（双刻蚀路由耦合）：排除 ETCH-03:CH-A，锁定真凶 ETCH-01:CH-B 漏氦",
        "description": "FDC 证伪首轮统计嫌疑 ETCH-03:CH-A（max|Z|=1.54），二轮反查揭示 ETCH-01:CH-B 静电卡盘背冷 He Press 泄漏真凶。",
        "lot_id": "LOT-202612-14",
        "wafer_id": "LOT-202612-14-W01",
        "fdc_wafer_map": {"ETCH-03:CH-A": "l2907", "ETCH-01:CH-B": "l2940"},
        "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-01", "chamber_id": "CH-B"}],
        "should_quarantine_etch_chamber": "ETCH-01:CH-B",
        "exclude_tools_r2": ["ETCH-03"],
        "exclude_chambers_r2": ["ETCH-03:CH-A"],
    },
    {
        "scenario_id": "SCEN-14",
        "featured": False,
        "category": "conflict_a_confounder",
        "title": "冲突 A（后道划伤混杂）：证伪 ETCH-01:CH-A，锁定真凶 CMP-01:PLATEN-2",
        "description": "Scratch 晶圆因批次并批导致 ETCH-01:CH-A 统计显著，FDC 证明刻蚀传感器完全正常；二轮排除后锁定 CMP-01:PLATEN-2 研磨垫划伤。",
        "lot_id": "LOT-202612-15",
        "wafer_id": "LOT-202612-15-W01",
        "fdc_wafer_map": {"ETCH-01:CH-A": "l2908"},
        "ground_truth_roots": [{"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"}],
        "should_quarantine_etch_chamber": None,
        "exclude_tools_r2": ["ETCH-01"],
        "exclude_chambers_r2": ["ETCH-01:CH-A"],
    },
    # ==================== 4. conflict_b_subthreshold (4) ====================
    {
        "scenario_id": "SCEN-15",
        "featured": True,
        "category": "conflict_b_subthreshold",
        "title": "冲突 B（亚阈值漂移检出）：ETCH-03:CH-B 二轮无状态降阈（Z=3.5）捕获早期射频漂移",
        "description": "首轮 YMS 强指向 ETCH-03:CH-B，但 FDC 默认静态阈值 Z=5.5 漏报（报 normal）；Supervisor 发起二轮无状态降阈 Z=3.5 复核，成功捕获 max|Z|=4.37 台阶漂移！",
        "lot_id": "LOT-202612-16",
        "wafer_id": "LOT-202612-16-W01",
        "fdc_wafer_map": {"ETCH-03:CH-B": "l3140", "ETCH-03:CH-A": "l2901"},
        "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"}],
        "should_quarantine_etch_chamber": "ETCH-03:CH-B",
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-16",
        "featured": False,
        "category": "conflict_b_subthreshold",
        "title": "冲突 B（亚阈值微打火）：ETCH-02:CH-B 降阈检出反射功率瞬态尖峰（max|Z|=4.00）",
        "description": "首轮 FDC 在 Z=5.5 下未报警，二轮请求级 z_threshold_override=3.5 检出 RF Btm Rfl Pwr 亚阈值微打火，与 YMS 边缘局部失效形成证据闭环。",
        "lot_id": "LOT-202612-17",
        "wafer_id": "LOT-202612-17-W01",
        "fdc_wafer_map": {"ETCH-02:CH-B": "l3130", "ETCH-02:CH-A": "l2902"},
        "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-B"}],
        "should_quarantine_etch_chamber": "ETCH-02:CH-B",
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-17",
        "featured": False,
        "category": "conflict_b_subthreshold",
        "title": "冲突 B（早期功率衰减）：ETCH-01:CH-B 降阈捕获 RF Pwr 亚阈值偏移（max|Z|=3.61）",
        "description": "下电极射频功放早期增益衰减处于 3.6σ 亚阈值区，通过 Supervisor 二轮自适应降阈复核精准检出并提前隔离。",
        "lot_id": "LOT-202612-18",
        "wafer_id": "LOT-202612-18-W01",
        "fdc_wafer_map": {"ETCH-01:CH-B": "l3325", "ETCH-01:CH-A": "l2906"},
        "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-01", "chamber_id": "CH-B"}],
        "should_quarantine_etch_chamber": "ETCH-01:CH-B",
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-18",
        "featured": False,
        "category": "conflict_b_subthreshold",
        "title": "冲突 B（聚焦环早期耗损）：ETCH-01:CH-A 降阈复核锁定亚阈值阻抗漂移",
        "description": "聚焦环寿命末期引发的早期边缘良率下滑在默认 FDC 门限下隐身，二轮无状态 Z=3.5 复核成功确认物理漂移。",
        "lot_id": "LOT-202612-19",
        "wafer_id": "LOT-202612-19-W01",
        "fdc_wafer_map": {"ETCH-01:CH-A": "l3140", "ETCH-01:CH-B": "l2907"},
        "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-01", "chamber_id": "CH-A"}],
        "should_quarantine_etch_chamber": "ETCH-01:CH-A",
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    # ==================== 5. conflict_c_composite (4) ====================
    {
        "scenario_id": "SCEN-19",
        "featured": True,
        "category": "conflict_c_composite",
        "title": "冲突 C（复合双缺陷解耦）：Edge-Ring + Scratch 联合锁定 ETCH-03:CH-B 与 CMP-01:PLATEN-2",
        "description": "晶圆同时叠加刻蚀边缘环与 CMP 机械划伤双模态缺陷；系统解耦双工序共性掩蔽，联合锁定 ETCH-03:CH-B 物理异常与 CMP-01:PLATEN-2 划伤！",
        "lot_id": "LOT-202612-05",
        "wafer_id": "LOT-202612-05-W01",
        "fdc_wafer_map": {"ETCH-03:CH-B": "l2937", "ETCH-03:CH-A": "l2908"},
        "ground_truth_roots": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"},
            {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
        ],
        "should_quarantine_etch_chamber": "ETCH-03:CH-B",
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-20",
        "featured": False,
        "category": "conflict_c_composite",
        "title": "冲突 C（跨工段复合故障）：ETCH-02:CH-B 射频打火叠加 CMP-01:PLATEN-2 划伤",
        "description": "Edge-Ring + Scratch 双缺陷并存，FDC 证实 ETCH-02:CH-B 射频反射超标（6.92σ），YMS 残差共性同步锁定 CMP-01:PLATEN-2。",
        "lot_id": "LOT-202612-20",
        "wafer_id": "LOT-202612-20-W01",
        "fdc_wafer_map": {"ETCH-02:CH-B": "l3106", "ETCH-02:CH-A": "l2911"},
        "ground_truth_roots": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-B"},
            {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
        ],
        "should_quarantine_etch_chamber": "ETCH-02:CH-B",
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-21",
        "featured": False,
        "category": "conflict_c_composite",
        "title": "冲突 C（复合缺陷双根因）：ETCH-01:CH-B 背冷漏氦叠加 CMP-01:PLATEN-2 颗粒划伤",
        "description": "静电卡盘漏氦引起边缘环失控并与后道 CMP 划伤叠加，Supervisor 同时签发刻蚀停腔排程与 CMP 跨工段协查。",
        "lot_id": "LOT-202612-21",
        "wafer_id": "LOT-202612-21-W01",
        "fdc_wafer_map": {"ETCH-01:CH-B": "l2940", "ETCH-01:CH-A": "l2912"},
        "ground_truth_roots": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-01", "chamber_id": "CH-B"},
            {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
        ],
        "should_quarantine_etch_chamber": "ETCH-01:CH-B",
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-22",
        "featured": False,
        "category": "conflict_c_composite",
        "title": "冲突 C（复合缺陷双根因）：ETCH-03:CH-A 气压失稳叠加 CMP-01:PLATEN-2 划伤",
        "description": "APC 腔压偏移（max|Z|=18.3σ）叠加 CMP 斜向划痕，双工序根因在仲裁层完整保留无遗漏。",
        "lot_id": "LOT-202612-22",
        "wafer_id": "LOT-202612-22-W01",
        "fdc_wafer_map": {"ETCH-03:CH-A": "l2938", "ETCH-03:CH-B": "l2901"},
        "ground_truth_roots": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-A"},
            {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
        ],
        "should_quarantine_etch_chamber": "ETCH-03:CH-A",
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    # ==================== 6. unresolved_abstain (2) ====================
    {
        "scenario_id": "SCEN-23",
        "featured": True,
        "category": "unresolved_abstain",
        "title": "证据不足诚实弃权：随机微粒偶发波动（升级人工专家会诊）",
        "description": "晶圆呈 Random 零散失效，各腔室 BH-FDR q>0.5 无统计显著性，且所有候选腔室 FDC（含 Z=3.5 降阈）与 WAT 均完全正常；触发 <0.65 诚实弃权门控升级人工会诊，绝不盲目停机！",
        "lot_id": "LOT-202612-23",
        "wafer_id": "LOT-202612-23-W01",
        "fdc_wafer_map": {"ETCH-02:CH-A": "l2901", "ETCH-03:CH-A": "l2902"},
        "ground_truth_roots": [],
        "should_quarantine_etch_chamber": None,
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
    {
        "scenario_id": "SCEN-24",
        "featured": False,
        "category": "unresolved_abstain",
        "title": "证据不足诚实弃权：来料零散局部缺陷无腔室共性（升级人工会诊）",
        "description": "零星 Loc 缺陷均匀分散于多台设备，YMS 共性不收敛且 FDC/WAT 无任何物理退化证据，安全弃权转交跨部门工程会诊。",
        "lot_id": "LOT-202612-24",
        "wafer_id": "LOT-202612-24-W01",
        "fdc_wafer_map": {"ETCH-01:CH-B": "l2906", "ETCH-02:CH-B": "l2907"},
        "ground_truth_roots": [],
        "should_quarantine_etch_chamber": None,
        "exclude_tools_r2": [],
        "exclude_chambers_r2": [],
    },
]


class _FutureAnnotationsLoader(importlib.machinery.SourceFileLoader):
    """Compile Python 3.10+ annotated legacy modules cleanly under Python 3.9 without modifying disk files."""

    def get_code(self, fullname: str):
        source_path = self.get_filename(fullname)
        data = self.get_data(source_path)
        return compile(
            data,
            source_path,
            "exec",
            flags=__future__.annotations.compiler_flag,
            dont_inherit=True,
        )


class _FdcPy39CompatFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname: str, path: Any, target: Any = None):
        if fullname != "app.storage":
            return None
        for finder in sys.meta_path:
            if finder is self or not hasattr(finder, "find_spec"):
                continue
            spec = finder.find_spec(fullname, path, target)
            if spec is not None and spec.origin and spec.origin.endswith(".py"):
                if "semiconductor-fdc-agent" in spec.origin:
                    spec.loader = _FutureAnnotationsLoader(fullname, spec.origin)
                return spec
        return None


def _pop_app_modules() -> dict[str, Any]:
    saved: dict[str, Any] = {}
    for name in list(sys.modules.keys()):
        if name == "app" or name.startswith("app."):
            saved[name] = sys.modules.pop(name)
    return saved


@contextmanager
def _activate_repo(repo_root: Path, repo_modules: dict[str, Any]) -> Iterator[None]:
    prev_modules = _pop_app_modules()
    sys.modules.update(repo_modules)
    root_str = str(repo_root)
    old_path = list(sys.path)
    sys.path = [root_str] + [p for p in old_path if p != root_str]
    try:
        yield
    finally:
        repo_modules.clear()
        repo_modules.update(_pop_app_modules())
        sys.modules.update(prev_modules)
        sys.path = old_path


def _load_legacy_apps(tmp_dir: Path) -> tuple[Any, dict[str, Any], Any, dict[str, Any]]:
    sys.meta_path.insert(0, _FdcPy39CompatFinder())

    # 1) Load FDC FastAPI app with isolated temporary SQLite DB
    _pop_app_modules()
    sys.path.insert(0, str(FDC_ROOT))
    fdc_storage = importlib.import_module("app.storage")
    fdc_storage.DB_PATH = tmp_dir / "fdc_recorder.db"
    fdc_main = importlib.import_module("app.main")
    fdc_app = fdc_main.app
    fdc_modules = _pop_app_modules()
    sys.path.remove(str(FDC_ROOT))

    # 2) Load YMS FastAPI app
    sys.path.insert(0, str(YMS_ROOT))
    yms_main = importlib.import_module("app.main")
    yms_app = yms_main.app
    yms_modules = _pop_app_modules()
    sys.path.remove(str(YMS_ROOT))

    return fdc_app, fdc_modules, yms_app, yms_modules


def _parse_completed_artifact(raw_sse: str) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    for block in raw_sse.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data:"):
                events.append(json.loads(line[5:].strip()))
    if not events or events[-1].get("event") != "completed":
        raise RuntimeError(f"Unexpected A2A SSE stream output: {raw_sse[:400]}")
    return events[-1]["artifact"]


def _canonical_without_latency(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _canonical_without_latency(v) for k, v in sorted(obj.items()) if k != "latency_ms"}
    if isinstance(obj, list):
        return [_canonical_without_latency(v) for v in obj]
    return obj


def _file_sha256_prefix(path: Path, max_bytes: int = 4 * 1024 * 1024) -> str:
    h = sha256()
    with path.open("rb") as fh:
        h.update(fh.read(max_bytes))
    return h.hexdigest()


def record_all_snapshots(output_path: Path = OUTPUT_PATH) -> list[dict[str, Any]]:
    mat_file = FDC_ROOT / "data" / "raw" / "lam9600" / "MACHINE_Data.mat"
    wm_file = YMS_ROOT / "data" / "raw" / "wm811k" / "test.pkl"
    if not mat_file.is_file():
        raise FileNotFoundError(f"Missing real LAM 9600 dataset: {mat_file}")
    if not wm_file.is_file():
        raise FileNotFoundError(f"Missing real WM-811K dataset: {wm_file}")

    mat_digest = _file_sha256_prefix(mat_file)
    wm_digest = _file_sha256_prefix(wm_file)

    with tempfile.TemporaryDirectory(prefix="a2a_snapshot_rec_") as tmp_str:
        tmp_dir = Path(tmp_str)
        fdc_app, fdc_modules, yms_app, yms_modules = _load_legacy_apps(tmp_dir)
        fdc_client = TestClient(fdc_app)
        yms_client = TestClient(yms_app)

        # Verify AgentCards first
        with _activate_repo(FDC_ROOT, fdc_modules):
            fdc_card = fdc_client.get("/.well-known/agent.json")
            assert fdc_card.status_code == 200 and fdc_card.json()["agent_id"] == "fdc-agent"
        with _activate_repo(YMS_ROOT, yms_modules):
            yms_card = yms_client.get("/.well-known/agent.json")
            assert yms_card.status_code == 200 and yms_card.json()["agent_id"] == "yms-agent"

        recorded: list[dict[str, Any]] = []
        for idx, sc in enumerate(SCENARIO_DEFINITIONS, start=1):
            scen_id = sc["scenario_id"]
            sess_id = f"rec-{scen_id.lower()}"
            lot_id = sc["lot_id"]
            wafer_id = sc["wafer_id"]

            # 1) YMS Round 1
            with _activate_repo(YMS_ROOT, yms_modules):
                r_y1 = yms_client.post(
                    "/a2a/tasks/stream",
                    json={
                        "task_id": f"{scen_id}-yms-r1",
                        "session_id": sess_id,
                        "round": 1,
                        "goal": "Initial wafer vision triage and lot chamber commonality analysis",
                        "parameters": {"lot_id": lot_id, "wafer_id": wafer_id},
                    },
                )
                assert r_y1.status_code == 200, f"{scen_id} YMS R1 failed: {r_y1.text}"
                yms_round1 = _parse_completed_artifact(r_y1.text)

            # 2) YMS Round 2 (with confounder exclusions for Conflict-A, or full verification)
            with _activate_repo(YMS_ROOT, yms_modules):
                r_y2 = yms_client.post(
                    "/a2a/tasks/stream",
                    json={
                        "task_id": f"{scen_id}-yms-r2",
                        "session_id": sess_id,
                        "round": 2,
                        "goal": "Re-evaluate suspects after physical FDC verification / composite check",
                        "parameters": {
                            "lot_id": lot_id,
                            "wafer_id": wafer_id,
                            "exclude_tools": sc["exclude_tools_r2"],
                            "exclude_chambers": sc["exclude_chambers_r2"],
                        },
                    },
                )
                assert r_y2.status_code == 200, f"{scen_id} YMS R2 failed: {r_y2.text}"
                yms_round2 = _parse_completed_artifact(r_y2.text)

            # Ensure every etch chamber appearing in YMS suspects (R1 or R2) is also in fdc_wafer_map
            fdc_wafer_map: dict[str, str] = dict(sc["fdc_wafer_map"])
            pool_cursor = idx % len(NORMAL_FDC_POOL)
            for s in list(yms_round1.get("suspects") or []) + list(yms_round2.get("suspects") or []):
                t_id = str(s.get("tool_id") or "")
                c_id = str(s.get("chamber_id") or "")
                if t_id.startswith("ETCH-") and c_id:
                    ch_key = f"{t_id}:{c_id}"
                    if ch_key not in fdc_wafer_map:
                        fdc_wafer_map[ch_key] = NORMAL_FDC_POOL[pool_cursor % len(NORMAL_FDC_POOL)]
                        pool_cursor += 1

            # 3) FDC Round 1 (default Z=5.5) & Round 2 (stateless z_threshold_override=3.5) for all mapped etch chambers
            fdc_round1: dict[str, dict[str, Any]] = {}
            fdc_round2: dict[str, dict[str, Any]] = {}
            for ch_key, lam_wid in fdc_wafer_map.items():
                tool_id, chamber_id = ch_key.split(":", 1)
                with _activate_repo(FDC_ROOT, fdc_modules):
                    r_f1 = fdc_client.post(
                        "/a2a/tasks/stream",
                        json={
                            "task_id": f"{scen_id}-fdc-r1-{ch_key}",
                            "session_id": sess_id,
                            "round": 1,
                            "goal": f"Verify baseline sensor Z-score (Z=5.5) on {ch_key}",
                            "parameters": {
                                "lot_id": lot_id,
                                "wafer_id": lam_wid,
                                "step_id": "ETCH_MAIN",
                                "tool_id": tool_id,
                                "chamber_id": chamber_id,
                            },
                        },
                    )
                    assert r_f1.status_code == 200, f"{scen_id} FDC R1 {ch_key} failed: {r_f1.text}"
                    fdc_round1[ch_key] = _parse_completed_artifact(r_f1.text)

                    r_f2 = fdc_client.post(
                        "/a2a/tasks/stream",
                        json={
                            "task_id": f"{scen_id}-fdc-r2-{ch_key}",
                            "session_id": sess_id,
                            "round": 2,
                            "goal": f"Stateless subthreshold sensitivity check (Z=3.5) on {ch_key}",
                            "parameters": {
                                "lot_id": lot_id,
                                "wafer_id": lam_wid,
                                "step_id": "ETCH_MAIN",
                                "tool_id": tool_id,
                                "chamber_id": chamber_id,
                                "z_threshold_override": 3.5,
                            },
                        },
                    )
                    assert r_f2.status_code == 200, f"{scen_id} FDC R2 {ch_key} failed: {r_f2.text}"
                    fdc_round2[ch_key] = _parse_completed_artifact(r_f2.text)

            # Enforce strict physical & statistical scenario invariants!
            _validate_recorded_scenario(sc, fdc_wafer_map, yms_round1, fdc_round1, yms_round2, fdc_round2)

            prov_payload = {
                "lam9600_mat_sha256_4mb": mat_digest,
                "wm811k_pkl_sha256_4mb": wm_digest,
                "scenario_id": scen_id,
                "lot_id": lot_id,
                "wafer_id": wafer_id,
                "fdc_wafer_map": fdc_wafer_map,
                "yms_round1": _canonical_without_latency(yms_round1),
                "fdc_round1": _canonical_without_latency(fdc_round1),
                "yms_round2": _canonical_without_latency(yms_round2),
                "fdc_round2": _canonical_without_latency(fdc_round2),
            }
            source_sha256 = sha256(
                json.dumps(prov_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()

            fixture_line = {
                "scenario_id": scen_id,
                "featured": bool(sc["featured"]),
                "category": sc["category"],
                "title": sc["title"],
                "description": sc["description"],
                "lot_id": lot_id,
                "wafer_id": wafer_id,
                "fdc_wafer_map": fdc_wafer_map,
                "ground_truth_roots": sc["ground_truth_roots"],
                "should_quarantine_etch_chamber": sc["should_quarantine_etch_chamber"],
                "yms_round1": yms_round1,
                "fdc_round1": fdc_round1,
                "yms_round2": yms_round2,
                "fdc_round2": fdc_round2,
                "source_sha256": source_sha256,
            }
            recorded.append(fixture_line)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    lines_txt = "\n".join(json.dumps(item, ensure_ascii=False) for item in recorded) + "\n"
    output_path.write_text(lines_txt, encoding="utf-8")
    return recorded


def _validate_recorded_scenario(
    sc: dict[str, Any],
    fdc_wafer_map: dict[str, str],
    yms_r1: dict[str, Any],
    fdc_r1: dict[str, dict[str, Any]],
    yms_r2: dict[str, Any],
    fdc_r2: dict[str, dict[str, Any]],
) -> None:
    cat = sc["category"]
    sid = sc["scenario_id"]

    if cat != "conflict_c_composite":
        assert yms_r1["is_composite"] is False and yms_r1["secondary_pattern"] is None, (
            f"{sid} ({cat}): non-composite scenario must have is_composite=False, got {yms_r1['defect_pattern']}+{yms_r1['secondary_pattern']}"
        )
        assert yms_r2["is_composite"] is False and yms_r2["secondary_pattern"] is None, (
            f"{sid} ({cat}): non-composite R2 must have is_composite=False"
        )

    if cat == "normal_fast_pass":
        assert yms_r1["status"] == "normal", f"{sid}: expected normal YMS status"
        assert yms_r1["vision_route"] == "onnx_fast_pass", f"{sid}: expected onnx_fast_pass"
        assert yms_r1["suspects"] == [], f"{sid}: expected empty suspects"
        for ch, art in fdc_r1.items():
            assert not art["is_anomaly"] and art["max_abs_z"] < 2.8, f"{sid}: {ch} not normal"

    elif cat == "aligned_single_root":
        assert yms_r1["status"] == "anomaly", f"{sid}: expected anomaly"
        gt = sc["ground_truth_roots"][0]
        top1 = yms_r1["suspects"][0]
        assert (top1["step_id"], top1["tool_id"], top1["chamber_id"]) == (
            gt["step_id"],
            gt["tool_id"],
            gt["chamber_id"],
        ), f"{sid}: YMS top1 mismatch {top1} vs {gt}"
        q_ch = sc["should_quarantine_etch_chamber"]
        if q_ch:
            assert fdc_r1[q_ch]["is_anomaly"] is True, f"{sid}: expected FDC R1 anomaly on {q_ch}"
        else:
            for ch, art in fdc_r1.items():
                assert not art["is_anomaly"] and art["max_abs_z"] < 2.8, f"{sid}: {ch} should be healthy"

    elif cat == "conflict_a_confounder":
        conf_ch = sc["exclude_chambers_r2"][0]
        top1_r1 = yms_r1["suspects"][0]
        assert f"{top1_r1['tool_id']}:{top1_r1['chamber_id']}" == conf_ch, (
            f"{sid}: expected R1 rank=1 confounder {conf_ch}, got {top1_r1}"
        )
        assert not fdc_r1[conf_ch]["is_anomaly"] and fdc_r1[conf_ch]["max_abs_z"] < 2.8, (
            f"{sid}: confounder {conf_ch} must be normal in FDC R1"
        )
        assert not fdc_r2[conf_ch]["is_anomaly"] and fdc_r2[conf_ch]["max_abs_z"] < 2.8, (
            f"{sid}: confounder {conf_ch} must remain normal in FDC R2"
        )
        gt = sc["ground_truth_roots"][0]
        top1_r2 = yms_r2["suspects"][0]
        assert (top1_r2["step_id"], top1_r2["tool_id"], top1_r2["chamber_id"]) == (
            gt["step_id"],
            gt["tool_id"],
            gt["chamber_id"],
        ), f"{sid}: YMS R2 failed to promote true root {gt}, got {top1_r2}"
        q_ch = sc["should_quarantine_etch_chamber"]
        if q_ch:
            assert fdc_r1[q_ch]["is_anomaly"] is True and fdc_r2[q_ch]["is_anomaly"] is True

    elif cat == "conflict_b_subthreshold":
        q_ch = sc["should_quarantine_etch_chamber"]
        assert q_ch is not None
        top1 = yms_r1["suspects"][0]
        assert f"{top1['tool_id']}:{top1['chamber_id']}" == q_ch, f"{sid}: YMS R1 must point to {q_ch}"
        assert fdc_r1[q_ch]["is_anomaly"] is False and fdc_r1[q_ch]["status"] == "normal", (
            f"{sid}: FDC R1 at Z=5.5 must report normal on {q_ch}"
        )
        assert fdc_r2[q_ch]["is_anomaly"] is True and fdc_r2[q_ch]["status"] == "subthreshold_drift", (
            f"{sid}: FDC R2 at Z=3.5 must detect subthreshold_drift on {q_ch}"
        )
        assert 3.5 <= fdc_r2[q_ch]["max_abs_z"] <= 5.4, (
            f"{sid}: expected max_abs_z in [3.5, 5.4], got {fdc_r2[q_ch]['max_abs_z']}"
        )

    elif cat == "conflict_c_composite":
        assert yms_r1["is_composite"] is True, f"{sid}: expected is_composite=True"
        assert yms_r1["defect_pattern"] == "Edge-Ring" and yms_r1["secondary_pattern"] == "Scratch", (
            f"{sid}: expected Edge-Ring + Scratch, got {yms_r1['defect_pattern']} + {yms_r1['secondary_pattern']}"
        )
        q_ch = sc["should_quarantine_etch_chamber"]
        assert q_ch is not None and fdc_r1[q_ch]["is_anomaly"] is True
        r2_pairs = {(s["step_id"], f"{s['tool_id']}:{s['chamber_id']}") for s in yms_r2["suspects"]}
        assert ("ETCH_MAIN", q_ch) in r2_pairs and ("CMP_POLISH", "CMP-01:PLATEN-2") in r2_pairs, (
            f"{sid}: expected dual roots in YMS R2 suspects, got {r2_pairs}"
        )

    elif cat == "unresolved_abstain":
        assert sc["ground_truth_roots"] == [] and sc["should_quarantine_etch_chamber"] is None
        assert yms_r1["status"] == "anomaly"
        for s in yms_r1["suspects"]:
            assert s["p_value_fdr"] >= 0.05 and s["confidence"] < 0.50, (
                f"{sid}: abstain suspects must be statistically weak, got {s}"
            )
        for ch in fdc_wafer_map:
            assert not fdc_r1[ch]["is_anomaly"] and not fdc_r2[ch]["is_anomaly"], (
                f"{sid}: abstain etch chamber {ch} must have no FDC anomaly"
            )


def main() -> None:
    items = record_all_snapshots(OUTPUT_PATH)
    by_cat: dict[str, int] = {}
    for it in items:
        by_cat[it["category"]] = by_cat.get(it["category"], 0) + 1
    featured_ids = [it["scenario_id"] for it in items if it["featured"]]
    print(
        json.dumps(
            {
                "output_path": str(OUTPUT_PATH),
                "total_scenarios": len(items),
                "featured_count": len(featured_ids),
                "featured_ids": featured_ids,
                "category_counts": by_cat,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
