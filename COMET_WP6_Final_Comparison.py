import json
from pathlib import Path

base = Path(
    "research_enhancement/reports/"
    "wp6_final_evaluation"
)

recovery = json.loads(
    (base/"memory_recovery/FINAL_SUMMARY.json").read_text()
)

assert recovery["conditions"] == 24

memory = {
    (
        r["model"],
        r["backend"],
        r["physical_tenants"],
        r["offered_rps"]
    ): r
    for r in recovery["results"]
}

assert len(memory) == 24

source = Path(
    "COMET_WP6_Policy_Comparison.py"
).read_text()

# Preserve the original comparison results.
source = source.replace(
    'OUT = BASE / "policy_comparison"',
    'OUT = BASE / "policy_comparison_final"'
)

start = source.index("    memory_values = []")
end = source.index("    row = {", start)

source = (
    source[:start]
    + '''
    recovered = RECOVERED_MEMORY[(model,backend,n,rate)]

    memory_values = [
        trial["pss_mib"]
        for trial in recovered["runs"]
    ]

    memory_complete = (
        len(memory_values) == recovered["repetitions"]
        and len(memory_values) >= 20
    )

    memory_stats = runner.precision(memory_values)

'''
    + source[end:]
)

source = source.replace(
    '"memory_coverage": len(memory_values),',
    '''"memory_coverage": len(memory_values),
        "memory_source": "separate matched-condition recovery",
        "memory_repetitions": len(memory_values),'''
)

namespace = {
    "__name__": "__main__",
    "RECOVERED_MEMORY": memory
}

print("RECOVERED MEMORY CONDITIONS:", len(memory))
print("MEMORY REPETITIONS:",
      recovery["total_repetitions"])
print("MEMORY PRECISION PASSED:",
      recovery["precision_passed"])

exec(
    compile(source, "WP6_Final_Comparison", "exec"),
    namespace
)

print("WP6 FINAL ORACLE COMPARISON COMPLETE")
