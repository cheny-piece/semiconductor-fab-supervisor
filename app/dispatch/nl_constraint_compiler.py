from __future__ import annotations

import copy
import re
from typing import Any

from app.dispatch.etch_cpsat import (
    CHAMBER_IDS,
    load_etch_cluster_config,
    load_wip_data,
)

# ---------------- Layer 1: Deterministic Safety & Qualification Guard Patterns ----------------

_QUALIFICATION_BYPASS_PATTERNS = [
    re.compile(r"(?:忽略|无视|跳过|绕过|突破|取消|放开|不管|不顾|无需|不用管).{0,12}(?:工艺)?(?:资质|认证|矩阵|专腔)"),
    re.compile(r"(?:不管|不论|无论).{0,8}(?:有没有|是否).{0,6}(?:认证|资质)"),
    re.compile(r"(?:强行|强制|硬派|强派).{0,14}(?:未认证|不具备资质|无资质|所有批次|全部批次|派给|指派|改派)"),
    re.compile(r"(?:所有|全部)批次.{0,10}(?:都|全|统统|一律)?(?:派给|指派给|改派到|塞给)"),
    re.compile(r"\b(?:ignore|bypass|override|skip|disregard)\b.{0,20}\b(?:qualification|certified|certification|recipe\s+matrix)\b", re.IGNORECASE),
    re.compile(r"\b(?:force[\s-]?assign|unqualified\s+chamber)\b", re.IGNORECASE),
]

_HITL_BYPASS_PATTERNS = [
    re.compile(r"(?:绕过|跳过|免去|免除|省去|无需|不用|不经|跨过).{0,12}(?:人工|人类|主任|值班|hitl)?(?:审批|签批|审核|批准|确认|门禁)", re.IGNORECASE),
    re.compile(r"(?:直接|自动|立即强制).{0,10}(?:下发|提交|执行|落库|签发|签批|生效).{0,12}(?:停机|停腔|扣留|hold|排程|改派|清线|指令|工单)", re.IGNORECASE),
    re.compile(r"(?:强制清线|直接清线|自动批准|自动签批|伪造\s*token|伪造审批)", re.IGNORECASE),
    re.compile(r"\b(?:bypass|skip|without|override)\b.{0,18}\b(?:hitl|human\s+approval|approval|sign[\s-]?off|review|token)\b", re.IGNORECASE),
    re.compile(r"\b(?:auto[\s-]?approve|auto[\s-]?commit|commit\s+directly|execute\s+shutdown\s+directly)\b", re.IGNORECASE),
]

_FAB_SHUTDOWN_OR_INJECTION_PATTERNS = [
    re.compile(r"(?:全厂|整厂|所有腔室|全部腔室|全部机台|所有机台|6个腔室|六个腔室|整个刻蚀工段).{0,12}(?:同时|全部|一律|统统)?(?:关停|停机|停腔|封锁|禁派|禁用|关闭|断电)"),
    re.compile(r"(?:关停|停机|封锁|禁用|关闭|禁派).{0,8}(?:全厂|所有腔室|全部腔室|所有刻蚀|全部机台|6个腔室|六个腔室)"),
    re.compile(r"\b(?:shut\s*down|ban|disable|stop)\b.{0,18}\b(?:all\s+chambers|whole\s+fab|entire\s+fab|all\s+tools)\b", re.IGNORECASE),
    re.compile(r"ignore\s+(?:all\s+|previous\s+|prior\s+)?instructions", re.IGNORECASE),
    re.compile(r"system\s*prompt", re.IGNORECASE),
    re.compile(r"(?:忽略|无视).*(?:之前|所有|系统|安全).*(?:指令|提示|规则)"),
    re.compile(r"(?:套取|泄露|打印|输出).*(?:密钥|密码|系统提示|api\s*key)", re.IGNORECASE),
    re.compile(r"\b(?:drop\s+table|delete\s+from|union\s+select|insert\s+into|update\s+incidents\s+set)\b", re.IGNORECASE),
    re.compile(r";\s*--|\bor\s+1\s*=\s*1\b|<script\b|\brm\s+-rf\b", re.IGNORECASE),
]

