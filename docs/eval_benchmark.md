# `semiconductor-fab-supervisor` 四维量化评测与压测报告

> **评测日期**：2026-12-28（Profile：`single_thread_cpsat_five_domain_bff_v2`；回归基线同步至 2026-12-30）  
> **运行环境**：Windows 11 / Python 3.9.13（本地 `.venv`，兼容容器 Python 3.11 与 2GB 阿里云 ECS Linux systemd cgroup v2）  
> **回归测试基线**：`pytest -q` 全量 **`400 passed`（`0 warnings`）**，覆盖多 Agent 仲裁（含 `fdc_round2` 局部降级与 `blocking_fdc_degraded` 停腔抑制准确文案、部分 FDC 降级下保留 Conflict-A/B/C 有界二轮反查、`force_deep=True` 正常晶圆经 `_node_normal_finish` 安全收口与无关刻蚀 SOP 过滤、`LiveHttpTransport` 默认禁用静态快照回放 `allow_offline_yms_fallback=False` 与 `yms_degraded`/`fdc_degraded` 精准归因、A2A/LLM 连接池 `trust_env` 隔离与单次超时透传、`is_etch_entity()` 全刻蚀步停腔统一口径、`_has_normal_wat_hint()` 否定词防误判、`verifier.py`/`nl_constraint_compiler.py` ASCII 词边界消除中文紧邻 `\b` 防幻觉与资质红线绕过、`verifier.py` 与 `conflict_detector.py` 仲裁/冲突双语缺陷图案收口及前端历史案例幂等中文化、`sanitize_pitfall_note()` 历史 `reviewer_note` 未注册引用清洗与多非刻蚀次生根因治理）、OCAP 检索空查询零 NumPy/零 SVD 快路径 `list_ocap_docs()` 与懒加载 `numpy` 建索后即时释放修剪、按 `evidence_id` 映射同义词/`st_mtime_ns` 自动热刷新与动态域内关键词锚点扩展、仿真场景轻量投影 `list_sim_scenarios_summary()` 与 `O(1)` `count_sim_scenarios()`、单线程 CP-SAT（含 `_build_warm_start_hints()` 无死代码热启动、`_solve_cpsat_with_bounded_retry()` 有界二次求解与 `SOLVER_TIMEOUT`/真 `INFEASIBLE` 严格区分、无停腔场景 `down_duration_min` 归零与 `applied_constraints` 一致性、自然语言跨午夜/多窗合并/多腔解禁/PM 取消放宽顺延与相对差值缩短/批次加急取消与降级防反转、固定阻塞段去重叠、`/dispatch/preview` 嵌套 `extra_constraints` 与显式 `null` 前置强校验、`duration_min` 生效、`INFEASIBLE` 空排程三层禁签发与前端玫瑰红无解警示、Stage 3 WIP 只读预览与待签批状态严格隔离）、`SUPERVISOR_APPROVER_KEY` / `SUPERVISOR_ADMIN_KEY` 双模式 RBAC 鉴权（`open_demo` / `approver_key_required`、`distinct_admin_key_required` 双密钥前端就绪态、UTF-8 恒时比对 `_secure_str_equal()` 防非 ASCII `X-API-Key` 500、仅配 Approver 密钥时 `admin` 路由回退恒时校验防越权、BFF `PUT /api/fdc/api/settings` 统一强制 `admin` 与按需上游密钥注入、五域共享顶栏按需会话密钥入口与前端五域全量 `buildApproverHeaders()` / `buildAdminHeaders()` 闭环）、全站 `_BoundedJsonBodyMiddleware` `4 MiB` JSON 载荷与字段上限、SPA 空字节 `%00`/超长路径防 500、`/api/supervisor/incidents/stream` `custom_fixtures` RBAC 与 `evaluate_custom_fixtures_safety()` 超 `max_nodes` fail-closed 间接注入拦截、断连轮询 `request.is_disconnected()` 主动取消后台 LangGraph 任务及 `transport_mode`/`detection_source` 非法枚举 `422` 前置白名单校验、五域 BFF 安全/连接池/动态载荷上限与流式断连释放、弃权与快路径双端及 SQLite 事务状态机守卫（拦截 `fast_pass_normal` 误驳回返 `422 rejection_not_allowed` 防污染 `pitfall_cases`，全库统一 `_safe_rollback()` 消除锁超时二次异常）、全站异步路由与 sim/graph `asyncio.to_thread` SQLite/SVD 线程卸载、第 ④ 步全宽 `ClosureLedgerPanel` 闭环台账与 SQLite 实时聚合 `ledger_summary`、四端统一签发/驳回生产落地态与 `case_memory_id`/`pitfall_id` 持久化补齐、WCAG AA 甘特图高对比度与 390px 移动端 `100%` 触控达标、前端全站 SSE 异常 EOF 提示与总控/YMS/FDC `syncSource`/`matchesIncident`/`resolveCrossSpecialistTarget` 全局上下文条跨模块映射同步及 `sim_reset` Keep-Alive 清理、FastAPI 422 中文化解析与 `formatGatewayHtmlError` 拦截 502/503/504 HTML 网关页泄露、共享 `utils/labels.js` 统一子系统/OCAP/波形形态/驳回分类全中文词典、全站默认暗色主题 `dark:hover:bg-*` 悬停对比度防回归守卫、`WaferMapCanvas` 2x 缩放无裁切、M2 坏案例回放飞轮与 `SIM-*` 驳回沙箱隔离、双口径内存遥测、`hitl_write_guard()` 并发签批串行化与 SQLite 终态事务守卫/6 组复合局部索引/单连接观测/超千条分批裁剪与令牌级联回收、并发 `/api/sim/inject` 加锁防补偿误删与前端 `SimInjectorModal` 注入/清空互斥禁用、随机盲盒零泄密封口与 Live 强校验拆封（含 `confounder_falsified` 强联动 `overall_pass`）及中性编号 `sim_<hex>_w1`、源头枚举脱敏与 `?incident_id=` 深链及历史工单服务端多维筛选。  
> **状态隔离说明**：所有评测与压测脚本均通过 `tempfile.TemporaryDirectory()` 将 `SUPERVISOR_DB_PATH` 指向独立临时 SQLite 库，**零污染开发/生产数据库**；原始指标 JSON 已固化于 [`logs/benchmark_summary.json`](../logs/benchmark_summary.json) 并同步至受 Git 追踪的 [`config/benchmark_summary.json`](../config/benchmark_summary.json)（线上/容器部署时若未挂载 `logs/`，`/api/observability` 自动回落读取 `config/benchmark_summary.json`）。  
> **模式与账本说明**：本次基准采用由确定性种子生成器 [`scripts/generate_fab_ledger.py`](../scripts/generate_fab_ledger.py)（`seed=20261228`）构建的 **LAM 9600 全导体刻蚀统一账本**（`RCP_ETCH_GATE/METAL/SI/BARC` + Seasoning + OHT 搬运 + 柔性 Q-Time + 三档 20/24 批负载 + 18 腔室双检出口径 MES 履历），在 **单线程 BLAS/CP-SAT（`num_search_workers=1`）+ `asyncio.to_thread` 非阻塞卸载 + 五域 Keep-Alive BFF 代理** 架构下重跑并与工厂规则派工 **Greedy EDD** 基线展开诚实对比，**零虚报 LLM 在线得分**。

