import json
import copy
from pathlib import Path

import COMET_WP5_Tenant_Profile as runner

ROOT = runner.ROOT
REPORTS = ROOT / "research_enhancement/reports"
BASE = REPORTS / "wp6_final_evaluation"
WP5 = REPORTS / "wp5_scheduler_v2"

def load(path):
    return json.loads(path.read_text())

def save(path, data):
    runner.save(path, data)

frozen = load(
    WP5 / "finalisation/SCHEDULER_CHECKPOINT.json"
)

assert frozen["scheduler_logic_frozen"]

for path, expected in frozen["sha256"].items():
    assert runner.fleet.sha(ROOT/path) == expected, path

original = load(WP5 / "profiles_v2_partial.json")

profiles = {}

sources = {
    "rf_trees_400": BASE/"onboarding/rf_trees_400",
    "svm_c_0p03": BASE/"onboarding/svm_c_0p03",
    "lr": BASE/"lr_onboarding"
}

anchors = ("1", "20", "200")

lr_memory = load(
    ROOT / (
        "research_enhancement/automated_supervisor_workplan/"
        "wp2_lr_controlled_density_20261121/RESULT.json"
    )
)["precision_by_density"]

lr_kernel = load(
    REPORTS / (
        "supervisor_wp2_wp3_execution/"
        "20261124_033232_1568742/wp3_kernel_lr.json"
    )
)

native = runner.precision(
    lr_kernel["native_kernel_ns_per_inference"]
)

guest = runner.precision(
    lr_kernel[
        "wasm_guest_call_including_host_overhead_estimated_ns_per_inference"
    ]
)

factor = original["profiles"]["rf_trees_100"][
    "wasmtime"
]["interpolation"]["p95_correction_factor"]

for model, folder in sources.items():

    results = load(folder/"FINAL_SUMMARY.json")["results"]

    paths = load(
        folder/"REQUEST_PATH_DECOMPOSITION.json"
    )["results"]

    timing = {
        (
            r["backend"],
            r["physical_tenants"],
            r["offered_rps"]
        ): r["components"]
        for r in paths
    }

    assert len(results) == 18
    assert len(timing) == 18

    profiles[model] = {}

    for backend in ("wasmtime", "docker"):

        if model == "lr":

            p = {
                "memory_by_tenant": {
                    n: {
                        "mean_mib":
                            lr_memory[n][backend]["mean_pss_mib"],
                        "precision_ok":
                            lr_memory[n][backend]["accepted"],
                        "ci95_relative_pct":
                            lr_memory[n][backend]["student_t_pct"]
                    }
                    for n in anchors
                },

                "memory_scope":
                    "historical LR application PSS; "
                    "not matched common-ingress PSS",

                "compute": {
                    "native_kernel": {
                        "mean_ns": native["mean"],
                        "accepted": native["precision_ok"]
                    },
                    "wasmtime_typed_guest_call": {
                        "mean_ns": guest["mean"],
                        "accepted": guest["precision_ok"],
                        "measurement":
                            "guest call estimated by subtraction; "
                            "includes host-to-guest overhead"
                    },
                    "wasmtime_to_native_ratio":
                        guest["mean"]/native["mean"],
                    "scope": "WP3 batched LR attribution"
                },

                "serving_observations": {}
            }

        else:

            p = copy.deepcopy(
                original["profiles"][model][backend]
            )

            p["memory_by_tenant"] = {
                n: p["memory_by_tenant"][n]
                for n in anchors
            }

            # Do not expose additional serving observations
            # to the final sparse-profile scheduler.
            p["serving_observations"] = {}

        p["tenant_conditioned_serving"] = {}

        p["source"] = str(folder.relative_to(ROOT))

        p["interpolation"] = {
            "method": "piecewise_linear",
            "extrapolation": False,
            "p95_correction_factor": factor,
            "scope": "RF100 development correction transferred "
                     "without held-out tuning",
            "independent_corrected_validation": False
        }

        for r in results:

            if r["backend"] != backend:
                continue

            n = r["physical_tenants"]
            rate = r["offered_rps"]
            stats = r["precision"]["P95_ms"]

            p["tenant_conditioned_serving"].setdefault(
                str(n), {}
            )[str(rate)] = {
                "p95_ms": stats["mean"],
                "p95_precision_ok": stats["precision_ok"],
                "p95_ci95_halfwidth_ms":
                    stats["ci95_halfwidth"],
                "completion_rate": r["completion_rate"],
                "error_rate": r["error_rate"],
                "correctness_pass": r["correctness_pass"],
                "precision_ok": r["precision_ok"],
                "lost_requests": r["lost_requests"],
                "repetitions": len(r["runs"]),
                "request_path": timing[(backend,n,rate)],
                "source": str(folder.relative_to(ROOT))
            }

        profiles[model][backend] = p

payload = {
    "schema_version": "comet-profile-v2",
    "status": "SPARSE_ONBOARDING_PROFILES",
    "policy": "memory_first_feasible_v2",
    "production_backends": ["wasmtime","docker"],
    "profiles": profiles,
    "heldout_measurements_used": False,
    "limitations": [
        "Historical LR memory excludes common ingress.",
        "LR guest call is estimated by subtraction.",
        "RF100 correction transferred without held-out tuning.",
        "Statistical precision failures are retained.",
        "Memory profiles require matched live validation."
    ]
}

target = BASE/"WP6_SPARSE_PROFILES.json"

save(target, payload)

print("MODELS:", len(profiles))
print("BACKEND PROFILES:", 6)
print("MEMORY ANCHORS:", 18)
print("SERVING ANCHORS:", 54)
print("P95 CORRECTION FACTOR:", factor)
print("LR GUEST CALL MEAN NS:", guest["mean"])
print("PROFILE SHA256:", runner.fleet.sha(target))
print("WP6 SPARSE PROFILE INTEGRATION COMPLETE")
