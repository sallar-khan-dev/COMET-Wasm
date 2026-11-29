import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

BASE = Path(
    "research_enhancement/reports/wp5_scheduler_v2/"
    "interpolation_validation/rf_trees_100"
)

OUT = BASE / "figures"
OUT.mkdir(exist_ok=True)

actual = json.loads(
    (BASE/"FINAL_SUMMARY.json").read_text()
)

frozen = json.loads(
    (BASE/"FROZEN_PREDICTIONS.json").read_text()
)

def key(r):
    return (
        r["backend"],
        r["physical_tenants"],
        r["offered_rps"]
    )

lookup = {
    key(r): r for r in actual["results"]
}

rows = []

for p in frozen["predictions"]:
    r = lookup[key(p)]

    pred = p["predicted_p95_ms"]
    obs = r["precision"]["P95_ms"]["mean"]
    ci = r["precision"]["P95_ms"]["ci95_halfwidth"]

    rows.append({
        "backend": p["backend"],
        "tenants": p["physical_tenants"],
        "offered_rps": p["offered_rps"],
        "repetitions": r["repetitions"],
        "predicted_p95_ms": pred,
        "actual_p95_ms": obs,
        "actual_p95_ci95_ms": ci,
        "actual_p95_ci95_pct":
            r["precision"]["P95_ms"]["ci95_relative_pct"],
        "signed_deviation_ms": obs-pred,
        "signed_deviation_pct": 100*(obs-pred)/pred,
        "absolute_error_pct": 100*abs(obs-pred)/obs,
        "underestimated": obs > pred,
        "actual_to_predicted_ratio": obs/pred,
        "predicted_completion_rate":
            p["predicted_completion_rate"],
        "actual_completion_rate": r["completion_rate"],
        "predicted_error_rate": p["predicted_error_rate"],
        "actual_error_rate": r["error_rate"],
        "lost_requests": r["lost_requests"],
        "correctness_pass": r["correctness_pass"],
        "anchor_p95_precision_pass":
            p["p95_anchors_precision_ok"],
        "anchor_overall_precision_pass":
            p["all_anchors_precision_ok"],
        "actual_p95_precision_pass":
            r["precision"]["P95_ms"]["precision_ok"],
        "actual_overall_precision_pass": r["precision_ok"],
        "failed_metrics": ";".join(
            k for k,v in r["precision"].items()
            if not v["precision_ok"]
        ),
        "error_statistics": json.dumps(r["error_statistics"])
    })

with (BASE/"INTERPOLATION_RESULTS.csv").open("w", newline="") as f:
    writer = csv.DictWriter(f, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)

summary = {
    "conditions": len(rows),
    "repetitions": sum(r["repetitions"] for r in rows),
    "offered_requests": sum(
        x["offered"]
        for r in actual["results"] for x in r["runs"]
    ),
    "lost_requests": sum(r["lost_requests"] for r in rows),
    "correctness_passed": sum(
        r["correctness_pass"] for r in rows
    ),
    "p95_precision_passed": sum(
        r["actual_p95_precision_pass"] for r in rows
    ),
    "overall_precision_passed": sum(
        r["actual_overall_precision_pass"] for r in rows
    ),
    "underestimated_conditions": sum(
        r["underestimated"] for r in rows
    ),
    "mean_absolute_error_ms": float(np.mean([
        abs(r["signed_deviation_ms"]) for r in rows
    ])),
    "mean_absolute_percentage_error": float(np.mean([
        r["absolute_error_pct"] for r in rows
    ])),
    "maximum_underestimation_pct": max(
        r["signed_deviation_pct"] for r in rows
    ),
    "empirical_max_actual_to_predicted_ratio": max(
        r["actual_to_predicted_ratio"] for r in rows
    ),
    "conservative_correction_required": any(
        r["underestimated"] for r in rows
    ),
    "correction_status": "NOT_YET_IMPLEMENTED",
    "scope": "RF100 development interpolation validation",
    "results": rows
}

