#!/usr/bin/env python3

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "research_enhancement/reports"

BOUNDARY = REPORTS / "wp4_final_boundary"
SERVING = REPORTS / "wp4_scaled_gateway_adaptive"
COMPUTE = REPORTS / "wp4_scaled_batched_compute"

OUT = REPORTS / "wp5_scheduler_v2"
OUT.mkdir(parents=True, exist_ok=True)


def read_csv(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def boolean(v):
    return str(v).lower() == "true"


def number(v):
    return float(v) if v not in ("", None) else None


memory = read_csv(
    BOUNDARY / "measured_memory_boundary.csv"
)

boundary = read_csv(
    BOUNDARY / "compute_memory_boundary.csv"
)

decomposition = read_csv(
    BOUNDARY / "request_path_decomposition.csv"
)

compute = {
    x["model"]: x
    for x in json.loads(
        (COMPUTE / "FINAL_SUMMARY.json").read_text()
    )["models"]
}

models = sorted(compute)

profiles = {}

for model in models:
    profiles[model] = {}

    candidates = []

    for p in (SERVING / model).glob("*/STATE.json"):
        state = json.loads(p.read_text())

        if state.get("status") == "BASELINE_COMPLETE":
            candidates.append((p, state))

    if not candidates:
        raise RuntimeError(
            f"Missing corrected serving state: {model}"
        )

    source, state = sorted(
        candidates, key=lambda x: str(x[0])
    )[-1]

    for backend in ("wasmtime", "docker"):
        profile = {
            "memory_by_tenant": {},
            "serving_observations": {},
            "compute": {},
            "source": str(source.relative_to(ROOT)),
            "tenant_conditioned_serving": {},
            "memory_scope": "application_PSS_MiB"
        }

        for row in memory:
            if row["model"] != model:
                continue

            profile["memory_by_tenant"][
                row["tenants"]
            ] = {
                "mean_mib": float(
                    row[f"{backend}_pss_mib"]
                ),
                "ci95_relative_pct": float(
                    row[f"{backend}_ci_pct"]
                ),
                "precision_ok": boolean(
                    row["precision_pass"]
                )
            }

        c = compute[model]

        profile["compute"] = {
            "native_kernel": c["native_kernel"],
            "wasmtime_typed_guest_call":
                c["wasmtime_typed_guest_call"],
            "wasmtime_to_native_ratio":
                c["wasmtime_to_native_ratio"],
            "scope": c["scope"]
        }

        for condition in state["results"]:
            if condition["backend"] != backend:
                continue

            rate = int(condition["rate"])

            point = {
                "offered_rps": rate,
                "repetitions": condition["runs"],
                "precision": condition["precision"],
                "all_precision_ok":
                    condition["all_precision_ok"],
                "lost_requests":
                    condition["lost_requests"],
                "request_path": {},
                "tenant_regime": None
            }

            for row in decomposition:
                if (
                    row["model"] == model
                    and row["backend"] == backend
                    and int(row["offered_rps"]) == rate
                ):
                    point["request_path"][
                        row["component"]
                    ] = {
                        "mean_ns": number(row["mean_ns"]),
                        "ci95_relative_pct":
                            number(row["ci95_pct"]),
                        "precision_ok":
                            boolean(row["accepted"]),
                        "repetitions": int(row["n"]),
                        "coverage_ok":
                            boolean(row["coverage_ok"])
                    }

            profile["serving_observations"][
                str(rate)
            ] = point

        profiles[model][backend] = profile


# WP5: measured RF100 tenant-conditioned serving anchors.
RF100 = OUT / "tenant_profiling/rf_trees_100"

VALIDATION = (
    OUT / "interpolation_validation/rf_trees_100"
)

anchor_data = json.loads(
    (RF100 / "FINAL_SUMMARY.json").read_text()
)

assessment = json.loads(
    (VALIDATION / "INTERPOLATION_ASSESSMENT.json").read_text()
)

assert len(anchor_data["results"]) == 18
assert assessment["conditions"] == 8

factor = max(
    1.0,
    assessment["empirical_max_actual_to_predicted_ratio"]
)

for r in anchor_data["results"]:
    profile = profiles["rf_trees_100"][r["backend"]]

    tenants = str(r["physical_tenants"])
    rate = str(r["offered_rps"])

    curve = profile["tenant_conditioned_serving"].setdefault(
        tenants, {}
    )

    curve[rate] = {
        "p95_ms": r["precision"]["P95_ms"]["mean"],
        "p95_precision_ok":
            r["precision"]["P95_ms"]["precision_ok"],
        "p95_ci95_halfwidth_ms":
            r["precision"]["P95_ms"]["ci95_halfwidth"],
        "completion_rate": r["completion_rate"],
        "error_rate": r["error_rate"],
        "correctness_pass": r["correctness_pass"],
        "precision_ok": r["precision_ok"],
        "lost_requests": r["lost_requests"],
        "repetitions": r["repetitions"],
        "request_path": {},
        "request_path_status": "NOT_YET_INTEGRATED",
        "source": str(RF100.relative_to(ROOT))
    }

    profile["interpolation"] = {
        "method": "piecewise_linear",
        "extrapolation": False,
        "p95_correction_factor": factor,
        "scope": "rf_trees_100_only",
        "validation_conditions": 8,
        "independent_corrected_validation": False,
        "source": str(VALIDATION.relative_to(ROOT))
    }

print("RF100 TENANT-CONDITIONED ANCHORS:", 18)
print("EMPIRICAL P95 CORRECTION FACTOR:", factor)


# WP5: tenant-conditioned measured request-path decomposition.
request_path_data = json.loads(
    (RF100/"REQUEST_PATH_DECOMPOSITION.json").read_text()
)

assert request_path_data["conditions"] == 18

for r in request_path_data["results"]:

    profile = profiles[r["model"]][r["backend"]]

    point = profile["tenant_conditioned_serving"][
        str(r["physical_tenants"])
    ][str(r["offered_rps"])]

    point["request_path"] = r["components"]
    point["request_path_status"] = "MEASURED"
    point["request_path_scope"] = request_path_data["scope"]

print("REQUEST PATH ANCHORS INTEGRATED:", 18)

payload = {
    "schema_version": "comet-profile-v2",
    "status": "PARTIAL_MEASURED_EVIDENCE",
    "production_backends": ["wasmtime", "docker"],
    "policy": "memory_first_feasible_v2",
    "precision": {
        "minimum_repetitions": 20,
        "maximum_repetitions": 60,
        "confidence_level": 0.95,
        "relative_threshold_pct": 2.5
    },
    "profiles": profiles,
    "limitations": [
        "Serving tenant regimes must be established "
        "from the actual runner configuration.",
        "Density measurements cannot establish "
        "tenant-conditioned serving capacity.",
        "Request-path precision failures are retained.",
        "Application PSS is not total system memory.",
        "Native execution is attribution only.",
        "No extrapolation or fabricated anchors."
    ]
}

path = OUT / "profiles_v2_partial.json"

path.write_text(
    json.dumps(payload, indent=2, allow_nan=False)
    + "\n"
)

print("MODELS:", len(profiles))
print("BACKEND PROFILES:", len(profiles)*2)

print("MEMORY ANCHORS:", sum(
    len(p["memory_by_tenant"])
    for m in profiles.values()
    for p in m.values()
))

print("SERVING OBSERVATIONS:", sum(
    len(p["serving_observations"])
    for m in profiles.values()
    for p in m.values()
))

print("SAVED:", path)
print("WP5 MEASURED PROFILE IMPORT COMPLETE")
