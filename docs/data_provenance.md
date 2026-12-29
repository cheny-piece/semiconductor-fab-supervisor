# Fab AI 耦合故障注入与数据来源参考说明（Data Provenance & Methodology）

> 本文档完整记录 `Fab AI 多智能体协同平台`（YMS 良率台 + FDC 波形台 + 总控仲裁与排程）所依托的 **4 份公开权威基准与论文出处**，以及「可控三系统联动故障注入实验台」的半实物数字孪生生成规范与防作弊边界。

---

## 1. 为什么采用「公开真实信号 + 正向因果仿真」？

真实晶圆厂的 **MES 过站履历 + YMS 良率晶圆图 + FDC 机台传感器波形** 跨库关联数据属于晶圆厂最高机密，全球目前没有任何公开数据集同时包含三者。

因此，本平台遵循半导体工业界与学术界（*IEEE Transactions on Semiconductor Manufacturing*、*Winter Simulation Conference*）通行的**半实物数字孪生（Hybrid Digital Twin）**评测范式：
- **底层感知信号 100% 源自公开真实晶圆厂数据**（台积电 WM-811K 晶圆图 + 德州仪器 LAM 9600 刻蚀机实测波形）；
- **跨系统业务关联与排产队列**遵循 Intel 联合发布的 **SMT2020** 排产标准与 **路由混杂盲测范式**正向生成；
- **系统架构与数据源完全解耦**（A2A + FastMCP + 只读 SQL），接入真实晶圆厂只读视图后，仲裁与排程核心无需改动。

---

## 2. 四层数据来源与公开参考对照表

### ① 晶圆空间缺陷图与复合缺陷（YMS 良率台）
- **权威出处**：
  - **WM-811K / LSWMD**：Ming-Ju Wu, Jyh-Shing R. Jang, Jui-Long Chen, *"Wafer Map Failure Pattern Recognition and Similarity Ranking for Large-Scale Data Sets,"* **IEEE Transactions on Semiconductor Manufacturing**, vol. 28, no. 1, pp. 1–12, 2015.
    - 公开数据页：https://www.kaggle.com/datasets/qingyi/wm-811k-wafer-map
    - IEEE DOI：https://doi.org/10.1109/TSM.2014.2377614
  - **MixedWM38**：J. Wang, C. Xu, Z. Yang, J. Zhang, X. Li, *"Deformable Convolutional Networks for Efficient Mixed-type Wafer Defect Pattern Recognition,"* **IEEE Transactions on Semiconductor Manufacturing**, vol. 34, no. 1, pp. 51–62, 2021 (online 2020).
    - 开源仓库：https://github.com/Junliangwangdhu/WaferMap
    - IEEE DOI：https://doi.org/10.1109/TSM.2020.3020985
- **本平台实现口径**：
  - 单缺陷晶圆图直接从 WM-811K 测试集抽样（记录真实样本索引 `wm811k_sample_idx`）；
  - 双源复合缺陷（如 `Edge-Ring + Scratch`）严格遵循 **MixedWM38** 空间叠加（Superposition）范式，将两张真实单缺陷晶圆图叠合，绝不手画几何假图。

### ② 刻蚀机 72 维传感器波形与早期微弱漂移（FDC 波形台）
- **权威出处**：
  - **LAM 9600 Metal Etch Benchmark**：B. M. Wise, N. B. Gallagher, S. W. Butler, D. D. White, G. G. Barna, *"A comparison of principal component analysis, multiway principal component analysis, trilinear decomposition and parallel factor analysis for fault detection in a semiconductor etch process,"* **Journal of Chemometrics**, vol. 13, pp. 379–396, 1999（德州仪器 TI 在真实 LAM 9600 等离子体刻蚀机上录制，共 108 片正常片 + 21 片人为注入已知物理故障片）。
    - 官方数据归档：https://eigenvector.com/resources/data-sets/ （*Semiconductor metal etch, including known faults*）
    - 公开分析参考：https://github.com/maitreyo18/Plasma-Etch-Monitoring-and-Root-Cause-Analysis
- **本平台实现口径**：
  - 绝不手画正弦波或人工直线。新注入的 FDC 波形通过对同实验组（`l29`/`l31`/`l33`）的**真实正常片** $W_{\text{normal}}(t)$ 与**真实故障片** $W_{\text{fault}}(t)$ 做步序对齐后的物理幅值混合（Magnitude Scaling / Morphing）生成：
    $$W_{\text{sim}}(t) = W_{\text{normal}}(t) + \alpha \cdot \big(W_{\text{fault}}(t) - W_{\text{normal}}(t)\big) + \varepsilon_{\text{noise}}$$
  - 保留真实刻蚀步序（Step 切换、等离子体启辉瞬态、多传感器物理耦合），通过调节系数 $\alpha$ 构造亚阈值早期漂移（`3.7σ~4.8σ`）或强物理故障（`6.5σ~9.5σ`），并在溯源卡中完整披露 `source_normal_wafer`、`source_fault_wafer`、`alpha` 与 `matrix_sha256`。

### ③ 机台资质矩阵、换线清洗与 Q-Time 排产队列（总控排程）
- **权威出处**：
  - **SMT2020 Testbed**：D. Kopp, M. Hassoun, A. A. Kalir, L. Mönch, *"SMT2020—A Semiconductor Manufacturing Testbed,"* **IEEE Transactions on Semiconductor Manufacturing / Winter Simulation Conference**, 2020（Intel 与德国哈根大学联合发布）。
    - 官方模型下载：https://p2schedgen.fernuni-hagen.de/index.php/downloads/simulation
    - GitHub 排程基准：https://github.com/prosysscience/FJSP-SMT2020
