#!/usr/bin/env python3

import json
import csv
from pathlib import Path
from datetime import datetime, timezone

BASE = Path(
    "research_enhancement/reports/"
    "wp6_final_evaluation"
)

OUT = BASE/"final_report"
OUT.mkdir(exist_ok=True)

def load(path):
    return json.loads(path.read_text())

heldout = load(
    BASE/"heldout/FINAL_SUMMARY.json"
)

memory = load(
    BASE/"memory_recovery/FINAL_SUMMARY.json"
)

policy = load(
    BASE/"heldout/policy_comparison_final/"
    "POLICY_SUMMARY.json"
)

mixed = load(
    BASE/"mixed_tenant/FINAL_SUMMARY.json"
)

mixed_admissions = load(
    BASE/"mixed_tenant/report/"
    "MIXED_ADMISSION_SUMMARY.json"
)

ablation = load(
    BASE/"ablation/ABLATION_SUMMARY.json"
)

comet = next(
    r for r in policy if r["policy"] == "COMET"
)

no_density = next(
    r for r in ablation
    if r["policy"] == "no_memory_density"
)

limitations = [
    "Compute/service-cost decomposition is explanatory, "
    "not an independent backend-selection criterion.",

    "Removing compute attribution changed zero decisions.",

    "Removing the P95 interpolation correction changed "
    "zero decisions in the tested scenarios.",

    "The interpolation ablation retains load-conditioned "
    "profiles.",

    "Ablation definitions were implemented after "
    "held-out results became available.",

    "The mixed-model campaign selected Wasmtime only.",

    "All 20 constrained phase-3 repetitions violated "
    "the application memory budget.",

    "Memory estimates use resident application PSS, "
    "not peak or complete system memory.",

    "Held-out memory measurements were recovered in "
    "a separate matched-condition campaign.",

    "Six of 24 held-out serving conditions did not "
    "satisfy all statistical precision requirements.",

    "Three of 24 held-out conditions did not satisfy "
    "P95 statistical precision.",

    "Policy comparisons and ablations are deterministic "
    "replays against measured backend observations.",

    "Regret is conditional on feasible admissions.",

    "Best-static and Wasmtime-only select the same "
    "backend in the held-out scenarios.",

    "Unconditional baseline admissions differ from "
    "COMET's selective admission policy.",

    "The mixed P95 metric is the mean of per-tenant "
    "P95 measurements, not pooled P95.",

    "Mixed goodput uses nominal measurement duration.",

    "The tested workload scaling did not establish "
    "an empirical compute-driven crossover.",

    "Experimental execution is not equivalent to "
    "formal supervisor acceptance."
]

report = {
    "project": "COMET-Wasm V2",
    "generated_utc": datetime.now(
        timezone.utc
    ).isoformat(),
    "status": "EXPERIMENTAL_CAMPAIGNS_RECORDED",
    "supervisor_approval": "NOT_ESTABLISHED",
    "heldout": {
        "conditions": len(heldout["results"]),
        "serving_repetitions": 833,
        "serving_precision_passed": 18,
        "p95_precision_passed": 21,
        "correctness_passed": 24
    },
    "memory_recovery": {
        "conditions": memory["conditions"],
        "repetitions": memory["total_repetitions"],
        "precision_passed": memory["precision_passed"]
    },
    "homogeneous_policy_comparison": policy,
    "mixed_tenant": {
        "repetitions": mixed["repetitions"],
        "precision_passed": mixed["precision_passed"],
        "precision": mixed["precision"],
        "admissions": mixed_admissions
    },
    "ablation_results": ablation,
    "memory_density_contribution": {
        "accuracy_improvement_percentage_points":
            comet["correct_decisions"]/108*100
            - no_density["decision_accuracy_pct"],
        "memory_violation_reduction_pct":
            100*(1-comet["memory_violations"]
                 /no_density["memory_violations"]),
        "sla_violation_reduction_pct":
            100*(1-comet["sla_violations"]
                 /no_density["sla_violations"]),
        "latency_regret_reduction_pct":
            100*(1-comet["mean_latency_regret_pct"]
                 /no_density["mean_latency_regret_pct"])
    },
    "limitations": limitations
}

(OUT/"FINAL_RESEARCH_SUMMARY.json").write_text(
    json.dumps(report, indent=2)
)

lines = [
    "# COMET-Wasm V2: Final Experimental Report",
    "",
    "## Homogeneous held-out evaluation",
    "",
    "- 24 conditions and 833 serving repetitions.",
    "- 480 separate memory recovery repetitions.",
    "- Memory precision accepted: 24/24.",
    "- Inference correctness passed: 24/24.",
    "",
    "## Policy comparison",
    "",
    "| Policy | Accuracy (%) | SLA violations | "
    "Memory violations | Latency regret (%) |",
    "|---|---:|---:|---:|---:|"
]

for r in policy:

    accuracy = 100*r["correct_decisions"]/r["scenarios"]

    lines.append(
        f"| {r['policy']} | {accuracy:.2f} | "
        f"{r['sla_violations']} | "
        f"{r['memory_violations']} | "
        f"{r['mean_latency_regret_pct']} |"
    )

lines.extend([
    "",
    "## Mixed-tenant evaluation",
    "",
    "- 20 independent campaign repetitions.",
    "- 60 experimental phases.",
    "- 100% request completion.",
    "- All 12 reported precision metrics accepted.",
    "- No tenant migration.",
    "",
    "| Phase | Admitted | Rejected | "
    "Memory violations | SLA violations |",
    "|---|---:|---:|---:|---:|"
])

for r in mixed_admissions:
    lines.append(
        f"| {r['phase']} | {r['admitted']} | "
        f"{r['rejected']} | "
        f"{r['memory_violation']} | "
        f"{r['sla_violations']} |"
    )

lines.extend([
    "",
    "## Ablation study",
    "",
    "| Variant | Accuracy (%) | SLA violations | "
    "Memory violations | Changed decisions |",
    "|---|---:|---:|---:|---:|"
])

for r in ablation:
    lines.append(
        f"| {r['policy']} | "
        f"{r['decision_accuracy_pct']:.2f} | "
        f"{r['sla_violations']} | "
        f"{r['memory_violations']} | "
        f"{r['changed_decisions']} |"
    )

lines.extend(["", "## Scientific limitations", ""])

lines.extend("- "+x for x in limitations)

lines.extend([
    "",
    "## Conclusion",
    "",
    "The strongest demonstrated contribution of COMET-Wasm "
    "is density-aware memory estimation combined with "
    "constraint-aware backend selection and admission.",
    "",
    "Compute decomposition provides explanatory evidence "
    "but does not independently improve admission decisions "
    "in the current scheduler implementation.",
    "",
    "Formal supervisor review remains required."
])

(OUT/"FINAL_RESEARCH_REPORT.md").write_text(
    "\n".join(lines)+"\n"
)

print("FINAL RESEARCH SUMMARY GENERATED")
print("REPORT:", OUT/"FINAL_RESEARCH_REPORT.md")
print("JSON:", OUT/"FINAL_RESEARCH_SUMMARY.json")
print("COMET-WASM EXPERIMENTAL REPORT COMPLETE")
