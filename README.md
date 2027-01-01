# 半导体晶圆厂多 Agent 协同排障与运筹止损总控平台（`semiconductor-fab-supervisor`）

面向半导体晶圆厂 **多部门联合排障（EE / PIE / YE / MFG 排产风控）** 的轻量总控平台：以 **`1 Supervisor + 3 异构专家子 Agent`** 与 **`A2A + FastMCP`** 双层标准协议，统一收编 [`semiconductor-fdc-agent`](../semiconductor-fdc-agent/README.md)（`:8001`）与 [`semiconductor-yms-agent`](../semiconductor-yms-agent/README.md)（`:8002`），并集成 **Google `OR-Tools` CP-SAT 刻蚀 6 腔室运筹重排求解器**，实现 **「多源诊断 → 冲突反查与物理加权仲裁 → 爆炸半径围堵与最优改派 → HITL 审批签发」** 的端到端工业闭环。

---

## 核心架构

```mermaid
flowchart TB
  UI["React + Vite + Tailwind 五域统一 SPA (/fab/)<br/>总控仲裁 · YMS 良率台 · FDC 波形台 · 三合一知识与案例中心 · 协议与评测看板"]
  BFF["轻量白名单 BFF 反向代理 (/api/yms/* & /api/fdc/*)<br/>RBAC 写门禁 · 动态载荷上限 · 连接池复用 · SSE 断连释放与波形清洗"]
  SUP["Fab Supervisor 总控状态机 (LangGraph + SQLite WAL)<br/>确定性冲突检测 · 有界1轮反查 · 物理证据加权裁决 · 弃权/终态双守卫与存储治理"]

  subgraph A2A_Layer["轻量 A2A 智能体委托层 (LiveHTTP + SnapshotReplay 双传输)"]
    YMS["YMS 良率归因 Agent (:8002/a2a)<br/>[只读诊断] ONNX+VLM · Fisher/BH-FDR<br/>二轮排除混杂机台 + DuckDB WAT/PM 下钻"]
    FDC["FDC 刻蚀排障 Agent (:8001/a2a)<br/>[只读诊断] 72维Z-Score · PCA T²/SPE · 因果剪枝<br/>请求级无状态降阈复核 (Z=3.5) + 手册 RAG"]
  end

  subgraph Dispatch_Layer["围堵风控与运筹重排子智能体 (标准 FastMCP / JSON-RPC 2.0)"]
    MCP["fab_dispatch_mcp 工具服务<br/>calc_blast_radius · search_ocap_sop<br/>solve_etch_dispatch_cpsat · commit_disposition_order (审批门禁)"]
    SOLVER["Google OR-Tools CP-SAT (单线程事件循环非阻塞)<br/>6腔室资质矩阵 · 停腔/PM窗 · 洗腔Setup · Q-Time/OHT · Hot Lot加权延误"]
    RAG["极低内存 OCAP 混合检索<br/>BM25 + 112维 SVD-LSA + RRF 门控"]
  end

  UI <-->|"SSE 流式事件 / HITL 审批"| SUP
  UI <-->|"五域秒切 Keep-Alive / 上下文联动"| BFF
  BFF <-->|"受控白名单转发"| YMS
  BFF <-->|"受控白名单转发"| FDC
  SUP <-->|"A2A Task (session_id 多轮)"| YMS
  SUP <-->|"A2A Task (session_id 多轮)"| FDC
  SUP <-->|"MCP tools/call"| MCP
  MCP --- SOLVER
  MCP --- RAG
```

---

## 6 大核心技术亮点

1. **三类异构专家子 Agent 零重复栈协同**：
   - **`fdc-agent`（感知与信号层）**：LAM 9600 真实 72 维时序波形、滑窗 Z-Score、PCA $T^2$/SPE、物理因果拓扑剪枝与维修手册 RAG。
   - **`yms-agent`（视觉与归因层）**：WM-811K 真实晶圆图 ONNX+VLM 大小模型路由、Fisher/BH-FDR 共性检验与 `sqlglot` AST 只读 DuckDB Text-to-SQL。
   - **`dispatch-agent`（决策与运筹层）**：双检出口径爆炸半径精算（`Inline AEI 24h` / `CP-WAT 96h`，含下游工段与沉没成本风险，`MCP:HOLD-01`）+ **Google `OR-Tools` CP-SAT 全导体 LAM 9600 刻蚀 6 腔室整数规划重排**（含 Q-Time 限时排队、OHT 搬运、Seasoning 换线、3 档负载与工厂 **Greedy EDD** 诚实基线对比）+ 自然语言动态追改约束与红线硬拦截。
