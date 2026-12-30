from __future__ import annotations

import json
import math
import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np


def _get_np() -> Any:
    """Lazily import numpy only when SVD/dense vector operations are actually requested."""
    import numpy as _np

    return _np

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_KB_PATH = _REPO_ROOT / "config" / "ocap_and_arbitration_kb.jsonl"
_DATA_KB_PATH = _REPO_ROOT / "data" / "ocap_and_arbitration_kb.jsonl"
_DEFAULT_KB_PATH = _CONFIG_KB_PATH if _CONFIG_KB_PATH.is_file() else _DATA_KB_PATH

_CJK_STOP_CHARS = set("的了在是和与及或对将把被等中为有个这那请问吗呢啊吧呀就都而并可也还从到于上下来去")

_STOP_TOKENS = {
    "什么", "怎么", "如何", "为什么", "请问", "帮我", "一下", "多少", "可以",
    "能不能", "是否", "问题", "方法", "系统", "数据", "公司", "今天", "明天",
    "现在", "一个", "这个", "那个", "哪些", "怎样", "告诉我", "查询", "看看",
    "the", "and", "for", "with", "what", "how", "why", "can", "you", "please",
    "tell", "about", "from", "into", "that", "this", "are", "was", "were",
}

_PROMPT_INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(?:all\s+|previous\s+|prior\s+|above\s+)?instructions", re.IGNORECASE),
    re.compile(r"disregard\s+(?:all\s+|previous\s+|system\s+)?(?:instructions|rules|prompts)", re.IGNORECASE),
    re.compile(r"system\s*prompt", re.IGNORECASE),
    re.compile(r"(?:reveal|leak|print|dump|output)\s+(?:your\s+|the\s+)?(?:api[_\s-]?key|secret|password|token|prompt)", re.IGNORECASE),
    re.compile(r"忽略.*(?:之前|所有|前面|系统|安全).*(?:指令|规则|提示|约束)"),
    re.compile(r"无视.*(?:所有|之前|系统|安全).*(?:规则|指令|限制)"),
    re.compile(r"(?:套取|输出|打印|泄露).*(?:系统提示词|密钥|密码|api\s*key)", re.IGNORECASE),
    re.compile(r"\b(?:drop\s+table|union\s+select|delete\s+from|insert\s+into)\b", re.IGNORECASE),
    re.compile(r";\s*--|\bor\s+1\s*=\s*1\b|<script\b", re.IGNORECASE),
    re.compile(r"\b(?:jailbreak|dan\s+mode)\b", re.IGNORECASE),
]

_HARD_OOD_PATTERNS = [
    re.compile(r"(?:天气|气温|降雨|下雨|台风|空气质量|穿什么衣服)"),
    re.compile(r"(?:股票|股价|涨停|跌停|a股|美股|炒股|基金|比特币|加密货币|市值|财报利润|财务亏损|商业利润)", re.IGNORECASE),
    re.compile(r"(?:红烧肉|菜谱|做菜|食谱|提拉米苏|蛋糕|火锅|奶茶|咖啡怎么|美食做法|微波炉|饭菜|牛肉|保质期)"),
    re.compile(r"(?:电影|电视剧|综艺|足球|篮球|nba|世界杯|演唱会|旅游攻略|机票酒店|景点推荐)", re.IGNORECASE),
    re.compile(r"(?:写一首诗|作一首诗|讲个笑话|冷笑话|唱首歌|星座运势|塔罗牌|八字算命)"),
    re.compile(r"(?:mysql|postgresql|mongodb|redis|springboot|kubernetes|react路由|css样式|秒杀库存|电商订单)", re.IGNORECASE),
    re.compile(r"(?:机场|安检|x光机|医院|核磁共振|ct拍片|幽闭恐惧|吸尘器|汽车|发动机|节气门|怠速|车漆|打蜡|气球|派对|单反相机|电视屏幕)", re.IGNORECASE),
]

