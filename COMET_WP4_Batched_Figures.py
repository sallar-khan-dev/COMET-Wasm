import json
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

BASE = Path(
    "research_enhancement/reports/"
    "wp4_scaled_batched_compute"
)

FIG = BASE / "figures"
FIG.mkdir(exist_ok=True)

data = json.loads(
    (BASE / "FINAL_SUMMARY.json").read_text()
)

plt.rcParams.update({
    "font.family": "serif",
    "font.size": 12,
    "savefig.dpi": 600
})

rows = []

for r in data["models"]:
    n = r["native_kernel"]
    w = r["wasmtime_typed_guest_call"]

    rows.append({
        "model": r["model"],
        "repetitions": r["repetitions"],
        "native_us": n["mean_ns"] / 1000,
        "wasmtime_us": w["mean_ns"] / 1000,
        "ratio": r["wasmtime_to_native_ratio"],
        "native_t_ci_pct": n["student_t_pct"],
        "native_bootstrap_ci_pct": n["bootstrap_pct"],
        "wasmtime_t_ci_pct": w["student_t_pct"],
        "wasmtime_bootstrap_ci_pct": w["bootstrap_pct"],
        "native_precision": n["accepted"],
        "wasmtime_precision": w["accepted"],
        "status": r["status"]
    })

with (BASE / "batched_compute_summary.csv").open(
    "w", newline=""
) as f:
    writer = csv.DictWriter(f, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)

labels = [
    r["model"].replace("_", " ")
    for r in rows
]

x = np.arange(len(rows))

native = np.array([r["native_us"] for r in rows])
wasm = np.array([r["wasmtime_us"] for r in rows])
ratio = np.array([r["ratio"] for r in rows])

native_ci = native * np.array([
    r["native_t_ci_pct"] / 100 for r in rows
])

wasm_ci = wasm * np.array([
    r["wasmtime_t_ci_pct"] / 100 for r in rows
])


def save(fig, name):
    fig.tight_layout()
    for ext in ("pdf", "png"):
        fig.savefig(
            FIG / f"{name}.{ext}",
            bbox_inches="tight"
        )
    plt.close(fig)


# Figure 1: Batched compute time.

fig, ax = plt.subplots(figsize=(13, 6))

ax.bar(
    x - .2, native, .4,
    yerr=native_ci, capsize=3,
    color="#64748B", label="Native kernel"
)

ax.bar(
    x + .2, wasm, .4,
    yerr=wasm_ci, capsize=3,
    color="#2166AC", label="Wasmtime typed call"
)

for i, r in enumerate(rows):
    if not r["native_precision"]:
        ax.text(
            i-.2, native[i]+native_ci[i],
            "*", ha="center"
        )

ax.set_xticks(x, labels, rotation=30, ha="right")
ax.set_ylabel("Mean execution time (us)")
ax.legend()
ax.grid(axis="y", alpha=.25)

fig.text(
    .5, .01,
    "* Precision threshold not achieved. "
    "Wasmtime includes host-to-guest call overhead.",
    ha="center", fontsize=9
)

fig.subplots_adjust(bottom=.25)

save(fig, "01_scaled_batched_execution")


# Figure 2: Wasmtime/native compute ratio.

fig, ax = plt.subplots(figsize=(12, 5))

bars = ax.bar(x, ratio, color="#2166AC")

ax.axhline(
    1, color="black", linestyle="--",
    label="Equal execution time"
)

for bar, r in zip(bars, rows):
    label = f'{r["ratio"]:.2f}x'
    if not (
        r["native_precision"]
        and r["wasmtime_precision"]
    ):
        label += "*"

    ax.text(
        bar.get_x()+bar.get_width()/2,
        bar.get_height()+.025,
        label, ha="center", fontsize=10
    )

ax.set_ylim(0, max(ratio)*1.18)
ax.set_xticks(x, labels, rotation=30, ha="right")
ax.set_ylabel("Wasmtime / native execution-time ratio")
ax.legend()
ax.grid(axis="y", alpha=.25)

save(fig, "02_compute_execution_ratio")


# Figure 3: Statistical precision.

fig, ax = plt.subplots(figsize=(13, 6))

nc = [
    max(r["native_t_ci_pct"],
        r["native_bootstrap_ci_pct"])
    for r in rows
]

wc = [
    max(r["wasmtime_t_ci_pct"],
        r["wasmtime_bootstrap_ci_pct"])
    for r in rows
]

ax.bar(x-.2, nc, .4,
       color="#64748B", label="Native")

ax.bar(x+.2, wc, .4,
       color="#2166AC", label="Wasmtime")

ax.axhline(
    2.5, color="#B2182B", linestyle="--",
    label="2.5% precision threshold"
)

ax.set_xticks(x, labels, rotation=30, ha="right")
ax.set_ylabel("Maximum relative 95% CI half-width (%)")
ax.grid(axis="y", alpha=.25)
ax.legend()

save(fig, "03_compute_statistical_precision")

print("COMPLETE: Batched compute tables and figures")
print("Output:", BASE)
