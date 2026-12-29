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
    re.compile(
        r"(?<![A-Za-z0-9_])(?:ETCH-?0?([123])|E0?([123]))\s*(?::|/|-|\s+|的)\s*CH-?([AB])(?![A-Za-z0-9_])",
        re.IGNORECASE,
    ),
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
    r"[；;。！!\n]+"
    r"|[，,](?=\s*(?:并|并且|同时|但是|但|另外|再|把|将|暂时|临时|禁止|禁派|禁排|停派|停排|解除|恢复|取消|放开|停腔|故障|今晚|不要|别|指派|改派|派给|派到|派往|\bunban\b|\blift\b|\brestore\b))"
    r"|(?:(?<=[\u4e00-\u9fffA-Za-z0-9])|\s+)(?:并且|并|同时|但是|但|另外|且)\s*(?=(?:把|将|禁止|禁派|禁排|停派|停排|解除|恢复|取消|放开|指派|改派|派给|派到|派往|派工到|排到|排入|分配到|分配给|加急|提为|提升|设为|升级为|优先))",
    re.IGNORECASE,
)
_CHAMBER_COMMA_BOUNDARY_RE = re.compile(
    r"[，,](?=\s*(?:ETCH-?0?[123]|E0?[123]|[123]\s*号(?:刻蚀)?机))",
    re.IGNORECASE,
)
_COMPLETE_LEFT_CLAUSE_RE = re.compile(
    r"(?:(?<![A-Za-z_])pm(?![A-Za-z_])|保养|定检|维护|点检|洗腔|maintenance"
    r"|(?:解除|恢复|取消|放开).{0,120}(?:禁派|禁排|停派|停排|禁用|封锁|派工|排产)"
    r"|(?:禁止|禁派|禁排|停派|停排|禁用|封锁|\bban\b|\bdisable\b|\bblock\b).{0,80}(?:派工|排产|使用)?"
    r"|加急|提为|提升|设为|改为|升级为|优先|hot\s*lot|super\s*hot|\bboost\b|\bexpedite\b|\brush\b"
    r"|(?:停腔|检修|维修|故障恢复|排障).{0,24}\d)",
    re.IGNORECASE,
)
_INDEPENDENT_RIGHT_ACTION_RE = re.compile(
    r"(?:(?<![A-Za-z_])pm(?![A-Za-z_])|保养|定检|维护|点检|洗腔|maintenance"
    r"|加急|提为|提升|设为|改为|升级为|优先|hot\s*lot|super\s*hot|\bboost\b|\bexpedite\b|\brush\b"
    r"|(?:停腔|检修|维修|故障恢复|排障).{0,24}\d"
    r"|(?:解除|恢复|取消|放开).{0,120}(?:禁派|禁排|停派|停排|禁用|封锁|派工|排产)"
    r"|\b(?:unban|re-?enable|restore)\b)",
    re.IGNORECASE,
)
_UNFINISHED_UNBAN_PREFIX_RE = re.compile(r"(?:解除|恢复|取消|放开)", re.IGNORECASE)
_UNBAN_OBJECT_RE = re.compile(r"(?:禁派|禁排|停派|停排|禁用|封锁|派工|排产)", re.IGNORECASE)
_LOT_ID_RE = re.compile(r"(?<![A-Za-z0-9_\-])(LOT-[A-Z0-9\-]+)(?![A-Za-z0-9_\-])", re.IGNORECASE)


