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

OUT = BASE/"decomposition_figures"
OUT.mkdir(exist_ok=True)

data = json.loads(
    (BASE/"REQUEST_PATH_DECOMPOSITION.json").read_text()
)["results"]

plt.rcParams.update({
    "font.family": "serif",
    "font.size": 12,
    "savefig.dpi": 600
})

colors = {
    "wasmtime": "#2166AC",
    "docker": "#B2182B"
}

def save(fig, name):
    fig.tight_layout()
    for ext in ("pdf", "png"):
        fig.savefig(
            OUT/f"{name}.{ext}",
            bbox_inches="tight"
        )
    plt.close(fig)

lookup = {
    (r["backend"], r["physical_tenants"],
     r["offered_rps"]): r
    for r in data
}

for metric in [
    "nonexecution_total_ns",
    "isolated_execution_ns",
    "request_total_ns"
]:
    fig, axes = plt.subplots(
        1, 3, figsize=(15, 4.8)
    )

    for ax, n in zip(axes, [1, 20, 200]):

        for backend in ("wasmtime", "docker"):

            rates = [100, 600, 2400]

            points = [
                lookup[backend, n, rate]
                ["components"][metric]
                for rate in rates
            ]

            means = [
                p["mean_ns"]/1000
                for p in points
            ]

            errors = [
                p["ci95_halfwidth_ns"]/1000
                for p in points
            ]

            ax.errorbar(
                rates, means,
                yerr=errors,
                marker="o",
                capsize=3,
                color=colors[backend],
                label=backend.capitalize()
            )

            for rate, mean, point in zip(
                rates, means, points
            ):
                if not point["precision_ok"]:
                    ax.scatter(
                        rate, mean,
                        marker="x", s=90,
                        color="black", zorder=5
                    )

        ax.set_xscale("log")
        ax.set_xticks(
            [100,600,2400],
            ["100","600","2400"]
        )
        ax.set_title(f"N = {n} tenants")
        ax.set_xlabel("Offered RPS")
        ax.set_ylabel("Time (µs)")
        ax.grid(alpha=.2)
        ax.legend()

    save(fig, metric)

metrics = [
    "isolated_execution_ns",
    "gateway_outside_inference_ns",
    "inference_nonexecution_ns",
    "nonexecution_total_ns",
    "request_total_ns",
    "adapter_roundtrip_ns",
    "scheduling_delay_ns",
    "latency_from_dispatch_ns",
    "latency_from_schedule_ns"
]

passed = []
failed = []

for metric in metrics:
    points = [
        r["components"][metric]
        for r in data
        if r["components"][metric]["applicable"]
    ]

    passed.append(sum(
        p["precision_ok"] for p in points
    ))

    failed.append(
        len(points)-passed[-1]
    )

fig, ax = plt.subplots(figsize=(10, 6))

x = np.arange(len(metrics))

ax.barh(
    x, passed,
    color="#2166AC",
    label="Precision passed"
)

ax.barh(
    x, failed,
    left=passed,
    color="#D97706",
    label="Precision limited"
)

ax.set_yticks(
    x, [
        m.replace("_ns","").replace("_"," ")
        for m in metrics
    ]
)

ax.set_xlabel("Experimental conditions")
ax.legend()

save(fig, "request_path_precision")

print("FIGURES GENERATED:", 4)
print("REQUEST PATH FIGURES COMPLETE")
