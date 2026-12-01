import json
from pathlib import Path

import COMET_WP6_Heldout as heldout
import COMET_WP5_Tenant_Profile as runner

ROOT = runner.ROOT
BASE = heldout.BASE
OUT = BASE/"mixed_tenant"
OUT.mkdir(parents=True, exist_ok=True)

models = ("lr", "rf_trees_400", "svm_c_0p03")

checkpoint = json.loads(
    (heldout.REPORTS/
     "wp5_scheduler_v2/finalisation/"
     "SCHEDULER_CHECKPOINT.json").read_text()
)

assert checkpoint["scheduler_logic_frozen"]

for path, expected in checkpoint["sha256"].items():
    assert runner.fleet.sha(ROOT/path) == expected, path

config = {
    "models": {},
    "phases": [
        {
            "phase": 1,
            "offered_rps_per_tenant": 100,
            "constraint_regime": "relaxed"
        },
        {
            "phase": 2,
            "offered_rps_per_tenant": 150,
            "constraint_regime": "selective"
        },
        {
            "phase": 3,
            "offered_rps_per_tenant": 200,
            "constraint_regime": "constrained"
        }
    ],
    "minimum_repetitions": 20,
    "maximum_repetitions": 60,
    "relative_ci_target_pct": 2.5,
    "duration_seconds": 15,
    "server_cpu": runner.SERVER_CPU,
    "client_cpu": runner.CLIENT_CPU,
    "migration_allowed": False,
    "profile_sha256": runner.fleet.sha(
        BASE/"WP6_SPARSE_PROFILES.json"
    ),
    "scheduler_frozen": True
}

for model in models:

    if model == "lr":
        image, samples = heldout.configure_lr()
    else:
        image, samples = heldout.existing.configure(
            model, "heldout"
        )

    config["models"][model] = {
        "wasm": str(runner.WASM),
        "golden": str(runner.GOLDEN),
        "reference": str(runner.REFERENCE),
        "docker_image_id": image,
        "wasm_sha256": runner.fleet.sha(runner.WASM),
        "reference_sha256":
            runner.fleet.sha(runner.REFERENCE)
    }

runner.save(OUT/"MIXED_CONFIG.json", config)

print(json.dumps(config, indent=2))
print("WP6 MIXED-TENANT CONFIGURATION PREPARED")
