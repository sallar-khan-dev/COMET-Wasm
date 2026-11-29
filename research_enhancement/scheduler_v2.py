"""COMET-Wasm V2: constraint-first admission-time backend selection.

Profile schema:
    profiles[model][backend] = {
        "memory_by_tenant": {
            physical_tenant_count: {
                "mean_mib": float,
                "precision_ok": bool
            }
        },
        "tenant_conditioned_serving": {
            physical_tenant_count: {
                offered_rps: {
                    "p95_ms": float,
                    "completion_rate": float,
                    "error_rate": float,
                    "correctness_pass": bool,
                    "precision_ok": bool,
                    "request_path": dict
                }
            }
        },
        "compute": {
            "native_kernel": dict,
            "wasmtime_typed_guest_call": dict,
            "wasmtime_to_native_ratio": float
        }
    }

RF100 serving interpolation uses an empirical P95 correction.
Precision limitations propagate from contributing anchors.
No correction is assumed for other models.

Native execution is attribution only.
No extrapolation, weighted scores or migration.
"""

from dataclasses import dataclass
from bisect import bisect_right
import math


class UnsupportedOperatingPoint(ValueError):
    pass


@dataclass(frozen=True)
class Estimate:
    memory_mib: float
    p95_ms: float
    capacity_rps: float
    error_rate: float
    completion_rate: float
    compute_ratio: float
    native_kernel_ns: float
    wasmtime_kernel_ns: float
    request_path_ns: float


def interpolate(anchors, x, *, log_x=False):
    pts = sorted(
        (float(k), float(v))
        for k, v in anchors.items()
    )

    if (
        not pts
        or x < pts[0][0]
        or x > pts[-1][0]
    ):
        raise UnsupportedOperatingPoint(
            "Outside measured range"
        )

    for k, v in pts:
        if x == k:
            return v

    i = bisect_right([a for a, _ in pts], x)
    x0, y0 = pts[i-1]
    x1, y1 = pts[i]

    if log_x:
        if min(x, x0, x1) <= 0:
            raise ValueError("Invalid logarithmic load")

        x, x0, x1 = map(
            math.log2, (x, x0, x1)
        )

    return y0+(y1-y0)*(x-x0)/(x1-x0)



def exact_point(table, key):
    for k, value in table.items():
        if float(k) == float(key):
            return value

    raise UnsupportedOperatingPoint(
        f"Uncharacterised operating point: {key}"
    )


def bracket(table, x):
    keys = sorted(float(k) for k in table)

    if not keys or x < keys[0] or x > keys[-1]:
        raise UnsupportedOperatingPoint(
            "Outside measured range"
        )

    if x in keys:
        return [x]

    i = bisect_right(keys, x)
    return [keys[i-1], keys[i]]




def estimate_memory(profile, tenants):
    """Application PSS within characterised tenant range."""

    table = profile["memory_by_tenant"]
    levels = bracket(table, tenants)

    if len(levels) == 1:
        result = dict(exact_point(table, tenants))
        result["interpolated"] = False
        return result

    points = [
        exact_point(table, n)
        for n in levels
    ]

    return {
        "mean_mib": interpolate({
            n: point["mean_mib"]
            for n, point in zip(levels, points)
        }, tenants),
        "precision_ok": all(
            point["precision_ok"]
            for point in points
        ),
        "interpolated": True,
        "source_tenant_counts": levels
    }


def interpolate_request_path(keys, points, x):
    """Interpolate measured timing components without extrapolation."""
    paths = [p["request_path"] for p in points]

    common = set.intersection(*[
        set(path) for path in paths
    ])

    result = {}

    for metric in sorted(common):
        values = [path[metric] for path in paths]

        if any(v.get("mean_ns") is None for v in values):
            continue

        result[metric] = {
            "mean_ns": interpolate({
                k: v["mean_ns"]
                for k, v in zip(keys, values)
            }, x),
            "precision_ok": all(
                v.get("precision_ok", False)
                for v in values
            ),
            "coverage_ok": all(
                v.get("coverage_ok", False)
                for v in values
            ),
            "interpolated": True
        }

    return result


