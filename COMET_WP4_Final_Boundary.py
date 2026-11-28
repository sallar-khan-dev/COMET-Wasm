#!/usr/bin/env python3

import csv
import json
import math
import re
from pathlib import Path
from collections import defaultdict, Counter

import numpy as np
from scipy.stats import t

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path.cwd()
REPORTS = ROOT / "research_enhancement/reports"

SERVING = REPORTS / "wp4_scaled_gateway_adaptive"
COMPUTE = REPORTS / "wp4_scaled_batched_compute"
DENSITY = REPORTS / "wp4_scaled_controlled_density"

OUT = REPORTS / "wp4_final_boundary"
FIG = OUT / "figures"

FIG.mkdir(parents=True, exist_ok=True)

MODELS = [
    "rf_trees_100", "rf_trees_200", "rf_trees_400",
    "svm_c_0p03", "svm_c_0p1", "svm_c_0p3",
    "mlp_width_64", "mlp_width_128", "mlp_width_256"
]

BACKENDS = ["wasmtime", "docker"]
RATES = [100, 600, 2400]
LEVELS = [1, 5, 10, 20, 50, 100, 200]

THRESHOLD = 2.5

plt.rcParams.update({
    "font.family": "serif",
    "font.size": 11,
    "savefig.dpi": 600
})


def save_csv(path, rows):
    if not rows:
        return

    keys = list(dict.fromkeys(
        k for row in rows for k in row
    ))

    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)


def precision(values):
    a = np.asarray(values, dtype=float)
    n = len(a)

    if n < 2:
        return {
            "n": n,
            "mean_ns": float(a.mean()) if n else None,
            "ci95_pct": None,
            "accepted": False
        }

    mean = float(a.mean())

    half = float(
        t.ppf(.975, n-1)
        * a.std(ddof=1) / np.sqrt(n)
    )

    pct = (
        100 * half / mean
        if mean > 0 else None
    )

    return {
        "n": n,
        "mean_ns": mean,
        "ci95_pct": pct,
        "accepted": (
            n >= 20 and pct is not None
            and pct <= THRESHOLD
        )
    }


def valid_number(x):
    return (
        type(x) in (int, float)
        and math.isfinite(x)
        and x >= 0
    )


def components(record, model, backend):
    if (
        record.get("success") is not True
        or record.get("served_backend") != backend
        or record.get("model") != model
        or record.get("actual_prediction")
        != record.get("expected_prediction")
    ):
        return None

    total = record.get("request_total_ns")
    inf = record.get("inference_time_ns")
    execution = record.get("execution_time_ns")

    if not all(map(valid_number, [
        total, inf, execution
    ])):
        return None

    if backend == "wasmtime":
        if not total >= inf >= execution:
            return None

        result = {
            "gateway_outside_inference_ns": total-inf,
            "inference_nonexecution_ns": inf-execution
        }

    else:
        adapter = record.get("adapter_roundtrip_ns")

        if not valid_number(adapter):
            return None

        if not total >= adapter >= inf >= execution:
            return None

        result = {
            "gateway_outside_adapter_ns": total-adapter,
            "adapter_noninference_ns": adapter-inf,
            "backend_inference_nonexecution_ns":
                inf-execution
        }

    result.update({
        "request_total_ns": total,
        "isolated_execution_ns": execution,
        "nonexecution_total_ns": total-execution
    })

    return result


def serving_state(model):
    candidates = []

    for p in (SERVING / model).glob("*/STATE.json"):
        d = json.loads(p.read_text())

        if d.get("status") == "BASELINE_COMPLETE":
            candidates.append((p, d))

    if not candidates:
        raise RuntimeError(
            f"Missing serving campaign: {model}"
        )

    return sorted(
        candidates, key=lambda x: str(x[0])
    )[-1]


compute = {
    r["model"]: r
    for r in json.loads(
        (COMPUTE / "FINAL_SUMMARY.json").read_text()
    )["models"]
}

raw_runs = []
decomposition = []
boundary = []
memory = []
limitations = []

lookup = {}


# ==================================================
# EXISTING REQUEST-PATH DECOMPOSITION
# ==================================================