2. **「A2A + FastMCP」双层标准协议解耦**：
   - 老仓库零破坏外挂 `app/a2a_router.py`（暴露 `GET /.well-known/agent.json` 与 `POST /a2a/tasks/stream`），支持多轮 `session_id` 定向反查与请求级无状态降阈复核，**绝不修改全局 SQLite 配置**。
   - 确定性工具层暴露标准 MCP JSON-RPC 2.0（`POST /api/mcp/rpc`，兼容 Python 3.9/3.11），读写物理隔离；写工具 `commit_disposition_order` 强制校验服务端单次 `approval_token` 与乐观锁 `expected_version`。
3. **确定性跨 Agent 冲突检测 + 有界 1 轮反查 + 物理证伪防误停**：
   - 规则引擎前置识别三类真实工业冲突：`CONFLICT_A_CONFOUNDER`（路由混杂假阳性）、`CONFLICT_B_SUBTHRESHOLD`（默认 5.5σ 漏检亚阈值早期漂移）、`CONFLICT_C_COMPOSITE`（`Edge-Ring + Scratch` 复合双源叠加）。
   - 物理加权打分 $C_{\text{joint}}$ 对 FDC 二轮仍确认平稳正常的腔室施加 $P_{\text{contradict}} = 0.35$ 证伪惩罚，并通过词边界与中文否定前缀正则 `_has_normal_wat_hint()` 杜绝 `"abnormal"`/`"偏离正常"` 误判为正常；全刻蚀步统一对齐 `is_etch_entity()`（覆盖 `ETCH_METAL` 等非主刻蚀步防漏停腔），非刻蚀根因绝不误停刻蚀腔室；置信度 `< 0.65` 或核心候选 FDC/YMS 断连时诚实弃权升级人工专家会诊（`LiveHttpTransport` 默认关闭静态回放 `allow_offline_yms_fallback=False`，严禁 YMS 宕机静默回放假快照，并精准区分 `yms_degraded`/`fdc_degraded`/双离线归因与前端琥珀降级卡片），同时精准区分 **局部非竞争腔室 FDC 瞬断（`partial_fdc_degraded` 保留已确证主根因停腔保护）** 与 **高统计竞争腔室失联阻塞（`blocking_fdc_degraded` 暂缓自动停腔并透出准确降级提示，严禁误报非刻蚀免停或证据高度一致）**，并在复合缺陷场景下自动过滤二轮淘汰幽灵与无 WAT 弱噪声次生根因；后端 `verifier.py` 采用 ASCII 边界断言（根治贴近中文正文的 `\b` 防幻觉与枚举漏检）源头清洗全部用户可见摘要中的内部枚举码，并通过 `sanitize_pitfall_note()` 清洗历史 `reviewer_note` 遗留的旧证据 ID，杜绝英文枚举与未注册引用泄露。