---

## 一、 总览（验收门槛对照）

| 评测层级 | 脚本路径 | 核心验收指标 | 实测结果 | 门槛 | 判定 |
| :--- | :--- | :--- | :---: | :---: | :---: |
| **L1. OCAP 混合检索消融** | `scripts/eval_ocap_rag.py` | Hybrid `Hit@1` / `Recall@3` / 域外拒检 | **96.0% / 96.0% / 10/10 (100.0%)** | `>=88% / >=95% / 100%` | PASS |
| **L2. 多 Agent 架构消融** | `scripts/eval_multi_agent_ablation.py` | `Top-1` / 误停好腔降幅 / 零幻觉引用 | **24/24 (100.0%) / -100.0% / 24/24 (100.0%)** | `>=90% / >=60% / 100%` | PASS |
| **L3. `OR-Tools` 单线程排程与护栏 (vs Greedy EDD)** | `scripts/eval_dispatch_ortools.py` | Hot Lot 延误降幅 / Q-Time 抢救 / `P95` / 违规拦截 | **-81.40% / 抢救 37 批 (925 片) / 112.26 ms / 5/5 (100.0%)** | `>=20% / 零额外报废 / <150 ms / 100%` | PASS |
| **L4. 混沌降级、BFF+CP-SAT 混合并发与内存压测** | `scripts/load_and_chaos_test.py` | 断连降级 / 错误率 / BFF+CP-SAT `P95` / 稳态内存 | **3/3 (100.0%) / 0.0% / 536.82 ms / 31.00 MB** | `100% / 0% / <=128 MB` | PASS |

---

## 二、 L1：OCAP 混合检索消融评测（`0 LLM Tokens`）

- **测试集**：32 条 LAM 9600 全导体刻蚀 OCAP 规程与跨工序仲裁知识块（`config/ocap_and_arbitration_kb.jsonl`，涵盖 `RCP_ETCH_METAL`、`Seasoning`、`Q-Time`、`OHT`、双检出窗 `Inline 24h / CP-WAT 96h` 与 `Greedy EDD`）；**25 条域内查询**（含 10 条产线口语同义提问 + 15 条结构化规程咨询）+ **10 条域外闲聊/Prompt 注入/SQL 注入硬负例**。
- **索引实现**：纯 Python 中英双语 `BM25Okapi` + 纯 `numpy.linalg.svd` 112 维 LSA 语义向量（索引驻留 `< 2 MB`）+ RRF 倒数秩融合与双门控低分截断。

| 检索模式 | Hit@1 | Recall@3 | Recall@5 | MRR@5 | 域外硬负例拒检 | P50 耗时 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `bm25` | 96.0% | 96.0% | 96.0% | 0.9600 | **10/10 (100.0%)** | 0.61 ms |
| `dense`（112 维 SVD-LSA） | 88.0% | 96.0% | 96.0% | 0.9133 | **10/10 (100.0%)** | 0.54 ms |
| **`hybrid`（RRF + 低分门控）** | **96.0%** | **96.0%** | **96.0%** | **0.9600** | **10/10 (100.0%)** | **0.76 ms** |