for model in MODELS:
    state_path, state = serving_state(model)

    for condition in state["results"]:
        backend = condition["backend"]
        rate = int(condition["rate"])

        folder = state_path.parent / f"{model}_{backend}"

        files = sorted(folder.glob(
            f"rps{rate}_rep*.requests.jsonl"
        ))

        reps = []
        seen = set()

        print(
            f"PROCESS {model} {backend} RPS={rate}",
            flush=True
        )

        for p in files:
            match = re.fullmatch(
                rf"rps{rate}_rep(\d+)\.requests\.jsonl",
                p.name
            )

            if not match:
                continue

            rep = int(match.group(1))

            if rep in seen:
                raise RuntimeError(
                    f"Duplicate repetition: {p}"
                )

            prefix = p.name.removesuffix(
                ".requests.jsonl"
            )

            summary_path = folder / (
                prefix + ".summary.json"
            )

            if not summary_path.exists():
                limitations.append({
                    "source": str(p),
                    "reason": "Missing repetition summary"
                })
                continue

            summary = json.loads(
                summary_path.read_text()
            )

            counts = Counter()
            sums = defaultdict(float)

            with p.open() as f:
                for line in f:
                    counts["records"] += 1

                    try:
                        record = json.loads(line)
                    except ValueError:
                        counts["malformed"] += 1
                        continue

                    c = components(
                        record, model, backend
                    )

                    if c is None:
                        counts["invalid"] += 1
                        continue

                    counts["valid"] += 1

                    for k, v in c.items():
                        sums[k] += v

            expected = summary.get("offered_requests")

            if (
                expected is None
                or counts["records"] != expected
                or not counts["valid"]
            ):
                limitations.append({
                    "source": str(p),
                    "reason": "Incomplete request evidence",
                    "counts": dict(counts)
                })
                continue

            seen.add(rep)

            means = {
                k: v/counts["valid"]
                for k, v in sums.items()
            }

            row = {
                "model": model,
                "backend": backend,
                "offered_rps": rate,
                "repetition": rep,
                "source": str(p.relative_to(ROOT)),
                "records": counts["records"],
                "valid_records": counts["valid"],
                "invalid_records":
                    counts["records"]-counts["valid"],
                **means
            }

            raw_runs.append(row)
            reps.append(row)

        coverage_ok = (
            len(reps) == condition["runs"]
        )

        if not coverage_ok:
            limitations.append({
                "model": model,
                "backend": backend,
                "rate": rate,
                "reason": "Repetition coverage mismatch",
                "expected": condition["runs"],
                "observed": len(reps)
            })

        result = {
            "coverage_ok": coverage_ok,
            "serving_precision":
                condition["all_precision_ok"],
            "lost_requests":
                condition["lost_requests"],
            "P95_ms":
                condition["precision"]["P95_ms"]["mean_ms"],
            "P95_ci_pct":
                condition["precision"]["P95_ms"][
                    "ci95_relative_halfwidth_pct"
                ],
            "components": {}
        }

        keys = set()

        for r in reps:
            keys.update(
                k for k in r if k.endswith("_ns")
            )

        for key in sorted(keys):
            stats = precision([
                r[key] for r in reps if key in r
            ])

            if not coverage_ok:
                stats["accepted"] = False

            result["components"][key] = stats

            decomposition.append({
                "model": model,
                "backend": backend,
                "offered_rps": rate,
                "component": key,
                **stats,
                "coverage_ok": coverage_ok,
                "lost_requests":
                    condition["lost_requests"]
            })

        lookup[model, backend, rate] = result

        print(
            f"COMPLETE {model} {backend} RPS={rate}"
            f" runs={len(reps)}/{condition['runs']}",
            flush=True
        )


save_csv(
    OUT / "request_path_repetition_means.csv",
    raw_runs
)

save_csv(
    OUT / "request_path_decomposition.csv",
    decomposition
)


# ==================================================
# COMPUTE AND REQUEST-PATH BOUNDARY
# ==================================================