def interpolate_point(curve, rate):
    rates = bracket(curve, rate)

    if len(rates) == 1:
        return dict(exact_point(curve, rate))

    points = [exact_point(curve, k) for k in rates]

    result = {}

    for field in (
        "p95_ms", "error_rate", "completion_rate"
    ):
        result[field] = interpolate({
            k: v[field]
            for k, v in zip(rates, points)
        }, rate)

    for field in (
        "precision_ok",
        "correctness_pass",
        "p95_precision_ok"
    ):
        result[field] = all(
            v.get(field, False) for v in points
        )

    result["request_path"] = interpolate_request_path(
        rates, points, rate
    )
    result["interpolated"] = True

    return result


def estimate_serving(profile, tenants, rate):
    table = profile["tenant_conditioned_serving"]
    levels = bracket(table, tenants)

    points = [
        interpolate_point(exact_point(table, n), rate)
        for n in levels
    ]

    if len(levels) == 1:
        result = dict(points[0])
    else:
        result = {}

        for field in (
            "p95_ms", "error_rate", "completion_rate"
        ):
            result[field] = interpolate({
                n: v[field]
                for n, v in zip(levels, points)
            }, tenants)

        for field in (
            "precision_ok",
            "correctness_pass",
            "p95_precision_ok"
        ):
            result[field] = all(
                v.get(field, False) for v in points
            )

        result["request_path"] = interpolate_request_path(
            levels, points, tenants
        )
        result["interpolated"] = True

    interpolated = (
        len(levels) > 1
        or result.get("interpolated", False)
    )

    result["uncorrected_p95_ms"] = result["p95_ms"]

    factor = 1.0

    if interpolated:
        config = profile.get("interpolation")

        if not config:
            raise UnsupportedOperatingPoint(
                "Interpolation not characterised"
            )

        factor = config["p95_correction_factor"]

    result["p95_ms"] *= factor
    result["correction_factor"] = factor
    result["interpolated"] = interpolated

    return result


def estimate_capacity_curve(profile, tenants):
    table = profile["tenant_conditioned_serving"]
    levels = bracket(table, tenants)

    common_rates = set.intersection(*[
        {float(k) for k in exact_point(table, n)}
        for n in levels
    ])

    return {
        rate: estimate_serving(
            profile, tenants, rate
        )
        for rate in sorted(common_rates)
    }


def sustainable_capacity(curve, sla, max_error):
    """Highest measured offered rate satisfying constraints."""

    feasible = []

    for rate, point in curve.items():
        if (
            point["correctness_pass"]
            and point["p95_ms"] <= sla
            and point["error_rate"] <= max_error
            and point["completion_rate"] >= 1-max_error
        ):
            feasible.append(float(rate))

    return max(feasible, default=0.0)