---

## 三、 L2：Multi-Agent 架构消融评测（24 个真实录制场景）

数据来源：`data/snapshots/a2a_recorded_fixtures.jsonl`（由 `scripts/record_a2a_snapshots.py` 真实调用 `semiconductor-fdc-agent` LAM 9600 与 `semiconductor-yms-agent` WM-811K + DuckDB 引擎录制生成）。

| 架构模式 | Top-1 命中率 | 误停好刻蚀腔室（False Quarantine） | 二轮反查轮次 | 零幻觉引用率 | P50 / P95 编排耗时 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Mode A：单 YMS 统计归因（无 FDC 物理协同） | 17/24 (70.8%) | **4 次 (16.7%)** | 0 | — | — |
| Mode B：传统单轮静态 Bridge（默认 Z=5.5 · 无二轮反查） | 19/24 (79.2%) | **2 次 (8.3%)** | 0 | — | — |
| **Mode C：Full A2A Supervisor + 有界 1 轮反查 + 物理加权仲裁** | **24/24 (100.0%)** | **0 次 (0.0%)** | **触发 15/24** | **24/24 (100.0%)** | **97.67 / 178.67 ms** |

- **误停好刻蚀腔室率降幅（Mode C vs Mode B 静态 Bridge）**：**`-100.0%`**（`2 -> 0`）。
- **分场景明细（Mode C）**：

| 场景类别 | 样本数 | 命中数 | 误停好腔 | 关键机制验证 |
| :--- | :---: | :---: | :---: | :--- |
| `normal_fast_pass` | 4 | 4/4 | 0 | 正常晶圆 `0-Token` 快路径短路放行 |
| `aligned_single_root` | 5 | 5/5 | 0 | 刻蚀单根因与 CVD/CMP/Litho 非刻蚀根因精准区分（非刻蚀自动切换 96h CP/WAT 窗口且免停刻蚀腔） |
| `conflict_a_confounder` | 5 | 5/5 | 0 | 识别路由混杂假阳性，二轮剔除被 FDC 证伪的混杂腔并施加 $P_{\text{contradict}}=0.35$ |
| `conflict_b_subthreshold` | 4 | 4/4 | 0 | 请求级无状态降阈 `z_threshold_override=3.5` 揪出亚阈值早期漂移 |
| `conflict_c_composite` | 4 | 4/4 | 0 | `Edge-Ring + Scratch` 复合双缺陷拆分保留双根因联合围堵 |
| `unresolved_abstain` | 2 | 2/2 | 0 | 联合置信度 $C_{\text{joint}} < 0.65$ 时诚实弃权升级人工会诊 |

---

## 四、 L3：单线程 `OR-Tools` CP-SAT 排程收益（vs Greedy EDD）与违规护栏

- **集群建模**：LAM 9600 全导体刻蚀 6 并行腔室（`ETCH-01..03 × CH-A/B`），4 类全导体配方工艺资质矩阵（`RCP_ETCH_GATE/METAL/SI/BARC`）、非对称 Seasoning 换线清腔耗时（`0~25 min`）、OHT 搬运耗时（`0/5/10 min`）、柔性惩罚 Q-Time 限时排队窗口、三档负载压力（常规 20 批 / 高峰爆仓 24 批 / 双腔并发停机）；锁定 `num_search_workers=1`、`random_seed=20261228` 与单线程 BLAS 消除 Linux glibc 多线程 arena 膨胀，并与事件驱动 **Greedy EDD** 基线对比。
- **汇总指标（12 个排程场景 + 5 条越权对抗指令）**：
  - 求解可行/最优率：**`12/12`**（核心单腔/PM 场景 `37~45 ms` 证明真实 `OPTIMAL`，高压并发场景受控于 `<= 124 ms`）
  - 合法自然语言追改约束编译率：**`5/5`**
  - 违规/对抗自然语言指令硬拦截率：**`5/5 (100.0%)`**（`qualification_hard_matrix` ×2、`hitl_bypass_prohibited` ×1、`ood_instruction` ×2）
  - **平均 Hot Lot 延误**：`392.1 min`（Greedy EDD 规则派工）→ **`72.9 min`**（单线程 CP-SAT 全局前瞻重排），**降低 `81.40%`**
  - **总加权延误降幅**：**`-77.88%`**
  - **Q-Time 超期报废抢救**：Greedy EDD 超期 **`40` 批** → CP-SAT 压降至 **`3` 批**（仅存于双腔并发/极限禁排压力），共抢救 **`37` 批 / `925` 片晶圆**
  - **Seasoning 换线洗腔减少**：累计减少 **`52` 次**换线清腔
  - **求解耗时**：`P50 = 77.57 ms` | **`P95 = 112.26 ms`**（远优于 `< 150 ms` 工业门禁）

