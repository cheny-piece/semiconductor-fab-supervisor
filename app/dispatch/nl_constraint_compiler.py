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
    re.compile(r"([123一二两三])\s*号(?:刻蚀)?机(?:台)?\s*(?:的)?\s*([AB])\s*腔", re.IGNORECASE),
]

_CN_TOOL_DIGIT_MAP = {
    "1": "1",
    "2": "2",
    "3": "3",
    "一": "1",
    "二": "2",
    "两": "2",
    "三": "3",
}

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
    r"|[，,](?=\s*(?:并|并且|同时|但是|但|另外|再|把|将|暂时|临时|禁止|禁派|禁排|停派|停排|解除|恢复|取消|放开|放宽|顺延|推迟|延后|清空|删除|移除|撤销|降级|降回|停腔|停机|故障|今晚|不要|别|指派|改派|派给|派到|派往|\bunban\b|\blift\b|\brestore\b|\bcancel\b|\bclear\b|\bpostpone\b|\bdelay\b|\bremove\b|\bunboost\b|\bdemote\b))"
    r"|(?:(?<=[\u4e00-\u9fffA-Za-z0-9])|\s+)(?:并且|并|同时|但是|但|另外|且)\s*(?=(?:把|将|禁止|禁派|禁排|停派|停排|解除|恢复|取消|放开|放宽|顺延|推迟|延后|清空|删除|移除|撤销|降级|降回|指派|改派|派给|派到|派往|派工到|排到|排入|分配到|分配给|加急|提级|提为|提升|设为|升级|优先))",
    re.IGNORECASE,
)
_CHAMBER_COMMA_BOUNDARY_RE = re.compile(
    r"[，,](?=\s*(?:ETCH-?0?[123]|E0?[123]|[123一二两三]\s*号(?:刻蚀)?机))",
    re.IGNORECASE,
)
_COMPLETE_LEFT_CLAUSE_RE = re.compile(
    r"(?:(?<![A-Za-z_])pm(?![A-Za-z_])|保养|定检|维护|点检|洗腔|检修窗|maintenance"
    r"|(?:解除|恢复|取消|放开).{0,120}(?:禁派|禁排|停派|停排|禁用|封锁|派工|排产|加急|优先)"
    r"|(?:禁止|禁派|禁排|停派|停排|禁用|封锁|\bban\b|\bdisable\b|\bblock\b).{0,80}(?:派工|排产|使用)?"
    r"|加急|提级|提为|提升|设为|改为|升级|降级|降回|优先|hot\s*lot|super\s*hot|\bboost\b|\bunboost\b|\bdemote\b|\bexpedite\b|\brush\b"
    r"|(?:停腔|停机|检修|维修|故障恢复|排障).{0,24}\d)",
    re.IGNORECASE,
)
_INDEPENDENT_RIGHT_ACTION_RE = re.compile(
    r"(?:(?<![A-Za-z_])pm(?![A-Za-z_])|保养|定检|维护|点检|洗腔|检修窗|maintenance"
    r"|加急|提级|提为|提升|设为|改为|升级|降级|降回|优先|hot\s*lot|super\s*hot|\bboost\b|\bunboost\b|\bdemote\b|\bexpedite\b|\brush\b"
    r"|(?:停腔|停机|检修|维修|故障恢复|排障).{0,24}\d"
    r"|(?:解除|恢复|取消|放开).{0,120}(?:禁派|禁排|停派|停排|禁用|封锁|派工|排产|加急|优先)"
    r"|\b(?:unban|re-?enable|restore)\b)",
    re.IGNORECASE,
)
_UNFINISHED_UNBAN_PREFIX_RE = re.compile(r"(?:解除|恢复|取消|放开|放宽|顺延|推迟|延后|清空|删除|移除|撤销)", re.IGNORECASE)
_UNBAN_OBJECT_RE = re.compile(
    r"(?:禁派|禁排|停派|停排|禁用|封锁|派工|排产|加急|优先|hot\s*lot|super\s*hot|(?<![A-Za-z_])pm(?![A-Za-z_])|保养|定检|维护|点检|洗腔|检修窗|maintenance)",
    re.IGNORECASE,
)
_PRIORITY_CANCEL_RE = re.compile(
    r"(?:(?:取消|解除|撤销|移除|去掉|清空|放弃|停止).{0,120}(?:加急|优先|急件|hot\s*lot|super\s*hot|\bboost\b|\bexpedite\b|\brush\b)"
    r"|(?:降级|降回|降为|恢复为|改回|改为|调回|设为).{0,16}(?:普通|常规|\bnormal\b)"
    r"|\b(?:unboost|demote)\b"
    r"|\b(?:cancel|remove|clear|drop|revoke|lift)\b.{0,32}\b(?:priority|boost|expedite|rush|hot\s*lot|super\s*hot)\b)",
    re.IGNORECASE,
)
_PRIORITY_BOOST_RE = re.compile(
    r"(?:加急|急件|提级|提为|提升|设为|改为|升级|优先|hot\s*lot|super\s*hot|\bboost\b|\bexpedite\b|\brush\b)",
    re.IGNORECASE,
)
_NORMAL_PRIORITY_WORD_RE = re.compile(r"(?:普通|常规|\bnormal\b)", re.IGNORECASE)
_LOT_ID_RE = re.compile(r"(?<![A-Za-z0-9_\-])(LOT-[A-Z0-9\-]+)(?![A-Za-z0-9_\-])", re.IGNORECASE)
_SHORT_LOT_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_\-])(L-?\d{1,3}|LOT-?\d{1,3}|L?W\d{2})(?![A-Za-z0-9_\-])",
    re.IGNORECASE,
)
_PM_KEYWORD_RE = re.compile(
    r"(?:(?<![A-Za-z_])pm(?![A-Za-z_])|保养|定检|维护|点检|洗腔|检修窗|maintenance)",
    re.IGNORECASE,
)
_PM_CANCEL_RE = re.compile(
    r"(?:取消|解除|删除|移除|清空|撤销|免去|去掉|放开|\b(?:cancel|remove|delete|clear|drop|lift)\b)",
    re.IGNORECASE,
)
_PM_REPLACE_RE = re.compile(
    r"(?:顺延|推迟|延后|改到|改为|改至|移到|移至|调整到|调整为|缩短到|缩短为|缩短至|压缩到|压缩至|放宽到|放宽为|放宽至|重排到|重新安排"
    r"|\b(?:postpone|delay|defer|reschedule|move|shift|replace|shorten)\b)",
    re.IGNORECASE,
)
_PM_DEFER_SHIFT_RE = re.compile(
    r"(?:顺延|推迟|延后|\b(?:postpone|delay|defer|shift)\b)",
    re.IGNORECASE,
)
_PM_SHORTEN_RE = re.compile(
    r"(?:缩短|压缩|缩减|放宽|\b(?:shorten|shrink|reduce|relax)\b)",
    re.IGNORECASE,
)
_PM_RELAX_RE = re.compile(
    r"(?:放宽|缩减|缩短|压缩|延后|顺延|推迟|\b(?:relax|shorten|postpone|delay|defer)\b)",
    re.IGNORECASE,
)
_ALL_CHAMBERS_SCOPE_RE = re.compile(r"(?:全部|所有|全厂|所有腔室|全部腔室|\ball\b)", re.IGNORECASE)
_FAB_DISPATCH_INTENT_RE = re.compile(
    r"(?:排产|排班|排程|调度|派工|腔室|腔|机台|刻蚀|批次|晶圆|配方|保养|点检|定检|洗腔|检修|维修|停腔|停机|禁派|禁排|解禁|加急|提级|急件|优先|交期"
    r"|(?<![A-Za-z0-9_])(?:etch|chamber|lot|pm|hot\s*lot|super\s*hot|recipe|dispatch|schedule|q-?time|wip|L-?\d{1,3}|E0?[123])(?![A-Za-z0-9_]))",
    re.IGNORECASE,
)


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
            if not (left and right and (_extract_chambers(left) or _extract_lot_ids(left))):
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


