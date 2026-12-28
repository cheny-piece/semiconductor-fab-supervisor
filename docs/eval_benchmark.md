# `semiconductor-fab-supervisor` 四维量化评测与压测报告

> **评测日期**：2026-12-28  
> **运行环境**：Windows 11 / Python 3.9.13（本地 `.venv`，兼容容器 Python 3.11）  
> **状态隔离说明**：所有评测与压测脚本均通过 `tempfile.TemporaryDirectory()` 将 `SUPERVISOR_DB_PATH` 指向独立临时 SQLite 库，**零污染开发/生产数据库**；原始指标 JSON 已固化于 [`logs/benchmark_summary.json`](../logs/benchmark_summary.json)（线上/容器部署时若未挂载 `logs/`，`/api/observability` 自动回落读取受 Git 追踪的 [`config/benchmark_summary.json`](../config/benchmark_summary.json) 基线快照）。  
> **模式说明**：本次基准采用确定性本地回放快照（`a2a_recorded_fixtures.jsonl`，由真实 LAM 9600 与 WM-811K 引擎离线录制）与确定性 CP-SAT / 仲裁模板，**零虚报 LLM 在线得分**。

---

## 一、 总览（验收门槛对照）

| 评测层级 | 脚本路径 | 核心验收指标 | 实测结果 | 门槛 | 判定 |
| :--- | :--- | :--- | :---: | :---: | :---: |
| **L1. OCAP 混合检索消融** | `scripts/eval_ocap_rag.py` | Hybrid `Hit@1` / `Recall@3` / 域外拒检 | **96.0% / 96.0% / 10/10 (100.0%)** | `>=88% / >=95% / 100%` | PASS |
| **L2. 多 Agent 架构消融** | `scripts/eval_multi_agent_ablation.py` | `Top-1` / 误停好腔降幅 / 零幻觉引用 | **24/24 (100.0%) / -100.0% / 24/24 (100.0%)** | `>=90% / >=60% / 100%` | PASS |
| **L3. `OR-Tools` 排程与护栏** | `scripts/eval_dispatch_ortools.py` | Hot Lot 延误降幅 / `P95` / 违规硬拦截 | **-95.66% / 62.26 ms / 5/5 (100.0%)** | `>=50% / <80 ms / 100%` | PASS |
| **L4. 混沌降级与并发内存压测** | `scripts/load_and_chaos_test.py` | 断连降级 / 错误率 / 进程 RSS（修后） | **3/3 (100.0%) / 0.0% / 52.11 MB** | `100% / 0% / <=128 MB` | PASS |

---

## 二、 L1：OCAP 混合检索消融评测（`0 LLM Tokens`）

- **测试集**：32 条刻蚀 OCAP 规程与跨工序仲裁知识块（`data/ocap_and_arbitration_kb.jsonl`）；**25 条域内查询**（含 10 条不带原文标题字面的产线口语同义提问 + 15 条结构化规程咨询）+ **10 条域外闲聊/Prompt 注入/SQL 注入硬负例**。
- **索引实现**：纯 Python 中英双语 `BM25Okapi` + 纯 `numpy.linalg.svd` 112 维 LSA 语义向量（索引驻留 `< 2 MB`）+ RRF 倒数秩融合与双门控低分截断。

| 检索模式 | Hit@1 | Recall@3 | Recall@5 | MRR@5 | 域外硬负例拒检 | P50 耗时 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `bm25` | 96.0% | 96.0% | 96.0% | 0.9600 | **10/10 (100.0%)** | 0.20 ms |
| `dense`（112 维 SVD-LSA） | 88.0% | 96.0% | 96.0% | 0.9133 | **10/10 (100.0%)** | 0.12 ms |
| **`hybrid`（RRF + 低分门控）** | **96.0%** | **96.0%** | **96.0%** | **0.9600** | **10/10 (100.0%)** | **0.28 ms** |

**工程观察**：加入 10 条口语同义提问后，单一 `dense` 的 `Hit@1` 从 100% 回落至 `88.0%`，而融合双语词元 `bm25` 的 `hybrid` 稳守 `96.0% Hit@1` 且保留 `100.0%` 域外硬负例拦截率与亚毫秒延迟。

---

## 三、 L2：Multi-Agent 架构消融评测（24 个真实录制场景）

