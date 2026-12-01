# COMET-Wasm V2: Final Experimental Report

## Homogeneous held-out evaluation

- 24 conditions and 833 serving repetitions.
- 480 separate memory recovery repetitions.
- Memory precision accepted: 24/24.
- Inference correctness passed: 24/24.

## Policy comparison

| Policy | Accuracy (%) | SLA violations | Memory violations | Latency regret (%) |
|---|---:|---:|---:|---:|
| Wasmtime-only | 20.37 | 66 | 57 | 0.0 |
| Docker-only | 6.48 | 87 | 66 | 15.61275582331008 |
| Best-static | 20.37 | 66 | 57 | 0.0 |
| COMET | 83.33 | 17 | 2 | 1.837682902989235 |
| Oracle | 100.00 | 0 | 0 | 1.637636940282137 |

## Mixed-tenant evaluation

- 20 independent campaign repetitions.
- 60 experimental phases.
- 100% request completion.
- All 12 reported precision metrics accepted.
- No tenant migration.

| Phase | Admitted | Rejected | Memory violations | SLA violations |
|---|---:|---:|---:|---:|
| 1 | 60 | 0 | 0 | 0 |
| 2 | 60 | 0 | 0 | 0 |
| 3 | 35 | 25 | 20 | 0 |

## Ablation study

| Variant | Accuracy (%) | SLA violations | Memory violations | Changed decisions |
|---|---:|---:|---:|---:|
| Full COMET | 83.33 | 17 | 2 | 0 |
| no_compute_service_cost | 83.33 | 17 | 2 | 0 |
| no_memory_density | 69.44 | 25 | 15 | 16 |
| no_interpolation_correction | 83.33 | 17 | 2 | 0 |

## Scientific limitations

- Compute/service-cost decomposition is explanatory, not an independent backend-selection criterion.
- Removing compute attribution changed zero decisions.
- Removing the P95 interpolation correction changed zero decisions in the tested scenarios.
- The interpolation ablation retains load-conditioned profiles.
- Ablation definitions were implemented after held-out results became available.
- The mixed-model campaign selected Wasmtime only.
- All 20 constrained phase-3 repetitions violated the application memory budget.
- Memory estimates use resident application PSS, not peak or complete system memory.
- Held-out memory measurements were recovered in a separate matched-condition campaign.
- Six of 24 held-out serving conditions did not satisfy all statistical precision requirements.
- Three of 24 held-out conditions did not satisfy P95 statistical precision.
- Policy comparisons and ablations are deterministic replays against measured backend observations.
- Regret is conditional on feasible admissions.
- Best-static and Wasmtime-only select the same backend in the held-out scenarios.
- Unconditional baseline admissions differ from COMET's selective admission policy.
- The mixed P95 metric is the mean of per-tenant P95 measurements, not pooled P95.
- Mixed goodput uses nominal measurement duration.
- The tested workload scaling did not establish an empirical compute-driven crossover.
- Experimental execution is not equivalent to formal supervisor acceptance.

## Conclusion

The strongest demonstrated contribution of COMET-Wasm is density-aware memory estimation combined with constraint-aware backend selection and admission.

Compute decomposition provides explanatory evidence but does not independently improve admission decisions in the current scheduler implementation.

Formal supervisor review remains required.