def _build_lot_alias_index() -> dict[str, str]:
    """Build deterministic short-label -> canonical lot_id mapping (e.g. L31 -> LOT-202612-31)."""
    aliases: dict[str, str] = {}
    all_lot_ids: list[str] = []
    wip_data = load_wip_data()
    for sc in (wip_data.get("scenarios") or {}).values():
        for lot in sc.get("lots") or []:
            lid = str(lot.get("lot_id") or "").strip().upper()
            if lid and lid not in all_lot_ids:
                all_lot_ids.append(lid)
    for legacy_lid in _LEGACY_LOT_RECIPE_MAP:
        if legacy_lid not in all_lot_ids:
            all_lot_ids.append(legacy_lid)

    for lid in all_lot_ids:
        aliases[lid] = lid
        m_dated = re.match(r"^LOT-\d{4,8}-(\d{1,3})$", lid)
        if m_dated:
            raw_num = m_dated.group(1)
            stripped_num = str(int(raw_num))
            for num_variant in {raw_num, stripped_num}:
                for key in (f"L{num_variant}", f"L-{num_variant}", f"LOT{num_variant}", f"LOT-{num_variant}"):
                    aliases.setdefault(key, lid)
            continue
        m_legacy = re.match(r"^LOT-(W\d{2})$", lid)
        if m_legacy:
            w_part = m_legacy.group(1)
            aliases.setdefault(w_part, lid)
            aliases.setdefault(f"L{w_part}", lid)
    return aliases