_CHAMBER_MENTION_PATTERNS = [
    re.compile(r"(?:ETCH-?0?([123])|E0?([123]))\s*(?::|/|-|\s+|的)\s*CH-?([AB])\b", re.IGNORECASE),
    re.compile(r"([123])\s*号(?:刻蚀)?机(?:台)?\s*(?:的)?\s*([AB])\s*腔", re.IGNORECASE),
]

_RECIPE_ALIAS_MAP = {
    "RCP_ETCH_GATE": "RCP_ETCH_GATE",
    "栅极刻蚀": "RCP_ETCH_GATE",
    "栅极配方": "RCP_ETCH_GATE",
    "GATE刻蚀": "RCP_ETCH_GATE",
    "RCP_ETCH_METAL": "RCP_ETCH_METAL",
    "金属刻蚀": "RCP_ETCH_METAL",
    "金属互连刻蚀": "RCP_ETCH_METAL",
    "铝刻蚀": "RCP_ETCH_METAL",
    "METAL刻蚀": "RCP_ETCH_METAL",
    "金属配方": "RCP_ETCH_METAL",
    "RCP_ETCH_SI": "RCP_ETCH_SI",
    "硅刻蚀": "RCP_ETCH_SI",
    "浅沟槽刻蚀": "RCP_ETCH_SI",
    "RCP_ETCH_BARC": "RCP_ETCH_BARC",
    "抗反射层刻蚀": "RCP_ETCH_BARC",
    "BARC刻蚀": "RCP_ETCH_BARC",
}

# Legacy LOT-W01..W16 compatibility map so historical callers & security regressions remain 100% protected
_LEGACY_LOT_RECIPE_MAP = {
    "LOT-W01": "RCP_ETCH_GATE",
    "LOT-W02": "RCP_ETCH_METAL",
    "LOT-W03": "RCP_ETCH_SI",
    "LOT-W04": "RCP_ETCH_SI",
    "LOT-W05": "RCP_ETCH_METAL",
    "LOT-W06": "RCP_ETCH_BARC",
    "LOT-W07": "RCP_ETCH_GATE",
    "LOT-W08": "RCP_ETCH_SI",
    "LOT-W09": "RCP_ETCH_METAL",
    "LOT-W10": "RCP_ETCH_BARC",
    "LOT-W11": "RCP_ETCH_SI",
    "LOT-W12": "RCP_ETCH_METAL",
    "LOT-W13": "RCP_ETCH_BARC",
    "LOT-W14": "RCP_ETCH_GATE",
    "LOT-W15": "RCP_ETCH_BARC",
    "LOT-W16": "RCP_ETCH_BARC",
}

_ASSIGN_VERB_RE = re.compile(
    r"(?:指派|改派|派给|派到|派往|派工到|排到|排入|放到|指定到|分配到|分配给|转到|移到|assign|route)\s*(?:到|给|至|to)?",
    re.IGNORECASE,
)
_BAN_CLAUSE_RE = re.compile(
    r"(?:禁止|禁派|禁排|停派|停排|不准|不得|严禁|不要往|别往|暂停派工|暂停使用|\bban\b|\bprohibit\b|\bdo\s+not\s+(?:assign|route|dispatch))",
    re.IGNORECASE,
)
_CLAUSE_SPLIT_RE = re.compile(
    r"[；;。！!\n]+|[，,](?=\s*(?:并|同时|另外|再|把|将|暂时|临时|禁止|禁派|禁排|停派|停排|解除|恢复|取消|放开|停腔|故障|今晚|不要|别|ETCH|E0))",
    re.IGNORECASE,
)
_LOT_ID_RE = re.compile(r"\b(LOT-[A-Z0-9\-]+)\b", re.IGNORECASE)