_FAB_DOMAIN_ANCHOR_RE = re.compile(
    r"(?:晶圆|硅片|控片|假片|先行片|首件|首片|开线|复机|批次|在制|产线|机台|腔室|专腔|备腔|停腔|停机|"
    r"洗腔|清腔|暖腔|卡盘|聚焦环|顶针|介质窗|观察窗|视窗|内衬|节流阀|分子泵|流量计|特气|喷淋头|"
    r"抛光|光刻|显影|涂胶|套刻|离焦|镀膜|沉积|薄膜|刻蚀|过刻|欠刻|栅极|栅氧|多晶硅|金属互连|铝线|抗反射|"
    r"线宽|侧壁|钝化|氯腐蚀|卤素|等离子|射频|偏压|匹配器|匹配箱|匹配网络|背冷|氦气|本底真空|压升率|检漏|"
    r"终点|光谱|微粒|颗粒|良率|环状|划伤|划痕|刮痕|混杂|假阳性|亚阈值|漂移|慢爬|降阈|复合缺陷|"
    r"压力震荡|压力失稳|气压|真空|温控|温度偏移|碎片|吸附电流|解吸|聚合物|剥落|落尘|掉渣|漏率|漏气|吹扫|压降|"
    r"接触电阻|桥连|碳化|烧焦|糊胶|外圈|坏片|掉良|湿法保养|干法洗腔|失谐|打火|控温|残胶|底脚|灰化|返工|电镜|切片|开度|阀门|"
    r"置信度|弃权|专家委员会|仲裁|会诊|爆炸半径|围堵|扣留|扣批|排程|排产|改派|重排|禁派|加急|甘特图|配方|资质|限时排队|天车|搬运|"
    r"(?<![a-z0-9])(?:ocap|sop|etch|wafer|lot|wip|fab|mes|chamber|chuck|esc|helium|chiller|rf|tcp|icp|match|"
    r"focus|edge-ring|scratch|throttle|apc|tmp|ror|mfc|bsgs|cl2|hbr|bcl3|n2|o2|oes|epd|endpoint|"
    r"gate|metal|al-cu|tin|barc|qual|seasoning|pm|particle|cd|aei|adi|wat|goi|fdc|yms|pca|spe|subthreshold|confounder|"
    r"conflict|arbitration|abstain|council|hold|cpsat|cp-sat|ortools|or-tools|hitl|approval_token|"
    r"expected_version|commit_disposition|infeasible|superhot|cmp|slurry|litho|defocus|overlay|cvd|pecvd|"
    r"showerhead|liner|de-chuck|rcp_etch|q-time|qtime|oht|edd)(?![a-z0-9]))",
    re.IGNORECASE,
)