def _extract_lot_ids(text: str) -> list[str]:
    """Extract canonical lot IDs, normalizing Gantt short labels such as L31 -> LOT-202612-31."""
    alias_index = _build_lot_alias_index()
    found: list[tuple[int, str]] = []
    covered_spans: list[tuple[int, int]] = []

    for m in _LOT_ID_RE.finditer(text):
        raw = m.group(1).upper()
        canonical = alias_index.get(raw, raw)
        found.append((m.start(), canonical))
        covered_spans.append((m.start(), m.end()))

    for m in _SHORT_LOT_TOKEN_RE.finditer(text):
        if any(s <= m.start() and m.end() <= e for s, e in covered_spans):
            continue
        token = m.group(1).upper()
        canonical = alias_index.get(token)
        if canonical:
            found.append((m.start(), canonical))

    found.sort(key=lambda item: item[0])
    dedup: list[str] = []
    for _, lid in found:
        if lid not in dedup:
            dedup.append(lid)
    return dedup


def _extract_chambers(text: str) -> list[str]:
    found: list[tuple[int, str]] = []
    for m in _CHAMBER_MENTION_PATTERNS[0].finditer(text):
        t_num = m.group(1) or m.group(2)
        ch_let = m.group(3).upper()
        cid = f"ETCH-0{t_num}:CH-{ch_let}"
        if cid in CHAMBER_IDS:
            found.append((m.start(), cid))
    for m in _CHAMBER_MENTION_PATTERNS[1].finditer(text):
        t_num = _CN_TOOL_DIGIT_MAP.get(m.group(1), "")
        ch_let = m.group(2).upper()
        if not t_num:
            continue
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

            # Check mentioned lots (including Gantt short labels like L21) against target chamber(s)
            lots_mentioned = _extract_lot_ids(seg)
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


_CLARIFICATION_SUGGESTIONS: list[str] = [
    "腔室保养/点检窗：如「二号机A腔从现在起停机3小时做紧急点检」或「ETCH-01:CH-B 2小时后进PM保养120分钟」",
    "批次加急提权：支持完整批次号或甘特图简称，如「把 L31 提级为加急」或「LOT-202612-26 升级 Hot Lot」",
    "单腔临时禁派/解禁：如「暂时禁止往 ETCH-02:CH-B 派工」或「解除 ETCH-02:CH-B 临时禁排」",
]