def decide(
    profiles,
    model,
    offered_rps,
    tenants,
    memory_budget_mib,
    sla_p95_ms,
    *,
    max_error_rate=0.0
):
    if (
        offered_rps <= 0
        or tenants < 1
        or int(tenants) != tenants
        or memory_budget_mib <= 0
        or sla_p95_ms <= 0
        or not 0 <= max_error_rate <= 1
    ):
        raise ValueError("Invalid admission context")

    candidates = []

    for backend in ("wasmtime", "docker"):
        reasons = []
        estimate = None
        explanation = {}

        try:
            profile = profiles[model][backend]

            memory = estimate_memory(
                profile, tenants
            )

            curve = estimate_capacity_curve(
                profile, tenants
            )

            point = estimate_serving(
                profile, tenants, offered_rps
            )

            capacity = sustainable_capacity(
                curve,
                sla_p95_ms,
                max_error_rate
            )

            compute = profile["compute"]

            native = compute[
                "native_kernel"
            ]["mean_ns"]

            wasm = compute[
                "wasmtime_typed_guest_call"
            ]["mean_ns"]

            ratio = compute[
                "wasmtime_to_native_ratio"
            ]

            dispatch = point["request_path"][
                "nonexecution_total_ns"
            ]

            dispatch_ns = dispatch["mean_ns"]

            kernel_ns = (
                wasm if backend == "wasmtime"
                else native
            )

            estimate = Estimate(
                memory_mib=memory["mean_mib"],
                p95_ms=point["p95_ms"],
                capacity_rps=capacity,
                error_rate=point["error_rate"],
                completion_rate=point["completion_rate"],
                compute_ratio=ratio,
                native_kernel_ns=native,
                wasmtime_kernel_ns=wasm,
                request_path_ns=dispatch_ns
            )


            service_execution = point["request_path"][
                "isolated_execution_ns"
            ]

            service_total = point["request_path"][
                "request_total_ns"
            ]

            explanation = {
                "native_kernel_ns": native,
                "wasmtime_typed_guest_call_ns": wasm,
                "wasmtime_to_native_ratio": ratio,
                "measured_backend_execution_ns":
                    service_execution["mean_ns"],
                "nonexecution_service_ns":
                    dispatch_ns,
                "decomposed_backend_service_ns":
                    service_execution["mean_ns"] + dispatch_ns,
                "measured_backend_service_ns":
                    service_total["mean_ns"],
                "compute_precision_ok": (
                    compute["native_kernel"]["accepted"]
                    and compute[
                        "wasmtime_typed_guest_call"
                    ]["accepted"]
                ),
                "execution_precision_ok":
                    service_execution["precision_ok"],
                "dispatch_precision_ok":
                    dispatch["precision_ok"],
                "timing_coverage_ok": (
                    service_execution["coverage_ok"]
                    and dispatch["coverage_ok"]
                    and service_total["coverage_ok"]
                ),
                "uncorrected_p95_ms":
                    point["uncorrected_p95_ms"],
                "p95_correction_factor":
                    point["correction_factor"],
                "interpolated":
                    point["interpolated"],
                "scope": (
                    "Backend-specific service decomposition. "
                    "Native kernel is attribution only. "
                    "Mean service decomposition is not P95."
                )
            }

            explanation["statistical_precision"] = {
                "memory_precision_ok": memory["precision_ok"],
                "serving_precision_ok": point["precision_ok"],
                "p95_precision_ok": point.get(
                    "p95_precision_ok", False
                )
            }

            if not point["correctness_pass"]:
                reasons.append("correctness")

            if estimate.memory_mib > memory_budget_mib:
                reasons.append("memory_budget")

            if estimate.p95_ms > sla_p95_ms:
                reasons.append("p95_sla")

            if capacity < offered_rps:
                reasons.append("insufficient_capacity")

            if estimate.error_rate > max_error_rate:
                reasons.append("error_rate")

            if estimate.completion_rate < 1-max_error_rate:
                reasons.append("completion_rate")

        except (KeyError, ValueError, TypeError) as exc:
            reasons.append(
                "unsupported_profile: " + str(exc)
            )

        candidates.append({
            "backend": backend,
            "estimate": estimate,
            "feasible": not reasons,
            "reasons": reasons,
            "compute_explanation": explanation
        })

    feasible = [
        c for c in candidates if c["feasible"]
    ]

    winner = min(
        feasible,
        key=lambda c: (
            c["estimate"].memory_mib,
            c["estimate"].p95_ms,
            c["backend"]
        )
    ) if feasible else None


    by_backend = {
        c["backend"]: c["compute_explanation"]
        for c in candidates
    }

    boundary = {}

    if all(by_backend.values()):
        w = by_backend["wasmtime"]
        d = by_backend["docker"]

        if all(
            "measured_backend_execution_ns" in x
            for x in (w, d)
        ):
            compute_difference = (
                w["measured_backend_execution_ns"]
                - d["measured_backend_execution_ns"]
            )

            dispatch_advantage = (
                d["nonexecution_service_ns"]
                - w["nonexecution_service_ns"]
            )

            boundary = {
                "wasmtime_minus_docker_execution_ns":
                    compute_difference,
                "docker_minus_wasmtime_nonexecution_ns":
                    dispatch_advantage,
                "wasmtime_minus_docker_service_ns":
                    compute_difference-dispatch_advantage,
                "explanation": (
                    "Embedded Wasmtime has lower decomposed "
                    "mean service cost"
                    if compute_difference < dispatch_advantage
                    else "Docker has equal or lower decomposed "
                         "mean service cost"
                ),
                "scope": (
                    "Explanatory boundary only; "
                    "not a replacement for feasibility "
                    "or the memory-first policy"
                )
            }

    return {
        "admitted": winner is not None,
        "backend": winner["backend"] if winner else None,
        "candidates": candidates,
        "policy": "memory_first_feasible_v2",
        "compute_boundary": boundary
    }