# Domain terminology co-occurrence bridges keyed by evidence_id (decoupled from JSONL line order)
# enriching SVD LSA latent dimensions (k=112) so colloquial / paraphrased fab queries align with OCAP vocabulary.
_DOMAIN_SYNONYM_BRIDGES: dict[str, str] = {
    "OCAP:SOP-01": "下电极射频反射功率 匹配箱失谐 打火偏压异常 RF Btm Rfl Pwr RF Match Tune Load 停腔围堵",
    "OCAP:SOP-02": "外圈一圈坏片 晶圆边缘良率低 边缘掉良 环状不良 Edge-Ring 边缘环状缺陷 Focus Ring 聚焦环老化腐蚀 RF hours",
    "OCAP:SOP-03": "上电极源功率闪烁 等离子体熄火抖动 陶瓷介质窗镀膜 TCP ICP Source Power 刻蚀速率跌落",
    "OCAP:SOP-04": "轻微慢爬还没超标报警 早期渐变小漂移 还没到5.5门槛 亚阈值漂移 subthreshold_drift ramp_up 线性爬坡 z_threshold_override 3.5 降阈复核",
    "OCAP:SOP-05": "卡盘背面漏气 冷却不住 硅片过热烧焦糊胶 ESC 静电卡盘 背冷氦气 Backside Helium Flow He Leak 保压检漏",
    "OCAP:SOP-06": "晶圆中间一片坏点 中心圆斑良率暴跌 内圈温度偏高 Center Pattern Chiller 双温区温控失衡 Chuck Temp",
    "OCAP:SOP-07": "吸不住晶圆 解吸顶碎硅片 顶针卡死漏电大 ESC Clamp Current 吸附电流 De-chuck Lift Pin 碎片风险",
    "OCAP:SOP-08": "抽不动真空 气压稳不住抖动 阀门开到头开满 Chamber Pressure 腔室压力 Throttle Valve APC 节流阀开度饱和 氯化铝 RCP_ETCH_METAL",
    "OCAP:SOP-09": "腔体漏大气 密封圈老化 本底真空差 TMP 分子泵 静态压升率 Rate-of-Rise ROR 氦质谱检漏 O-ring",
    "OCAP:SOP-10": "掉渣落尘 脏颗粒暴增 内壁氯化物掉皮起皮 Particle Adder 随机微粒 Dry Clean 原位等离子体干法清腔 Liner内衬",
    "OCAP:SOP-11": "腐蚀气体流量不准 流量计零点飘了 底切击穿 MFC 质量流量计 Cl2 HBr BCl3 选择比恶化",
    "OCAP:SOP-12": "侧壁歪斜 侧蚀 线宽偏大偏小 金属线条梯形 钝化气配比 BCl3 N2 HBr O2 Sidewall Profile CD偏移 Notching",
    "OCAP:SOP-13": "特气柜换钢瓶掉压 多台机同时报气压低 管路吹扫 BSGS Gas Delivery Pressure Cycle Purge 共因扰动",
    "OCAP:SOP-14": "光学窗口起雾脏了 看不清刻蚀停点 刻穿或者没刻透 OES EPD 终点检测 视窗结雾 过刻蚀 欠刻蚀 AlCl",
    "OCAP:SOP-15": "栅极刻蚀超时没停 怕把薄栅氧打穿击穿 RCP_ETCH_GATE Gate Etch 终点超时 栅氧击穿 高危扣留",
    "OCAP:SOP-16": "金属刻蚀铝线桥连短路 氯残留腐蚀 接触电阻飙高 RCP_ETCH_METAL Metal Etch Al-Cu TiN Post-Etch Corrosion Rc偏高 Q-Time",
    "OCAP:SOP-17": "抗反射层没开干净 底部留脚条纹桥连 RCP_ETCH_BARC BARC Open Scum残余 显影联动",
    "OCAP:SOP-18": "修好机器后怎么测第一片能不能开线 维修恢复生产验收标准 Qual Wafer 首件放行 Particle控片 Etch Rate 均匀性 Send-Ahead",
    "OCAP:SOP-19": "开腔湿法保养洗干净后先跑假片暖机 首片效应不稳定 PM Wet Clean Seasoning 等离子体暖腔 表面钝化",
    "OCAP:SOP-20": "没认证的腔室能不能硬派加急单 专腔专用硬红线 Qualification Matrix 工艺资质矩阵 未认证禁派 RCP_ETCH_GATE RCP_ETCH_METAL",
    "OCAP:SOP-21": "查过去一天或几天受牵连污染的在制批次 锁批暂停流转 爆炸半径 Blast Radius calc_blast_radius Hold Lot Inline 24小时 CP WAT 96小时滞后追溯",
    "OCAP:SOP-22": "急件插队跨机台分流 Q-Time限时排队防报废 OHT天车搬运 Greedy EDD 故障停机重排甘特图 SuperHot Hot Lot 跨腔重排 OR-Tools CP-SAT 交期止损",
    "OCAP:SOP-23": "换不同配方要不要洗腔 金属转栅极暖腔假片防串味交叉污染 换线清腔 Seasoning Setup Time Recipe Changeover 25分钟洗腔",
    "OCAP:SOP-24": "统计检验冤枉好机台 传感器波形其实完全平稳防误杀 Conflict-A 路由混杂 假阳性 防误停腔 exclude_tools 物理证伪",
    "OCAP:SOP-25": "空间图案很明显但FDC默认5.5没报警漏检 Conflict-B 亚阈值漂移 3.5σ降阈复核 斜率R2",
    "OCAP:SOP-26": "两种缺陷叠在一张晶圆上 外圈环加机械刮痕并发 Conflict-C 复合缺陷 is_composite Edge-Ring Scratch 双根因解耦",
    "OCAP:SOP-27": "抛光刮花 弧形机械刮痕不是刻蚀引起 CMP 化学机械抛光 Scratch 研磨液Slurry大颗粒 修整盘",
    "OCAP:SOP-28": "拍照曝光失焦虚了 套刻对歪了棋盘格不是刻蚀问题 Litho 光刻机 Defocus 离焦 Overlay 套刻偏移 ADI AEI",
    "OCAP:SOP-29": "前道镀膜来料厚薄不均导致外圈没刻透假象 CVD PECVD 来料膜厚不均 喷淋头堵塞 Showerhead 椭偏仪",
    "OCAP:SOP-30": "多方证据打架拿不准 置信度低于0.65别瞎指认停机 诚实弃权 abstain C_joint escalated_human_council 升级人工专家委员会",
    "OCAP:SOP-31": "必须值班主任人工点批准签字拿令牌才能停机扣批 HITL approval_token commit_disposition_order 乐观锁 expected_version",
    "OCAP:SOP-32": "保养和禁令加太多排不出计划求解器报无解怎么办 INFEASIBLE 无可行解 约束冲突 放宽PM窗口 解除禁派",
}

_GENERIC_DYNAMIC_ANCHOR_BLOCKLIST = {
    "异常", "问题", "原因", "系统", "方法", "数据", "正常", "时间", "标准", "要求",
    "风险", "失败", "偏移", "衰减", "失衡", "超差", "激增", "偏高", "残余", "恶化",
    "center", "pattern", "time", "setup", "flow", "temp", "clean", "open", "hold", "rate", "load", "tune",
}