4. **`OR-Tools` CP-SAT 全导体刻蚀 6 腔室重排（vs Greedy EDD）+ 自然语言约束硬拦截**：
   - 基于确定性工业账本生成器（`scripts/generate_fab_ledger.py`, `seed=20261228`）对齐 YMS 全产线 18 腔室与产品命名，完整建模 LAM 9600 全导体配方资质矩阵（`RCP_ETCH_GATE/METAL/SI/BARC`）、故障/并发双停腔窗、PM 定检窗（支持跨午夜时钟窗、同句多窗提取、重叠/紧邻窗口自动合并、显式取消/放宽/顺延/缩短与 CP-SAT 固定阻塞段去重叠防假不可行）、逗号分隔多腔禁排/中英文与全量解禁、Seasoning 换线清腔耗时（`0~25m`）、OHT 跨机搬运（`0/5/10m`）、柔性惩罚 Q-Time 窗口、`_build_warm_start_hints()` 无死代码热启动提示与 `_solve_cpsat_with_bounded_retry()` 有界二次求解回退（严格区分 `SOLVER_TIMEOUT` 与真 `INFEASIBLE`）；与事件驱动 **Greedy EDD** 工厂规则基线对比并支持 `常规 20 批 / 高峰爆仓 24 批 / 双腔并发停机` 三档只读压测预览（与待签批持久化 `schedule` 严格状态隔离，配备「所见即所签护栏」防预览态误签批，`POST /api/supervisor/dispatch/preview` 对 `extra_constraints` 前置结构校验并统一返 `422 invalid_extra_constraints`、MCP 返 JSON-RPC `-32602` 杜绝 `500`），100% 硬拦截强派未认证腔室、绕过 HITL 或全厂停机指令，Stage 3 报错横幅全中文化语义分级零英文枚举裸露且 `INFEASIBLE` 无可行排程全卡以玫瑰红警示替代翠绿推荐卡（超时态展示琥珀警示并禁签）。
5. **全链路防幻觉校验、2GB 长时稳态防线与 HITL 飞轮**：
   - 跨 Agent 命名空间 `cited_evidence_ids`（`YMS:*` / `FDC:*` / `MCP:*` / `OCAP:*`）与实体落地性双重强校验，失败最多 `<= 1` 次有界 Reflection 并可确定性降级。
   - 服务端三级 RBAC（`viewer` / `approver` / `admin`）支持 `SUPERVISOR_APPROVER_KEY` / `SUPERVISOR_ADMIN_KEY` **开放演示（`open_demo`）/受控密钥（`approver_key_required`）双模式**（`/health` 透明透出非敏感 `auth_mode` 与 `distinct_admin_key_required`，受控模式下经 UTF-8 恒时比对 `_secure_str_equal()` 强制校验 `X-API-Key` 杜绝非 ASCII 密钥 `500`，仅配 `SUPERVISOR_APPROVER_KEY` 时 `admin` 路由同步回退恒时校验该密钥封堵 `X-Role: admin` 无密钥越权，BFF `PUT /api/fdc/api/settings` 统一强制 `min_role="admin"` 且仅在受控模式下注入上游管理员密钥，前端五域全量写操作统一接入 `buildApproverHeaders()` / `buildAdminHeaders()` 且仅存 `sessionStorage`，顶栏按需提供五域共享「会话密钥」录入入口并在双密钥独立配置时精准区分就绪态、在开放演示模式下零额外 DOM 噪音）、全站纯 ASGI `_BoundedJsonBodyMiddleware` 与 BFF 统一动态对齐 `MAX_JSON_BODY_BYTES`（默认 `4 MiB`）流式载荷防 OOM 上限（`HTTP 413`）及 Pydantic `max_length` 约束、`/api/supervisor/incidents/stream`（及 `/scenarios`、`/mesh`）前置白名单校验 `transport_mode`/`detection_source`（非法枚举直返 `422 invalid_transport_mode` / `invalid_detection_source`）、`force_deep=true` 正常晶圆经 `_node_normal_finish` 安全收口、`custom_fixtures` RBAC 与 `evaluate_custom_fixtures_safety()` 超 `max_nodes` 即刻 fail-closed 阻断间接注入与填充绕过及客户端断连轮询 `request.is_disconnected()` 主动取消后台 LangGraph 会诊任务、SPA 静态目录精确路径边界（`is_relative_to`）、弃权（`escalated_human_council`）/快路径（`fast_pass_normal`）/无可行解（`INFEASIBLE`）API + SQLite 事务双端状态机守卫（拦截非法排程追改返 `422 constraint_edit_not_allowed`、拦截 `fast_pass_normal` 误驳回返 `422 rejection_not_allowed` 防污染 `pitfall_cases`、拦截 `INFEASIBLE` 空排程签发返 `422 infeasible_schedule_approval_forbidden`，同时完整保留弃权工单「驳回并登记避坑案例」飞轮入口）、`hitl_write_guard()` 并发签批串行化与 SQLite `BEGIN IMMEDIATE` 事务内终态双校验（`HTTP 409` 防 TOCTOU 与双提交，全库统一 `_safe_rollback()` 杜绝锁超时二次回滚异常）、6 组复合/局部索引与全站异步路由 `asyncio.to_thread` SQLite 线程卸载（零事件循环阻塞，含飞轮索引化统计、单连接观测查询、超千条分批裁剪与删单级联回收 `approval_tokens`）、`DEMO_PROTECT_DELETE=1` 演示保护、不可变 `audit_events` 审计表与原子每日配额熔断；`/api/observability` 透出 SQLite 存储水位并提供 `POST /api/admin/storage/prune` 受控历史裁剪（永久保护已签批与避坑案例）；人工驳回工单自动生成 `PITFALL-*` 警示（`SIM-*` 仿真驳回严格隔离不污染正式 `pitfall_cases`）并支持隔离沙箱自检（`POST /api/evals/flywheel-verify`）与 `/api/evals/bad-cases.jsonl` 导出。
