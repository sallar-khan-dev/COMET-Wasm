import json
import csv
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

import COMET_WP5_Tenant_Profile as runner

ROOT = runner.ROOT
BASE = ROOT / (
    "research_enhancement/reports/"
    "wp6_final_evaluation/heldout"
)

OUT = BASE / "policy_comparison"
OUT.mkdir(exist_ok=True)

def load(path):
    return json.loads(path.read_text())

def save(path, data):
    runner.save(path, data)

def write_csv(path, rows):
    fields = list(dict.fromkeys(
        k for r in rows for k in r
    ))
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

data = load(BASE/"FINAL_SUMMARY.json")
prospective = load(BASE/"PROSPECTIVE_DECISIONS.json")

assert len(data["results"]) == 24
assert len(prospective["scenarios"]) == 108

observed = {}
rows = []

for r in data["results"]:

    model = r["model"]
    backend = r["backend"]
    n = r["physical_tenants"]
    rate = r["offered_rps"]

    folder = BASE/model/f"n{n}"/backend

    memory_values = []

    for trial in r["runs"]:

        rep = trial["repetition"]

        path = folder / (
            f"rps{rate}_rep{rep:02d}.memory.json"
        )

        if not path.exists():
            continue

        m = load(path)

        before = m["before"]
        after = m["after"]

        if before["complete"] and after["complete"]:
            memory_values.append(max(
                before["application_pss_mib"],
                after["application_pss_mib"]
            ))

    memory_complete = (
        len(memory_values) == len(r["runs"])
    )

    memory_stats = (
        runner.precision(memory_values)
        if len(memory_values) >= 2 else None
    )

    row = {
        "model": model,
        "backend": backend,
        "tenants": n,
        "offered_rps": rate,
        "repetitions": len(r["runs"]),
        "p95_ms": r["precision"]["P95_ms"]["mean"],
        "p95_ci95_halfwidth_ms":
            r["precision"]["P95_ms"]["ci95_halfwidth"],
        "p95_precision_ok":
            r["precision"]["P95_ms"]["precision_ok"],
        "goodput_rps":
            r["precision"]["goodput_rps"]["mean"],
        "completion_rate": r["completion_rate"],
        "error_rate": r["error_rate"],
        "correctness_pass": r["correctness_pass"],
        "precision_ok": r["precision_ok"],
        "lost_requests": r["lost_requests"],
        "memory_coverage": len(memory_values),
        "memory_complete": memory_complete,
        "memory_pss_mib": (
            memory_stats["mean"]
            if memory_stats and memory_complete
            else None
        ),
        "memory_precision_ok": (
            memory_stats["precision_ok"]
            if memory_stats and memory_complete
            else False
        ),
        "memory_ci95_relative_pct": (
            memory_stats["ci95_relative_pct"]
            if memory_stats and memory_complete
            else None
        )
    }

    observed[(model,n,rate,backend)] = row
    rows.append(row)

write_csv(OUT/"HELDOUT_RESULTS.csv", rows)

save(OUT/"HELDOUT_RESULTS.json", {
    "conditions": len(rows),
    "total_repetitions":
        sum(r["repetitions"] for r in rows),
    "precision_passed":
        sum(r["precision_ok"] for r in rows),
    "p95_precision_passed":
        sum(r["p95_precision_ok"] for r in rows),
    "correctness_passed":
        sum(r["correctness_pass"] for r in rows),
    "complete_memory_conditions":
        sum(r["memory_complete"] for r in rows),
    "memory_precision_passed":
        sum(r["memory_precision_ok"] for r in rows),
    "results": rows
})

comparisons = []
predictions = []