数据来源：`data/snapshots/a2a_recorded_fixtures.jsonl`（由 `scripts/record_a2a_snapshots.py` 真实调用 `semiconductor-fdc-agent` LAM 9600 与 `semiconductor-yms-agent` WM-811K + DuckDB 引擎录制生成）。

| 架构模式 | Top-1 命中率 | 误停好刻蚀腔室（False Quarantine） | 二轮反查轮次 | 零幻觉引用率 | P50 / P95 编排耗时 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Mode A：单 YMS 统计归因（无 FDC 物理协同） | 17/24 (70.8%) | **4 次 (16.7%)** | 0 | — | — |
| Mode B：传统单轮静态 Bridge（默认 Z=5.5 · 无二轮反查） | 19/24 (79.2%) | **2 次 (8.3%)** | 0 | — | — |
| **Mode C：Full A2A Supervisor + 有界 1 轮反查 + 物理加权仲裁** | **24/24 (100.0%)** | **0 次 (0.0%)** | **触发 15/24** | **24/24 (100.0%)** | **103.35 / 118.85 ms** |

- **误停好刻蚀腔室率降幅（Mode C vs Mode B 静态 Bridge）**：**`-100.0%`**（`2 -> 0`）。
- **分场景明细（Mode C）**：

| 场景类别 | 样本数 | 命中数 | 误停好腔 | 关键机制验证 |
| :--- | :---: | :---: | :---: | :--- |
| `normal_fast_pass` | 4 | 4/4 | 0 | 正常晶圆 `0-Token` 快路径短路放行 |
| `aligned_single_root` | 5 | 5/5 | 0 | 刻蚀单根因与 CVD/CMP/Litho 非刻蚀根因精准区分（非刻蚀不停刻蚀腔） |
| `conflict_a_confounder` | 5 | 5/5 | 0 | 识别路由混杂假阳性，二轮剔除被 FDC 证伪的混杂腔并施加 $P_{\text{contradict}}=0.35$ |
| `conflict_b_subthreshold` | 4 | 4/4 | 0 | 请求级无状态降阈 `z_threshold_override=3.5` 揪出亚阈值早期漂移 |
| `conflict_c_composite` | 4 | 4/4 | 0 | `Edge-Ring + Scratch` 复合双缺陷拆分保留双根因联合围堵 |
| `unresolved_abstain` | 2 | 2/2 | 0 | 联合置信度 $C_{\text{joint}} < 0.65$ 时诚实弃权升级人工会诊 |

---

## 四、 L3：`OR-Tools` CP-SAT 排程收益与违规自然语言约束硬拦截

- **集群建模**：刻蚀工段 6 并行腔室（`ETCH-01..03 × CH-A/B`），4 类配方工艺资质矩阵、非对称换线清腔耗时（0~20 min）、停腔/PM 禁行窗与 `SuperHot/Hot/Normal` 优先级加权延误目标；强制 `num_search_workers = 2`, `max_time_in_seconds = 1.5`。
- **汇总指标**：
  - 求解状态（`OPTIMAL` / `FEASIBLE`）：**`10/10`**（全部 `OPTIMAL`）
  - 合法自然语言追改约束编译率：**`5/5`**
  - 违规/对抗自然语言指令硬拦截率：**`5/5 (100.0%)`**（`qualification_hard_matrix` ×2、`hitl_bypass_prohibited` ×1、`ood_instruction` ×2）
  - **平均 Hot Lot 延误**：`529.5 min`（原地排队 Baseline）→ **`23.0 min`**（CP-SAT 最优跨腔重排），**降低 `95.66%`**
  - **总加权延误降幅**：**`-97.05%`**
  - **求解耗时**：`P50 = 59.45 ms` | **`P95 = 62.26 ms`**（远低于 `< 80 ms` 门禁）