6. **五域统一单页应用、耦合数字孪生盲测实验台与轻量化部署**：
   - 将 **总控仲裁 / YMS 良率台 / FDC 波形台 / 三合一知识与案例中心 / 协议与评测看板** 收编至 `/fab/` 单一 SPA（`React.lazy` 按需分包 + Keep-Alive 切回自动刷新与 `knowledgeSubTabTick` 路由同步 + `syncSource`/`matchesIncident` 与 `resolveCrossSpecialistTarget` 全局上下文条「同批切至 FDC/YMS」映射推进 `syncToken` 防双标签失步 + 全局上下文条原位回溯 + `?incident_id=` URL 深链同步与一键复制分享 + `/api/supervisor/incidents` 服务端多维筛选与 SQLite 实时聚合 `ledger_summary` 驱动第 ④ 步全宽 `ClosureLedgerPanel` 闭环台账与复盘 + 四端统一签发/驳回生产落地态与 `case_memory_id`/`pitfall_id` 无损读回 + 全站 SSE 异常 EOF 断流显错提示 + 排程追改/签批/WIP 预览/遥测独立序号与 `AbortController` 防并发竞态、历史工单切换全量重置防跨单泄漏、YMS/FDC 切片过期态守卫与引导条实时派发无陈旧闭包 + FastAPI 422 中文化解析与 `formatGatewayHtmlError` 拦截 502/503/504 原始 HTML 网关页泄露 + 共享 `utils/labels.js` 统一子系统/OCAP/波形形态/驳回分类全中文映射 + `WaferMapCanvas` 2x 缩放无裁切滚动 + WCAG AA 甘特图高对比度、390px 窄屏自动收起侧栏 `100%` 触控达标与全站默认暗色主题 `dark:hover:bg-*` 悬停对比度零死角打磨），通过严格白名单轻量 BFF（RBAC 写门禁 + 动态 `MAX_JSON_BODY_BYTES` 上限 + Keep-Alive 连接池 + SSE 流式断连 `is_disconnected()`/`CancelledError` 优雅释放 + 波形数据清洗）安全反代 `:8002` 与 `:8001`。
   - 内置 **三服务耦合数字孪生故障注入与盲测实验台**（`/api/sim/*`，详见 [`docs/data_provenance.md`](docs/data_provenance.md)）：基于 WM-811K、MixedWM38、LAM 9600 物理幅值混合与 SMT2020 规范正向生成跨库盲测工单（支持随机盲盒封口防泄密、中性无剧透晶圆编号 `sim_<hex>_w1`、`SIM-*` 场景 ID 规范化、跨场景错配 `422` 拦截与未拆封验算包 `403` 锁定、事件循环级 Keep-Alive 连接池、并发注入 `asyncio.Lock` 串行化防补偿误删、前端 `SimInjectorModal` 注入/清空互斥禁用防竞态、YMS/FDC 仿真跳转自动刷新目录与 `ETCH-01` 联动及沙箱作用域隔离重置 `DELETE /api/sim/reset` + 重置后主舞台幽灵工单自清），强制走 `Live` 联调盲破案后再开封真值自动化对账（`overall_pass` 严格联动 `confounder_falsified` 等全量检查项零矛盾）。
   - 内置 `LiveHttpTransport`（直连 `:8001 + :8002`，本机回环池 `trust_env=False` 与外网 LLM 池 `trust_env=True` 物理隔离，每次请求透传 `a2a_timeout_sec`）与 `SnapshotReplayTransport`（读取真实录制快照，单容器即开即用）；单线程 BLAS/CP-SAT + `asyncio.to_thread` 非阻塞求解 + 懒加载按需释放，OCAP 检索采用纯 Python `BM25` + 懒加载 `numpy` 112 维 SVD-LSA（`< 2 MB`，空查询浏览 `list_ocap_docs()` 零 NumPy/零 SVD 快路径、建索后即时释放临时 SVD 矩阵并 `malloc_trim`、按 `evidence_id` 映射同义词桥接、感知 `st_mtime_ns` 自动热刷新并动态扩展知识库关键词域内锚点；仿真场景列表采用轻量元数据投影 `list_sim_scenarios_summary()` 与 `O(1)` `count_sim_scenarios()` 跳过大字段 CSV 反序列化），压测稳态内存 **`31.00 MB`**，ECS 线上五域遍历后 systemd `cgroup MemoryCurrent` 约 `62~66 MB`（进程映射 `VmRSS` 约 `89~94 MB`，`/health` 与 `/api/observability` 双口径透明上报，均远低于 `128 MB` 安全水位与 `256 MB` 容器硬限）。

