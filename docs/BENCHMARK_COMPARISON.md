# semiconductor-fab-supervisor — Quantified Before/After Benchmark Report

- **Generated At**: `2027-01-02T00:15:28.905095+00:00`
- **Baseline Source**: `metrics_jsonl:eval_compare`
- **Focus Areas**: `semiconductor-industrial-ai, or-timeseries-causal, frontier-models-gemini-claude-gpt-deepseek, agent-harness`

<!-- BENCHMARK_SYNC:START -->
<!-- BENCHMARK_META: {"service":"semiconductor-fab-supervisor","generated_at":"2027-01-02T00:15:28.905095+00:00","test_count":442,"cache_hit_rate":1.0,"memory_rss_mb":57.78,"eval_metrics":{"l1_hit_at_1_pct":96.0,"l1_hard_negative_reject_pct":100.0,"l2_top1_accuracy_pct":100.0,"l2_citation_faithfulness_pct":100.0,"l3_hot_lot_delay_reduction_pct":82.47,"l3_adversarial_intercept_pct":100.0,"l3_p95_solve_ms":110.16,"ecs_rss_mb":86.0}} -->
### 最新实测量化对照（`eval-compare` 自动同步）
- **同步时间**：`2027-01-02T00:15:28.905095+00:00` | **回归测试**：**`442 passed`**

| 维度 | Before（基线/冷态） | After（当前/缓存态） | 变化量 |
|---|---:|---:|---:|
| 缓存命中率 | 100.0% | 100.0% | +0.0 pp |
| P50 延迟 | 74.53 ms | 75.03 ms | +0.50 ms |
| P95 延迟 | 109.93 ms | 110.16 ms | +0.23 ms |
| 进程 RSS | 57.83 MB | 57.78 MB | -0.05 MB |

**真实场景评测指标**：
- `l1_hit_at_1_pct`: `96.0`
- `l2_top1_accuracy_pct`: `100.0`
- `l3_hot_lot_delay_reduction_pct`: `82.47`
- `ecs_rss_mb`: `86.0`
<!-- BENCHMARK_SYNC:END -->

## Raw Before/After JSON
```json
{
  "before": {
    "cache_hit_rate": 1.0,
    "latency_p50_ms": 74.53,
    "latency_p95_ms": 109.93,
    "memory_rss_mb": 57.83,
    "eval_metrics": {
      "l1_hit_at_1_pct": 96.0,
      "l1_hard_negative_reject_pct": 100.0,
      "l2_top1_accuracy_pct": 100.0,
      "l2_citation_faithfulness_pct": 100.0,
      "l3_hot_lot_delay_reduction_pct": 80.77,
      "l3_adversarial_intercept_pct": 100.0,
      "l3_p95_solve_ms": 109.93,
      "ecs_rss_mb": 86.0
    }
  },
  "after": {
    "cache_hit_rate": 1.0,
    "latency_p50_ms": 75.03,
    "latency_p95_ms": 110.16,
    "memory_rss_mb": 57.78,
    "eval_metrics": {
      "l1_hit_at_1_pct": 96.0,
      "l1_hard_negative_reject_pct": 100.0,
      "l2_top1_accuracy_pct": 100.0,
      "l2_citation_faithfulness_pct": 100.0,
      "l3_hot_lot_delay_reduction_pct": 82.47,
      "l3_adversarial_intercept_pct": 100.0,
      "l3_p95_solve_ms": 110.16,
      "ecs_rss_mb": 86.0
    }
  },
  "delta": {
    "cache_hit_rate_pp": 0.0,
    "latency_p50_ms": 0.5,
    "latency_p95_ms": 0.23,
    "memory_rss_mb": -0.05
  },
  "ab_details": null
}
```