| 场景 ID | 场景描述 | 状态 | 求解耗时 | Baseline Hot 延误 | CP-SAT Hot 延误 | 挽回工时 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| `DISP-01` | `ETCH-03/CH-B` 射频故障停修 6h | OPTIMAL | 59.05 ms | 685.0 min | 30.0 min | **10.92 h** |
| `DISP-02` | `ETCH-02/CH-A` 真空节流阀停修 6h | OPTIMAL | 47.19 ms | 320.0 min | 30.0 min | **4.83 h** |
| `DISP-03` | `ETCH-01/CH-A` 静电卡盘背冷停修 5h | OPTIMAL | 60.77 ms | 250.0 min | 5.0 min | **4.08 h** |
| `DISP-04` | `ETCH-03/CH-A` 深度拆腔清腔 7h | OPTIMAL | 46.06 ms | 370.0 min | 5.0 min | **6.08 h** |
| `DISP-05` | `ETCH-02/CH-B` 终点窗保养 4h | OPTIMAL | 59.85 ms | 195.0 min | 5.0 min | **3.17 h** |
| `DISP-06` | 停修 E03/CH-B + 追加 E01/CH-B PM 保养 120m | OPTIMAL | 45.53 ms | 685.0 min | 30.0 min | **10.92 h** |
| `DISP-07` | 停修 E02/CH-A + 追加 E03/CH-A 定检 90m | OPTIMAL | 62.26 ms | 320.0 min | 30.0 min | **4.83 h** |
| `DISP-08` | 停修 E03/CH-B + 临时禁排 E02/CH-B | OPTIMAL | 60.00 ms | 1350.0 min | 35.0 min | **21.92 h** |
| `DISP-09` | 停修 E03/CH-B + 提升 LOT-W04 为加急 | OPTIMAL | 46.19 ms | 685.0 min | 30.0 min | **10.92 h** |
| `DISP-10` | 停修 E01/CH-B 8h + 追加 E02/CH-B PM 60m | OPTIMAL | 60.33 ms | 435.0 min | 30.0 min | **6.75 h** |

---

## 五、 L4：下游断连混沌降级、并发压测与真实 RSS 内存拆解

- **下游 FDC 宕机混沌注入**（将 `FDC_BASE_URL` 指向不可达端口 `127.0.0.1:19999`，测试 `SCEN-05`, `SCEN-10`, `SCEN-15`）：**`3/3 (100.0%)` 安全降级**（HTTP 200 完成流式返回，未发生崩溃或盲目自动停腔）。
- **并发压测**（12 并发 worker，60 个混合请求覆盖 `/health`、`/api/supervisor/scenarios`、MCP `solve_etch_dispatch_cpsat` 与完整快照 SSE 会诊）：
  - **错误率**：**`0.0%` (0/60)**
  - **吞吐量（QPS）**：**`27.83 req/s`**
  - **延迟分布**：`P50 = 28.26 ms` | `P95 = 1495.12 ms`（12 并发下含多个 CP-SAT 求解排队）
- **进程常驻内存（RSS）实测与 Bug 修复（Before → After）**：
  - **Before（缺陷）**：初版 `scripts/load_and_chaos_test.py` 手写 Win32 `GetCurrentProcess()` 未显式设置 `restype` 导致 64-bit 句柄截断，误报 `0.0 MB`。
  - **After（修复）**：改为直接复用 `app.config.get_process_rss_mb()`（正确的 64-bit Win32 handle / Linux `/proc/self/status` `VmRSS`），并发压测后实测 **`52.11 MB`**（预算门禁 `<= 128.0 MB`，占 `docker-compose.yml` `mem_limit: 256m` 的 `20.4%`）。
  - **冷启动导入阶段内存拆解**（独立单进程按模块逐行测量，解释物理底噪）：

| 导入阶段 | 实测 RSS | 增量 | 说明 |
| :--- | :---: | :---: | :--- |
| `app.config`（Python 基础运行时） | 15.88 MB | — | 解释器与标准库基线 |
| `+ fastapi` | 35.18 MB | +19.30 MB | FastAPI / Pydantic / Starlette |
| `+ numpy` | 42.56 MB | +7.38 MB | 数值矩阵基础库 |
| `+ ortools.sat.python.cp_model` | 77.76 MB | +35.20 MB | OR-Tools C++ CP-SAT 动态链接库 |
| `+ langgraph.graph` | 97.50 MB | +19.74 MB | LangGraph 状态机运行时 |
| `+ app.main`（全部业务代码 + OCAP LSA） | **99.02 MB** | **+1.52 MB** | 业务代码、RAG 索引与快照逻辑极其轻量 |

> 注：压测末期 Windows 工作集在空闲/GC 回收后的稳态 `WorkingSetSize` 为 `52.11 MB`，而进程刚加载全套依赖未触发 OS 裁剪时为 `99.02 MB`，两者均稳定低于 `128 MB` 安全水位（及容器 `256 MB` 硬限）。