for index, s in enumerate(
    prospective["scenarios"], 1
):

    model = s["model"]
    n = s["tenants"]
    rate = s["offered_rps"]

    budget = s["memory_budget_mib"]
    sla = s["sla_p95_ms"]
    max_error = s["max_error_rate"]

    measured = {
        b: observed[(model,n,rate,b)]
        for b in ("wasmtime","docker")
    }

    def feasible(r):

        if not r["memory_complete"]:
            return None

        return (
            r["correctness_pass"]
            and r["memory_pss_mib"] <= budget
            and r["p95_ms"] <= sla
            and r["error_rate"] <= max_error
            and r["completion_rate"] >= 1-max_error
        )

    feasibility = {
        b: feasible(r)
        for b,r in measured.items()
    }

    oracle_known = all(
        v is not None
        for v in feasibility.values()
    )

    eligible = [
        b for b,v in feasibility.items()
        if v is True
    ]

    oracle = min(
        eligible,
        key=lambda b: (
            measured[b]["memory_pss_mib"],
            measured[b]["p95_ms"],
            b
        )
    ) if eligible and oracle_known else None

    oracle_p95 = min(
        measured[b]["p95_ms"]
        for b in eligible
    ) if eligible and oracle_known else None

    oracle_goodput = max(
        measured[b]["goodput_rps"]
        for b in eligible
    ) if eligible and oracle_known else None

    comet = s["comet_decision"]

    choices = {
        "Wasmtime-only": "wasmtime",
        "Docker-only": "docker",
        "Best-static": s["best_static_backend"],
        "COMET": comet["backend"],
        "Oracle": oracle
    }

    for candidate in comet["candidates"]:

        b = candidate["backend"]
        estimate = candidate["estimate"]

        if estimate is None:
            continue

        actual = measured[b]

        predictions.append({
            "scenario": index,
            "model": model,
            "backend": b,
            "tenants": n,
            "offered_rps": rate,
            "predicted_p95_ms": estimate["p95_ms"],
            "observed_p95_ms": actual["p95_ms"],
            "predicted_memory_mib":
                estimate["memory_mib"],
            "observed_memory_mib":
                actual["memory_pss_mib"]
        })

    for policy, backend in choices.items():

        r = measured.get(backend)

        admitted = backend is not None

        valid = (
            feasibility[backend]
            if admitted else None
        )

        decision_correct = None

        if oracle_known:
            decision_correct = (
                valid is True if admitted
                else not eligible
            )

        comparisons.append({
            "scenario": index,
            "model": model,
            "tenants": n,
            "offered_rps": rate,
            "budget_class": s["budget_class"],
            "sla_class": s["sla_class"],
            "memory_budget_mib": budget,
            "sla_p95_ms": sla,
            "policy": policy,
            "backend": backend,
            "admitted": admitted,
            "oracle_known": oracle_known,
            "admission_correct": decision_correct,
            "observed_feasible": valid,
            "p95_violation": (
                r["p95_ms"] > sla
                if r else None
            ),
            "memory_violation": (
                r["memory_pss_mib"] > budget
                if r and r["memory_complete"]
                else None
            ),
            "completion_rate":
                r["completion_rate"] if r else None,
            "p95_ms": r["p95_ms"] if r else None,
            "goodput_rps":
                r["goodput_rps"] if r else None,
            "latency_regret_pct": (
                100*(r["p95_ms"]/oracle_p95-1)
                if r and valid is True and oracle_p95
                else None
            ),
            "throughput_regret_pct": (
                100*(1-r["goodput_rps"]/oracle_goodput)
                if r and valid is True and oracle_goodput
                else None
            )
        })

write_csv(OUT/"POLICY_COMPARISONS.csv", comparisons)

unique_predictions = {
    (
        r["model"],r["backend"],
        r["tenants"],r["offered_rps"]
    ): r
    for r in predictions
}

write_csv(
    OUT/"PREDICTION_RESULTS.csv",
    list(unique_predictions.values())
)

grouped = defaultdict(list)

for r in comparisons:
    grouped[r["policy"]].append(r)

summary = []

def mean(values):
    values = [v for v in values if v is not None]
    return sum(values)/len(values) if values else None

for policy, group in grouped.items():

    summary.append({
        "policy": policy,
        "scenarios": len(group),
        "admitted": sum(r["admitted"] for r in group),
        "rejected": sum(
            not r["admitted"] for r in group
        ),
        "wasmtime_selected": sum(
            r["backend"] == "wasmtime"
            for r in group
        ),
        "docker_selected": sum(
            r["backend"] == "docker"
            for r in group
        ),
        "correct_decisions": sum(
            r["admission_correct"] is True
            for r in group
        ),
        "incorrect_decisions": sum(
            r["admission_correct"] is False
            for r in group
        ),
        "unknown_decisions": sum(
            r["admission_correct"] is None
            for r in group
        ),
        "sla_violations": sum(
            r["p95_violation"] is True
            for r in group
        ),
        "memory_violations": sum(
            r["memory_violation"] is True
            for r in group
        ),
        "mean_completion_rate": mean([
            r["completion_rate"] for r in group
        ]),
        "mean_latency_regret_pct": mean([
            r["latency_regret_pct"] for r in group
        ]),
        "mean_throughput_regret_pct": mean([
            r["throughput_regret_pct"] for r in group
        ])
    })

write_csv(OUT/"POLICY_SUMMARY.csv", summary)
save(OUT/"POLICY_SUMMARY.json", summary)

plt.rcParams.update({
    "font.family": "serif",
    "font.size": 11,
    "figure.dpi": 300
})

names = [r["policy"] for r in summary]

for metric in (
    "correct_decisions",
    "incorrect_decisions",
    "sla_violations",
    "memory_violations",
    "wasmtime_selected",
    "docker_selected"
):

    fig,ax = plt.subplots(figsize=(8,4))

    ax.bar(names,[r[metric] for r in summary])
    ax.set_ylabel(metric.replace("_"," ").title())
    ax.tick_params(axis="x",rotation=15)
    ax.grid(axis="y",alpha=.25)
    fig.tight_layout()

    for ext in ("pdf","png"):
        fig.savefig(
            OUT/f"{metric}.{ext}",
            bbox_inches="tight"
        )

    plt.close(fig)

print("========== HELDOUT SUMMARY ==========")

result = load(OUT/"HELDOUT_RESULTS.json")
result.pop("results")

print(json.dumps(result,indent=2))

print("========== POLICY SUMMARY ==========")
print(json.dumps(summary,indent=2))

print("WP6 POLICY COMPARISON COMPLETE")