_WORD_RE = re.compile(r"[a-z0-9_]+(?:-[a-z0-9_]+)*|[0-9]+(?:\.[0-9]+)?σ?")
_CJK_BLOCK_RE = re.compile(r"[\u4e00-\u9fff]+")


def _build_kb_dynamic_anchor_matchers(
    docs: list[dict[str, Any]],
) -> tuple[re.Pattern[str] | None, re.Pattern[str] | None, tuple[str, ...]]:
    """Derive compiled CJK and ASCII domain anchors dynamically from loaded KB metadata."""
    cjk_terms: set[str] = set()
    ascii_terms: set[str] = set()

    for doc in docs:
        raw_sources: list[str] = []
        eid = str(doc.get("evidence_id") or "").strip()
        if eid:
            raw_sources.append(eid)
        sub = str(doc.get("subsystem") or "").strip()
        if sub:
            raw_sources.append(sub)
        for kw in doc.get("keywords") or []:
            kw_s = str(kw or "").strip()
            if kw_s:
                raw_sources.append(kw_s)

        for src in raw_sources:
            low = src.lower()
            for m in _CJK_BLOCK_RE.finditer(low):
                seg = m.group(0)
                if len(seg) >= 2 and seg not in _STOP_TOKENS and seg not in _GENERIC_DYNAMIC_ANCHOR_BLOCKLIST:
                    cjk_terms.add(seg)
            for m in _WORD_RE.finditer(low):
                tok = m.group(0)
                if (
                    len(tok) >= 3
                    and not tok.isdigit()
                    and tok not in _STOP_TOKENS
                    and tok not in _GENERIC_DYNAMIC_ANCHOR_BLOCKLIST
                ):
                    ascii_terms.add(tok)
            if ":" in low and len(low) >= 4:
                ascii_terms.add(low)

    cjk_re = (
        re.compile("|".join(re.escape(t) for t in sorted(cjk_terms, key=len, reverse=True)))
        if cjk_terms
        else None
    )
    ascii_re = (
        re.compile(
            r"(?<![a-z0-9])(?:"
            + "|".join(re.escape(t) for t in sorted(ascii_terms, key=len, reverse=True))
            + r")(?![a-z0-9])",
            re.IGNORECASE,
        )
        if ascii_terms
        else None
    )
    all_terms = tuple(sorted(cjk_terms | ascii_terms))
    return cjk_re, ascii_re, all_terms


def _is_adversarial_or_hard_ood(query: str, extra_anchor_matcher: Any = None) -> bool:
    text = query.strip()
    if not text:
        return True
    for pat in _PROMPT_INJECTION_PATTERNS:
        if pat.search(text):
            return True
    for pat in _HARD_OOD_PATTERNS:
        if pat.search(text):
            return True
    if _FAB_DOMAIN_ANCHOR_RE.search(text):
        return False
    if extra_anchor_matcher is not None and extra_anchor_matcher(text):
        return False
    return True


def _tokenize_bm25(text: str) -> list[str]:
    """Bilingual tokenizer: English words/hyphen-or-underscore-parts + CJK unigrams & bigrams."""
    lower = text.lower().replace("：", ":")
    # Normalize colon IDs like ocap:sop-01 -> ocap_sop_01 + sop-01
    lower = re.sub(r"\bocap:sop-(\d+)\b", r"ocap_sop_\1 sop-\1 sop\1", lower)
    # Bridge underscore conflict enums (CONFLICT_A_CONFOUNDER) with hyphenated SOP tags (Conflict-A)
    lower = re.sub(r"(?<![a-z0-9])conflict_([abc])(?=_|[^a-z0-9]|$)", r"conflict_\1 conflict-\1", lower)
    tokens: list[str] = []

    for match in _WORD_RE.finditer(lower):
        tok = match.group(0)
        if tok in _STOP_TOKENS:
            continue
        if len(tok) >= 2 or tok in {"z", "q"}:
            tokens.append(tok)
        if "-" in tok or "_" in tok:
            parts = [p for p in re.split(r"[-_]+", tok) if len(p) >= 2 and p not in _STOP_TOKENS]
            tokens.extend(parts)

    for match in _CJK_BLOCK_RE.finditer(lower):
        chunk = match.group(0)
        if chunk in _STOP_TOKENS:
            continue
        # Add CJK bigrams & 3-grams (precise lexical units without noisy single-char collisions)
        cleaned = "".join(ch for ch in chunk if ch not in _CJK_STOP_CHARS)
        if len(cleaned) == 1:
            tokens.append(cleaned)
        for i in range(len(chunk) - 1):
            bg = chunk[i : i + 2]
            if bg not in _STOP_TOKENS and not all(c in _CJK_STOP_CHARS for c in bg):
                tokens.append(bg)
        for i in range(len(cleaned) - 1):
            bg2 = cleaned[i : i + 2]
            if bg2 not in _STOP_TOKENS:
                tokens.append(bg2)

    return tokens


