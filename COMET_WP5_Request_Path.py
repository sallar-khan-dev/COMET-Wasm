import csv
import gzip
import json
import math
import statistics
from pathlib import Path

from scipy.stats import t

BASE = Path(
    "research_enhancement/reports/wp5_scheduler_v2/"
    "tenant_profiling/rf_trees_100"
)

data = json.loads(
    (BASE/"FINAL_SUMMARY.json").read_text()
)

METRICS = [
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

def precision(values):
    n = len(values)

    if n < 2:
        return {
            "n": n,
            "mean_ns": statistics.mean(values) if values else None,
            "ci95_relative_pct": None,
            "precision_ok": False
        }

    mean = statistics.mean(values)

    half = (
        t.ppf(.975, n-1)
        * statistics.stdev(values)
        / math.sqrt(n)
    )

    relative = 100*half/mean if mean > 0 else None

    return {
        "n": n,
        "mean_ns": mean,
        "ci95_halfwidth_ns": float(half),
        "ci95_relative_pct": (
            float(relative) if relative is not None else None
        ),
        "precision_ok": bool(
            n >= 20
            and relative is not None
            and relative <= 2.5
        )
    }

results = []
trial_rows = []

for condition in data["results"]:

    backend = condition["backend"]
    tenants = condition["physical_tenants"]
    rate = condition["offered_rps"]

    folder = BASE/f"n{tenants}"/backend

    print(
        "PROCESSING", backend,
        "N=", tenants,
        "RPS=", rate,
        flush=True
    )

    collected = {m: [] for m in METRICS}
    counts = {m: 0 for m in METRICS}

    offered = 0
    successful = 0

    for trial in condition["runs"]:

        rep = trial["repetition"]

        prefix = folder/f"rps{rate}_rep{rep:02d}"

        compressed = Path(
            str(prefix)+".requests.jsonl.gz"
        )

        uncompressed = Path(
            str(prefix)+".requests.jsonl"
        )

        if compressed.exists():
            stream = gzip.open(compressed, "rt")
        elif uncompressed.exists():
            stream = uncompressed.open()
        else:
            raise FileNotFoundError(prefix)

        sums = {m: 0 for m in METRICS}
        seen = {m: 0 for m in METRICS}

        total = 0
        success = 0

        with stream:
            for line in stream:
                r = json.loads(line)

                total += 1

                if not r["success"]:
                    continue

                success += 1

                execution = r.get("execution_time_ns")
                inference = r.get("inference_time_ns")
                request = r.get("request_total_ns")

                values = {
                    "isolated_execution_ns": execution,
                    "request_total_ns": request,
                    "adapter_roundtrip_ns":
                        r.get("adapter_roundtrip_ns"),
                    "scheduling_delay_ns":
                        r.get("scheduling_delay_ns"),
                    "latency_from_dispatch_ns":
                        r.get("latency_from_dispatch_ns"),
                    "latency_from_schedule_ns":
                        r.get("latency_from_schedule_ns")
                }

                if (
                    execution is not None
                    and inference is not None
                    and request is not None
                    and request >= inference >= execution >= 0
                ):
                    values.update({
                        "gateway_outside_inference_ns":
                            request-inference,
                        "inference_nonexecution_ns":
                            inference-execution,
                        "nonexecution_total_ns":
                            request-execution
                    })

                for metric, value in values.items():
                    if value is not None and value >= 0:
                        sums[metric] += value
                        seen[metric] += 1

        assert total == trial["offered"], str(prefix)
        assert success == trial["successful"], str(prefix)

        offered += total
        successful += success

        row = {
            "backend": backend,
            "tenants": tenants,
            "offered_rps": rate,
            "repetition": rep,
            "offered": total,
            "successful": success
        }

        for metric in METRICS:
            value = (
                sums[metric]/seen[metric]
                if seen[metric] else None
            )

            row[metric] = value
            row[metric+"_records"] = seen[metric]

            counts[metric] += seen[metric]

            if value is not None:
                collected[metric].append(value)

        trial_rows.append(row)

    components = {}

    for metric in METRICS:
        result = precision(collected[metric])

        result["records"] = counts[metric]

        result["coverage_ok"] = (
            counts[metric] == successful
            and successful > 0
        )

        result["applicable"] = not (
            backend == "wasmtime"
            and metric == "adapter_roundtrip_ns"
        )

        components[metric] = result

    results.append({
        "model": condition["model"],
        "backend": backend,
        "physical_tenants": tenants,
        "offered_rps": rate,
        "repetitions": condition["repetitions"],
        "offered_requests": offered,
        "successful_requests": successful,
        "lost_requests": offered-successful,
        "components": components
    })

    print(
        "COMPLETE", backend, tenants, rate,
        "nonexecution_ns=",
        components["nonexecution_total_ns"]["mean_ns"],
        "precision=",
        components["nonexecution_total_ns"]["precision_ok"],
        flush=True
    )

payload = {
    "conditions": len(results),
    "method": "Student-t CI across repetition means",
    "relative_precision_threshold_pct": 2.5,
    "scope": (
        "Successful request timing decomposition. "
        "Reported execution timing is not equivalent "
        "to isolated batched kernel timing. "
        "Nonexecution time is request total minus "
        "reported execution time."
    ),
    "results": results
}

(BASE/"REQUEST_PATH_DECOMPOSITION.json").write_text(
    json.dumps(payload, indent=2, allow_nan=False)+"\n"
)

with (BASE/"REQUEST_PATH_REPETITIONS.csv").open(
    "w", newline=""
) as f:
    writer = csv.DictWriter(
        f, fieldnames=list(trial_rows[0])
    )
    writer.writeheader()
    writer.writerows(trial_rows)

rows = []

for r in results:
    for metric, v in r["components"].items():
        rows.append({
            "backend": r["backend"],
            "tenants": r["physical_tenants"],
            "offered_rps": r["offered_rps"],
            "component": metric,
            **v
        })

fields = sorted({
    k for r in rows for k in r
})

with (BASE/"REQUEST_PATH_DECOMPOSITION.csv").open(
    "w", newline=""
) as f:
    writer = csv.DictWriter(f, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)

applicable = [
    v for r in results
    for v in r["components"].values()
    if v["applicable"]
]

print("\n===== FINAL ASSESSMENT =====")
print("CONDITIONS:", len(results))
print("REPETITIONS:", len(trial_rows))
print("APPLICABLE COMPONENTS:", len(applicable))
print("PRECISION PASSED:", sum(
    v["precision_ok"] for v in applicable
))
print("COMPLETE COVERAGE:", sum(
    v["coverage_ok"] for v in applicable
))
print("WP5 REQUEST PATH DECOMPOSITION COMPLETE")
