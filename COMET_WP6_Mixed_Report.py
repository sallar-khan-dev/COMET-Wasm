import json
import csv
from pathlib import Path
from collections import Counter

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

BASE = Path(
    "research_enhancement/reports/"
    "wp6_final_evaluation/mixed_tenant"
)

OUT = BASE/"report"
OUT.mkdir(exist_ok=True)

data = json.loads(
    (BASE/"FINAL_SUMMARY.json").read_text()
)

rows = []
admissions = []

for rep in data["results"]:
    for phase in rep["phases"]:

        decisions = phase["admissions"]

        for decision in decisions:
            admissions.append({
                "repetition": rep["repetition"],
                "phase": phase["phase"],
                **decision
            })

        rows.append({
            "repetition": rep["repetition"],
            "phase": phase["phase"],
            "active_tenants": len(phase["routes"]),
            "offered_rps": phase["total_offered_rps"],
            "goodput_rps": phase["goodput_rps"],
            "application_pss_mib":
                phase["application_pss_mib"],
            "memory_budget_mib":
                phase["memory_budget_mib"],
            "memory_violation":
                phase["memory_violation"],
            "mean_p95_ms": phase["mean_p95_ms"],
            "completion_rate": phase["completion_rate"],
            "sla_violations": phase["sla_violations"],
            "correctness_pass": phase["correctness_pass"],
            "no_migration": phase["no_migration"],
            "admitted": sum(
                d["admitted"] for d in decisions
            ),
            "rejected": sum(
                not d["admitted"] for d in decisions
            ),
            "wasmtime_selected": sum(
                d["backend"] == "wasmtime"
                for d in decisions if d["admitted"]
            ),
            "docker_selected": sum(
                d["backend"] == "docker"
                for d in decisions if d["admitted"]
            )
        })

with (OUT/"MIXED_RESULTS.csv").open("w") as f:
    writer = csv.DictWriter(
        f, fieldnames=list(rows[0])
    )
    writer.writeheader()
    writer.writerows(rows)

(OUT/"ADMISSION_DECISIONS.json").write_text(
    json.dumps(admissions, indent=2)
)

summary = []

for phase in (1,2,3):

    subset = [
        r for r in rows if r["phase"] == phase
    ]

    result = {
        "phase": phase,
        "repetitions": len(subset)
    }

    for metric in (
        "admitted",
        "rejected",
        "wasmtime_selected",
        "docker_selected",
        "memory_violation",
        "sla_violations"
    ):
        result[metric] = sum(
            r[metric] for r in subset
        )

    result["correctness_passed"] = sum(
        r["correctness_pass"] for r in subset
    )

    result["no_migration_passed"] = sum(
        r["no_migration"] for r in subset
    )

    summary.append(result)

(OUT/"MIXED_ADMISSION_SUMMARY.json").write_text(
    json.dumps(summary, indent=2)
)

with (OUT/"MIXED_ADMISSION_SUMMARY.csv").open("w") as f:
    writer = csv.DictWriter(
        f, fieldnames=list(summary[0])
    )
    writer.writeheader()
    writer.writerows(summary)

metrics = {
    "application_pss_mib": "Application PSS (MiB)",
    "mean_p95_ms": "Mean per-tenant P95 latency (ms)",
    "goodput_rps": "Nominal goodput (RPS)",
    "completion_rate": "Request completion rate"
}

plt.rcParams.update({
    "font.family": "serif",
    "font.size": 11,
    "pdf.fonttype": 42
})

for metric, label in metrics.items():

    stats = [
        data["precision"][str(p)][metric]
        for p in (1,2,3)
    ]

    fig, ax = plt.subplots(figsize=(6,4))

    ax.bar(
        ["Phase 1","Phase 2","Phase 3"],
        [s["mean"] for s in stats],
        yerr=[s["ci95_halfwidth"] for s in stats],
        capsize=5,
        color=["#355C7D","#527C98","#278B79"]
    )

    ax.set_ylabel(label)
    ax.grid(axis="y", alpha=.2)
    ax.set_axisbelow(True)

    fig.tight_layout()

    for ext in ("pdf","png"):
        fig.savefig(
            OUT/f"{metric}.{ext}",
            dpi=300,
            bbox_inches="tight"
        )

    plt.close(fig)

fig, ax = plt.subplots(figsize=(6,4))

labels = ["Phase 1","Phase 2","Phase 3"]

w = [r["wasmtime_selected"] for r in summary]
d = [r["docker_selected"] for r in summary]
r = [r["rejected"] for r in summary]

ax.bar(labels, w, label="Wasmtime")
ax.bar(labels, d, bottom=w, label="Docker")
ax.bar(
    labels, r,
    bottom=[a+b for a,b in zip(w,d)],
    label="Rejected"
)

ax.set_ylabel("New admission decisions")
ax.legend()
fig.tight_layout()

for ext in ("pdf","png"):
    fig.savefig(
        OUT/f"admission_decisions.{ext}",
        dpi=300,
        bbox_inches="tight"
    )

plt.close(fig)

print("========== MIXED ADMISSION SUMMARY ==========")
print(json.dumps(summary, indent=2))
print("WP6 MIXED-TENANT REPORT COMPLETE")
