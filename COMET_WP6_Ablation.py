#!/usr/bin/env python3

import json
import copy
import csv
import inspect
from pathlib import Path
from dataclasses import asdict, is_dataclass

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

import COMET_WP6_Heldout as heldout
import COMET_WP5_Tenant_Profile as runner

BASE = heldout.BASE
HELDOUT = BASE/"heldout"
OUT = BASE/"ablation"
OUT.mkdir(exist_ok=True)

def load(path):
    return json.loads(path.read_text())

def save(path, data):
    runner.save(path, data)

def serialise(value):
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(type(value).__name__)

checkpoint = load(
    heldout.REPORTS/
    "wp5_scheduler_v2/finalisation/"
    "SCHEDULER_CHECKPOINT.json"
)

for path, digest in checkpoint["sha256"].items():
    assert runner.fleet.sha(runner.ROOT/path) == digest

profiles = load(
    BASE/"WP6_SPARSE_PROFILES.json"
)["profiles"]

prospective = load(
    HELDOUT/"PROSPECTIVE_DECISIONS.json"
)

assert len(prospective["scenarios"]) == 108

scheduler = heldout.import_scheduler(checkpoint)

# Remove compute/service-cost attribution from a
# separate in-memory copy of the decision function.
# Preserve all feasibility and selection conditions.

source = inspect.getsource(scheduler.decide)

start = source.index(
    '            compute = profile["compute"]'
)

end = source.index(
    '            if not point["correctness_pass"]:',
    start
)

replacement = '''
            estimate = Estimate(
                memory_mib=memory["mean_mib"],
                p95_ms=point["p95_ms"],
                capacity_rps=capacity,
                error_rate=point["error_rate"],
                completion_rate=point["completion_rate"],
                compute_ratio=0.0,
                native_kernel_ns=0.0,
                wasmtime_kernel_ns=0.0,
                request_path_ns=0.0
            )
            explanation = {}

'''

source = source[:start]+replacement+source[end:]

namespace = dict(vars(scheduler))

exec(
    compile(source, "compute_ablation", "exec"),
    namespace
)

no_compute = namespace["decide"]

# Remove tenant-density-dependent memory estimates.
# Use the measured single-tenant memory footprint.

no_density = copy.deepcopy(profiles)

for backends in no_density.values():
    for profile in backends.values():

        table = profile["memory_by_tenant"]

        single = scheduler.exact_point(table, 1)

        for count in table:
            table[count]["mean_mib"] = single["mean_mib"]
            table[count]["precision_ok"] = (
                single["precision_ok"]
            )

# Remove the calibrated P95 interpolation correction.
# Preserve load-conditioned measured anchors.

no_correction = copy.deepcopy(profiles)

for backends in no_correction.values():
    for profile in backends.values():
        profile["interpolation"][
            "p95_correction_factor"
        ] = 1.0

variants = {
    "no_compute_service_cost": (
        profiles, no_compute
    ),
    "no_memory_density": (
        no_density, scheduler.decide
    ),
    "no_interpolation_correction": (
        no_correction, scheduler.decide
    )
}

full_summary = load(
    HELDOUT/"policy_comparison_final/"
    "POLICY_SUMMARY.json"
)

full = next(
    r for r in full_summary
    if r["policy"] == "COMET"
)

summary = [{
    **full,
    "policy": "Full COMET",
    "changed_decisions": 0
}]

wrapper = Path(
    "COMET_WP6_Final_Comparison.py"
).read_text()

