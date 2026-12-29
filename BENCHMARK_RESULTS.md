# TraceWeir paired benchmark

120 measured pairs per workload after four warm-up pairs. Each row counts a complete workflow.

| Workload | Mode | Catch | Completion | p50 ms | p99 ms | Tokens total |
|---|---|---:|---:|---:|---:|---:|
| Edit loop | baseline | 0.0% | 0.0% | 0.688 | 1.440 | 27988 |
| Edit loop | guarded | 100.0% | 100.0% | 1.091 | 2.710 | 4308 |
| Lost update | baseline | 0.0% | 0.0% | 0.489 | 0.879 | 2400 |
| Lost update | guarded | 100.0% | 100.0% | 3.980 | 6.966 | 4800 |
| Invalid cascade | baseline | 0.0% | 0.0% | 0.424 | 0.622 | 11484 |
| Invalid cascade | guarded | 100.0% | 0.0% | 1.792 | 2.379 | 1800 |
| Clean control | baseline | n/a | 100.0% | 0.414 | 0.716 | 1800 |
| Clean control | guarded | n/a | 100.0% | 2.381 | 3.103 | 1800 |

| Workload | Added p50 ms | Added p99 ms | Token reduction |
|---|---:|---:|---:|
| Edit loop | +0.403 | +1.270 | 84.6% |
| Lost update | +3.490 | +6.087 | -100.0% |
| Invalid cascade | +1.369 | +1.758 | 84.3% |
| Clean control | +1.967 | +2.387 | 0.0% |

Nearest-rank quantiles. Deltas compare corresponding quantiles, not paired difference quantiles.
Tokens count serialized tool replies and error notices with cl100k_base. Negative reduction means more tokens.
No model calls, wall-clock network waits or billed-token estimates. Inputs are synthetic and deterministic.
The guarded path includes journal writes and verified readback in memory. The baseline applies raw patches in layer order.
The invalid cascade requires a valid publish with the review flag unchanged. Both paths fail that completion predicate.
See [raw trials](benchmarks/raw_metrics.json) and [method](WHITEPAPER.md).