for model in MODELS:
    c = compute[model]

    kn = c["native_kernel"]
    kw = c["wasmtime_typed_guest_call"]

    for rate in RATES:
        w = lookup[model, "wasmtime", rate]
        d = lookup[model, "docker", rate]

        wc = w["components"]
        dc = d["components"]

        dw = wc.get("nonexecution_total_ns", {})
        dd = dc.get("nonexecution_total_ns", {})

        ratio = c["wasmtime_to_native_ratio"]

        estimate = None
        gap = None

        if (
            dw.get("mean_ns") is not None
            and dd.get("mean_ns") is not None
        ):
            gap = dd["mean_ns"]-dw["mean_ns"]

            if gap > 0 and ratio > 1:
                estimate = gap/(ratio-1)/1000

        precision_ok = all([
            kn["accepted"],
            kw["accepted"],
            dw.get("accepted", False),
            dd.get("accepted", False),
            w["serving_precision"],
            d["serving_precision"],
            w["coverage_ok"],
            d["coverage_ok"]
        ])

        row = {
            "model": model,
            "offered_rps": rate,
            "native_kernel_us": kn["mean_ns"]/1000,
            "wasmtime_typed_call_us":
                kw["mean_ns"]/1000,
            "compute_ratio": ratio,
            "wasmtime_nonexecution_us":
                dw["mean_ns"]/1000
                if dw.get("mean_ns") is not None
                else None,
            "docker_nonexecution_us":
                dd["mean_ns"]/1000
                if dd.get("mean_ns") is not None
                else None,
            "illustrative_crossover_native_us":
                estimate,
            "wasmtime_p95_ms": w["P95_ms"],
            "docker_p95_ms": d["P95_ms"],
            "wasmtime_p95_ci_pct": w["P95_ci_pct"],
            "docker_p95_ci_pct": d["P95_ci_pct"],
            "wasmtime_lost_requests":
                w["lost_requests"],
            "docker_lost_requests":
                d["lost_requests"],
            "observed_lower_p95":
                "wasmtime"
                if w["P95_ms"] < d["P95_ms"]
                else "docker"
                if d["P95_ms"] < w["P95_ms"]
                else "tie",
            "combined_precision_pass":
                precision_ok,
            "scope":
                "Illustrative estimate; not validated "
                "switching threshold or scheduler rule"
        }

        boundary.append(row)


save_csv(
    OUT / "compute_memory_boundary.csv",
    boundary
)


# ==================================================
# MEASURED MEMORY BOUNDARY
# ==================================================

for model in MODELS:
    data = json.loads(
        (DENSITY / model / "RESULT.json").read_text()
    )

    for level in LEVELS:
        r = data["precision_by_density"][str(level)]

        w = r["wasmtime"]
        d = r["docker"]

        memory.append({
            "model": model,
            "tenants": level,
            "wasmtime_pss_mib": w["mean_pss_mib"],
            "docker_pss_mib": d["mean_pss_mib"],
            "wasmtime_ci_pct": w["student_t_pct"],
            "docker_ci_pct": d["student_t_pct"],
            "wasmtime_reduction_pct":
                100*(1-w["mean_pss_mib"]
                     /d["mean_pss_mib"]),
            "precision_pass":
                w["accepted"] and d["accepted"]
        })


save_csv(
    OUT / "measured_memory_boundary.csv",
    memory
)


# ==================================================
# FINAL WP4 FIGURES
# ==================================================

def savefig(fig, name):
    fig.tight_layout()

    for ext in ("pdf", "png"):
        fig.savefig(
            FIG / f"{name}.{ext}",
            bbox_inches="tight"
        )

    plt.close(fig)


# 1. Observed P95 latency boundary.

fig, axes = plt.subplots(
    3, 3, figsize=(13, 10)
)

for ax, model in zip(axes.flat, MODELS):
    rows = [
        r for r in boundary
        if r["model"] == model
    ]

    for backend, color in [
        ("wasmtime", "#2166AC"),
        ("docker", "#B2182B")
    ]:
        y = [r[f"{backend}_p95_ms"] for r in rows]

        err = [
            r[f"{backend}_p95_ms"]
            * r[f"{backend}_p95_ci_pct"]/100
            for r in rows
        ]

        ax.errorbar(
            RATES, y, yerr=err,
            marker="o", capsize=3,
            color=color, label=backend
        )

        for r in rows:
            if (
                r[f"{backend}_lost_requests"]
                or r[f"{backend}_p95_ci_pct"] > 2.5
            ):
                ax.scatter(
                    r["offered_rps"],
                    r[f"{backend}_p95_ms"],
                    marker="x", color="black", s=60
                )

    ax.set_title(model.replace("_", " "))
    ax.set_xlabel("Offered requests/s")
    ax.set_ylabel("P95 latency (ms)")
    ax.grid(alpha=.25)
    ax.legend()