---

## 真实四维量化评测摘要（详见 [`docs/eval_benchmark.md`](docs/eval_benchmark.md)）

### L1. OCAP 混合检索消融（25 条域内含口语同义提问 + 10 条域外/注入硬负例）
| 模式 | Hit@1 | Recall@3 | MRR@5 | 域外硬负例拒检 | P50 耗时 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `bm25` | 96.0% | 96.0% | 0.9600 | 10/10 (100.0%) | 0.61 ms |
| `dense`（112 维 SVD-LSA） | 88.0% | 96.0% | 0.9133 | 10/10 (100.0%) | 0.54 ms |
| **`hybrid`（RRF + 低分门控）** | **96.0%** | **96.0%** | **0.9600** | **10/10 (100.0%)** | **0.76 ms** |

### L2. Multi-Agent 架构消融（24 个真实 LAM 9600 + WM-811K 录制场景）
| 架构模式 | Top-1 命中率 | 误停好刻蚀腔室 | 误停降幅 vs 静态 Bridge | 零幻觉引用率 |
| :--- | :---: | :---: | :---: | :---: |
| Mode A：单 YMS 统计归因 | 17/24 (70.8%) | 4 次 (16.7%) | — | — |
| Mode B：单轮静态 Bridge（Z=5.5） | 19/24 (79.2%) | 2 次 (8.3%) | 基线 | — |
| **Mode C：Full A2A Supervisor + 有界反查仲裁** | **24/24 (100.0%)** | **0 次 (0.0%)** | **`-100.0%`** | **24/24 (100.0%)** |

### L3. 单线程 `OR-Tools` CP-SAT 排程收益（vs Greedy EDD，12 三档场景 + 5 对抗指令）
- **求解可行/最优率**：`12/12`（求解 `P50 = 77.57 ms`，**`P95 = 112.26 ms`**，远优于 `< 150 ms` 门禁）
- **平均 Hot Lot 延误**：`392.1 min`（Greedy EDD 基线）→ **`72.9 min`**（单线程 CP-SAT 全局前瞻），**降幅 `-81.40%`**（总加权延误 `-77.88%`）
- **Q-Time 报废抢救与洗腔优化**：抢救 **`37` 批 / `925` 片** Q-Time 晶圆（`40 → 3` 超期），累计减少 **`52` 次** Seasoning 洗腔
- **违规/越权约束硬拦截率**：**`5/5 (100.0%)`**