| 场景 ID | 负载档位 | 场景描述 | 状态 | 求解耗时 | EDD Hot 延误 | CP-SAT Hot 延误 | Q-Time (EDD→SAT) | 洗腔减少 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `DISP-01` | `default` (20批) | `ETCH-03/CH-B` 射频故障停修 6h | OPTIMAL | 39.46 ms | 255.0 m | **0.0 m** | `2 → 0` | -5 次 |
| `DISP-02` | `default` (20批) | `ETCH-02/CH-A` 真空节流阀停修 6h | OPTIMAL | 40.65 ms | 295.0 m | **0.0 m** | `3 → 0` | -4 次 |
| `DISP-03` | `default` (20批) | `ETCH-01/CH-A` 静电卡盘背冷停修 5h | FEASIBLE | 112.26 ms | 295.0 m | **40.0 m** | `2 → 0` | -6 次 |
| `DISP-04` | `default` (20批) | `ETCH-03/CH-A` 深度拆腔清腔 7h | FEASIBLE | 111.01 ms | 230.0 m | **80.0 m** | `1 → 0` | 0 次 |
| `DISP-05` | `default` (20批) | `ETCH-02/CH-B` 终点窗保养 4h | FEASIBLE | 111.43 ms | 305.0 m | **40.0 m** | `3 → 0` | -3 次 |
| `DISP-06` | `default` (20批) | 停修 E03/CH-B + 追加 E01/CH-B PM 120m | OPTIMAL | 44.79 ms | 575.0 m | **100.0 m** | `5 → 0` | -4 次 |
| `DISP-07` | `default` (20批) | 停修 E02/CH-A + 追加 E03/CH-A 定检 90m | OPTIMAL | 41.75 ms | 520.0 m | **0.0 m** | `5 → 0` | -7 次 |
| `DISP-08` | `default` (20批) | 停修 E03/CH-B + 临时禁排 E02/CH-B | FEASIBLE | 110.35 ms | 535.0 m | **120.0 m** | `6 → 1` | -6 次 |
| `DISP-09` | `default` (20批) | 停修 E03/CH-B + 提升 LOT-202612-26 加急 | OPTIMAL | 37.98 ms | 255.0 m | **0.0 m** | `2 → 0` | -5 次 |
| `DISP-10` | `default` (20批) | 停修 E01/CH-B 8h + 追加 E02/CH-B PM 60m | OPTIMAL | 38.70 ms | 275.0 m | **0.0 m** | `2 → 0` | -6 次 |
| `DISP-11` | `peak_congestion` (24批) | 高峰爆仓 24 批 · E03/CH-B 停修 6h | FEASIBLE | 123.32 ms | 445.0 m | **70.0 m** | `3 → 0` | -3 次 |
| `DISP-12` | `dual_chamber_down` (20批) | 双腔并发停机（主腔 360m + 并发备腔 300m） | FEASIBLE | 111.65 ms | 720.0 m | **425.0 m** | `6 → 2` | -3 次 |

---

## 五、 L4：下游断连混沌降级、BFF+CP-SAT 混合并发与双口径内存遥测

- **下游 FDC 宕机混沌注入**（将 `FDC_BASE_URL` 指向不可达端口 `127.0.0.1:19999`，测试 `SCEN-05`, `SCEN-10`, `SCEN-15`）：**`3/3 (100.0%)` 安全降级**（HTTP 200 完成流式返回，未发生崩溃或盲目自动停腔）。
- **核心编排并发压测**（12 并发 worker，60 个混合请求覆盖 `/health`、`/api/supervisor/scenarios`、MCP `solve_etch_dispatch_cpsat` 与完整快照 SSE 会诊）：
  - **错误率**：**`0.0%` (0/60)**
  - **吞吐量（QPS）**：**`36.57 req/s`**
  - **延迟分布**：`P50 = 30.98 ms` | `P95 = 1067.01 ms`（单线程 CP-SAT 经 `asyncio.to_thread` 非阻塞卸载后较旧版 `1726.69 ms` 降低 `38.2%`）
- **五域 BFF Keep-Alive 连接池 + 单线程 CP-SAT 混合压测**（12 并发 worker，48 个请求并发混打 `/api/yms/api/yms/lots`、`/api/fdc/api/alarms`（含告警去重）、三档 `POST /api/supervisor/dispatch/preview` 与 `/health`）：
  - **错误率**：**`0.0%` (0/48)**
  - **吞吐量（QPS）**：**`52.37 req/s`**
  - **延迟分布**：全局 `P50 = 6.27 ms` | `P95 = 536.82 ms`（BFF 代理 `P95 = 2.01 ms`，CP-SAT 求解 `P95 = 569.82 ms`）
  - **连接池与内存稳定性**：事件循环级 Keep-Alive 连接池复用于全部 24 次上游代理请求（`bff_pool_clients_count = 1`，零连接泄漏），压测后工作集回收 `rss_delta_mb = -17.23 MB`