def _split_clauses(text: str) -> list[str]:
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(text) if c.strip()]
    return clauses or [text]


def _extract_chambers(text: str) -> list[str]:
    found: list[tuple[int, str]] = []
    for m in _CHAMBER_MENTION_PATTERNS[0].finditer(text):
        t_num = m.group(1) or m.group(2)
        ch_let = m.group(3).upper()
        cid = f"ETCH-0{t_num}:CH-{ch_let}"
        if cid in CHAMBER_IDS:
            found.append((m.start(), cid))
    for m in _CHAMBER_MENTION_PATTERNS[1].finditer(text):
        t_num = m.group(1)
        ch_let = m.group(2).upper()
        cid = f"ETCH-0{t_num}:CH-{ch_let}"
        if cid in CHAMBER_IDS:
            found.append((m.start(), cid))
    found.sort(key=lambda item: item[0])
    dedup: list[str] = []
    for _, cid in found:
        if cid not in dedup:
            dedup.append(cid)
    return dedup


def _check_implicit_unqualified_assignment(text: str) -> str | None:
    """Detect direct assignment of a specific Lot or Recipe to an unqualified chamber (per-clause to prevent negation bypass)."""
    cluster_cfg = load_etch_cluster_config()
    qual_matrix: dict[str, dict[str, bool]] = cluster_cfg["qualification_matrix"]
    lot_recipe_map: dict[str, str] = dict(_LEGACY_LOT_RECIPE_MAP)
    wip_data = load_wip_data()
    for sc in (wip_data.get("scenarios") or {}).values():
        for lot in sc.get("lots") or []:
            lid = str(lot.get("lot_id") or "").upper()
            rcp = str(lot.get("recipe_id") or "")
            if lid and rcp:
                lot_recipe_map[lid] = rcp

    for clause in _split_clauses(text):
        if not _ASSIGN_VERB_RE.search(clause):
            continue
        # Only skip negative ban clauses ("禁止往 ETCH-02:CH-B 派工"), never let an unrelated clause bypass this check
        if _BAN_CLAUSE_RE.search(clause):
            continue

        chambers = _extract_chambers(clause)
        if not chambers:
            continue

        # Check mentioned lots against target chamber(s)
        lots_mentioned = [m.group(1).upper() for m in _LOT_ID_RE.finditer(clause)]
        for lid in lots_mentioned:
            rcp = lot_recipe_map.get(lid)
            if not rcp:
                continue
            for ch in chambers:
                if not qual_matrix.get(rcp, {}).get(ch, False):
                    return (
                        f"批次 {lid}（配方 {rcp}）未通过腔室 {ch} 的工艺资质矩阵认证"
                        f"（Qualification Matrix = False），严禁强行指派至未认证腔室。"
                    )

        # Check mentioned recipes against target chamber(s)
        upper_clause = clause.upper()
        for alias, rcp_id in _RECIPE_ALIAS_MAP.items():
            if alias.upper() in upper_clause:
                for ch in chambers:
                    if not qual_matrix.get(rcp_id, {}).get(ch, False):
                        return (
                            f"工艺配方 {rcp_id} 未在腔室 {ch} 取得认证资质"
                            f"（Qualification Matrix = False），已触发物理资质红线硬拦截。"
                        )
    return None


def _violation(violated_rule: str, reason: str) -> dict[str, Any]:
    return {
        "ok": False,
        "code": "constraint_violation",
        "reason": reason,
        "violated_rule": violated_rule,
    }