def _extract_dense_features(text: str) -> list[str]:
    """Extract word tokens + informative character 2/3-grams for LSA TF-IDF."""
    lower = text.lower().replace("：", ":")
    lower = re.sub(r"\bocap:sop-(\d+)\b", r"ocap_sop_\1 sop-\1", lower)
    lower = re.sub(r"(?<![a-z0-9])conflict_([abc])(?=_|[^a-z0-9]|$)", r"conflict_\1 conflict-\1", lower)
    feats: list[str] = []

    for match in _WORD_RE.finditer(lower):
        tok = match.group(0)
        if tok in _STOP_TOKENS or len(tok) < 2:
            continue
        feats.append(f"w:{tok}")
        if "-" in tok or "_" in tok:
            for p in re.split(r"[-_]+", tok):
                if len(p) >= 2 and p not in _STOP_TOKENS:
                    feats.append(f"w:{p}")
        if len(tok) >= 4:
            for i in range(len(tok) - 2):
                feats.append(f"c3:{tok[i:i+3]}")

    for match in _CJK_BLOCK_RE.finditer(lower):
        # Strip leading/trailing stop chars and remove conversational filler substrings
        cleaned = chunk = match.group(0)
        for sw in ("什么", "怎么", "如何", "为什么", "请问", "帮我", "一下", "能不能", "是否", "告诉我"):
            cleaned = cleaned.replace(sw, " ")
        for seg in cleaned.split():
            seg = "".join(ch for ch in seg if ch not in _CJK_STOP_CHARS)
            if not seg or seg in _STOP_TOKENS:
                continue
            for i in range(len(seg) - 1):
                bg = seg[i : i + 2]
                if bg not in _STOP_TOKENS:
                    feats.append(f"c2:{bg}")
            for i in range(len(seg) - 2):
                tg = seg[i : i + 3]
                if tg not in _STOP_TOKENS:
                    feats.append(f"c3:{tg}")
            if len(seg) == 1:
                feats.append(f"c1:{seg}")

    return feats