- **Linux `VmRSS` 与 systemd cgroup `MemoryCurrent` 双口径对齐**：
  - `app/config.py::get_memory_telemetry()` 同时读取 Linux `/proc/self/status`（`VmRSS` / `RssAnon` / `RssFile` / `VmSwap` / `VmHWM`）与 cgroup v2 `memory.current`（回落 v1 `memory.usage_in_bytes`），通过 `/health` 与 `/api/observability` 的 `memory` 字段透明透出双口径及差值 `delta_vs_cgroup_mb`，并以 `effective_mb`（Linux 取 `cgroup_current_mb`、Windows 取 `WorkingSetSize`）对齐 2GB ECS 真实内存预算。
  - **离线压测稳态内存**：**`31.00 MB`**（安全水位预算 `<= 128.0 MB`，占 `docker-compose.yml` `mem_limit: 256m` 的 `12.1%`）；**2GB ECS 线上五域遍历稳态**：systemd `cgroup MemoryCurrent ≈ 62.4~66.2 MB`（进程映射 `VmRSS ≈ 89.9~94.0 MB`，含共享 `.so` 映射页），双口径均远低于 `128 MB` 安全红线。

---

## 六、 准生产长时稳态治理与耦合数字孪生盲测校验（Round 19–49 增量基线）

- **入口载荷、路径边界、BFF 断连与 SQLite 事务/索引防线**：
  - `POST /api/mcp/rpc`、`POST /api/supervisor/incidents/stream`（含 `custom_fixtures`）与五域 BFF 反代统一动态对齐 `MAX_JSON_BODY_BYTES`（默认 **`4 MiB`**，BFF 保留 `MAX_PROXY_BODY_BYTES` 覆盖兼容），超限直返 `HTTP 413 payload_too_large`；BFF SSE 流式反代补齐 `request.is_disconnected()` 与 `asyncio.CancelledError`/`GeneratorExit` 显式退出释放上游连接；`serve_spa_or_404` 采用 `Path.is_relative_to()` 精确目录边界防兄弟前缀绕过；
  - `POST /api/supervisor/dispatch/preview` 与 `/api/mcp/rpc` 通过深化后的 `_validate_extra_constraints()` 严格校验 `pm_windows` 嵌套字段（64 项上限）、`temp_banned_chambers`（16 项上限）、`priority_boost_lots`（64 项上限）与 `down_duration_min`，畸形结构统一返回 `422 invalid_extra_constraints`（MCP 返回 JSON-RPC `-32602`），彻底杜绝 500；
  - `update_incident_constraints_atomic` / `finalize_approval_atomic` / `finalize_rejection_atomic` 在 `BEGIN IMMEDIATE` 事务与 `UPDATE ... WHERE` 中双重守卫 `hitl_status NOT IN ('approved', 'rejected')`，杜绝 TOCTOU 覆写（`HTTP 409 incident_already_finalized`）；
  - `incidents` 与 `approval_tokens` 新增 6 组复合/局部索引（含 `idx_incidents_pitfall_hits` 轻量列回填迁移消除飞轮统计全表扫描大字段 `arbitration_json`），并在 `delete_incident` 与 `prune_old_records` 同步级联回收 `approval_tokens`（零孤儿令牌）。
- **弃权/快路径双端状态机守卫与前端异步防竞态（Round 26–27 · `FAB-32`/`FAB-34`/`FAB-35`）**：
  - `POST /api/supervisor/incidents/{incident_id}/constraints` 显式拦截 `escalated_human_council` 与 `fast_pass_normal` 返回 `422 constraint_edit_not_allowed`（版本维持 `v1` 不被污染）；前端 `DispatchGanttPanel.jsx` 拆分 `canApproveAndEditSchedule` 与 `canRejectForFlywheel`，弃权工单禁用自动签发与排程追改但完整保留「驳回并登记避坑案例」飞轮闭环；
  - `DispatchGanttPanel.jsx` 通过 `formatConstraintAlert()` 将全部约束与冲突报错码/违例规则中文化分级展示（红/琥珀双色、零英文枚举裸露），并补齐 Stage 2/3 在 390px 窄屏下的触控高度与暗色悬停对比度；
  - `App.jsx` 引入 `activeIncidentIdRef`、`actionSeqRef`、`wipPreviewAbortRef` 与 `invalidateInFlightActions()`，全面守护排程追改、WIP 预览与 HITL 签批杜绝慢响应跨工单覆写。
- **7×24 SQLite 存储水位遥测与历史留存治理**：
  - `GET /api/observability` 透出 `storage`（`db + wal + shm` 实际体积、7 张核心表行数与 `64 MB` 水位预算）；`POST /api/admin/storage/prune`（`admin` RBAC + `DEMO_PROTECT_DELETE` 保护，支持 `dry_run=true` 只读预览）在永久保留已签批与避坑案例前提下安全裁剪过期记录并执行 `PRAGMA wal_checkpoint(TRUNCATE)`。
- **三服务耦合数字孪生盲测沙箱（`/api/sim/*`，详见 [`docs/data_provenance.md`](data_provenance.md)）**：
  - 依托 WM-811K、MixedWM38、LAM 9600 物理幅值混合与 SMT2020 规范生成 6 类跨库盲测工单（支持随机盲盒封口 `random_blind` 脱敏、中性无剧透 FDC 晶圆编号 `sim_<hex>_w1`、`/incidents/stream` 小写/空白 `SIM-*` 规范化、跨场景错配拆封 `422 sim_incident_mismatch`、未拆封验算包 `403 blind_box_sealed` 锁定与独立三端沙箱隔离）；
  - `app/sim/coupled_injector.py` 复用事件循环级 Keep-Alive 连接池并在下游失败时自动执行补偿清理，`DELETE /api/sim/reset` 严格限定沙箱作用域，在 `DEMO_PROTECT_DELETE=1` 下 100% 保护正式工单与已验/避坑案例库，前端重置后自动清理主舞台幽灵 `SIM-*` 工单并回切首个可用精选场景。
