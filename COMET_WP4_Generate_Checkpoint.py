import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path.cwd()
REPORTS = ROOT / "research_enhancement/reports"

DENSITY = REPORTS / "wp4_scaled_controlled_density"
SERVING = REPORTS / "wp4_scaled_gateway_adaptive"

OUT = REPORTS / "wp4_checkpoint_20261128"
FIG = OUT / "figures"
FIG.mkdir(parents=True, exist_ok=True)

plt.rcParams.update({
    "font.family": "serif",
    "font.size": 11,
    "axes.labelsize": 12,
    "legend.fontsize": 10,
    "figure.dpi": 150,
    "savefig.dpi": 600
})

COLORS = {
    "wasmtime": "#2166AC",
    "docker": "#B2182B"
}

MODELS = [
    "rf_trees_100",
    "rf_trees_200",
    "rf_trees_400",
    "svm_c_0p03",
    "svm_c_0p1",
    "svm_c_0p3",
    "mlp_width_64",
    "mlp_width_128",
    "mlp_width_256"
]

LEVELS = [1, 5, 10, 20, 50, 100, 200]

density_rows = []
serving_rows = []


def write_csv(path, rows):
    if not rows:
        return
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=list(rows[0])
        )
        writer.writeheader()
        writer.writerows(rows)


def finish(fig, name):
    fig.tight_layout()
    for ext in ("pdf", "png"):
        fig.savefig(
            FIG / f"{name}.{ext}",
            bbox_inches="tight"
        )
    plt.close(fig)


# ==================================================
# DENSITY RESULTS
# ==================================================

for model in MODELS:
    path = DENSITY / model / "RESULT.json"
    data = json.loads(path.read_text())

    for level, backends in data["precision_by_density"].items():
        for backend, s in backends.items():
            density_rows.append({
                "model": model,
                "tenants": int(level),
                "backend": backend,
                "repetitions": s["n"],
                "mean_pss_mib": s["mean_pss_mib"],
                "student_t_ci_pct": s["student_t_pct"],
                "bootstrap_ci_pct": s["bootstrap_pct"],
                "precision_pass": s["accepted"]
            })

assert len(density_rows) == 126
assert sum(r["repetitions"] for r in density_rows) == 2520
assert all(r["precision_pass"] for r in density_rows)

write_csv(OUT / "density_summary.csv", density_rows)

# Figure 1: Density curves for all nine models.

fig, axes = plt.subplots(3, 3, figsize=(13, 10))

for ax, model in zip(axes.flat, MODELS):
    for backend in COLORS:
        rows = sorted(
            [r for r in density_rows
             if r["model"] == model
             and r["backend"] == backend],
            key=lambda r: r["tenants"]
        )

        x = [r["tenants"] for r in rows]
        y = [r["mean_pss_mib"] for r in rows]
        err = [
            r["mean_pss_mib"]
            * r["student_t_ci_pct"] / 100
            for r in rows
        ]

        ax.errorbar(
            x, y, yerr=err,
            color=COLORS[backend],
            marker="o", capsize=3,
            label=backend.capitalize()
        )

    ax.set_title(model.replace("_", " "))
    ax.set_xlabel("Physical tenants")
    ax.set_ylabel("Application PSS (MiB)")
    ax.set_xscale("log")
    ax.set_xticks(LEVELS)
    ax.set_xticklabels(LEVELS)
    ax.grid(alpha=.25)
    ax.legend()

finish(fig, "01_scaled_memory_density")


# Figure 2: Memory saving by physical tenant density.

comparison = []

for model in MODELS:
    for n in LEVELS:
        vals = {
            r["backend"]: r["mean_pss_mib"]
            for r in density_rows
            if r["model"] == model
            and r["tenants"] == n
        }

        saving = 100 * (
            1 - vals["wasmtime"] / vals["docker"]
        )

        comparison.append({
            "model": model,
            "tenants": n,
            "wasmtime_pss_mib": vals["wasmtime"],
            "docker_pss_mib": vals["docker"],
            "wasmtime_pss_reduction_pct": saving
        })

write_csv(
    OUT / "memory_backend_comparison.csv",
    comparison
)

fig, ax = plt.subplots(figsize=(10, 6))

for model in MODELS:
    rows = [
        r for r in comparison
        if r["model"] == model
    ]

    ax.plot(
        [r["tenants"] for r in rows],
        [r["wasmtime_pss_reduction_pct"] for r in rows],
        marker="o",
        label=model.replace("_", " ")
    )