(BASE/"INTERPOLATION_ASSESSMENT.json").write_text(
    json.dumps(summary, indent=2)+"\n"
)

plt.rcParams.update({
    "font.family": "serif",
    "font.size": 12,
    "savefig.dpi": 600
})

labels = [
    f'{r["backend"][0].upper()}-{r["tenants"]}\n'
    f'{r["offered_rps"]} RPS'
    for r in rows
]

x = np.arange(len(rows))

def save(fig, name):
    fig.tight_layout()
    fig.savefig(OUT/f"{name}.pdf", bbox_inches="tight")
    fig.savefig(OUT/f"{name}.png", bbox_inches="tight")
    plt.close(fig)

# Figure 1: Predicted vs measured P95
fig, ax = plt.subplots(figsize=(12, 5))

ax.bar(
    x-.19,
    [r["predicted_p95_ms"] for r in rows],
    width=.38,
    label="Frozen prediction",
    color="#2166AC"
)

ax.bar(
    x+.19,
    [r["actual_p95_ms"] for r in rows],
    width=.38,
    yerr=[r["actual_p95_ci95_ms"] for r in rows],
    capsize=3,
    label="Measured P95 (95% CI)",
    color="#B2182B"
)

ax.set_xticks(x, labels)
ax.set_ylabel("P95 latency (ms)")
ax.legend()
ax.grid(axis="y", alpha=.2)

save(fig, "predicted_vs_actual_p95")

# Figure 2: Signed prediction deviation
fig, ax = plt.subplots(figsize=(12, 5))

errors = [r["signed_deviation_pct"] for r in rows]

ax.bar(
    x, errors,
    color=["#B2182B" if e>0 else "#2166AC" for e in errors]
)

ax.axhline(0, color="black", linewidth=1)
ax.set_xticks(x, labels)
ax.set_ylabel("Signed prediction deviation (%)")
ax.set_title("Positive values indicate latency underestimation")
ax.grid(axis="y", alpha=.2)

save(fig, "interpolation_deviation")

# Figure 3: Prediction agreement
fig, ax = plt.subplots(figsize=(6, 6))

for backend, color in [
    ("wasmtime", "#2166AC"),
    ("docker", "#B2182B")
]:
    subset = [r for r in rows if r["backend"] == backend]

    ax.errorbar(
        [r["predicted_p95_ms"] for r in subset],
        [r["actual_p95_ms"] for r in subset],
        yerr=[r["actual_p95_ci95_ms"] for r in subset],
        fmt="o", capsize=3,
        label=backend.capitalize(),
        color=color
    )

ax.plot([1.7, 2.6], [1.7, 2.6], "k--", label="Perfect agreement")

ax.set_xlim(1.7, 2.6)
ax.set_ylim(1.7, 2.6)
ax.set_xlabel("Predicted P95 (ms)")
ax.set_ylabel("Measured P95 (ms)")
ax.legend()
ax.grid(alpha=.2)

save(fig, "prediction_agreement")

# Figure 4: Statistical precision
fig, ax = plt.subplots(figsize=(8, 5))

metrics = ["P50_ms", "P95_ms", "P99_ms",
           "goodput_rps", "completion_rate"]

passed = [
    sum(r["precision"][m]["precision_ok"]
        for r in actual["results"])
    for m in metrics
]

ax.bar(range(5), passed, color="#2166AC", label="Passed")

ax.bar(
    range(5),
    [8-p for p in passed],
    bottom=passed,
    color="#B2182B",
    label="Precision limit"
)

ax.set_xticks(
    range(5),
    ["P50", "P95", "P99", "Nominal RPS", "Completion"]
)

ax.set_ylabel("Experimental conditions")
ax.set_ylim(0, 9)
ax.legend()

save(fig, "validation_precision")

print("\n===== INTERPOLATION ASSESSMENT =====")

for k,v in summary.items():
    if k != "results":
        print(k, ":", v)

print("\nCSV, JSON and 4 PDF/PNG figure pairs generated.")
