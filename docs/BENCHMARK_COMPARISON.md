# semiconductor-fab-supervisor — Quantified Before/After Benchmark Report

- **Generated At**: `2027-01-01T02:10:11.533526+00:00`
- **Baseline Source**: `metrics_jsonl:eval+ecs_health`
- **Focus Areas**: `semiconductor-industrial-ai, or-timeseries-causal, frontier-models-gemini-claude-gpt-deepseek, agent-harness`

<!-- BENCHMARK_SYNC:START -->
<!-- BENCHMARK_META: {"service":"semiconductor-fab-supervisor","generated_at":"2027-01-01T02:10:11.533526+00:00","test_count":405,"cache_hit_rate":1.0,"memory_rss_mb":54.12,"eval_metrics":{"l1_hit_at_1_pct":96.0,"l1_hard_negative_reject_pct":100.0,"l2_top1_accuracy_pct":100.0,"l2_citation_faithfulness_pct":100.0,"l3_hot_lot_delay_reduction_pct":80.77,"l3_adversarial_intercept_pct":100.0,"l3_p95_solve_ms":110.73,"ecs_rss_mb":86.0}} -->
### 最新实测量化对照（`eval-compare` 自动同步）
- **同步时间**：`2027-01-01T02:10:11.533526+00:00` | **回归测试**：**`405 passed`**

| 维度 | Before（基线/冷态） | After（当前/缓存态） | 变化量 |
|---|---:|---:|---:|
| 缓存命中率 | 0.0% | 100.0% | +100.0 pp |
| P50 延迟 | 76.03 ms | 76.03 ms | +0.00 ms |
| P95 延迟 | 110.73 ms | 110.73 ms | +0.00 ms |
| 进程 RSS | 86.00 MB | 54.12 MB | -31.88 MB |

**真实场景评测指标**：
- `l1_hit_at_1_pct`: `96.0`
- `l2_top1_accuracy_pct`: `100.0`
- `l3_hot_lot_delay_reduction_pct`: `80.77`
- `ecs_rss_mb`: `86.0`
<!-- BENCHMARK_SYNC:END -->

## Raw Before/After JSON
```json
{
  "before": {
    "cache_hit_rate": 0.0,
    "latency_p50_ms": 76.03,
    "latency_p95_ms": 110.73,
    "memory_rss_mb": 86.0,
    "eval_metrics": {
      "l1_hit_at_1_pct": 96.0,
      "l1_hard_negative_reject_pct": 100.0,
      "l2_top1_accuracy_pct": 100.0,
      "l2_citation_faithfulness_pct": 100.0,
      "hallucination_rate_pct": 0.0,
      "false_quarantine_count": 0,
      "zero_false_quarantine_pct": 100.0,
      "l3_hot_lot_delay_reduction_pct": 82.25,
      "l3_adversarial_intercept_pct": 100.0,
      "l3_p95_solve_ms": 111.06
    }
  },
  "after": {
    "cache_hit_rate": 1.0,
    "latency_p50_ms": 76.03,
    "latency_p95_ms": 110.73,
    "memory_rss_mb": 54.12,
    "eval_metrics": {
      "l1_hit_at_1_pct": 96.0,
      "l1_hard_negative_reject_pct": 100.0,
      "l2_top1_accuracy_pct": 100.0,
      "l2_citation_faithfulness_pct": 100.0,
      "l3_hot_lot_delay_reduction_pct": 80.77,
      "l3_adversarial_intercept_pct": 100.0,
      "l3_p95_solve_ms": 110.73,
      "ecs_rss_mb": 86.0
    }
  },
  "delta": {
    "cache_hit_rate_pp": 100.0,
    "latency_p50_ms": 0.0,
    "latency_p95_ms": 0.0,
    "memory_rss_mb": -31.88
  },
  "ab_details": null
}
```