def _split_clauses(text: str) -> list[str]:
    raw_clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(text) if c.strip()]
    if not raw_clauses:
        return [text]

    clauses: list[str] = []
    for seg in raw_clauses:
        # Only split on a comma before a chamber mention when BOTH sides carry complete independent actions,
        # preserving comma-separated multi-chamber lists like "禁止 ETCH-01:CH-A, ETCH-02:CH-B 派工"
        # and "解除 ETCH-01:CH-A, ETCH-02:CH-B 的禁排限制".
        cursor = 0
        split_points: list[int] = []
        for m in _CHAMBER_COMMA_BOUNDARY_RE.finditer(seg):
            left = seg[cursor : m.start()].strip()
            right = seg[m.end() :].strip()
            if not (left and right and (_extract_chambers(left) or _LOT_ID_RE.search(left))):
                continue
            # Never split when left is an unfinished unban prefix ("解除 ETCH-01:CH-A") waiting for trailing "禁排"
            if _UNFINISHED_UNBAN_PREFIX_RE.search(left) and not _UNBAN_OBJECT_RE.search(left):
                continue
            if _COMPLETE_LEFT_CLAUSE_RE.search(left) and _INDEPENDENT_RIGHT_ACTION_RE.search(right):
                split_points.append(m.start())
                cursor = m.end()
        if not split_points:
            clauses.append(seg)
        else:
            prev = 0
            for idx in split_points:
                part = seg[prev:idx].strip(" ，,")
                if part:
                    clauses.append(part)
                prev = idx + 1
            tail = seg[prev:].strip(" ，,")
            if tail:
                clauses.append(tail)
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
        assign_matches = list(_ASSIGN_VERB_RE.finditer(clause))
        if not assign_matches:
            continue

        # Defense-in-depth against compound ban+assign clauses without punctuation:
        # only treat an assign verb as negated when a ban keyword directly governs it
        # (no already-completed chamber ban separating the ban keyword from the assign verb).
        eval_segments: list[str] = []
        ban_matches = list(_BAN_CLAUSE_RE.finditer(clause))
        if not ban_matches:
            eval_segments.append(clause)
        else:
            for am in assign_matches:
                prefix_before_assign = clause[: am.start()]
                prior_bans = [bm for bm in ban_matches if bm.end() <= am.start()]
                if prior_bans:
                    last_ban = prior_bans[-1]
                    between = clause[last_ban.end() : am.start()]
                    # If the ban already closed over a chamber (e.g. "禁止 ETCH-02:CH-B 派工 把 LOT-... 改派到 ETCH-01:CH-A"),
                    # this later assign verb is an independent affirmative assignment and must be checked!
                    if _extract_chambers(between):
                        # Extract the tail starting after the banned chamber mention
                        sub_start = last_ban.end()
                        for cm in _CHAMBER_MENTION_PATTERNS[0].finditer(clause, last_ban.end(), am.start()):
                            sub_start = max(sub_start, cm.end())
                        for cm in _CHAMBER_MENTION_PATTERNS[1].finditer(clause, last_ban.end(), am.start()):
                            sub_start = max(sub_start, cm.end())
                        eval_segments.append(clause[sub_start:].strip())
                    else:
                        # Directly governed by ban (e.g. "禁止往 ETCH-02:CH-B 派工" / "禁止把 LOT-21 改派到 ETCH-01:CH-A")
                        continue
                else:
                    # Assign appeared before any ban keyword
                    eval_segments.append(clause[: ban_matches[0].start()].strip() or clause)

        for seg in eval_segments:
            chambers = _extract_chambers(seg)
            if not chambers:
                continue

            # Check mentioned lots against target chamber(s)
            lots_mentioned = [m.group(1).upper() for m in _LOT_ID_RE.finditer(seg)]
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
            upper_seg = seg.upper()
            for alias, rcp_id in _RECIPE_ALIAS_MAP.items():
                if alias.upper() in upper_seg:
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


