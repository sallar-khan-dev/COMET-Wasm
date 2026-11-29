import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np

BASE = Path(
    "research_enhancement/reports/wp5_scheduler_v2/"
    "tenant_profiling/rf_trees_100"
)

OUT = BASE / "figures"
OUT.mkdir(exist_ok=True)

data = json.loads(
    (BASE / "FINAL_SUMMARY.json").read_text()
)

results = data["results"]

plt.rcParams.update({
    "font.family": "serif",
    "font.size": 12,
    "axes.labelsize": 12,
    "axes.titlesize": 13,
    "legend.fontsize": 10,
    "savefig.dpi": 600
})

colors = {
    "wasmtime": "#2166AC",
    "docker": "#B2182B"
}

rows = []

for r in results:
    row = {
        "model": r["model"],
        "backend": r["backend"],
        "tenants": r["physical_tenants"],
        "offered_rps": r["offered_rps"],
        "repetitions": r["repetitions"],
        "completion_rate": r["completion_rate"],
        "error_rate": r["error_rate"],
        "lost_requests": r["lost_requests"],
        "correctness_pass": r["correctness_pass"],
        "overall_precision_pass": r["precision_ok"]
    }

    for metric, value in r["precision"].items():
        row[metric+"_mean"] = value["mean"]
        row[metric+"_ci95"] = value["ci95_halfwidth"]
        row[metric+"_ci95_pct"] = value["ci95_relative_pct"]
        row[metric+"_precision_pass"] = value["precision_ok"]

    rows.append(row)

with (BASE/"RF100_FINAL_RESULTS.csv").open("w", newline="") as f:
    writer = csv.DictWriter(f, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)


def save(fig, name):
    fig.savefig(OUT/f"{name}.pdf", bbox_inches="tight")
    fig.savefig(OUT/f"{name}.png", bbox_inches="tight")
    plt.close(fig)


for metric in ("P50_ms", "P95_ms", "P99_ms", "goodput_rps"):
    fig, axes = plt.subplots(
        1, 3, figsize=(13, 4.2), sharey=True
    )

    for ax, n in zip(axes, (1, 20, 200)):
        for backend in ("wasmtime", "docker"):
            subset = sorted(
                [
                    r for r in results
                    if r["physical_tenants"] == n
                    and r["backend"] == backend
                ],
                key=lambda r: r["offered_rps"]
            )

            x = [r["offered_rps"] for r in subset]
            y = [r["precision"][metric]["mean"] for r in subset]
            ci = [
                r["precision"][metric]["ci95_halfwidth"]
                for r in subset
            ]

            ax.errorbar(
                x, y, yerr=ci,
                marker="o",
                capsize=4,
                linewidth=1.7,
                color=colors[backend],
                label=backend.capitalize()
            )

            for r, xx, yy in zip(subset, x, y):
                if not r["precision"][metric]["precision_ok"]:
                    ax.scatter(
                        xx, yy,
                        marker="x", s=90,
                        color="black", zorder=5
                    )

        ax.set_title(f"{n} physical tenants")
        ax.set_xlabel("Offered RPS")
        ax.set_xscale("log")
        ax.set_xticks([100, 600, 2400])
        ax.set_xticklabels(["100", "600", "2400"])
        ax.grid(alpha=.2)

    axes[0].set_ylabel(
        "Nominal successful RPS"
        if metric == "goodput_rps"
        else metric.replace("_ms", " latency (ms)")
    )

    axes[0].legend()

    fig.text(
        .5, .01,
        "95% Student-t CI; × indicates metric precision not achieved.",
        ha="center", fontsize=10
    )

    fig.tight_layout(rect=[0, .06, 1, 1])
    save(fig, metric+"_comparison")


metrics = [
    "P50_ms", "P95_ms", "P99_ms",
    "goodput_rps", "completion_rate"
]

passed = [
    sum(r["precision"][m]["precision_ok"] for r in results)
    for m in metrics
]

labels = ["P50", "P95", "P99", "Throughput", "Completion"]

fig, ax = plt.subplots(figsize=(8, 4.5))

x = np.arange(len(metrics))

ax.bar(x, passed, label="Passed", color="#2166AC")
ax.bar(
    x, [18-p for p in passed],
    bottom=passed,
    label="Precision limit",
    color="#B2182B"
)

ax.set_xticks(x, labels)
ax.set_ylabel("Experimental conditions")
ax.set_ylim(0, 20)
ax.legend()
ax.grid(axis="y", alpha=.2)

for i, p in enumerate(passed):
    ax.text(i, p/2, str(p), ha="center", color="white")

fig.tight_layout()
save(fig, "statistical_precision")

print("Conditions:", len(results))
print("Repetitions:", sum(r["repetitions"] for r in results))
print("Precision passed:", data["precision_passed"])
print("CSV and 5 PDF/PNG figure pairs generated.")