- **本平台实现口径**：
  - 多腔室机台群（`ETCH-01`~`ETCH-03` × `CH-A/B`）、专腔工艺资质硬矩阵（Qualification Hard Matrix）、顺序相关换线清洗（Seasoning/Setup）以及防氧化限时死线 **CQT（Critical Queue Time）** 与 OHT 跨机搬运约束均对标 SMT2020 建模规范。

### ④ MES 过站路由混杂与隐藏真值盲测（三系统耦合）
- **权威出处**：
  - **半导体过站轨迹根因定位与路由混杂评测范式**：如 IBM Research 论文 K. Miyaguchi, M. Joko, R. Sheraw, T. Idé, *"Wafer Defect Root Cause Analysis with Partial Trajectory Regression,"* arXiv:2507.20357, 2025.
    - arXiv 原文：https://arxiv.org/abs/2507.20357
- **本平台实现口径**：
  - 先选定隐藏真凶腔室与物理机理模板，再正向生成 25 片晶圆的 MES 过站路线（在 Conflict-A 混杂陷阱中刻意让约 80% 受害晶圆同步经过无辜的冤大头腔室）、WAT 电性偏移、PM 履历及过去 24h 受波及在制批次；
  - 写入 YMS 与 FDC 沙箱的原始表中**严禁携带任何 `ground_truth`、`conflict_type` 或 `is_root` 作弊标签**；
  - 总控强制走 **`Live` 跨进程 A2A 联调**完成盲破案后，再从总控侧密封账本中开封真值进行自动化对账，并支持一键打包下载本次注入的原始晶圆 CSV、72 维传感器 CSV 与 MES 过站 CSV 供第三方独立验算。

---

## 3. 六类受物理约束的故障模板（Physical Coupling Matrix）

| 模板 ID | 中文名称 | 真凶工序与腔室 | 晶圆缺陷图谱（WM-811K） | FDC 波形物理混合（LAM 9600） | 期望系统行为 |
|---|---|---|---|---|---|
| `rf_single_root` | 单腔射频/聚焦环故障 | 刻蚀 `ETCH_MAIN`（可选 6 腔） | `Edge-Ring` 真实图 | `rf_power` 故障片强混合（`α ≈ 0.85~1.15`） | 锁定真凶刻蚀腔并重排止损 |
| `vacuum_single_root` | 单腔真空/节流阀故障 | 刻蚀 `ETCH_MAIN`（可选 6 腔） | `Center` / `Donut` 真实图 | `vacuum_pressure` 故障片强混合（`α ≈ 0.85~1.15`） | 锁定真凶刻蚀腔并重排止损 |
| `conflict_a_confounder` | 混杂假阳性陷阱（Conflict-A） | 非刻蚀 `CMP-01:PLATEN-2` + 冤大头刻蚀腔 | `Scratch` 真实图 | 冤大头刻蚀腔配**真实正常片（`α = 0.0`）** | 证伪冤大头刻蚀腔、**零误停好腔**，锁定 CMP |
| `conflict_b_subthreshold` | 亚阈值早期漂移（Conflict-B） | 刻蚀 `ETCH_MAIN`（可选 6 腔） | `Edge-Ring` 真实图 | 真实故障片中度混合（`α ≈ 0.45~0.58`，`max\|Z\| ∈ [3.7, 4.9]`） | 默认 5.5σ 漏检，触发二轮 3.5σ 降阈捕获真凶 |
| `conflict_c_composite` | 双源复合缺陷（Conflict-C） | 主刻蚀腔 + 次 `CMP-01:PLATEN-2` | **MixedWM38 叠加 `Edge-Ring + Scratch`** | 刻蚀腔故障片强混合 + CMP 路由共性 | 拆解双根因、合并过去账双源爆炸半径 |
| `abstain_weak_noise` | 弱噪声边界反例（诚实弃权） | 无明确单根因 | `Random` 稀疏散点 | 真实正常片（`α = 0.0`） | 置信度 `< 0.65` 诚实弃权，严禁盲目停腔 |

---

## 4. 沙箱安全与防污染护栏

1. **三端独立沙箱**：YMS 使用独立 `data/yms_sim_sandbox.duckdb`（绝不触碰主库 `yms_analytics.duckdb`）；FDC 使用独立 `data/sim_wafers.npz`（绝不污染 129 片参考基线窗）；总控使用 `sim_scenarios` 表与 `incidents.is_simulated=1` 隔离标记。
2. **内存与数量上限**：最多同时保留 **5 个 `SIM-*` 仿真批次**（超出自动淘汰最旧批次），三服务合计新增内存 `< 4 MB`，满足 2GB ECS 长期稳态运行。
3. **正式记忆零污染与并发串行保护**：仿真工单无论签批或驳回均严格沙箱隔离，绝不写入正式长期案例记忆库（`verified_arbitration_cases`）或正式避坑库（`pitfall_cases`）；并发注入/补偿回滚/重置按 `(event_loop, db_path)` 作用域加 `asyncio.Lock` 串行保护杜绝误清同胞数据，并支持 RBAC 受控的一键全链路清空（`DELETE /api/sim/reset`，严格限定沙箱作用域并在 `DEMO_PROTECT_DELETE=1` 下 100% 保护正式数据）。
4. **盲盒零剧透与拆封防错配**：随机盲盒模式（`blind_sealed=true`）生成中性无剧透 FDC 晶圆编号 `sim_<hex>_w1`（绝不暴露 `_conf`/`_root` 题型后缀），`GET /api/sim/scenarios` 自动隐藏真值元信息，未完成任意 Live 仲裁前下载 `bundle.zip` 返回 `403 blind_box_sealed`，且 `GET /api/sim/scenarios/{sim_id}/grade/{incident_id}` 强制校验工单归属匹配（跨场景错配返 `422 sim_incident_mismatch`）。