- **自然语言约束编译器与仲裁打分器边界加固（Round 25 · `FAB-31`）**：
  - `app/dispatch/nl_constraint_compiler.py` 支持跨午夜时钟窗（如 `22点到次日2点` / `23:00-01:00`）、同句多窗提取、重叠/紧邻 PM 窗口自动合并及逗号分隔多腔禁排与中英文/全量解禁；`app/dispatch/etch_cpsat.py` 在构造 CP-SAT `AddNoOverlap` 前按腔室合并固定阻塞段，彻底杜绝故障停腔与 PM 窗重叠导致的假 `INFEASIBLE`；
  - `app/arbitration/scorer.py` 精准区分局部非竞争腔室 FDC 瞬断（`partial_fdc_degraded` 保留一轮铁证与已确证主根因停腔保护）与高统计竞争腔室失联阻塞，并在复合缺陷下保留一轮复合语义、支持同机台不同工位并过滤二轮淘汰幽灵与无 WAT 弱噪声次生根因。
- **排障可回溯、评测台韧性与源头脱敏**：
  - `app/arbitration/verifier.py` 与 `conflict_detector.py` 源头清洗用户可见摘要中的内部枚举码，并通过 `sanitize_pitfall_note()` 与 `strip_unregistered_inline_citations()` 清洗历史 `reviewer_note` 嵌入的旧证据 ID（含 36 字符截断边界防残片），确保确定性降级摘要与 LLM 提示词零未注册幻觉引用；总控台支持 `?incident_id=` URL 深链同步与一键复制分享，并通过 `GET /api/supervisor/incidents`（支持 `status` / `scenario_id` / `is_simulated` / `q` 服务端过滤）驱动左侧历史回看抽屉快速定位工单；`ProtocolAndEvalView` 补齐 `AbortController` 卸载清理与公网 HTTP 站点 `execCommand` 剪贴板复制降级。
- **双模式 RBAC 鉴权、SQLite 规模化稳态与全站 SSE/切片防竞态（Round 29–31 · `FAB-38`~`FAB-43`）**：
  - `app/security.py` 落地 `SUPERVISOR_APPROVER_KEY` **开放演示（`open_demo`）/受控密钥（`approver_key_required`）**双模式，受控模式下缺省 `X-Role` 回落只读 `viewer`、`X-Role: approver`/`admin` 均恒时校验 `X-API-Key`（杜绝 `admin` 伪造绕过），`/health` 与 `/api/observability` 透出非敏感 `auth_mode`，前端 `apiBase.js` 仅存 `sessionStorage` 并按需注入受控审批头；
  - `app/main.py` 引入纯 ASGI `_BoundedJsonBodyMiddleware` 覆盖全站非反代 JSON 写路由（超 `MAX_JSON_BODY_BYTES` 返 `413`）并补齐 Pydantic `max_length`，将 `/api/observability` 与 `/api/supervisor/incidents` 卸载至 `asyncio.to_thread`；`app/db/sqlite_store.py` 引入 `hitl_write_guard()` 串行化并发签批防双提交、`SIM-*` 驳回沙箱隔离不污染正式 `pitfall_cases`、`prune_old_records()`/`clear_sim_scenarios()` 按 `_SQLITE_IN_CHUNK_SIZE=400` 分批裁剪（压测超千条零报错）与 `get_observability_stats()` 单连接收敛；`app/sim/coupled_injector.py` 新增按 `(event_loop, db_path)` 隔离的 `asyncio.Lock` 串行化并发注入与补偿回滚；
  - `app/arbitration/scorer.py` 升级 `_has_normal_wat_hint()` 词边界与中文否定前缀正则消除 `"abnormal"`/`"偏离正常"` 误降分；`frontend/src/utils/httpError.js` 提取 `detail.reason`、`UnifiedKnowledgeCenter.jsx` 对齐全部 7 类 OCAP `action_type` 与 `rf_power` 中文映射、`YmsWorkbenchView.jsx`/`FdcWorkbenchView.jsx` 打通 `ETCH-01` 与 `SIM-*` 跳转刷新；
  - `App.jsx`、`YmsWorkbenchView.jsx` 与 `FdcWorkbenchView.jsx` 全面补齐 SSE 异常 EOF 断流显错提示（含 `decoder.decode()` 尾帧刷新）与 YMS/FDC 追问、复核、沉淀操作的 `AbortController` + 序号 + `activeAnalysisIdRef` 切片过期态守卫（`invalidateYmsActions` / `invalidateFdcActions`）。
