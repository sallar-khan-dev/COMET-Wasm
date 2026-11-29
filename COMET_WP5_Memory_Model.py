import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from research_enhancement.scheduler_v2 import estimate_memory

BASE = Path(
    "research_enhancement/reports/wp5_scheduler_v2"
)

OUT = BASE/"memory_model"
OUT.mkdir(exist_ok=True)

profiles = json.loads(
    (BASE/"profiles_v2_partial.json").read_text()
)["profiles"]

rows = []

fig, ax = plt.subplots(figsize=(9,5))

for backend, color in [
    ("wasmtime", "#2166AC"),
    ("docker", "#B2182B")
]:
    profile = profiles["rf_trees_100"][backend]

    measured = sorted(
        int(n) for n in profile["memory_by_tenant"]
    )

    counts = list(range(1,201))

    values = [
        estimate_memory(profile,n)["mean_mib"]
        for n in counts
    ]

    ax.plot(
        counts,values,
        color=color,
        label=backend.capitalize()
    )

    ax.scatter(
        measured,
        [
            estimate_memory(profile,n)["mean_mib"]
            for n in measured
        ],
        color=color,
        marker="o",
        zorder=5
    )

    for n in counts:
        result = estimate_memory(profile,n)

        rows.append({
            "model":"rf_trees_100",
            "backend":backend,
            "tenants":n,
            "pss_mib":result["mean_mib"],
            "interpolated":result["interpolated"],
            "anchor_precision_ok":result["precision_ok"]
        })

ax.set_xlabel("Physical tenants")
ax.set_ylabel("Application PSS (MiB)")
ax.set_title("RF-100 memory-density model")
ax.grid(alpha=.2)
ax.legend()

fig.tight_layout()

for ext in ("pdf","png"):
    fig.savefig(
        OUT/f"memory_density_model.{ext}",
        dpi=600,bbox_inches="tight"
    )

plt.close(fig)

with (OUT/"MEMORY_MODEL.csv").open("w",newline="") as f:
    writer = csv.DictWriter(
        f,fieldnames=list(rows[0])
    )
    writer.writeheader()
    writer.writerows(rows)

print("MEMORY MODEL RESULTS AND FIGURES SAVED")