def _merge_pm_windows(
    pm_windows: list[dict[str, Any]],
    horizon_min: int = 720,
) -> list[dict[str, Any]]:
    """Normalize, sort, and merge overlapping or adjacent PM windows per chamber."""
    by_ch: dict[str, list[dict[str, Any]]] = {}
    for raw in pm_windows:
        if not isinstance(raw, dict):
            continue
        ch = str(raw.get("chamber_id") or "").strip().upper()
        if ch not in CHAMBER_IDS:
            extracted = _extract_chambers(ch)
            ch = extracted[0] if extracted else ""
        if not ch:
            continue
        s_min = max(0, min(int(raw.get("start_min", 0)), horizon_min - 15))
        e_min = max(s_min + 15, min(int(raw.get("end_min", s_min + 60)), horizon_min))
        reason = str(raw.get("reason") or "PM保养").strip() or "PM保养"
        by_ch.setdefault(ch, []).append(
            {
                "chamber_id": ch,
                "start_min": s_min,
                "end_min": e_min,
                "reason": reason,
            }
        )

    merged_all: list[dict[str, Any]] = []
    for ch in sorted(by_ch.keys()):
        items = sorted(by_ch[ch], key=lambda item: (item["start_min"], item["end_min"]))
        merged_ch: list[dict[str, Any]] = []
        for item in items:
            if not merged_ch or item["start_min"] > merged_ch[-1]["end_min"]:
                merged_ch.append(dict(item))
            else:
                cur = merged_ch[-1]
                cur["end_min"] = max(cur["end_min"], item["end_min"])
                existing_parts = [p for p in cur["reason"].split("/") if p]
                for part in item["reason"].split("/"):
                    if part and part not in existing_parts:
                        existing_parts.append(part)
                cur["reason"] = "/".join(existing_parts) or "PM保养"
        merged_all.extend(merged_ch)
    return merged_all