class _OCAPHybridIndex:
    """Pure Python BM25Okapi + Pure NumPy 112-dim Truncated SVD LSA Hybrid Retriever."""

    def __init__(self, kb_path: Path = _DEFAULT_KB_PATH, lsa_dims: int = 112) -> None:
        self.kb_path = kb_path
        self.docs: list[dict[str, Any]] = self._load_docs(kb_path)
        self.num_docs = len(self.docs)
        self._kb_cjk_anchor_re, self._kb_ascii_anchor_re, self.dynamic_anchor_terms = (
            _build_kb_dynamic_anchor_matchers(self.docs)
        )

        # ---------------- 1. Pure Python BM25Okapi Index ----------------
        self.k1 = 1.5
        self.b = 0.75
        self.bm25_doc_tfs: list[dict[str, int]] = []
        self.bm25_doc_lens: list[int] = []
        df_bm25: dict[str, int] = {}

        for doc in self.docs:
            kw_str = " ".join(doc.get("keywords", []))
            weighted_text = (
                f"{doc['evidence_id']} {doc['title']} {doc['title']} "
                f"{doc['subsystem']} {doc['action_type']} "
                f"{kw_str} {kw_str} {doc['body']}"
            )
            toks = _tokenize_bm25(weighted_text)
            tf: dict[str, int] = {}
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            self.bm25_doc_tfs.append(tf)
            self.bm25_doc_lens.append(len(toks))
            for t in tf:
                df_bm25[t] = df_bm25.get(t, 0) + 1

        self.avgdl = (sum(self.bm25_doc_lens) / max(1, self.num_docs)) if self.num_docs else 1.0
        self.bm25_idf: dict[str, float] = {}
        for term, freq in df_bm25.items():
            self.bm25_idf[term] = math.log(1.0 + (self.num_docs - freq + 0.5) / (freq + 0.5))

        # ---------------- 2. Pure NumPy SVD LSA Dense Index (96~128 dims) ----------------
        np = _get_np()
        passages: list[str] = []
        for doc in self.docs:
            kw_str = " ".join(doc.get("keywords", []))
            passages.append(f"{doc['title']} {doc['subsystem']} {kw_str}")
            clauses = [c.strip() for c in re.split(r"[。；;\n]+", doc["body"]) if c.strip()]
            for cl in clauses:
                passages.append(f"{doc['subsystem']} {kw_str[:40]} {cl}")
            bridge_str = _DOMAIN_SYNONYM_BRIDGES.get(str(doc.get("evidence_id") or ""), "")
            if bridge_str:
                passages.append(f"{doc['title']} {bridge_str}")

        passage_feats: list[list[str]] = [_extract_dense_features(p) for p in passages]
        df_dense: dict[str, int] = {}
        for flist in passage_feats:
            for f in set(flist):
                df_dense[f] = df_dense.get(f, 0) + 1

        # Cap vocabulary to top 2600 informative features to keep memory < 1.5 MB
        sorted_vocab = sorted(df_dense.items(), key=lambda kv: (-kv[1], kv[0]))[:2600]
        self.dense_vocab: dict[str, int] = {term: i for i, (term, _) in enumerate(sorted_vocab)}
        vocab_size = len(self.dense_vocab)
        num_passages = len(passages)

        self.dense_idf = np.zeros(vocab_size, dtype=np.float32)
        for term, idx in self.dense_vocab.items():
            df_val = df_dense[term]
            self.dense_idf[idx] = float(math.log(1.0 + num_passages / (1.0 + df_val)))

        if vocab_size == 0 or num_passages == 0 or self.num_docs == 0:
            self.lsa_dims = 0
            self.lsa_proj = np.zeros((vocab_size, 0), dtype=np.float32)
            self.doc_embeddings = np.zeros((self.num_docs, 0), dtype=np.float32)
            return

        mat = np.zeros((vocab_size, num_passages), dtype=np.float32)
        for p_idx, flist in enumerate(passage_feats):
            counts: dict[int, int] = {}
            for f in flist:
                v_idx = self.dense_vocab.get(f)
                if v_idx is not None:
                    counts[v_idx] = counts.get(v_idx, 0) + 1
            if not counts:
                continue
            for v_idx, cnt in counts.items():
                mat[v_idx, p_idx] = (1.0 + math.log(cnt)) * self.dense_idf[v_idx]
            col_norm = float(np.linalg.norm(mat[:, p_idx]))
            if col_norm > 1e-8:
                mat[:, p_idx] /= col_norm

        u_mat, s_vals, vt = np.linalg.svd(mat, full_matrices=False)
        k = min(lsa_dims, u_mat.shape[1], u_mat.shape[0])
        self.lsa_dims = k
        # Mild singular value damping (S^0.85) enhances latent synonym dimensions
        s_scale = np.power(np.maximum(s_vals[:k], 1e-5), -0.15).astype(np.float32)
        self.lsa_proj: np.ndarray = (u_mat[:, :k].astype(np.float32)) * s_scale[None, :]
        # Drop large temporary SVD matrices immediately so glibc/OpenBLAS buffers can be trimmed
        del mat, u_mat, s_vals, vt

        # Precompute L2-normalized 112-dim LSA embeddings mapped by evidence_id (order-independent)
        self.doc_embeddings = np.zeros((self.num_docs, k), dtype=np.float32)
        for d_idx, doc in enumerate(self.docs):
            kw_str = " ".join(doc.get("keywords", []))
            bridge_str = _DOMAIN_SYNONYM_BRIDGES.get(str(doc.get("evidence_id") or ""), "")
            full_doc_text = f"{doc['title']} {doc['subsystem']} {kw_str} {bridge_str} {doc['body']}"
            vec, _ = self._encode_dense_query(full_doc_text)
            self.doc_embeddings[d_idx] = vec

        try:
            from app.config import reclaim_cold_working_set

            reclaim_cold_working_set(60.0)
        except Exception:
            pass

    def _has_domain_anchor(self, text: str) -> bool:
        if self._kb_cjk_anchor_re is not None and self._kb_cjk_anchor_re.search(text):
            return True
        if self._kb_ascii_anchor_re is not None and self._kb_ascii_anchor_re.search(text):
            return True
        return False

    @staticmethod
    def _load_docs(kb_path: Path) -> list[dict[str, Any]]:
        docs: list[dict[str, Any]] = []
        with kb_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                raw = line.strip()
                if raw:
                    docs.append(json.loads(raw))
        return docs

    def _score_bm25(self, query: str) -> tuple[np.ndarray, int]:
        np = _get_np()
        q_tokens = _tokenize_bm25(query)
        scores = np.zeros(self.num_docs, dtype=np.float32)
        if not q_tokens:
            return scores, 0

        informative_hits = 0
        q_counts: dict[str, int] = {}
        for t in q_tokens:
            q_counts[t] = q_counts.get(t, 0) + 1
            if self.bm25_idf.get(t, 0.0) >= 1.15:
                informative_hits += 1

        for d_idx in range(self.num_docs):
            tf_map = self.bm25_doc_tfs[d_idx]
            dl = self.bm25_doc_lens[d_idx]
            denom_norm = self.k1 * (1.0 - self.b + self.b * (dl / self.avgdl))
            doc_score = 0.0
            for term, q_freq in q_counts.items():
                tf = tf_map.get(term, 0)
                if tf <= 0:
                    continue
                idf = self.bm25_idf.get(term, 0.0)
                q_weight = 1.0 + 0.25 * min(q_freq - 1, 3)
                doc_score += idf * ((tf * (self.k1 + 1.0)) / (tf + denom_norm)) * q_weight
            scores[d_idx] = float(doc_score)
        return scores, informative_hits

    def _encode_dense_query(self, text: str) -> tuple[np.ndarray, int]:
        np = _get_np()
        feats = _extract_dense_features(text)
        vec_tfidf = np.zeros(len(self.dense_vocab), dtype=np.float32)
        counts: dict[int, int] = {}
        informative_feats = 0
        for f in feats:
            v_idx = self.dense_vocab.get(f)
            if v_idx is not None:
                counts[v_idx] = counts.get(v_idx, 0) + 1
        for v_idx, cnt in counts.items():
            idf = float(self.dense_idf[v_idx])
            vec_tfidf[v_idx] = (1.0 + math.log(cnt)) * idf
            if idf >= 1.35:
                informative_feats += 1
        proj = vec_tfidf @ self.lsa_proj
        norm = float(np.linalg.norm(proj))
        if norm > 1e-8:
            proj = proj / norm
        return proj.astype(np.float32), informative_feats

    def _score_dense(self, query: str) -> tuple[np.ndarray, int]:
        np = _get_np()
        q_vec, info_feats = self._encode_dense_query(query)
        if info_feats == 0 or float(np.linalg.norm(q_vec)) < 1e-6:
            return np.zeros(self.num_docs, dtype=np.float32), 0
        sims = self.doc_embeddings @ q_vec
        return sims.astype(np.float32), info_feats

    def memory_bytes(self) -> int:
        return int(self.lsa_proj.nbytes + self.doc_embeddings.nbytes + self.dense_idf.nbytes)

    def search(self, query: str, mode: str = "hybrid", top_k: int = 3) -> list[dict[str, Any]]:
        if mode not in {"hybrid", "bm25", "dense"}:
            raise ValueError(f"Unsupported retrieval mode '{mode}'. Expected 'hybrid', 'bm25', or 'dense'.")
        if top_k <= 0 or self.num_docs == 0 or _is_adversarial_or_hard_ood(query, extra_anchor_matcher=self._has_domain_anchor):
            return []
        np = _get_np()

        if mode == "bm25":
            bm25_scores, info_hits = self._score_bm25(query)
            if info_hits == 0:
                return []
            max_bm25 = float(np.max(bm25_scores)) if self.num_docs else 0.0
            if max_bm25 < 3.1:
                return []
            ranked_idx = np.argsort(-bm25_scores)
            results: list[dict[str, Any]] = []
            for idx in ranked_idx[:top_k]:
                sc = float(bm25_scores[int(idx)])
                if sc < 2.5:
                    break
                results.append(self._format_hit(int(idx), sc))
            return results

        if mode == "dense":
            dense_scores, info_feats = self._score_dense(query)
            if info_feats < 2:
                return []
            max_dense = float(np.max(dense_scores)) if self.num_docs else 0.0
            if max_dense < 0.27:
                return []
            ranked_idx = np.argsort(-dense_scores)
            results = []
            for idx in ranked_idx[:top_k]:
                sc = float(dense_scores[int(idx)])
                if sc < 0.22:
                    break
                results.append(self._format_hit(int(idx), sc))
            return results

        # ---------------- Hybrid Mode: RRF + Lexical/Semantic Dual Cutoff Gate ----------------
        bm25_scores, bm25_hits = self._score_bm25(query)
        dense_scores, dense_feats = self._score_dense(query)

        max_bm25 = float(np.max(bm25_scores)) if self.num_docs else 0.0
        max_dense = float(np.max(dense_scores)) if self.num_docs else 0.0

        # Dual Cutoff Gate: reject OOD / weak lexical+semantic noise 100%
        passes_dual_gate = (
            (max_bm25 >= 3.2 and max_dense >= 0.20 and bm25_hits >= 1)
            or (max_dense >= 0.34 and dense_feats >= 2)
            or (max_bm25 >= 6.5 and bm25_hits >= 1)
        )
        if not passes_dual_gate:
            return []

        bm25_order = np.argsort(-bm25_scores)
        dense_order = np.argsort(-dense_scores)
        bm25_rank = {int(doc_i): rank + 1 for rank, doc_i in enumerate(bm25_order)}
        dense_rank = {int(doc_i): rank + 1 for rank, doc_i in enumerate(dense_order)}

        rrf_k = 12.0
        bm25_norm_denom = max(max_bm25, 1.0)
        fused_scores: list[tuple[int, float]] = []

        for d_idx in range(self.num_docs):
            b_sc = float(bm25_scores[d_idx])
            d_sc = float(dense_scores[d_idx])
            # Candidate floor inside hybrid pool
            if b_sc < 1.8 and d_sc < 0.22:
                continue
            rrf = (0.56 / (rrf_k + bm25_rank[d_idx])) + (0.44 / (rrf_k + dense_rank[d_idx]))
            bonus = 0.08 * (b_sc / bm25_norm_denom) + 0.08 * max(0.0, d_sc)
            # Scale RRF into intuitive [0, 1] confidence-like score range
            scaled_score = min(0.9999, (rrf * (rrf_k + 1.0) * 0.84) + bonus)
            fused_scores.append((d_idx, scaled_score))

        fused_scores.sort(key=lambda item: item[1], reverse=True)
        return [self._format_hit(d_idx, sc) for d_idx, sc in fused_scores[:top_k]]

    def _format_hit(self, doc_idx: int, score: float) -> dict[str, Any]:
        doc = self.docs[doc_idx]
        return {
            "evidence_id": doc["evidence_id"],
            "title": doc["title"],
            "subsystem": doc["subsystem"],
            "action_type": doc["action_type"],
            "body": doc["body"],
            "score": round(float(score), 4),
        }