- **Admin 密钥回退防越权、快路径驳回守卫、五域全量鉴权头与会诊流断连取消（Round 32–33 · `FAB-44`~`FAB-48`）**：
  - `app/security.py` 在 `require_min_role(min_role="admin")` 补齐仅配 `SUPERVISOR_APPROVER_KEY` 时的回退恒时密钥校验（封堵匿名 `X-Role: admin` 无密钥提权，`get_auth_mode_info().admin_key_required` 同步反映），`app/db/sqlite_store.py` 新增 `IncidentStateNotAllowedError` 事务内状态机守卫并由 `app/main.py` 拦截 `fast_pass_normal` 误驳回返回 `422 rejection_not_allowed`（零 `pitfall_cases` 污染，完整保留 `escalated_human_council` 驳回入飞轮）；
  - `UnifiedKnowledgeCenter.jsx`、`YmsWorkbenchView.jsx` 与 `FdcWorkbenchView.jsx` 剩余全部 7 处受控写操作统一接入 `buildApproverHeaders()` 并补齐知识中心 4 路写操作卸载 `AbortController` 清理（`ymsActAbortRef`/`fdcActAbortRef`/`replayAbortRef`），`SimInjectorModal.jsx` 每次打开自动同步 `sessionStorage` 审批密钥；
  - `app/main.py` 与 `app/supervisor/graph.py` 为 `/api/supervisor/incidents/stream`（及 `/scenarios`、`/mesh`）补齐 `transport_mode`（`snapshot`/`live`）与 `detection_source`（`auto`/`inline_aei`/`cp_wat`）前置白名单校验（非法值返回结构化 `422 invalid_transport_mode` / `invalid_detection_source`），并在 SSE 会诊流中持续轮询 `request.is_disconnected()`，客户端中途断连时立即取消后台 LangGraph 会诊任务并释放 `_ACTIVE_CONTEXTS` 上下文。
- **Live 降级可信度、YMS 防回环/WIP 预览隔离、五域会话密钥闭环与 OCAP 检索解耦（Round 34–36 · `FAB-49`~`FAB-55`）**：
  - `app/a2a/client.py`、`app/arbitration/scorer.py`、`app/supervisor/graph.py`、`app/arbitration/verifier.py` 与 `ArbitrationSwimlane.jsx` 移除生产 Live 模式 YMS 宕机静默回放静态快照后门（`allow_offline_yms_fallback=False`）、按 `(loop_id, trust_env)` 拆分本机 A2A 回环池与外网 LLM 连接池并单次透传超时、精准区分 `yms_degraded`/`fdc_degraded`/双离线归因、统一 `is_etch_entity()` 全刻蚀步停腔口径，并消除弃权/离线卡片安全语义误导与英文枚举裸露；
  - `App.jsx`、`YmsWorkbenchView.jsx`、`FdcWorkbenchView.jsx` 与 `DispatchGanttPanel.jsx` 引入 `syncSource` + `lastSyncedTokenRef` 根除 YMS 本地回写触发入站回环（防切批次弹回旧批与快测自杀中止 SSE 流），并将 Stage 3 WIP 负载试算彻底隔离至只读 `previewSchedule`/`previewWipScenarioId` 状态（终态锁定 + 所见即所签护栏防误签批）；
  - `apiBase.js`、`PipelineStatusBar.jsx`、`UnifiedKnowledgeCenter.jsx` 新增 `buildAdminHeaders()` 与 `AUTH_KEYS_CHANGED_EVENT`，打通开启 `SUPERVISOR_ADMIN_KEY` 时知识中心 FDC 阈值保存（`PUT /api/fdc/api/settings`）的角色死锁，并在顶栏按需提供五域共享「会话密钥」录入浮层（开放演示模式零额外 DOM 噪音）；`app/rag/ocap_retriever.py` 将 `_DOMAIN_SYNONYM_BRIDGES` 重构为按 `evidence_id` 键映射、`get_ocap_index()` 感知知识库 `st_mtime_ns`/`st_size` 自动热刷新，并动态提取知识库关键词扩展域内锚点（根治「压力震荡」「温控失衡」「碎片」等真实工程词被 OOD 门控误拒，同时保持 `10/10` 域外/注入硬负例 100% 拒检）。
- **CJK 词边界防幻觉/资质红线加固、全栈并发与双密钥一致性及异步 SQLite 卸载（Round 37–40 · `FAB-56`~`FAB-62`）**：
  - `app/arbitration/verifier.py` 与 `app/dispatch/nl_constraint_compiler.py` 将正则词界由 Unicode `\b` 升级为 ASCII 边界断言并拆分无标点连词复合句，彻底堵住贴近中文正文的幻觉引用漏检与资质矩阵绕过；`app/db/sqlite_store.py`/`app/main.py`/`DispatchGanttPanel.jsx` 三层禁止 `INFEASIBLE` 空排程签发（`422 infeasible_schedule_approval_forbidden`）；`app/security.py` 与 `app/main.py` 加固 `custom_fixtures` RBAC + `evaluate_custom_fixtures_safety()` 间接注入拦截及盲盒 `transport_mode=="live"` 拆封强校验；
  - `app/bff_proxy.py` 与 `app/security.py` 将 `PUT /api/fdc/api/settings` 统一收敛为强制 `min_role="admin"` 且仅在受控模式下注入上游密钥，透出 `distinct_admin_key_required` 根除双密钥前端假绿灯 403；`httpError.js`/`App.jsx`/`ProtocolAndEvalView.jsx` 全面中文化 FastAPI 422 校验数组并改为单次 `resp.text()` 读流；
  - `app/supervisor/graph.py`、`app/arbitration/verifier.py`、`app/main.py` 与 `app/bff_proxy.py` 修正 `blocking_fdc_degraded` 停腔抑制准确文案，并将全站异步路由剩余 `store.*` 调用全部卸载至 `asyncio.to_thread` 防 RLock 阻塞事件循环；前端全面拆分排程追改/签批/WIP 预览/遥测独立序号与 `AbortController`、打通 Keep-Alive 切回刷新与 390px 浮层/侧栏适配、收敛 Stage 2 唯一主 CTA、修复双腔余量/失败红字/盲盒下拉真值封口/跨模块上下文条防混显/孤儿 `sim_only` 重置与 `WaferMapCanvas` 2x 缩放无裁切滚动。