savefig(fig, "01_observed_latency_boundary")


# 2. Request-path and isolated execution cost.

fig, axes = plt.subplots(
    3, 3, figsize=(15, 10)
)

for ax, model in zip(axes.flat, MODELS):
    for i, backend in enumerate(BACKENDS):
        for j, rate in enumerate(RATES):
            r = lookup[model, backend, rate]
            c = r["components"]

            e = c.get("isolated_execution_ns", {})
            o = c.get("nonexecution_total_ns", {})

            if (
                e.get("mean_ns") is None
                or o.get("mean_ns") is None
            ):
                continue

            position = j+(i-.5)*.35
            execution = e["mean_ns"]/1000
            overhead = o["mean_ns"]/1000

            ax.bar(
                position, execution, .35,
                color="#2166AC"
            )

            ax.bar(
                position, overhead, .35,
                bottom=execution,
                color="#BDBDBD",
                hatch="//" if backend=="docker" else None
            )

            if not (
                e["accepted"] and o["accepted"]
                and r["coverage_ok"]
                and not r["lost_requests"]
            ):
                ax.scatter(
                    position, execution+overhead,
                    marker="x", color="black"
                )

    ax.set_title(model.replace("_", " "))
    ax.set_xticks(range(3), RATES)
    ax.set_xlabel("Offered requests/s")
    ax.set_ylabel("Mean gateway service time (us)")

from matplotlib.patches import Patch

fig.legend(handles=[
    Patch(color="#2166AC", label="Execution"),
    Patch(color="#BDBDBD", label="Nonexecution"),
    Patch(facecolor="white", edgecolor="black",
          hatch="//", label="Docker, right bar")
], loc="upper center", ncol=3)

fig.subplots_adjust(top=.90)

savefig(fig, "02_request_path_decomposition")


# 3. Measured memory reduction.

fig, ax = plt.subplots(figsize=(11, 6))

for model in MODELS:
    rows = [r for r in memory if r["model"] == model]

    ax.plot(
        LEVELS,
        [r["wasmtime_reduction_pct"] for r in rows],
        marker="o",
        label=model.replace("_", " ")
    )

ax.axhline(0, color="black", linestyle="--")
ax.set_xscale("log")
ax.set_xticks(LEVELS, LEVELS)
ax.set_xlabel("Physical tenants")
ax.set_ylabel("Wasmtime PSS reduction (%)")
ax.grid(alpha=.25)
ax.legend(ncol=2)

savefig(fig, "03_measured_memory_boundary")


# ==================================================
# FINAL EVIDENCE STATUS
# ==================================================

summary = {
    "scaled_models": len(MODELS),
    "serving_conditions": len(lookup),
    "matched_latency_comparisons": len(boundary),
    "wasmtime_lower_observed_p95": sum(
        r["observed_lower_p95"] == "wasmtime"
        for r in boundary
    ),
    "docker_lower_observed_p95": sum(
        r["observed_lower_p95"] == "docker"
        for r in boundary
    ),
    "memory_comparisons": len(memory),
    "memory_precision_passed": sum(
        r["precision_pass"] for r in memory
    ),
    "decomposition_components": len(decomposition),
    "decomposition_precision_passed": sum(
        r["accepted"] for r in decomposition
    ),
    "repetition_means": len(raw_runs),
    "coverage_and_record_limitations": limitations,
    "interpretation": [
        "Measured latency and memory are distinct conditions.",
        "Native is compute attribution, not a deployment backend.",
        "Wasmtime typed-call timing includes host-call overhead.",
        "Crossover estimates are illustrative, not validated.",
        "No synthetic Docker advantage is manufactured.",
        "No automatic supervisor GO decision is asserted."
    ]
}

(OUT / "FINAL_SUMMARY.json").write_text(
    json.dumps(summary, indent=2)+"\n"
)

print(json.dumps(summary, indent=2))
print("WP4 BOUNDARY ANALYSIS FINISHED")