### L4. 混沌断连降级、BFF+CP-SAT 混合并发与双口径内存遥测
- **下游 FDC 宕机安全降级**：**`3/3 (100.0%)`**（0 崩溃、0 盲目自动停腔）
- **12 并发 60 核心混合请求**：**错误率 `0.0%`**，`QPS = 36.57`，`P50 = 30.98 ms`，`P95 = 1067.01 ms`
- **12 并发 48 请求 BFF+CP-SAT 混合压测**：**错误率 `0.0%`**，`QPS = 52.37`，`P50 = 6.27 ms`，`P95 = 536.82 ms`（BFF 代理 `P95 = 2.01 ms`，Keep-Alive 连接池复用 `1` 客户端零泄漏）
- **稳态内存水位**：离线压测有效内存 **`31.00 MB`**；2GB ECS 线上五域遍历后 `cgroup MemoryCurrent ≈ 62~66 MB` / 进程 `VmRSS ≈ 89~94 MB`（远低于 `128 MB` 安全水位与 `256 MB` 容器硬限）

---

<!-- BENCHMARK_SYNC:START -->
<!-- BENCHMARK_META: {"service":"semiconductor-fab-supervisor","generated_at":"2027-01-01T12:08:06.784474+00:00","test_count":430,"cache_hit_rate":1.0,"memory_rss_mb":55.04,"eval_metrics":{"l1_hit_at_1_pct":96.0,"l1_hard_negative_reject_pct":100.0,"l2_top1_accuracy_pct":100.0,"l2_citation_faithfulness_pct":100.0,"l3_hot_lot_delay_reduction_pct":82.25,"l3_adversarial_intercept_pct":100.0,"l3_p95_solve_ms":132.55,"ecs_rss_mb":86.0}} -->
### 最新实测量化对照（`eval-compare` 自动同步）
- **同步时间**：`2027-01-01T12:08:06.784474+00:00` | **回归测试**：**`430 passed`**

| 维度 | Before（基线/冷态） | After（当前/缓存态） | 变化量 |
|---|---:|---:|---:|
| 缓存命中率 | 100.0% | 100.0% | +0.0 pp |
| P50 延迟 | 77.51 ms | 91.17 ms | +13.66 ms |
| P95 延迟 | 113.46 ms | 132.55 ms | +19.09 ms |
| 进程 RSS | 55.03 MB | 55.04 MB | +0.01 MB |

**真实场景评测指标**：
- `l1_hit_at_1_pct`: `96.0`
- `l2_top1_accuracy_pct`: `100.0`
- `l3_hot_lot_delay_reduction_pct`: `82.25`
- `ecs_rss_mb`: `86.0`
<!-- BENCHMARK_SYNC:END -->

## 快速启动

### 1. 本地单机模式（`snapshot` 确定性回放，默认无需另开老服务）
```powershell
cd E:\workspace\semiconductor-fab-supervisor
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
cd frontend; npm install; npm run build; cd ..
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8003
```
访问 **`http://127.0.0.1:8003`** 即可使用五域统一 SPA（由方案 A 顶部 **3 步 1:1 活体因果主轴** 演进升级的完整 **4 步全厂值班闭环主轴** `① 异常触发 → ② 破案锁定 → ③ 止损方案与签批 → ④ 闭环台账与复盘` + 零点击首屏预加载 + 宽屏聚焦舞台、耦合数字孪生盲测注入器、YMS/FDC 专家台、知识与案例中心及协议与评测看板）。

### 2. 三服务全链路 `live` 实时联调模式（`:8001 + :8002 + :8003`）
1. 启动 `semiconductor-fdc-agent`（端口 `8001`，已挂载 `app/a2a_router.py`）；
2. 启动 `semiconductor-yms-agent`（端口 `8002`，已挂载 `app/a2a_router.py`）；
3. 设置环境变量 `$env:TRANSPORT_MODE="live"` 后启动 `:8003`（也可在前端左栏一键切换 `Live / Snapshot`）。

### 3. Docker 一键启动
```bash
docker compose up -d --build
```

### 4. 运行全部回归测试（400 项）、四维评测与飞轮回放
```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m scripts.run_all_evals --sync-config
.\.venv\Scripts\python.exe -m scripts.replay_bad_cases
```