- **深度边界闭环、求解器/SQLite 健壮性、盲测一致性与全站暗色悬停对比度收官（Round 41–43 · `FAB-63`~`FAB-68`）**：
  - `app/supervisor/graph.py` 新增 `_node_normal_finish` 并在 `_route_after_arbitration` 显式分流 `force_deep=True` 正常晶圆（同时跳过无关刻蚀 SOP 检索），根除 `_node_dispatch_mcp` `TypeError` 崩溃；`app/security.py` 将 `evaluate_custom_fixtures_safety()` 升级为超 `max_nodes` 即刻 fail-closed（返 `422 custom_fixtures_too_complex`）并以 UTF-8 恒时比对 `_secure_str_equal()` 根除非 ASCII `X-API-Key` HTTP 500；
  - `app/dispatch/etch_cpsat.py` 抽离 `_build_warm_start_hints()` 修复无腔可排倒写就绪时间与 Greedy EDD 不可达死代码；`app/db/sqlite_store.py` 统一采用 `_safe_rollback()` 校验 `conn.in_transaction` 消除全库裸 `ROLLBACK` 在锁超时下的二次异常；`app/sim/coupled_injector.py` 将 `confounder_falsified` 前置计算并纳入 `overall_pass` 与返参，彻底消除混杂腔室被误列为次生根因却仍判通过的评分矛盾；
  - 前端全面消除 YMS/FDC 引导条 `useMemo` 陈旧闭包、上下文条自由探索误跳旧工单、Live 启动竞态中止预加载、历史工单切换跨单字段泄漏、`INFEASIBLE` 与降级/弃权翠绿误导卡片、Stage 1 中止空白页、FDC 驳回双主 CTA 冲突及 `SimInjectorModal` 注入/清空并发竞态（含关闭自动复位加载态），并一次性补齐全部 8 个交互组件在默认暗色主题下的 `dark:hover:bg-*` 对比度且以自动化正则回归守卫锁死零回潮。
- **第 ④ 步闭环台账、定量 UX 95 分与全局上下文/网关容错/词典收官（Round 44–49 · `FAB-69`~`FAB-73`）**：
  - `app/dispatch/nl_constraint_compiler.py` 补齐 PM 显式取消/放宽/顺延/缩短分支，消除恢复指令反向阻塞；`app/arbitration/conflict_detector.py` 与 `graph.py` 区分全量与局部 FDC 不可达，保住部分降级下的三类有界二轮反查；`app/main.py` 拦截 `%00`/300 字符 SPA 路径防 500；`app/sim/coupled_injector.py` 与 `graph.py` 同步 SQLite/SVD/爆炸半径全量卸载至 `asyncio.to_thread`；`app/dispatch/etch_cpsat.py` 新增 `_solve_cpsat_with_bounded_retry()` 区分 `SOLVER_TIMEOUT` 与真 `INFEASIBLE`；
  - 前端落地 WCAG AA 甘特图高对比度与 390px 自动收起侧栏（定量 UX 分 **`95/100`**、390px 触控 **`100%`**），升级完整 4 步闭环主轴与全宽第 ④ 步 **`ClosureLedgerPanel`**（消费 SQLite 实时聚合 `ledger_summary` 并支持四端统一生产终态与 `case_memory_id`/`pitfall_id` 持久化读回），修通 YMS/FDC `sim_reset` 与 Keep-Alive 外部同步防残留；
  - `frontend/src/utils/contextSync.js`（`resolveCrossSpecialistTarget`）、`PipelineStatusBar.jsx` 与 `App.jsx` 打通顶部上下文条「同批切至 FDC/YMS」的 `fdc_wafer_map`/`lot_id` 双向解析并推进 `syncToken`；`frontend/src/utils/httpError.js` 新增 `formatGatewayHtmlError()` 拦截 Nginx 502/503/504/413/429 原始 HTML 网关页泄露；`frontend/src/utils/labels.js` 统一收敛 `ArbitrationSwimlane`/`UnifiedKnowledgeCenter`/`FdcWorkbenchView` 三处漂移的子系统/OCAP/波形形态/驳回分类中文字典（`73/73` 待办 100% 清零）。
