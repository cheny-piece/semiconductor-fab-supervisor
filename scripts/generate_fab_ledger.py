"""Deterministic YMS-aligned industrial fab ledger generator (LAM 9600 Conductor Etch + SMT2020).

Generates byte-for-byte reproducible JSON artifacts (seed=20261228):
- config/etch_cluster_smt2020.json  (6-chamber LAM 9600 conductor etch cluster, Seasoning setups, OHT transfer)
- config/etch_wip_scenarios.json    (3-tier WIP load scenarios with Q-Time/OHT + 18-chamber dual-window MES trackout)

Usage:
    python -m scripts.generate_fab_ledger
    python -m scripts.generate_fab_ledger --sync-data
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

SEED = 20261228
REPO_ROOT = Path(__file__).resolve().parents[1]
CLUSTER_CONFIG_PATH = REPO_ROOT / "config" / "etch_cluster_smt2020.json"
CANONICAL_WIP_PATH = REPO_ROOT / "config" / "etch_wip_scenarios.json"
LEGACY_DATA_WIP_PATH = REPO_ROOT / "data" / "wip_queues" / "etch_wip_scenarios.json"

YMS_STAGE_CHAMBERS: list[tuple[str, str, list[tuple[str, list[str]]]]] = [
    (
        "ETCH_MAIN",
        "RCP_ETCH_SI",
        [
            ("ETCH-01", ["CH-A", "CH-B"]),
            ("ETCH-02", ["CH-A", "CH-B"]),
            ("ETCH-03", ["CH-A", "CH-B"]),
        ],
    ),
    (
        "CMP_POLISH",
        "RCP_CMP_CU",
        [
            ("CMP-01", ["PLATEN-1", "PLATEN-2"]),
            ("CMP-02", ["PLATEN-1", "PLATEN-2"]),
        ],
    ),
    (
        "CVD_OXIDE",
        "RCP_CVD_ILD",
        [
            ("CVD-01", ["CH-A", "CH-B"]),
            ("CVD-02", ["CH-A", "CH-B"]),
        ],
    ),
    (
        "LITHO_DUV",
        "RCP_LITHO_M4",
        [
            ("SCAN-03", ["STAGE-1", "STAGE-2"]),
            ("SCAN-04", ["STAGE-1", "STAGE-2"]),
        ],
    ),
]


def build_cluster_config() -> dict[str, Any]:
    """Build LAM 9600 6-chamber all-conductor etch cluster config (zero fluorocarbon dielectric mixing)."""
    return {
        "cluster_id": "LAM9600_CONDUCTOR_ETCH_CLUSTER_SMT2020",
        "description": "LAM 9600 3-Tool x Dual-Chamber Conductor Plasma Etch Cluster (BCl3/Cl2/HBr, Seasoning Setup & OHT)",
        "horizon_min": 720,
        "priority_weights": {
            "SuperHot": 10,
            "Hot": 5,
            "Normal": 1,
        },
        "reroute_penalty_scaled": 15,
        "setup_clean_penalty_scaled": 30,
        "oht_transfer_min": {
            "same_chamber": 0,
            "same_tool_swap": 5,
            "cross_tool_oht": 10,
        },
        "chambers": [
            {
                "chamber_id": "ETCH-01:CH-A",
                "tool_id": "ETCH-01",
                "sub_chamber": "CH-A",
                "role": "Conductor Metal/Si Workhorse",
                "qualified_recipes": ["RCP_ETCH_SI", "RCP_ETCH_BARC", "RCP_ETCH_METAL"],
            },
            {
                "chamber_id": "ETCH-01:CH-B",
                "tool_id": "ETCH-01",
                "sub_chamber": "CH-B",
                "role": "High-Sensitivity Poly/Metal Gate Certified",
                "qualified_recipes": ["RCP_ETCH_SI", "RCP_ETCH_BARC", "RCP_ETCH_GATE"],
            },
            {
                "chamber_id": "ETCH-02:CH-A",
                "tool_id": "ETCH-02",
                "sub_chamber": "CH-A",
                "role": "High-Sensitivity Poly/Metal Gate Certified",
                "qualified_recipes": ["RCP_ETCH_SI", "RCP_ETCH_BARC", "RCP_ETCH_GATE"],
            },
            {
                "chamber_id": "ETCH-02:CH-B",
                "tool_id": "ETCH-02",
                "sub_chamber": "CH-B",
                "role": "Dedicated Al-Cu/TiN Metal Interconnect Chamber",
                "qualified_recipes": ["RCP_ETCH_BARC", "RCP_ETCH_METAL"],
            },
            {
                "chamber_id": "ETCH-03:CH-A",
                "tool_id": "ETCH-03",
                "sub_chamber": "CH-A",
                "role": "Conductor Metal/Si Workhorse",
                "qualified_recipes": ["RCP_ETCH_SI", "RCP_ETCH_BARC", "RCP_ETCH_METAL"],
            },
            {
                "chamber_id": "ETCH-03:CH-B",
                "tool_id": "ETCH-03",
                "sub_chamber": "CH-B",
                "role": "Golden Full-Conductor Flagship Chamber (BCl3/Cl2/HBr)",
                "qualified_recipes": ["RCP_ETCH_SI", "RCP_ETCH_BARC", "RCP_ETCH_GATE", "RCP_ETCH_METAL"],
            },
        ],
        "recipes": {
            "RCP_ETCH_BARC": {
                "recipe_id": "RCP_ETCH_BARC",
                "display_name": "Bottom Anti-Reflective Coating Open Etch",
                "chemistry": "Cl2/O2/Ar",
                "default_duration_min": 45,
                "sensitivity_tier": "standard",
                "qualified_chambers": [
                    "ETCH-01:CH-A",
                    "ETCH-01:CH-B",
                    "ETCH-02:CH-A",
                    "ETCH-02:CH-B",
                    "ETCH-03:CH-A",
                    "ETCH-03:CH-B",
                ],
            },
            "RCP_ETCH_SI": {
                "recipe_id": "RCP_ETCH_SI",
                "display_name": "Shallow Trench Silicon Main Etch",
                "chemistry": "Cl2/HBr/O2",
                "default_duration_min": 65,
                "sensitivity_tier": "medium",
                "qualified_chambers": [
                    "ETCH-01:CH-A",
                    "ETCH-01:CH-B",
                    "ETCH-02:CH-A",
                    "ETCH-03:CH-A",
                    "ETCH-03:CH-B",
                ],
            },
            "RCP_ETCH_METAL": {
                "recipe_id": "RCP_ETCH_METAL",
                "display_name": "Al-Cu/TiN Metal Interconnect Conductor Etch (LAM 9600)",
                "chemistry": "BCl3/Cl2/N2",
                "default_duration_min": 75,
                "sensitivity_tier": "high",
                "qualified_chambers": [
                    "ETCH-01:CH-A",
                    "ETCH-02:CH-B",
                    "ETCH-03:CH-A",
                    "ETCH-03:CH-B",
                ],
            },
            "RCP_ETCH_GATE": {
                "recipe_id": "RCP_ETCH_GATE",
                "display_name": "Critical Metal/Poly Gate Precision Etch",
                "chemistry": "BCl3/Cl2/HBr/He",
                "default_duration_min": 85,
                "sensitivity_tier": "critical_gate",
                "qualified_chambers": [
                    "ETCH-01:CH-B",
                    "ETCH-02:CH-A",
                    "ETCH-03:CH-B",
                ],
            },
        },
        "qualification_matrix": {
            "RCP_ETCH_BARC": {
                "ETCH-01:CH-A": True,
                "ETCH-01:CH-B": True,
                "ETCH-02:CH-A": True,
                "ETCH-02:CH-B": True,
                "ETCH-03:CH-A": True,
                "ETCH-03:CH-B": True,
            },
            "RCP_ETCH_SI": {
                "ETCH-01:CH-A": True,
                "ETCH-01:CH-B": True,
                "ETCH-02:CH-A": True,
                "ETCH-02:CH-B": False,
                "ETCH-03:CH-A": True,
                "ETCH-03:CH-B": True,
            },
            "RCP_ETCH_METAL": {
                "ETCH-01:CH-A": True,
                "ETCH-01:CH-B": False,
                "ETCH-02:CH-A": False,
                "ETCH-02:CH-B": True,
                "ETCH-03:CH-A": True,
                "ETCH-03:CH-B": True,
            },
            "RCP_ETCH_GATE": {
                "ETCH-01:CH-A": False,
                "ETCH-01:CH-B": True,
                "ETCH-02:CH-A": True,
                "ETCH-02:CH-B": False,
                "ETCH-03:CH-A": False,
                "ETCH-03:CH-B": True,
            },
        },
        "setup_matrix_min": {
            "RCP_ETCH_BARC": {
                "RCP_ETCH_BARC": 0,
                "RCP_ETCH_SI": 10,
                "RCP_ETCH_METAL": 10,
                "RCP_ETCH_GATE": 25,
            },
            "RCP_ETCH_SI": {
                "RCP_ETCH_BARC": 10,
                "RCP_ETCH_SI": 0,
                "RCP_ETCH_METAL": 15,
                "RCP_ETCH_GATE": 15,
            },
            "RCP_ETCH_METAL": {
                "RCP_ETCH_BARC": 10,
                "RCP_ETCH_SI": 15,
                "RCP_ETCH_METAL": 0,
                "RCP_ETCH_GATE": 25,
            },
            "RCP_ETCH_GATE": {
                "RCP_ETCH_BARC": 10,
                "RCP_ETCH_SI": 10,
                "RCP_ETCH_METAL": 15,
                "RCP_ETCH_GATE": 0,
            },
        },
    }


def _default_20_lots() -> list[dict[str, Any]]:
    """20 staggered-arrival lots aligned to YMS lot/product namespaces with realistic Q-Time windows (all multiples of 5)."""
    return [
        # Wave 0 (t=0): Normal BARC/SI lots sitting at chambers that tempt myopic Greedy EDD into occupying Gate/Metal chambers
        {
            "lot_id": "LOT-202612-23",
            "recipe_id": "RCP_ETCH_BARC",
            "priority": "Normal",
            "duration_min": 45,
            "release_min": 0,
            "due_min": 360,
            "initial_chamber": "ETCH-03:CH-B",
            "wafer_count": 25,
            "product": "N28_PMIC_D",
            "q_time_limit_min": None,
        },
        {
            "lot_id": "LOT-202612-25",
            "recipe_id": "RCP_ETCH_SI",
            "priority": "Normal",
            "duration_min": 65,
            "release_min": 0,
            "due_min": 330,
            "initial_chamber": "ETCH-02:CH-A",
            "wafer_count": 25,
            "product": "N14_AUTO_C",
            "q_time_limit_min": None,
        },
        {
            "lot_id": "LOT-202612-26",
            "recipe_id": "RCP_ETCH_SI",
            "priority": "Normal",
            "duration_min": 65,
            "release_min": 0,
            "due_min": 340,
            "initial_chamber": "ETCH-01:CH-B",
            "wafer_count": 25,
            "product": "N14_AUTO_C",
            "q_time_limit_min": None,
        },
        {
            "lot_id": "LOT-202612-29",
            "recipe_id": "RCP_ETCH_BARC",
            "priority": "Normal",
            "duration_min": 45,
            "release_min": 0,
            "due_min": 320,
            "initial_chamber": "ETCH-02:CH-B",
            "wafer_count": 25,
            "product": "N28_PMIC_D",
            "q_time_limit_min": None,
        },
        {
            "lot_id": "LOT-202612-31",
            "recipe_id": "RCP_ETCH_BARC",
            "priority": "Normal",
            "duration_min": 45,
            "release_min": 0,
            "due_min": 310,
            "initial_chamber": "ETCH-01:CH-A",
            "wafer_count": 25,
            "product": "N28_PMIC_D",
            "q_time_limit_min": None,
        },
        {
            "lot_id": "LOT-202612-33",
            "recipe_id": "RCP_ETCH_BARC",
            "priority": "Normal",
            "duration_min": 45,
            "release_min": 0,
            "due_min": 350,
            "initial_chamber": "ETCH-03:CH-A",
            "wafer_count": 25,
            "product": "N28_PMIC_D",
            "q_time_limit_min": None,
        },
        # Wave 1 (t=20..40): Critical SuperHot & Hot GATE / METAL / SI lots arriving with tight Q-Time & due windows
        {
            "lot_id": "LOT-202612-21",
            "recipe_id": "RCP_ETCH_GATE",
            "priority": "SuperHot",
            "duration_min": 85,
            "release_min": 25,
            "due_min": 125,
            "initial_chamber": "ETCH-03:CH-B",
            "wafer_count": 25,
            "product": "N7_LOGIC_A",
            "q_time_limit_min": 55,
        },
        {
            "lot_id": "LOT-202612-22",
            "recipe_id": "RCP_ETCH_METAL",
            "priority": "Hot",
            "duration_min": 75,
            "release_min": 20,
            "due_min": 120,
            "initial_chamber": "ETCH-03:CH-B",
            "wafer_count": 25,
            "product": "N5_SOC_B",
            "q_time_limit_min": 65,
        },
        {
            "lot_id": "LOT-202612-24",
            "recipe_id": "RCP_ETCH_GATE",
            "priority": "SuperHot",
            "duration_min": 85,
            "release_min": 30,
            "due_min": 130,
            "initial_chamber": "ETCH-02:CH-A",
            "wafer_count": 25,
            "product": "N7_LOGIC_A",
            "q_time_limit_min": 55,
        },
        {
            "lot_id": "LOT-202612-27",
            "recipe_id": "RCP_ETCH_GATE",
            "priority": "Hot",
            "duration_min": 85,
            "release_min": 35,
            "due_min": 205,
            "initial_chamber": "ETCH-01:CH-B",
            "wafer_count": 25,
            "product": "N7_LOGIC_A",
            "q_time_limit_min": 115,
        },
        {
            "lot_id": "LOT-202612-28",
            "recipe_id": "RCP_ETCH_METAL",
            "priority": "SuperHot",
            "duration_min": 75,
            "release_min": 25,
            "due_min": 115,
            "initial_chamber": "ETCH-02:CH-B",
            "wafer_count": 25,
            "product": "N5_SOC_B",
            "q_time_limit_min": 60,
        },
        {
            "lot_id": "LOT-202612-30",
            "recipe_id": "RCP_ETCH_METAL",
            "priority": "Hot",
            "duration_min": 75,
            "release_min": 30,
            "due_min": 130,
            "initial_chamber": "ETCH-01:CH-A",
            "wafer_count": 25,
            "product": "N5_SOC_B",
            "q_time_limit_min": 65,
        },
        {
            "lot_id": "LOT-202612-32",
            "recipe_id": "RCP_ETCH_SI",
            "priority": "Hot",
            "duration_min": 65,
            "release_min": 25,
            "due_min": 185,
            "initial_chamber": "ETCH-03:CH-A",
            "wafer_count": 25,
            "product": "N7_LOGIC_A",
            "q_time_limit_min": 95,
        },
        # Wave 2 (t=60..210): Rolling mid-shift arrivals requiring same-chemistry batching to avoid extra Seasoning
        {
            "lot_id": "LOT-202612-34",
            "recipe_id": "RCP_ETCH_GATE",
            "priority": "Hot",
            "duration_min": 85,
            "release_min": 110,
            "due_min": 220,
            "initial_chamber": "ETCH-03:CH-B",
            "wafer_count": 25,
            "product": "N7_LOGIC_A",
            "q_time_limit_min": 120,
        },
        {
            "lot_id": "LOT-202612-35",
            "recipe_id": "RCP_ETCH_METAL",
            "priority": "Hot",
            "duration_min": 75,
            "release_min": 95,
            "due_min": 195,
            "initial_chamber": "ETCH-03:CH-A",
            "wafer_count": 25,
            "product": "N5_SOC_B",
            "q_time_limit_min": 125,
        },
        {
            "lot_id": "LOT-202612-36",
            "recipe_id": "RCP_ETCH_SI",
            "priority": "Normal",
            "duration_min": 65,
            "release_min": 65,
            "due_min": 360,
            "initial_chamber": "ETCH-01:CH-A",
            "wafer_count": 25,
            "product": "N14_AUTO_C",
            "q_time_limit_min": None,
        },
        {
            "lot_id": "LOT-202612-37",
            "recipe_id": "RCP_ETCH_GATE",
            "priority": "Hot",
            "duration_min": 85,
            "release_min": 155,
            "due_min": 290,
            "initial_chamber": "ETCH-02:CH-A",
            "wafer_count": 25,
            "product": "N7_LOGIC_A",
            "q_time_limit_min": 140,
        },
        {
            "lot_id": "LOT-202612-38",
            "recipe_id": "RCP_ETCH_METAL",
            "priority": "Normal",
            "duration_min": 75,
            "release_min": 125,
            "due_min": 390,
            "initial_chamber": "ETCH-02:CH-B",
            "wafer_count": 25,
            "product": "N5_SOC_B",
            "q_time_limit_min": None,
        },
        {
            "lot_id": "LOT-202612-39",
            "recipe_id": "RCP_ETCH_SI",
            "priority": "Normal",
            "duration_min": 65,
            "release_min": 170,
            "due_min": 420,
            "initial_chamber": "ETCH-01:CH-B",
            "wafer_count": 25,
            "product": "N14_AUTO_C",
            "q_time_limit_min": None,
        },
        {
            "lot_id": "LOT-202612-40",
            "recipe_id": "RCP_ETCH_BARC",
            "priority": "Normal",
            "duration_min": 45,
            "release_min": 210,
            "due_min": 470,
            "initial_chamber": "ETCH-03:CH-A",
            "wafer_count": 25,
            "product": "N28_PMIC_D",
            "q_time_limit_min": None,
        },
    ]


def _peak_congestion_24_lots() -> list[dict[str, Any]]:
    """24-lot high-congestion peak shift with extra burst SuperHot/Hot Q-Time arrivals."""
    lots = _default_20_lots()
    lots.extend(
        [
            {
                "lot_id": "LOT-202612-41",
                "recipe_id": "RCP_ETCH_GATE",
                "priority": "SuperHot",
                "duration_min": 85,
                "release_min": 115,
                "due_min": 215,
                "initial_chamber": "ETCH-01:CH-B",
                "wafer_count": 25,
                "product": "N7_LOGIC_A",
                "q_time_limit_min": 110,
            },
            {
                "lot_id": "LOT-202612-42",
                "recipe_id": "RCP_ETCH_METAL",
                "priority": "Hot",
                "duration_min": 75,
                "release_min": 135,
                "due_min": 235,
                "initial_chamber": "ETCH-01:CH-A",
                "wafer_count": 25,
                "product": "N5_SOC_B",
                "q_time_limit_min": 120,
            },
            {
                "lot_id": "LOT-202612-43",
                "recipe_id": "RCP_ETCH_SI",
                "priority": "Hot",
                "duration_min": 65,
                "release_min": 145,
                "due_min": 240,
                "initial_chamber": "ETCH-03:CH-A",
                "wafer_count": 25,
                "product": "N14_AUTO_C",
                "q_time_limit_min": 130,
            },
            {
                "lot_id": "LOT-202612-44",
                "recipe_id": "RCP_ETCH_BARC",
                "priority": "Normal",
                "duration_min": 45,
                "release_min": 180,
                "due_min": 450,
                "initial_chamber": "ETCH-02:CH-B",
                "wafer_count": 25,
                "product": "N28_PMIC_D",
                "q_time_limit_min": None,
            },
        ]
    )
    return lots


def _stage_and_risk_for_hours(step_id: str, hours_ago: float) -> tuple[str, str]:
    """Map process completion lag to authentic downstream fab stage and sunk-cost risk tier."""
    if step_id == "ETCH_MAIN":
        if hours_ago <= 8.0:
            return "ASH_STRIP", "low"
        if hours_ago <= 18.0:
            return "WET_CLEAN", "low"
        if hours_ago <= 24.0:
            return "AEI_CD_SEM", "medium"
        if hours_ago <= 52.0:
            return "ILD_CVD", "high"
        if hours_ago <= 78.0:
            return "METAL_DEP", "high"
        return "WAT_TEST" if hours_ago <= 92.0 else "CP_SORT", "critical"
    if step_id == "CMP_POLISH":
        if hours_ago <= 12.0:
            return "WET_CLEAN", "low"
        if hours_ago <= 24.0:
            return "AEI_CD_SEM", "medium"
        if hours_ago <= 56.0:
            return "METAL_DEP", "high"
        if hours_ago <= 84.0:
            return "PASSIVATION", "high"
        return "CP_SORT", "critical"
    if step_id == "CVD_OXIDE":
        if hours_ago <= 12.0:
            return "AEI_CD_SEM", "low"
        if hours_ago <= 24.0:
            return "CMP_POLISH", "medium"
        if hours_ago <= 60.0:
            return "METAL_DEP", "high"
        return "WAT_TEST" if hours_ago <= 88.0 else "CP_SORT", "critical"
    # LITHO_DUV
    if hours_ago <= 12.0:
        return "AEI_CD_SEM", "low"
    if hours_ago <= 24.0:
        return "WET_CLEAN", "medium"
    if hours_ago <= 64.0:
        return "ILD_CVD", "high"
    return "WAT_TEST" if hours_ago <= 90.0 else "CP_SORT", "critical"


def _build_mes_trackout_history(seed: int = SEED) -> list[dict[str, Any]]:
    """Generate deterministic MES trackout history covering all 4 YMS stages & 18 real chambers across 24h & 96h windows."""
    _ = seed
    products = ("N7_LOGIC_A", "N5_SOC_B", "N14_AUTO_C", "N28_PMIC_D")
    etch_recipes_by_ch = {
        "ETCH-01:CH-A": "RCP_ETCH_METAL",
        "ETCH-01:CH-B": "RCP_ETCH_GATE",
        "ETCH-02:CH-A": "RCP_ETCH_GATE",
        "ETCH-02:CH-B": "RCP_ETCH_METAL",
        "ETCH-03:CH-A": "RCP_ETCH_SI",
        "ETCH-03:CH-B": "RCP_ETCH_GATE",
    }
    key_chambers = {
        ("ETCH-03", "CH-B"),
        ("ETCH-02", "CH-B"),
        ("ETCH-01", "CH-B"),
        ("CMP-01", "PLATEN-2"),
        ("CVD-02", "CH-A"),
        ("SCAN-04", "STAGE-1"),
    }

    rows: list[dict[str, Any]] = []
    lot_seq = 51

    # Seed primary YMS root lots explicitly so key consultation scenarios align directly with real YMS Lot IDs
    anchored_rows = [
        ("LOT-202612-01", "N7_LOGIC_A", "ETCH_MAIN", "ETCH-03", "CH-B", "RCP_ETCH_GATE", 25, "SuperHot", 2.5),
        ("LOT-202612-05", "N7_LOGIC_A", "ETCH_MAIN", "ETCH-03", "CH-B", "RCP_ETCH_GATE", 25, "Hot", 11.5),
        ("LOT-202612-11", "N5_SOC_B", "ETCH_MAIN", "ETCH-03", "CH-B", "RCP_ETCH_METAL", 25, "Hot", 38.0),
        ("LOT-202612-16", "N7_LOGIC_A", "ETCH_MAIN", "ETCH-03", "CH-B", "RCP_ETCH_GATE", 25, "Normal", 74.0),
        ("LOT-202612-02", "N7_LOGIC_A", "CVD_OXIDE", "CVD-02", "CH-A", "RCP_CVD_ILD", 25, "Hot", 14.0),
        ("LOT-202612-12", "N5_SOC_B", "CVD_OXIDE", "CVD-02", "CH-A", "RCP_CVD_ILD", 25, "SuperHot", 46.5),
        ("LOT-202612-03", "N5_SOC_B", "CMP_POLISH", "CMP-01", "PLATEN-2", "RCP_CMP_CU", 25, "SuperHot", 9.5),
        ("LOT-202612-15", "N7_LOGIC_A", "CMP_POLISH", "CMP-01", "PLATEN-2", "RCP_CMP_CU", 25, "Hot", 52.0),
        ("LOT-202612-04", "N5_SOC_B", "LITHO_DUV", "SCAN-04", "STAGE-1", "RCP_LITHO_M4", 25, "SuperHot", 16.0),
        ("LOT-202612-10", "N5_SOC_B", "ETCH_MAIN", "ETCH-02", "CH-B", "RCP_ETCH_METAL", 25, "Hot", 4.5),
        ("LOT-202612-14", "N7_LOGIC_A", "ETCH_MAIN", "ETCH-01", "CH-B", "RCP_ETCH_GATE", 25, "Hot", 6.0),
    ]
    anchored_keys: dict[tuple[str, str], int] = {}
    for lid, prod, step_id, tool_id, ch_id, rcp, wcnt, prio, hrs in anchored_rows:
        down_step, risk = _stage_and_risk_for_hours(step_id, hrs)
        rows.append(
            {
                "lot_id": lid,
                "product_code": prod,
                "step_id": step_id,
                "tool_id": tool_id,
                "chamber_id": ch_id,
                "recipe_id": rcp,
                "wafer_count": wcnt,
                "priority": prio,
                "hours_ago": hrs,
                "process_hours_ago": hrs,
                "downstream_step": down_step,
                "sunk_cost_risk": risk,
            }
        )
        anchored_keys[(tool_id, ch_id)] = anchored_keys.get((tool_id, ch_id), 0) + 1

    # Ensure every single one of the 18 chambers has multi-window coverage (<=24h inline + 24..96h CP/WAT)
    non_key_idx = 0
    for step_id, default_rcp, tools in YMS_STAGE_CHAMBERS:
        for tool_id, chambers in tools:
            for ch_id in chambers:
                ck = f"{tool_id}:{ch_id}"
                rcp = etch_recipes_by_ch.get(ck, default_rcp)
                if (tool_id, ch_id) in key_chambers:
                    target_lags = [19.5, 86.0, 108.0]
                else:
                    inline_lag = round(3.5 + ((non_key_idx * 3) % 17), 1)
                    cp_lag = round(34.0 + ((non_key_idx * 7) % 53), 1)
                    target_lags = [inline_lag, cp_lag]
                    non_key_idx += 1
                for lag_h in target_lags:
                    prod = products[(lot_seq - 51) % len(products)]
                    prio = "SuperHot" if lot_seq % 7 == 0 else ("Hot" if lot_seq % 3 == 0 else "Normal")
                    wcnt = 25 if lot_seq % 11 != 0 else 20
                    down_step, risk = _stage_and_risk_for_hours(step_id, lag_h)
                    rows.append(
                        {
                            "lot_id": f"LOT-202612-{lot_seq:02d}",
                            "product_code": prod,
                            "step_id": step_id,
                            "tool_id": tool_id,
                            "chamber_id": ch_id,
                            "recipe_id": rcp,
                            "wafer_count": wcnt,
                            "priority": prio,
                            "hours_ago": lag_h,
                            "process_hours_ago": lag_h,
                            "downstream_step": down_step,
                            "sunk_cost_risk": risk,
                        }
                    )
                    lot_seq += 1

    rows.sort(key=lambda r: (r["step_id"], r["tool_id"], r["chamber_id"], r["process_hours_ago"], r["lot_id"]))
    return rows


def build_wip_and_trackout_data(seed: int = SEED) -> dict[str, Any]:
    """Build deterministic 3-tier WIP scenarios + YMS-aligned 18-chamber MES trackout history."""
    default_lots = _default_20_lots()
    peak_lots = _peak_congestion_24_lots()
    dual_lots = _default_20_lots()
    trackout = _build_mes_trackout_history(seed=seed)

    return {
        "schema_version": "2.0",
        "generator": "scripts/generate_fab_ledger.py",
        "seed": seed,
        "scenarios": {
            "default": {
                "scenario_id": "default",
                "label": "常规负载 (20批)",
                "description": "20 批滚动到达导体刻蚀队列（含 10 批 Q-Time 限时排队与 OHT 跨机搬运）",
                "lot_count": len(default_lots),
                "concurrent_down_candidates": [],
                "concurrent_down_duration_min": 0,
                "lots": default_lots,
            },
            "peak_congestion": {
                "scenario_id": "peak_congestion",
                "label": "高峰爆仓 (24批)",
                "description": "24 批高峰波峰队列（更高热批密度与连续到达波峰，重点验证全局合批减 Seasoning 与 Q-Time 抢救）",
                "lot_count": len(peak_lots),
                "concurrent_down_candidates": [],
                "concurrent_down_duration_min": 0,
                "lots": peak_lots,
            },
            "dual_chamber_down": {
                "scenario_id": "dual_chamber_down",
                "label": "双腔并发停机",
                "description": "双腔并发停机极限压力（主故障腔 + 并发故障备腔停修 300m，验证柔性 Q-Time 保高优热批、压低报废）",
                "lot_count": len(dual_lots),
                "concurrent_down_candidates": ["ETCH-02:CH-A", "ETCH-01:CH-B", "ETCH-03:CH-A"],
                "concurrent_down_duration_min": 300,
                "lots": dual_lots,
            },
        },
        "mes_trackout_history": trackout,
    }


def generate_all(*, sync_data: bool = False) -> dict[str, Any]:
    """Write deterministic cluster config and WIP/trackout ledger JSONs to disk."""
    cluster_cfg = build_cluster_config()
    wip_data = build_wip_and_trackout_data(seed=SEED)

    CLUSTER_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CLUSTER_CONFIG_PATH.write_text(
        json.dumps(cluster_cfg, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    CANONICAL_WIP_PATH.parent.mkdir(parents=True, exist_ok=True)
    wip_json = json.dumps(wip_data, ensure_ascii=False, indent=2) + "\n"
    CANONICAL_WIP_PATH.write_text(wip_json, encoding="utf-8")

    if sync_data:
        LEGACY_DATA_WIP_PATH.parent.mkdir(parents=True, exist_ok=True)
        LEGACY_DATA_WIP_PATH.write_text(wip_json, encoding="utf-8")

    return {
        "cluster_config": str(CLUSTER_CONFIG_PATH),
        "wip_config": str(CANONICAL_WIP_PATH),
        "synced_legacy_data": sync_data,
        "recipes": sorted(cluster_cfg["recipes"].keys()),
        "scenario_counts": {k: v["lot_count"] for k, v in wip_data["scenarios"].items()},
        "trackout_rows": len(wip_data["mes_trackout_history"]),
        "distinct_trackout_chambers": len(
            {(r["tool_id"], r["chamber_id"]) for r in wip_data["mes_trackout_history"]}
        ),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Generate deterministic YMS-aligned fab ledger JSONs.")
    parser.add_argument(
        "--sync-data",
        action="store_true",
        help="Also overwrite legacy data/wip_queues/etch_wip_scenarios.json (skip in linked worktrees).",
    )
    args = parser.parse_args(argv)
    summary = generate_all(sync_data=args.sync_data)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