ax.axhline(0, color="black", linestyle="--")
ax.set_xscale("log")
ax.set_xticks(LEVELS)
ax.set_xticklabels(LEVELS)
ax.set_xlabel("Physical tenants")
ax.set_ylabel("Wasmtime application PSS reduction (%)")
ax.grid(alpha=.25)
ax.legend(ncol=2)

finish(fig, "02_memory_reduction")


# Figure 3: Density statistical precision.

fig, ax = plt.subplots(figsize=(11, 5))

for backend in COLORS:
    rows = [
        r for r in density_rows
        if r["backend"] == backend
    ]

    ax.scatter(
        range(1, len(rows) + 1),
        [max(r["student_t_ci_pct"],
             r["bootstrap_ci_pct"]) for r in rows],
        label=backend.capitalize(),
        color=COLORS[backend],
        s=20
    )

ax.axhline(
    2.5, color="black", linestyle="--",
    label="2.5% precision threshold"
)

ax.set_xlabel("Backend-specific density condition")
ax.set_ylabel("Maximum relative CI half-width (%)")
ax.grid(alpha=.25)
ax.legend()

finish(fig, "03_density_statistical_precision")


# ==================================================
# SCALED SERVING RESULTS
# ==================================================

for model in MODELS:
    candidates = []

    for path in (SERVING / model).glob("*/STATE.json"):
        d = json.loads(path.read_text())

        if d.get("status") == "BASELINE_COMPLETE":
            candidates.append((path, d))

    assert candidates, f"Missing serving results: {model}"

    path, data = sorted(
        candidates, key=lambda x: str(x[0])
    )[-1]

    for r in data["results"]:
        row = {
            "model": model,
            "backend": r["backend"],
            "offered_rps": r["rate"],
            "repetitions": r["runs"],
            "all_precision_ok": r["all_precision_ok"],
            "lost_requests": r.get("lost_requests", ""),
            "source": str(path.relative_to(ROOT))
        }

        for metric in ("P50_ms", "P95_ms", "P99_ms"):
            s = r["precision"][metric]

            row[metric] = s["mean_ms"]
            row[metric + "_ci_pct"] = (
                s["ci95_relative_halfwidth_pct"]
            )
            row[metric + "_precision_ok"] = (
                s["precision_ok"]
            )

        serving_rows.append(row)

assert len(serving_rows) == 54

write_csv(OUT / "serving_summary.csv", serving_rows)

# Figures 4–6: Latency curves.

for idx, metric in enumerate(
    ("P50_ms", "P95_ms", "P99_ms"), 4
):
    fig, axes = plt.subplots(3, 3, figsize=(13, 10))

    for ax, model in zip(axes.flat, MODELS):
        for backend in COLORS:
            rows = sorted(
                [r for r in serving_rows
                 if r["model"] == model
                 and r["backend"] == backend],
                key=lambda r: r["offered_rps"]
            )

            x = [r["offered_rps"] for r in rows]
            y = [r[metric] for r in rows]
            err = [
                r[metric] * r[metric + "_ci_pct"] / 100
                for r in rows
            ]

            ax.errorbar(
                x, y, yerr=err,
                color=COLORS[backend],
                marker="o", capsize=3,
                label=backend.capitalize()
            )

            failed = [
                r for r in rows
                if not r[metric + "_precision_ok"]
            ]

            if failed:
                ax.scatter(
                    [r["offered_rps"] for r in failed],
                    [r[metric] for r in failed],
                    marker="x", color="black", s=50
                )

        ax.set_title(model.replace("_", " "))
        ax.set_xlabel("Offered requests/s")
        ax.set_ylabel(metric.replace("_", " "))
        ax.grid(alpha=.25)
        ax.legend()

    finish(fig, f"{idx:02d}_{metric}_serving")


summary = {
    "checkpoint": "2026-11-28",
    "scaled_models": 9,
    "density_conditions": len(density_rows),
    "density_precision_passed": sum(
        r["precision_pass"] for r in density_rows
    ),
    "density_repetitions": sum(
        r["repetitions"] for r in density_rows
    ),
    "serving_conditions": len(serving_rows),
    "serving_precision_passed": sum(
        r["all_precision_ok"] for r in serving_rows
    ),
    "serving_repetitions": sum(
        r["repetitions"] for r in serving_rows
    ),
    "wp4_final_compute_boundary": "PENDING",
    "wp5": "PENDING",
    "wp6": "PENDING"
}

(OUT / "CHECKPOINT_SUMMARY.json").write_text(
    json.dumps(summary, indent=2) + "\n"
)

print(json.dumps(summary, indent=2))
print("FIGURES AND TABLES GENERATED:", OUT)