def _parse_pm_window_from_clause(clause: str, horizon_min: int = 720) -> list[dict[str, Any]]:
    if not re.search(r"(?:(?<![A-Za-z_])pm(?![A-Za-z_])|保养|定检|维护|点检|洗腔|检修窗|maintenance)", clause, re.IGNORECASE):
        return []
    chambers = _extract_chambers(clause)
    if not chambers:
        return []

    spans: list[tuple[int, int]] = []

    # Pattern 1: Relative offset + duration, e.g. "2小时后进 PM 保养 120 分钟" / "60分钟后保养2小时"
    rel_re = re.compile(
        r"(\d+(?:\.\d+)?)\s*(小时|h|hr|hrs|hour|hours|分钟|分|min|mins|m)\s*(?:后|之后|以后)",
        re.IGNORECASE,
    )
    rel_matches = list(rel_re.finditer(clause))
    for idx, rel_m in enumerate(rel_matches):
        val = float(rel_m.group(1))
        unit = rel_m.group(2).lower()
        start_min = int(round(val * 60)) if unit.startswith(("小", "h")) else int(round(val))
        next_start = rel_matches[idx + 1].start() if idx + 1 < len(rel_matches) else len(clause)
        tail = clause[rel_m.end() : next_start]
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
        spans.append((start_min, start_min + max(15, dur)))

    # Pattern 2: One or more clock/minute ranges, incl. overnight cross-midnight windows
    # e.g. "今晚 3 点到 5 点 E02/CH-A 定检" / "23:00-01:00" / "22点到次日2点" / "1点到2点以及4点到5点"
    if not spans:
        unit_pat = r"(点|时|小时|分钟|分|(?:hours?|hrs?|minutes?|mins?|h|m)(?![a-z]))"
        clock_re = re.compile(
            rf"(?<!\d)(\d{{1,3}})(?::(\d{{2}}))?\s*{unit_pat}?\s*(到|至|~|－|-|to)\s*(?:次日|明天|凌晨)?\s*(\d{{1,3}})(?::(\d{{2}}))?\s*{unit_pat}?(?!\d)",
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
                s_min = v1
                e_min = v2 if v2 > v1 else v1 + 60
            else:
                if 12 <= v1 <= 23 and v2 < v1 and v2 <= 12:
                    # Cross-midnight shift window (e.g. 22:00-01:00 / 23点到次日1点): preserve true duration
                    # mapped onto the active 12h shift coordinate (12:00 -> 0m .. 24:00 -> 720m).
                    cross_dur = ((v2 + 24) * 60 + m2) - (v1 * 60 + m1)
                    s_min = (v1 - 12) * 60 + m1
                    e_min = s_min + max(15, cross_dur)
                else:
                    # Convert same-day clock hours (e.g. 3点到5点 -> 180m~300m; 20点到22点 -> modulo 12h shift)
                    if v1 >= 12 and v2 > v1 and (v2 * 60 + m2) > horizon_min:
                        base_shift = (v1 // 12) * 12
                        v1 -= base_shift
                        v2 -= base_shift
                    s_min = v1 * 60 + m1
                    e_min = v2 * 60 + m2
                    if e_min <= s_min:
                        e_min = s_min + 120
            spans.append((s_min, e_min))

    # Pattern 3: English "in X hours ... for Y min"
    if not spans:
        en_rel = re.search(
            r"\bin\s+(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m)\b",
            clause,
            re.IGNORECASE,
        )
        if en_rel:
            v_s = float(en_rel.group(1))
            u_s = en_rel.group(2).lower()
            s_min = int(round(v_s * 60)) if u_s.startswith("h") else int(round(v_s))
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
            spans.append((s_min, s_min + max(15, dur)))

    # Pattern 4: Duration only, e.g. "ETCH-01:CH-B 进行 PM 保养 90 分钟"
    if not spans:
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
        spans.append((0, max(15, dur)))

    reason_label = "定检" if "定检" in clause else "PM保养"
    raw_windows: list[dict[str, Any]] = []
    for s_raw, e_raw in spans:
        s_clamped = max(0, min(s_raw, horizon_min - 15))
        e_clamped = max(s_clamped + 15, min(e_raw, horizon_min))
        for ch in chambers:
            raw_windows.append(
                {
                    "chamber_id": ch,
                    "start_min": s_clamped,
                    "end_min": e_clamped,
                    "reason": reason_label,
                }
            )
    return _merge_pm_windows(raw_windows, horizon_min=horizon_min)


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
            prev_by_ch: dict[str, list[dict[str, Any]]] = {}
            for old in pm_windows:
                prev_by_ch.setdefault(str(old.get("chamber_id") or "").upper(), []).append(old)
            pm_windows = _merge_pm_windows(pm_windows + extracted_pms)
            for pm in extracted_pms:
                had_overlap = any(
                    not (pm["end_min"] < int(old.get("start_min", 0)) or pm["start_min"] > int(old.get("end_min", 0)))
                    for old in prev_by_ch.get(pm["chamber_id"], [])
                )
                merged_match = next(
                    (
                        m
                        for m in pm_windows
                        if m["chamber_id"] == pm["chamber_id"]
                        and m["start_min"] <= pm["start_min"]
                        and m["end_min"] >= pm["end_min"]
                    ),
                    pm,
                )
                if had_overlap:
                    summaries.append(
                        f"合并更新 {merged_match['chamber_id']} {merged_match['reason']}窗口"
                        f" [{merged_match['start_min']}m~{merged_match['end_min']}m]"
                    )
                else:
                    summaries.append(
                        f"新增 {pm['chamber_id']} {pm['reason']}窗口 [{pm['start_min']}m~{pm['end_min']}m]"
                    )
            clause_matched = True

        # Slot B: Unban / Restore chamber OR Temporary Chamber Ban
        if not clause_matched and re.search(
            r"(?:(?:解除|恢复|取消|放开).{0,120}(?:禁派|禁排|停派|停排|禁用|封锁|派工|排产)|\b(?:unban|re-?enable|restore)\b|\blift\b.{0,24}\bban\b)",
            clause,
            re.IGNORECASE,
        ):
            unban_chs = _extract_chambers(clause)
            if unban_chs:
                removed_chs: list[str] = []
                for ch in unban_chs:
                    if ch in temp_banned:
                        temp_banned.remove(ch)
                        removed_chs.append(ch)
                if removed_chs:
                    summaries.append(f"解除腔室 {', '.join(removed_chs)} 临时禁派限制")
                else:
                    summaries.append(f"腔室 {', '.join(unban_chs)} 当前无临时禁派限制（保持可用）")
                clause_matched = True
            elif re.search(r"(?:全部|所有|全厂|所有腔室|全部腔室|\ball\b)", clause, re.IGNORECASE):
                if temp_banned:
                    cleared = list(temp_banned)
                    temp_banned.clear()
                    summaries.append(f"解除全部腔室（{', '.join(cleared)}）临时禁派限制")
                else:
                    summaries.append("当前无临时禁派腔室（保持全部可用）")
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

    pm_windows = _merge_pm_windows(pm_windows)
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
