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

    result["request_path"] = {}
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

        result["request_path"] = {}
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
            point["precision_ok"]
            and point["correctness_pass"]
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

            memory = exact_point(
                profile["memory_by_tenant"],
                tenants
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

            explanation = {
                "batched_compute_ns": kernel_ns,
                "nonexecution_service_ns": dispatch_ns,
                "illustrative_service_cost_ns":
                    kernel_ns+dispatch_ns,
                "compute_ratio": ratio,
                "compute_precision_ok": (
                    compute["native_kernel"]["accepted"]
                    and compute[
                        "wasmtime_typed_guest_call"
                    ]["accepted"]
                ),
                "dispatch_precision_ok":
                    dispatch["precision_ok"],
                "scope":
                    "Explanatory service-cost estimate; "
                    "not an end-to-end P95 prediction"
            }

            if not memory["precision_ok"]:
                reasons.append("memory_precision")

            if not point["precision_ok"]:
                reasons.append("serving_precision")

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

    return {
        "admitted": winner is not None,
        "backend": winner["backend"] if winner else None,
        "candidates": candidates,
        "policy": "memory_first_feasible_v2"
    }
