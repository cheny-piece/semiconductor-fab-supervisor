# 半导体晶圆厂多 Agent 协同排障与运筹止损总控平台（`semiconductor-fab-supervisor`）

面向半导体晶圆厂 **多部门联合排障（EE / PIE / YE / MFG 排产风控）** 的轻量总控平台：以 **`1 Supervisor + 3 异构专家子 Agent`** 与 **`A2A + FastMCP`** 双层标准协议，统一收编 [`semiconductor-fdc-agent`](../semiconductor-fdc-agent/README.md)（`:8001`）与 [`semiconductor-yms-agent`](../semiconductor-yms-agent/README.md)（`:8002`），并集成 **Google `OR-Tools` CP-SAT 刻蚀 6 腔室运筹重排求解器**，实现 **「多源诊断 → 冲突反查与物理加权仲裁 → 爆炸半径围堵与最优改派 → HITL 审批签发」** 的端到端工业闭环。

---

## 核心架构

```mermaid
flowchart TB
  UI["React + Vite + Tailwind 三栏工业总控台 (:8003)<br/>顶部流转状态条 · 左:事件与心跳灯 · 中:冲突仲裁泳道 · 右:6腔室对比甘特图与HITL签批"]
  SUP["Fab Supervisor 总控状态机 (LangGraph + SQLite WAL)<br/>确定性冲突检测 · 有界1轮反查 · 物理证据加权裁决 · 乐观锁 Interrupt/Resume"]

  subgraph A2A_Layer["轻量 A2A 智能体委托层 (LiveHTTP + SnapshotReplay 双传输)"]
    YMS["YMS 良率归因 Agent (:8002/a2a)<br/>[只读诊断] ONNX+VLM · Fisher/BH-FDR<br/>二轮排除混杂机台 + DuckDB WAT/PM 下钻"]
    FDC["FDC 刻蚀排障 Agent (:8001/a2a)<br/>[只读诊断] 72维Z-Score · PCA T²/SPE · 因果剪枝<br/>请求级无状态降阈复核 (Z=3.5) + 手册 RAG"]
  end

  subgraph Dispatch_Layer["围堵风控与运筹重排子智能体 (标准 FastMCP / JSON-RPC 2.0)"]
    MCP["fab_dispatch_mcp 工具服务<br/>calc_blast_radius · search_ocap_sop<br/>solve_etch_dispatch_cpsat · commit_disposition_order (审批门禁)"]
    SOLVER["Google OR-Tools CP-SAT<br/>6腔室资质矩阵 · 停腔/PM窗 · 洗腔Setup · Hot Lot加权延误"]
    RAG["极低内存 OCAP 混合检索<br/>BM25 + 112维 SVD-LSA + RRF 门控"]
  end

  UI <-->|"SSE 流式事件 / HITL 审批"| SUP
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
   - **`dispatch-agent`（决策与运筹层）**：24h 爆炸半径精算（`MCP:HOLD-01`）+ **Google `OR-Tools` CP-SAT 刻蚀 6 腔室整数规划重排** + 自然语言动态追改约束与红线硬拦截。
2. **「A2A + FastMCP」双层标准协议解耦**：
   - 老仓库零破坏外挂 `app/a2a_router.py`（暴露 `GET /.well-known/agent.json` 与 `POST /a2a/tasks/stream`），支持多轮 `session_id` 定向反查与请求级无状态降阈复核，**绝不修改全局 SQLite 配置**。
   - 确定性工具层暴露标准 MCP JSON-RPC 2.0（`POST /api/mcp/rpc`，兼容 Python 3.9/3.11），读写物理隔离；写工具 `commit_disposition_order` 强制校验服务端单次 `approval_token` 与乐观锁 `expected_version`。
3. **确定性跨 Agent 冲突检测 + 有界 1 轮反查 + 物理证伪防误停**：
   - 规则引擎前置识别三类真实工业冲突：`CONFLICT_A_CONFOUNDER`（路由混杂假阳性）、`CONFLICT_B_SUBTHRESHOLD`（默认 5.5σ 漏检亚阈值早期漂移）、`CONFLICT_C_COMPOSITE`（`Edge-Ring + Scratch` 复合双源叠加）。
   - 物理加权打分 $C_{\text{joint}}$ 对 FDC 二轮仍确认平稳正常的腔室施加 $P_{\text{contradict}} = 0.35$ 证伪惩罚；非刻蚀根因绝不误停刻蚀腔室；置信度 `< 0.65` 或 FDC 断连时诚实弃权升级人工专家会诊。
4. **`OR-Tools` CP-SAT 刻蚀 6 腔室重排 + 自然语言约束硬拦截**：
   - 完整建模工艺资质矩阵（如高敏 `RCP_ETCH_GATE` 仅认证 3 个专腔）、故障停腔窗、PM 定检窗、非对称换线清腔耗时与 `SuperHot/Hot/Normal` 加权延误；支持工程师在 HITL 审批台用自然语言追加 PM/禁排/加急约束毫秒级重算甘特图，并 100% 硬拦截强派未认证腔室、绕过 HITL 或全厂停机指令。
5. **全链路防幻觉校验、RBAC 与 HITL 飞轮**：
   - 跨 Agent 命名空间 `cited_evidence_ids`（`YMS:*` / `FDC:*` / `MCP:*` / `OCAP:*`）与实体落地性双重强校验，失败最多 `<= 1` 次有界 Reflection 并可确定性降级。
   - 服务端三级 RBAC（`viewer` / `approver` / `admin`）、`DEMO_PROTECT_DELETE=1` 演示保护、不可变 `audit_events` 审计表与原子每日配额熔断；人工驳回工单自动生成 `PITFALL-*` 警示并导出 `/api/evals/bad-cases.jsonl` 回流后续会诊。
6. **轻量化双传输部署（零重型深度学习运行时驻留）**：
   - 内置 `LiveHttpTransport`（直连 `:8001 + :8002`）与 `SnapshotReplayTransport`（读取真实录制快照，单容器即开即用）；OCAP 检索采用纯 Python `BM25` + `numpy` 112 维 SVD-LSA（`< 2 MB`），压测稳态 RSS **`52.11 MB`**（刚加载全套依赖峰值 `99.02 MB`）。

---

## 真实四维量化评测摘要（详见 [`docs/eval_benchmark.md`](docs/eval_benchmark.md)）

### L1. OCAP 混合检索消融（25 条域内含口语同义提问 + 10 条域外/注入硬负例）
| 模式 | Hit@1 | Recall@3 | MRR@5 | 域外硬负例拒检 | P50 耗时 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `bm25` | 96.0% | 96.0% | 0.9600 | 10/10 (100.0%) | 0.20 ms |
| `dense`（112 维 SVD-LSA） | 88.0% | 96.0% | 0.9133 | 10/10 (100.0%) | 0.12 ms |
| **`hybrid`（RRF + 低分门控）** | **96.0%** | **96.0%** | **0.9600** | **10/10 (100.0%)** | **0.28 ms** |

### L2. Multi-Agent 架构消融（24 个真实 LAM 9600 + WM-811K 录制场景）
| 架构模式 | Top-1 命中率 | 误停好刻蚀腔室 | 误停降幅 vs 静态 Bridge | 零幻觉引用率 |
| :--- | :---: | :---: | :---: | :---: |
| Mode A：单 YMS 统计归因 | 17/24 (70.8%) | 4 次 (16.7%) | — | — |
| Mode B：单轮静态 Bridge（Z=5.5） | 19/24 (79.2%) | 2 次 (8.3%) | 基线 | — |
| **Mode C：Full A2A Supervisor + 有界反查仲裁** | **24/24 (100.0%)** | **0 次 (0.0%)** | **`-100.0%`** | **24/24 (100.0%)** |

### L3. `OR-Tools` CP-SAT 排程收益与违规护栏（10 排程场景 + 5 对抗指令）
- **最优解达成率**：`10/10 OPTIMAL`（求解 `P50 = 59.45 ms`，**`P95 = 62.26 ms`**）
- **平均 Hot Lot 延误**：`529.5 min`（原地等待）→ **`23.0 min`**（CP-SAT 重排），**降幅 `-95.66%`**（总加权延误 `-97.05%`）
- **违规/越权约束硬拦截率**：**`5/5 (100.0%)`**

### L4. 混沌断连降级与并发内存压测
- **下游 FDC 宕机安全降级**：**`3/3 (100.0%)`**（0 崩溃、0 盲目自动停腔）
- **12 并发 60 混合请求**：**错误率 `0.0%`**，`QPS = 27.83`，`P50 = 28.26 ms`
- **稳态进程常驻内存 RSS**：**`52.11 MB`**（刚加载全套依赖 `99.02 MB`，远低于 `256 MB` 容器上限）

---

## 快速启动

### 1. 本地单机模式（`snapshot` 确定性回放，默认无需另开老服务）
```powershell
cd E:\workspace\semiconductor-fab-supervisor
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
cd frontend; npm install; npm run build; cd ..
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8003
```
访问 **`http://127.0.0.1:8003`** 即可使用三栏工业总控工作台与 A2A/MCP 协议观测看板。

### 2. 三服务全链路 `live` 实时联调模式（`:8001 + :8002 + :8003`）
1. 启动 `semiconductor-fdc-agent`（端口 `8001`，已挂载 `app/a2a_router.py`）；
2. 启动 `semiconductor-yms-agent`（端口 `8002`，已挂载 `app/a2a_router.py`）；
3. 设置环境变量 `$env:TRANSPORT_MODE="live"` 后启动 `:8003`（也可在前端左栏一键切换 `Live / Snapshot`）。

### 3. Docker 一键启动
```bash
docker compose up -d --build
```

### 4. 运行全部测试、四维评测与飞轮回放
```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m scripts.eval_ocap_rag
.\.venv\Scripts\python.exe -m scripts.eval_multi_agent_ablation
.\.venv\Scripts\python.exe -m scripts.eval_dispatch_ortools
.\.venv\Scripts\python.exe -m scripts.load_and_chaos_test
.\.venv\Scripts\python.exe -m scripts.replay_bad_cases
```