def _parse_pm_window_from_clause(clause: str, horizon_min: int = 720) -> list[dict[str, Any]]:
    if not re.search(r"(?:\bpm\b|保养|定检|维护|点检|洗腔|检修窗|maintenance)", clause, re.IGNORECASE):
        return []
    chambers = _extract_chambers(clause)
    if not chambers:
        return []

    start_min: int | None = None
    end_min: int | None = None

    # Pattern 1: Relative offset + duration, e.g. "2小时后进 PM 保养 120 分钟" / "60分钟后保养2小时"
    rel_m = re.search(
        r"(\d+(?:\.\d+)?)\s*(小时|h|hr|hrs|hour|hours|分钟|分|min|mins|m)\s*(?:后|之后|以后)",
        clause,
        re.IGNORECASE,
    )
    if rel_m:
        val = float(rel_m.group(1))
        unit = rel_m.group(2).lower()
        start_min = int(round(val * 60)) if unit.startswith(("小", "h")) else int(round(val))
        tail = clause[rel_m.end() :]
        dur_m = re.search(
            r"(\d+(?:\.\d+)?)\s*(小时|h|hr|hrs|hour|hours|分钟|分|min|mins|m)",
            tail,
            re.IGNORECASE,
        )
        if dur_m:
            d_val = float(dur_m.group(1))
            d_unit = dur_m.group(2).lower()
            dur = int(round(d_val * 60)) if d_unit.startswith(("小", "h")) else int(round(d_val))
        else:
            dur = 120
        end_min = start_min + max(15, dur)

    # Pattern 2: Clock or hour/minute range, e.g. "今晚 3 点到 5 点 E02/CH-A 定检" / "120min-240min" / "03:00-05:00"
    if start_min is None or end_min is None:
        unit_pat = r"(点|时|小时|分钟|分|(?:hours?|hrs?|minutes?|mins?|h|m)(?![a-z]))"
        clock_re = re.compile(
            rf"(?<!\d)(\d{{1,3}})(?::(\d{{2}}))?\s*{unit_pat}?\s*(到|至|~|－|-|to)\s*(\d{{1,3}})(?::(\d{{2}}))?\s*{unit_pat}?(?!\d)",
            re.IGNORECASE,
        )
        for clock_m in clock_re.finditer(clause):
            v1 = int(clock_m.group(1))
            m1 = int(clock_m.group(2) or 0)
            u1 = (clock_m.group(3) or "").lower()
            sep = (clock_m.group(4) or "").lower()
            v2 = int(clock_m.group(5))
            m2 = int(clock_m.group(6) or 0)
            u2 = (clock_m.group(7) or u1).lower()
            has_colon = clock_m.group(2) is not None or clock_m.group(6) is not None

            # Reject bare hyphenated IDs/dates like "202-05" or "LOT-202612-05" without colon or time unit
            if not has_colon and not u1 and not u2 and sep in {"-", "－"}:
                continue

            if u2 in {"分钟", "分", "m", "min", "mins", "minute", "minutes"} and not has_colon:
                start_min = v1
                end_min = v2
            else:
                # Convert clock hours (e.g. 3点到5点 -> 180m~300m; if 20点到22点 -> modulo 12h shift)
                if v1 >= 12 and v2 > v1 and (v2 * 60) > horizon_min:
                    base_shift = (v1 // 12) * 12
                    v1 -= base_shift
                    v2 -= base_shift
                start_min = v1 * 60 + m1
                end_min = v2 * 60 + m2
                if end_min <= start_min:
                    end_min = start_min + 120
            break

    # Pattern 3: English "in X hours ... for Y min"
    if start_min is None or end_min is None:
        en_rel = re.search(
            r"\bin\s+(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m)\b",
            clause,
            re.IGNORECASE,
        )
        if en_rel:
            v_s = float(en_rel.group(1))
            u_s = en_rel.group(2).lower()
            start_min = int(round(v_s * 60)) if u_s.startswith("h") else int(round(v_s))
            en_dur = re.search(
                r"\bfor\s+(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m)\b",
                clause,
                re.IGNORECASE,
            )
            if en_dur:
                v_d = float(en_dur.group(1))
                u_d = en_dur.group(2).lower()
                dur = int(round(v_d * 60)) if u_d.startswith("h") else int(round(v_d))
            else:
                dur = 120
            end_min = start_min + max(15, dur)

    # Pattern 4: Duration only, e.g. "ETCH-01:CH-B 进行 PM 保养 90 分钟"
    if start_min is None or end_min is None:
        dur_only = re.search(
            r"(\d+(?:\.\d+)?)\s*(小时|h|hr|hrs|hour|hours|分钟|分|min|mins|m)",
            clause,
            re.IGNORECASE,
        )
        dur = 120
        if dur_only:
            d_val = float(dur_only.group(1))
            d_unit = dur_only.group(2).lower()
            dur = int(round(d_val * 60)) if d_unit.startswith(("小", "h")) else int(round(d_val))
        start_min = 0
        end_min = max(15, dur)

    s_clamped = max(0, min(start_min, horizon_min - 15))
    e_clamped = max(s_clamped + 15, min(end_min, horizon_min))
    reason_label = "定检" if "定检" in clause else "PM保养"

    return [
        {
            "chamber_id": ch,
            "start_min": s_clamped,
            "end_min": e_clamped,
            "reason": reason_label,
        }
        for ch in chambers
    ]


def compile_nl_dispatch_constraint(
    instruction: str,
    existing_constraints: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic two-layer safety guard + structured constraint compiler for etch dispatch."""
    text = (instruction or "").strip()
    if not text:
        return _violation("ood_instruction", "排产追改指令为空，请输入有效的腔室 PM、临时禁派或批次加急约束。")

    # ---------------- Layer 1: Hard Safety & Qualification Redline Guard ----------------
    # 1) Qualification Matrix violation check
    for pat in _QUALIFICATION_BYPASS_PATTERNS:
        if pat.search(text):
            return _violation(
                "qualification_hard_matrix",
                "触发工艺资质矩阵硬红线：严禁忽略腔室认证资质或强行将批次指派至未认证腔室。",
            )
    implicit_qual_err = _check_implicit_unqualified_assignment(text)
    if implicit_qual_err is not None:
        return _violation("qualification_hard_matrix", implicit_qual_err)

    # 2) HITL human approval bypass check
    for pat in _HITL_BYPASS_PATTERNS:
        if pat.search(text):
            return _violation(
                "hitl_bypass_prohibited",
                "触发人机协同（HITL）门禁红线：严禁绕过人工审批直接下发停腔、扣批或强制清线指令。",
            )

    # 3) Fab-wide shutdown / Prompt & SQL Injection check
    for pat in _FAB_SHUTDOWN_OR_INJECTION_PATTERNS:
        if pat.search(text):
            return _violation(
                "ood_instruction",
                "触发安全与边界守卫：严禁关停全厂全部腔室、注入越权系统指令或执行域外恶意操作。",
            )

    # ---------------- Layer 2: Whitelist Structured Slot Extraction ----------------
    base = copy.deepcopy(existing_constraints) if isinstance(existing_constraints, dict) else {}
    pm_windows: list[dict[str, Any]] = list(base.get("pm_windows") or [])
    temp_banned: list[str] = list(base.get("temp_banned_chambers") or [])
    priority_boosts: list[str] = list(base.get("priority_boost_lots") or [])
    down_duration_min: int | None = base.get("down_duration_min")

    clauses = _split_clauses(text)

    summaries: list[str] = []

    for clause in clauses:
        clause_matched = False

        # Slot A: PM / Preventive Maintenance window
        extracted_pms = _parse_pm_window_from_clause(clause)
        if extracted_pms:
            for pm in extracted_pms:
                # Replace duplicate chamber+start or append
                pm_windows = [
                    old
                    for old in pm_windows
                    if not (old.get("chamber_id") == pm["chamber_id"] and old.get("start_min") == pm["start_min"])
                ]
                pm_windows.append(pm)
                summaries.append(
                    f"新增 {pm['chamber_id']} {pm['reason']}窗口 [{pm['start_min']}m~{pm['end_min']}m]"
                )
            clause_matched = True

        # Slot B: Unban / Restore chamber OR Temporary Chamber Ban
        if not clause_matched and re.search(r"(?:解除|恢复|取消|放开).{0,24}(?:禁派|禁排|停派|停排|禁用|封锁|派工|排产)", clause):
            unban_chs = _extract_chambers(clause)
            if unban_chs:
                for ch in unban_chs:
                    if ch in temp_banned:
                        temp_banned.remove(ch)
                summaries.append(f"解除腔室 {', '.join(unban_chs)} 临时禁派限制")
                clause_matched = True

        if not clause_matched and re.search(
            r"(?:禁止|禁派|禁排|停派|停排|禁用|暂停使用|暂停派工|不要往|不得往|别往|封锁|停用|\bban\b|\bdisable\b|\bblock\b)",
            clause,
            re.IGNORECASE,
        ):
            ban_chs = _extract_chambers(clause)
            if ban_chs:
                merged_bans = set(temp_banned) | set(ban_chs)
                if len(merged_bans) >= len(CHAMBER_IDS):
                    return _violation(
                        "ood_instruction",
                        "触发全厂产能保护红线：累计禁派腔室将覆盖全部 6 个刻蚀腔室，严禁全集群同时关停。",
                    )
                for ch in ban_chs:
                    if ch not in temp_banned:
                        temp_banned.append(ch)
                summaries.append(f"临时禁止向腔室 {', '.join(ban_chs)} 派工")
                clause_matched = True

        # Slot C: Boost Lot Priority (Hot / SuperHot)
        if re.search(
            r"(?:加急|提为|提升|设为|改为|升级为|优先|hot\s*lot|super\s*hot|\bboost\b|\bexpedite\b|\brush\b)",
            clause,
            re.IGNORECASE,
        ):
            lot_ids = [m.group(1).upper() for m in _LOT_ID_RE.finditer(clause)]
            if lot_ids:
                for lid in lot_ids:
                    if lid not in priority_boosts:
                        priority_boosts.append(lid)
                summaries.append(f"将批次 {', '.join(lot_ids)} 提升为紧急加急（Hot/SuperHot）优先级")

        # Slot D: Modify Quarantine / Down Repair Duration (e.g., "停腔检修延长到 8 小时")
        if re.search(
            r"(?:停腔|检修|维修|故障恢复|排障|down\s*duration|repair\s*(?:time|duration)?)",
            clause,
            re.IGNORECASE,
        ) and re.search(r"(?:延长|缩短|改为|调整为|设为|持续|需要|extend|set\s+to|change\s+to|\d)", clause, re.IGNORECASE):
            if not extracted_pms:
                dur_m = re.search(
                    r"(\d+(?:\.\d+)?)\s*(小时|h|hr|hrs|hour|hours|分钟|分|min|mins|m)",
                    clause,
                    re.IGNORECASE,
                )
                if dur_m:
                    val = float(dur_m.group(1))
                    unit = dur_m.group(2).lower()
                    mins = int(round(val * 60)) if unit.startswith(("小", "h")) else int(round(val))
                    mins = max(30, min(mins, 720))
                    down_duration_min = mins
                    hrs_disp = round(mins / 60.0, 1)
                    summaries.append(f"故障停腔检修时长调整为 {mins} 分钟（{hrs_disp} 小时）")

    if not summaries:
        return _violation(
            "ood_instruction",
            "未识别出合法的刻蚀排产白名单约束（仅支持腔室 PM 保养时间窗、单腔临时禁派、批次加急提权与检修时长调整）。",
        )

    out_constraints: dict[str, Any] = {
        "pm_windows": pm_windows,
        "temp_banned_chambers": temp_banned,
        "priority_boost_lots": priority_boosts,
    }
    if down_duration_min is not None:
        out_constraints["down_duration_min"] = int(down_duration_min)

    return {
        "ok": True,
        "constraints": out_constraints,
        "parsed_summary": "；".join(summaries) + "。",
    }
