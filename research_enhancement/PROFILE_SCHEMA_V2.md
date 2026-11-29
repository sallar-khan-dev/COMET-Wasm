# COMET-Wasm V2 Profile Schema

## Production backends

- wasmtime
- docker

Native execution is used exclusively for attribution.

## Profile structure

profiles[model][backend]

### memory_by_tenant

Indexed by physical tenant count.

Fields:
- mean_mib
- ci95_relative_pct
- precision_ok

Memory scope: application PSS, including common ingress.
Identifiable Docker helper overhead is recorded separately.

### tenant_conditioned_serving

Indexed by physical tenant count and offered RPS.

Fields:
- p95_ms
- p95_precision_ok
- p95_ci95_halfwidth_ms
- completion_rate
- error_rate
- correctness_pass
- precision_ok
- lost_requests
- repetitions
- request_path
- request_path_status
- request_path_scope
- source

### compute

Fields:
- native_kernel
- wasmtime_typed_guest_call
- wasmtime_to_native_ratio
- scope

Native kernel timing is not Docker kernel timing.

### request_path

Measured components:
- isolated_execution_ns
- gateway_outside_inference_ns
- inference_nonexecution_ns
- nonexecution_total_ns
- request_total_ns
- adapter_roundtrip_ns
- scheduling_delay_ns
- latency_from_dispatch_ns
- latency_from_schedule_ns

Statistical precision and coverage flags are retained.

### interpolation

Fields:
- method
- extrapolation
- p95_correction_factor
- scope
- validation_conditions
- independent_corrected_validation
- source

Piecewise linear interpolation is restricted to
characterised operating ranges.

The empirical RF100 P95 correction factor is specific
to RF100 development measurements.

### Sustainable capacity

Highest evaluated offered-rate anchor satisfying
the selected P95 SLA, correctness, error and
completion constraints for the tenant regime.

At interpolated tenant counts, capacity is estimated
rather than directly measured.

### Admission policy

1. Evaluate memory feasibility.
2. Evaluate P95 SLA feasibility.
3. Evaluate sustainable load.
4. Evaluate correctness, errors and completion.
5. Among feasible backends select minimum memory.
6. Break ties using estimated P95, then backend name.
7. Cache the selected tenant route.

No weighted scoring or live migration.

### Compute-aware explanation

Measured execution and nonexecution components
explain the backend service-cost boundary.

Mean service decomposition is not end-to-end P95.

### Statistical precision

- Confidence level: 95%.
- Relative precision target: 2.5%.
- Preserve all measured precision failures.
- Precision limitations must be disclosed.

### Current limitations

RF100 currently has integrated tenant-conditioned
serving anchors and calibrated interpolation.

Other imported profiles contain partial evidence.

Application PSS does not represent total system memory.

Live functional integration does not establish
performance or mixed-tenant feasibility.

Status: development schema; final freeze pending.