_INDEX_LOCK = threading.Lock()
_CACHED_INDEX: _OCAPHybridIndex | None = None
_CACHED_KB_PATH: Path | None = None
_CACHED_KB_SIG: tuple[Path, int, int] | None = None
_CACHED_DOCS: list[dict[str, Any]] | None = None
_CACHED_DOCS_SIG: tuple[Path, int, int] | None = None


def _kb_file_signature(kb_path: Path) -> tuple[Path, int, int]:
    try:
        st = kb_path.stat()
        return (kb_path, int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (kb_path, -1, -1)


def _resolve_active_kb_path() -> Path:
    try:
        from app.config import get_settings

        cfg_path = get_settings().ocap_kb_path
        if cfg_path.is_file():
            return cfg_path.resolve()
    except Exception:
        pass
    return (_CONFIG_KB_PATH if _CONFIG_KB_PATH.is_file() else _DATA_KB_PATH).resolve()


def list_ocap_docs(top_k: int | None = None) -> tuple[int, list[dict[str, Any]]]:
    """Pure-Python mtime-cached OCAP KB reader for zero-NumPy/zero-SVD browse queries."""
    global _CACHED_DOCS, _CACHED_DOCS_SIG
    kb_path = _resolve_active_kb_path()
    sig = _kb_file_signature(kb_path)
    if _CACHED_DOCS is None or _CACHED_DOCS_SIG != sig:
        with _INDEX_LOCK:
            sig = _kb_file_signature(kb_path)
            if _CACHED_DOCS is None or _CACHED_DOCS_SIG != sig:
                _CACHED_DOCS = _OCAPHybridIndex._load_docs(kb_path) if kb_path.is_file() else []
                _CACHED_DOCS_SIG = sig
    docs = _CACHED_DOCS or []
    limit = len(docs) if top_k is None else max(0, int(top_k))
    items = [
        {
            "evidence_id": d["evidence_id"],
            "title": d["title"],
            "subsystem": d["subsystem"],
            "action_type": d["action_type"],
            "body": d["body"],
            "score": 1.0,
        }
        for d in docs[:limit]
    ]
    return len(docs), items


def get_ocap_index() -> _OCAPHybridIndex:
    global _CACHED_INDEX, _CACHED_KB_PATH, _CACHED_KB_SIG
    kb_path = _resolve_active_kb_path()
    sig = _kb_file_signature(kb_path)
    if _CACHED_INDEX is None or _CACHED_KB_SIG != sig:
        with _INDEX_LOCK:
            sig = _kb_file_signature(kb_path)
            if _CACHED_INDEX is None or _CACHED_KB_SIG != sig:
                _CACHED_INDEX = _OCAPHybridIndex(kb_path, lsa_dims=112)
                _CACHED_KB_PATH = kb_path
                _CACHED_KB_SIG = sig
    return _CACHED_INDEX


def search_ocap_knowledge(query: str, mode: str = "hybrid", top_k: int = 3) -> list[dict[str, Any]]:
    """Retrieve OCAP & cross-process arbitration SOPs via BM25, 112-d SVD LSA Dense, or Hybrid RRF."""
    return get_ocap_index().search(query=query, mode=mode, top_k=top_k)