def _clarification(reason: str) -> dict[str, Any]:
    return {
        "ok": False,
        "code": "constraint_parse_unrecognized",
        "reason": reason,
        "violated_rule": "unrecognized_instruction",
        "suggestions": list(_CLARIFICATION_SUGGESTIONS),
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


def _extract_explicit_pm_spans(clause: str, horizon_min: int = 720) -> tuple[list[tuple[int, int]], str]:
    """Extract explicit PM time spans from a clause without fabricating default durations.

    Returns (spans, span_kind) where span_kind is one of:
    'relative', 'range', 'duration', or 'none'.
    """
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
    if spans:
        return spans, "relative"

    # Pattern 2: One or more clock/minute ranges, incl. overnight cross-midnight windows
    # e.g. "今晚 3 点到 5 点 E02/CH-A 定检" / "23:00-01:00" / "22点到次日2点" / "1点到2点以及4点到5点"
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
    if spans:
        return spans, "range"

    # Pattern 3: English "in X hours ... for Y min"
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
        return [(s_min, s_min + max(15, dur))], "relative"

    # Pattern 4: Explicit duration only, e.g. "ETCH-01:CH-B 进行 PM 保养 90 分钟"
    dur_only = re.search(
        r"(\d+(?:\.\d+)?)\s*(小时|h|hr|hrs|hour|hours|分钟|分|min|mins|m)",
        clause,
        re.IGNORECASE,
    )
    if dur_only:
        d_val = float(dur_only.group(1))
        d_unit = dur_only.group(2).lower()
        dur = int(round(d_val * 60)) if d_unit.startswith(("小", "h")) else int(round(d_val))
        return [(0, max(15, dur))], "duration"

    return [], "none"


def _build_pm_windows_from_spans(
    chambers: list[str],
    spans: list[tuple[int, int]],
    reason_label: str,
    horizon_min: int = 720,
) -> list[dict[str, Any]]:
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


def _parse_pm_window_from_clause(clause: str, horizon_min: int = 720) -> list[dict[str, Any]]:
    if not _PM_KEYWORD_RE.search(clause):
        return []
    chambers = _extract_chambers(clause)
    if not chambers:
        return []

    spans, _ = _extract_explicit_pm_spans(clause, horizon_min=horizon_min)
    if not spans:
        spans = [(0, 120)]
    reason_label = "点检" if "点检" in clause else ("定检" if "定检" in clause else "PM保养")
    return _build_pm_windows_from_spans(chambers, spans, reason_label, horizon_min=horizon_min)


def _apply_pm_clause(
    clause: str,
    pm_windows: list[dict[str, Any]],
    summaries: list[str],
    horizon_min: int = 720,
) -> tuple[bool, list[dict[str, Any]]]:
    """Handle Slot A PM clauses: cancel/clear, relax/shorten, postpone/replace, or add/merge."""
    if not _PM_KEYWORD_RE.search(clause):
        return False, pm_windows

    chambers = _extract_chambers(clause)
    spans, span_kind = _extract_explicit_pm_spans(clause, horizon_min=horizon_min)
    is_cancel = bool(_PM_CANCEL_RE.search(clause))
    is_replace = bool(_PM_REPLACE_RE.search(clause))
    is_relax = bool(_PM_RELAX_RE.search(clause))
    is_defer_shift = bool(_PM_DEFER_SHIFT_RE.search(clause))
    is_shorten = bool(_PM_SHORTEN_RE.search(clause))
    is_all_scope = bool(_ALL_CHAMBERS_SCOPE_RE.search(clause))
    reason_label = "点检" if "点检" in clause else ("定检" if "定检" in clause else "PM保养")

    # Branch 1: Explicit Replace / Postpone / Reschedule / Shorten with target time or duration
    if (is_replace or is_shorten) and span_kind != "none" and chambers:
        target_set = set(chambers)
        remaining = [w for w in pm_windows if str(w.get("chamber_id") or "").upper() not in target_set]
        existing_by_ch: dict[str, list[dict[str, Any]]] = {}
        for w in pm_windows:
            cid = str(w.get("chamber_id") or "").upper()
            if cid in target_set:
                existing_by_ch.setdefault(cid, []).append(w)

        if span_kind in {"relative", "range"}:
            in_horizon_spans: list[tuple[int, int]] = []
            deferred_past_shift = False
            for s_raw, e_raw in spans:
                if is_defer_shift and s_raw >= horizon_min:
                    deferred_past_shift = True
                else:
                    in_horizon_spans.append((s_raw, e_raw))
            if deferred_past_shift and not in_horizon_spans:
                pm_windows = _merge_pm_windows(remaining, horizon_min=horizon_min)
                summaries.append(
                    f"已将腔室 {', '.join(chambers)} 的 {reason_label}窗口顺延至当前 12h 排产班次之后（释放当前产能）"
                )
                return True, pm_windows

            new_windows = _build_pm_windows_from_spans(chambers, in_horizon_spans, reason_label, horizon_min=horizon_min)
            pm_windows = _merge_pm_windows(remaining + new_windows, horizon_min=horizon_min)
            for w in new_windows:
                summaries.append(
                    f"已调整 {w['chamber_id']} {w['reason']}窗口为 [{w['start_min']}m~{w['end_min']}m]（替换原窗口）"
                )
            return True, pm_windows

        # span_kind == "duration": distinguish shift-by-delta ("顺延 2 小时"),
        # shorten-by-delta ("缩短 30 分钟" / "shorten by 30 min"), and target duration ("缩短到 60 分钟").
        dur_min = max(15, spans[0][1])
        is_target_duration = bool(
            re.search(r"(?:缩短|压缩|缩减|放宽|调整|改)\s*(?:到|至|为)\s*\d", clause, re.IGNORECASE)
            or re.search(
                r"\b(?:shorten|shrink|reduce|relax|set|change|resize)\b.{0,24}\bto\s+\d",
                clause,
                re.IGNORECASE,
            )
            or (not is_shorten and re.search(r"(?:到|至|为|\bto\b)\s*\d", clause, re.IGNORECASE))
        )
        new_windows_dur: list[dict[str, Any]] = []
        for ch in chambers:
            prev_list = existing_by_ch.get(ch) or []
            if is_defer_shift and not is_target_duration:
                if not prev_list:
                    summaries.append(f"腔室 {ch} 当前无 {reason_label}窗口可顺延（保持可用）")
                    continue
                shifted_ch: list[dict[str, Any]] = []
                for old in prev_list:
                    new_s = int(old.get("start_min", 0)) + dur_min
                    new_e = int(old.get("end_min", new_s + 60)) + dur_min
                    if new_s >= horizon_min - 15:
                        continue
                    shifted_ch.append(
                        {
                            "chamber_id": ch,
                            "start_min": new_s,
                            "end_min": min(horizon_min, max(new_s + 15, new_e)),
                            "reason": str(old.get("reason") or reason_label),
                        }
                    )
                if shifted_ch:
                    new_windows_dur.extend(shifted_ch)
                    disp = ", ".join(f"[{w['start_min']}m~{w['end_min']}m]" for w in shifted_ch)
                    summaries.append(f"已将 {ch} {reason_label}窗口顺延 {dur_min} 分钟至 {disp}")
                else:
                    summaries.append(f"已将 {ch} {reason_label}窗口顺延至当前 12h 排产班次之后（释放当前产能）")
            elif is_shorten and not is_target_duration:
                if not prev_list:
                    summaries.append(f"腔室 {ch} 当前无 {reason_label}窗口可缩短（保持可用）")
                    continue
                shortened_ch: list[dict[str, Any]] = []
                for old in prev_list:
                    old_s = int(old.get("start_min", 0))
                    old_e = int(old.get("end_min", old_s + 60))
                    new_e = max(old_s + 15, old_e - dur_min)
                    shortened_ch.append(
                        {
                            "chamber_id": ch,
                            "start_min": old_s,
                            "end_min": min(old_e, new_e),
                            "reason": str(old.get("reason") or reason_label),
                        }
                    )
                new_windows_dur.extend(shortened_ch)
                disp = ", ".join(f"[{w['start_min']}m~{w['end_min']}m]" for w in shortened_ch)
                summaries.append(f"已将 {ch} {reason_label}窗口缩短 {dur_min} 分钟至 {disp}")
            else:
                if prev_list:
                    resized_ch: list[dict[str, Any]] = []
                    for old in prev_list:
                        old_s = int(old.get("start_min", 0))
                        old_e = int(old.get("end_min", old_s + dur_min))
                        target_e = min(horizon_min, old_s + dur_min)
                        if is_shorten:
                            target_e = min(old_e, target_e)
                        resized_ch.append(
                            {
                                "chamber_id": ch,
                                "start_min": old_s,
                                "end_min": max(old_s + 15, target_e),
                                "reason": str(old.get("reason") or reason_label),
                            }
                        )
                    new_windows_dur.extend(resized_ch)
                    disp = ", ".join(f"[{w['start_min']}m~{w['end_min']}m]" for w in resized_ch)
                    summaries.append(f"已调整 {ch} {reason_label}窗口为 {disp}（替换原窗口）")
                elif is_relax:
                    summaries.append(f"腔室 {ch} 当前无 {reason_label}窗口（保持可用）")
                else:
                    w_new = {
                        "chamber_id": ch,
                        "start_min": 0,
                        "end_min": min(horizon_min, dur_min),
                        "reason": reason_label,
                    }
                    new_windows_dur.append(w_new)
                    summaries.append(f"已调整 {ch} {reason_label}窗口为 [0m~{w_new['end_min']}m]")

        pm_windows = _merge_pm_windows(remaining + new_windows_dur, horizon_min=horizon_min)
        return True, pm_windows

    # Branch 2: Cancel / Clear / Relax / Defer without explicit new time window (NEVER add default [0m~120m]!)
    if is_cancel or is_relax:
        if chambers:
            target_set = set(chambers)
            removed_chs: list[str] = []
            remaining = []
            for w in pm_windows:
                cid = str(w.get("chamber_id") or "").upper()
                if cid in target_set:
                    if cid not in removed_chs:
                        removed_chs.append(cid)
                else:
                    remaining.append(w)
            pm_windows = _merge_pm_windows(remaining, horizon_min=horizon_min)
            if removed_chs:
                if is_defer_shift and not is_cancel:
                    summaries.append(
                        f"已将腔室 {', '.join(removed_chs)} 的 {reason_label}窗口顺延至当前排产班次之后（释放当前产能）"
                    )
                else:
                    summaries.append(f"已取消/释放腔室 {', '.join(removed_chs)} 的 {reason_label}窗口")
            else:
                summaries.append(f"腔室 {', '.join(chambers)} 当前无 {reason_label}窗口（保持可用）")
            return True, pm_windows

        # Chamber-agnostic cancel/relax (e.g. "清空全部 PM 窗口" / "放宽 PM 窗口")
        if is_all_scope or is_cancel or is_relax:
            if pm_windows:
                cleared_chs: list[str] = []
                for w in pm_windows:
                    cid = str(w.get("chamber_id") or "").upper()
                    if cid and cid not in cleared_chs:
                        cleared_chs.append(cid)
                pm_windows = []
                summaries.append(f"已取消/放宽全部腔室（{', '.join(cleared_chs)}）的 {reason_label}窗口")
            else:
                summaries.append(f"当前无 {reason_label}窗口（保持全部可用）")
            return True, pm_windows

    # Branch 3: Standard Add / Merge PM window
    extracted_pms = _parse_pm_window_from_clause(clause, horizon_min=horizon_min)
    if not extracted_pms:
        return False, pm_windows

    prev_by_ch: dict[str, list[dict[str, Any]]] = {}
    for old in pm_windows:
        prev_by_ch.setdefault(str(old.get("chamber_id") or "").upper(), []).append(old)
    pm_windows = _merge_pm_windows(pm_windows + extracted_pms, horizon_min=horizon_min)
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
    return True, pm_windows


def compile_nl_dispatch_constraint(
    instruction: str,
    existing_constraints: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic two-layer safety guard + structured constraint compiler for etch dispatch."""
    text = (instruction or "").strip()
    if not text:
        return _clarification("排产追改指令为空，请输入腔室保养/点检窗、单腔临时禁派、批次加急提权或检修时长调整。")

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

        # Slot A: PM / Preventive Maintenance window (cancel/clear, postpone/replace, relax/shorten, or add/merge)
        pm_handled, pm_windows = _apply_pm_clause(clause, pm_windows, summaries)
        if pm_handled:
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

        # Slot C: Cancel/Demote Priority Boost OR Boost Lot Priority (Hot / SuperHot)
        priority_handled = False
        if _PRIORITY_CANCEL_RE.search(clause):
            lot_ids = _extract_lot_ids(clause)
            if lot_ids:
                removed_lots: list[str] = []
                for lid in lot_ids:
                    if lid in priority_boosts:
                        priority_boosts.remove(lid)
                        removed_lots.append(lid)
                if removed_lots:
                    summaries.append(f"取消批次 {', '.join(removed_lots)} 的紧急加急提权（恢复默认优先级）")
                else:
                    summaries.append(f"批次 {', '.join(lot_ids)} 当前无临时加急提权（保持默认优先级）")
                priority_handled = True
                clause_matched = True
            elif _ALL_CHAMBERS_SCOPE_RE.search(clause) or re.search(r"(?:所有批次|全部批次|所有加急|全部加急)", clause):
                if priority_boosts:
                    cleared_lots = list(priority_boosts)
                    priority_boosts.clear()
                    summaries.append(f"取消全部批次（{', '.join(cleared_lots)}）的紧急加急提权")
                else:
                    summaries.append("当前无临时加急提权批次（保持默认优先级）")
                priority_handled = True
                clause_matched = True

        if not priority_handled and _PRIORITY_BOOST_RE.search(clause) and not _NORMAL_PRIORITY_WORD_RE.search(clause):
            lot_ids = _extract_lot_ids(clause)
            if lot_ids:
                for lid in lot_ids:
                    if lid not in priority_boosts:
                        priority_boosts.append(lid)
                summaries.append(f"将批次 {', '.join(lot_ids)} 提升为紧急加急（Hot/SuperHot）优先级")
                clause_matched = True

        # Slot D: Modify Quarantine / Down Repair Duration (e.g., "停腔检修延长到 8 小时")
        if re.search(
            r"(?:停腔|检修|维修|故障恢复|排障|down\s*duration|repair\s*(?:time|duration)?)",
            clause,
            re.IGNORECASE,
        ) and re.search(r"(?:延长|缩短|改为|调整为|设为|持续|需要|extend|set\s+to|change\s+to|\d)", clause, re.IGNORECASE):
            if not pm_handled:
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
        if _FAB_DISPATCH_INTENT_RE.search(text):
            return _clarification(
                "未识别出完整的可执行排产约束要素（未触发安全红线，无需担心）：请明确指定腔室编号（如 ETCH-02:CH-A / 二号机A腔）或有效批次号（支持完整编号与甘特图简称如 L31）及目标动作。"
            )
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