for name, (variant_profiles, decide) in variants.items():

    scenarios = copy.deepcopy(prospective)

    changed = 0

    for scenario in scenarios["scenarios"]:

        original = scenario["comet_decision"]

        decision = decide(
            variant_profiles,
            scenario["model"],
            scenario["offered_rps"],
            scenario["tenants"],
            scenario["memory_budget_mib"],
            scenario["sla_p95_ms"],
            max_error_rate=scenario["max_error_rate"]
        )

        decision = json.loads(
            json.dumps(decision, default=serialise)
        )

        changed += (
            original["backend"] != decision["backend"]
            or original["admitted"] != decision["admitted"]
        )

        scenario["comet_decision"] = decision

    save(OUT/f"{name}_DECISIONS.json", scenarios)

    # Reuse the exact final policy comparison,
    # including recovered held-out memory evidence.
    # Do not change any original experimental files.

    injection = f'''
source = source.replace(
    'prospective = load(BASE/"PROSPECTIVE_DECISIONS.json")',
    'prospective = RECOVERED_SCENARIOS'
)

source = source.replace(
    'OUT = BASE / "policy_comparison_final"',
    'OUT = BASE / "ablation" / "{name}"'
)

'''

    destination = HELDOUT/"ablation"/name
    destination.mkdir(parents=True, exist_ok=True)

    modified = wrapper.replace(
        "namespace = {",
        injection+"\\nnamespace = {".replace("\\n","\n"),
        1
    )

    modified = modified.replace(
        '"RECOVERED_MEMORY": memory',
        '"RECOVERED_MEMORY": memory, '
        '"RECOVERED_SCENARIOS": ABLATED_SCENARIOS'
    )

    exec(
        compile(modified, name, "exec"),
        {
            "__name__": "__main__",
            "ABLATED_SCENARIOS": scenarios
        }
    )

    results = load(
        destination/"POLICY_SUMMARY.json"
    )

    result = next(
        r for r in results
        if r["policy"] == "COMET"
    )

    summary.append({
        **result,
        "policy": name,
        "changed_decisions": changed
    })

    print(
        f"ABLATION COMPLETE: {name} "
        f"CHANGED DECISIONS={changed}",
        flush=True
    )

for row in summary:
    row["decision_accuracy_pct"] = (
        100*row["correct_decisions"]/row["scenarios"]
    )

save(OUT/"ABLATION_SUMMARY.json", summary)

with (OUT/"ABLATION_SUMMARY.csv").open("w") as f:
    writer = csv.DictWriter(
        f, fieldnames=list(summary[0])
    )
    writer.writeheader()
    writer.writerows(summary)

labels = [
    "Full COMET",
    "No compute",
    "No density",
    "No correction"
]

metrics = {
    "decision_accuracy_pct": "Decision accuracy (%)",
    "sla_violations": "SLA violations",
    "memory_violations": "Memory-budget violations",
    "mean_latency_regret_pct": "Mean latency regret (%)",
    "mean_throughput_regret_pct": "Mean throughput regret (%)",
    "changed_decisions": "Changed decisions"
}

plt.rcParams.update({
    "font.family": "serif",
    "font.size": 11,
    "pdf.fonttype": 42
})

for metric, ylabel in metrics.items():

    values = [r[metric] for r in summary]

    fig, ax = plt.subplots(figsize=(7,4))

    bars = ax.bar(
        labels,
        [v if v is not None else 0 for v in values],
        color=[
            "#278B79",
            "#527C98",
            "#527C98",
            "#527C98"
        ]
    )

    for bar, value in zip(bars, values):
        if value is None:
            ax.annotate(
                "N/A",
                (bar.get_x()+bar.get_width()/2, 0),
                ha="center",
                va="bottom"
            )

    ax.set_ylabel(ylabel)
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

save(OUT/"ABLATION_METHOD.json", {
    "evaluation": "Deterministic held-out policy replay",
    "scenarios": 108,
    "compute_ablation":
        "Remove kernel and service-cost explanation",
    "memory_ablation":
        "Replace density-dependent PSS with N=1 PSS",
    "load_ablation":
        "Disable calibrated P95 interpolation correction",
    "statistical_precision":
        "Inherited from measured held-out backend results",
    "independent_policy_repetitions": False,
    "frozen_scheduler_modified": False,
    "heldout_tuning": False
})

print("========== FINAL ABLATION SUMMARY ==========")
print(json.dumps(summary, indent=2))
print("WP6 ALL THREE ABLATIONS COMPLETE")
