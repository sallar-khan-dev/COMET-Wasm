#!/usr/bin/env bash
set -euo pipefail

cd /home/sallar/wasiMultitenant

BASE=research_enhancement/reports/wp5_scheduler_v2
mkdir -p "$BASE/finalisation"

echo "========================================"
echo "WP5: CONSOLIDATED FINALISATION"
echo "========================================"

echo "[1/6] Final profile schema and scope"

.venv/bin/python - <<'PY'
import json
from pathlib import Path

base = Path(
    "research_enhancement/reports/wp5_scheduler_v2"
)

source = base/"profiles_v2_partial.json"

data = json.loads(source.read_text())
profiles = data["profiles"]

reference = profiles["rf_trees_100"]["wasmtime"]

def structure(obj):
    if isinstance(obj, dict):
        return {
            k: structure(v)
            for k,v in obj.items()
        }
    if isinstance(obj,list):
        return "array"
    return type(obj).__name__

n = next(iter(reference["tenant_conditioned_serving"]))
r = next(iter(reference["tenant_conditioned_serving"][n]))

schema = {
    "version":"COMET-Wasm-V2",
    "root":"profiles[model][backend]",
    "profile_fields":sorted(reference),
    "memory_anchor_fields":structure(
        next(iter(reference["memory_by_tenant"].values()))
    ),
    "serving_anchor_fields":structure(
        reference["tenant_conditioned_serving"][n][r]
    ),
    "compute_fields":structure(reference["compute"]),
    "interpolation_fields":structure(
        reference["interpolation"]
    ),
    "backend_scope":["wasmtime","docker"],
    "native_scope":"attribution_only",
    "memory_scope":"application_PSS",
    "extrapolation":False,
    "policy":"memory_first_feasible_v2",
    "statistical_precision":{
        "confidence_level":0.95,
        "relative_target_pct":2.5,
        "retain_precision_failures":True
    }
}

(base/"finalisation/PROFILE_SCHEMA.json").write_text(
    json.dumps(schema,indent=2)+"\n"
)

p = Path("research_enhancement/scheduler_v2.py")
s = p.read_text()

import ast

tree = ast.parse(s)

doc = (
    "COMET-Wasm V2 admission-time backend selection.\n\n"
    "Profile schema: profiles[model][backend].\n"
    "Profile fields: "
    + ", ".join(schema["profile_fields"])
    + ".\n"
    "Memory anchors: memory_by_tenant.\n"
    "Serving anchors: tenant_conditioned_serving.\n"
    "Compute attribution: compute.\n"
    "Interpolation configuration: interpolation.\n"
    "Canonical schema: reports/wp5_scheduler_v2/"
    "finalisation/PROFILE_SCHEMA.json.\n"
    "Feasibility first, followed by minimum application PSS.\n"
    "No extrapolation or live migration.\n"
)

if ast.get_docstring(tree) is not None:
    lines = s.splitlines(keepends=True)
    first = tree.body[0]
    lines[first.lineno-1:first.end_lineno] = [
        '"""'+doc+'"""\n'
    ]
    s = "".join(lines)
else:
    s = '"""'+doc+'"""\n\n'+s

compile(s,str(p),"exec")
p.write_text(s)

coverage = {}

for model, backends in profiles.items():
    coverage[model] = {}

    for backend, profile in backends.items():
        coverage[model][backend] = {
            "memory_anchors":len(
                profile["memory_by_tenant"]
            ),
            "tenant_conditioned_anchors":sum(
                len(curve) for curve in
                profile["tenant_conditioned_serving"].values()
            ),
            "compute_available":bool(
                profile.get("compute")
            )
        }

(base/"finalisation/PROFILE_COVERAGE.json").write_text(
    json.dumps(coverage,indent=2)+"\n"
)

print("FINAL PROFILE SCHEMA RECORDED")
PY

echo "[2/6] Preserve WP6 workload separation"

.venv/bin/python - <<'PY'
import json
from pathlib import Path

out = Path(
    "research_enhancement/reports/wp5_scheduler_v2/"
    "finalisation"
)

record = {
    "development_model":"rf_trees_100",
    "proposed_wp6_models":{
        "light":"lr",
        "boundary_region_candidate":"rf_trees_400",
        "heavy":"svm_c_0p03"
    },
    "validated_compute_crossover":False,
    "selection_status":"candidate",
    "supervisor_approval_verified":False,
    "heldout_campaign_started":False,
    "limitations":[
        "Prior WP1-WP4 characterisation already exists.",
        "RF400 is near an illustrative boundary only.",
        "No validated Docker compute advantage.",
        "RF100 correction factor is model-specific.",
        "WP6 sparse onboarding must precede heldout evaluation."
    ]
}

(out/"WP6_WORKLOAD_CANDIDATES.json").write_text(
    json.dumps(record,indent=2)+"\n"
)

print("WP6 WORKLOAD SEPARATION RECORDED")
PY

echo "[3/6] Execute Python scheduler tests"

.venv/bin/python -m unittest \
research_enhancement.tests.test_scheduler_v2 -v \
2>&1 | tee "$BASE/finalisation/python_tests.log"

echo "[4/6] Execute Rust integration tests and build"

(
    cd serving/common_ingress

    cargo test --release --locked 2>&1 |
    tee "../../$BASE/finalisation/rust_tests.log"

    cargo build --release --locked 2>&1 |
    tee "../../$BASE/finalisation/release_build.log"
)

echo "[5/6] Record scheduler checkpoint"

.venv/bin/python - <<'PY'
import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

base = Path(
    "research_enhancement/reports/wp5_scheduler_v2"
)

paths = [
    Path("research_enhancement/scheduler_v2.py"),
    Path("research_enhancement/admission_v2.py"),
    Path("research_enhancement/build_profiles_v2.py"),
    Path("research_enhancement/PROFILE_SCHEMA_V2.md"),
    Path("serving/common_ingress/src/main.rs"),
    Path("serving/common_ingress/src/routes.rs"),
    Path("serving/common_ingress/src/wasm_adapter.rs"),
    Path("serving/worker_pool/src/lib.rs"),
    Path("serving/common_ingress/Cargo.lock"),
    Path(
        "serving/common_ingress/target/release/"
        "comet_common_ingress"
    ),
    base/"profiles_v2_partial.json",
    base/"finalisation/PROFILE_SCHEMA.json"
]

hashes = {}

for p in paths:
    assert p.is_file(),str(p)
    hashes[str(p)] = hashlib.sha256(
        p.read_bytes()
    ).hexdigest()

manifest = {
    "timestamp":datetime.now(
        timezone.utc
    ).isoformat(),
    "status":"WP5_DEVELOPMENT_CHECKPOINT",
    "scheduler_logic_checkpointed":True,
    "formal_supervisor_acceptance":False,
    "development_model":"rf_trees_100",
    "policy":"memory_first_feasible_v2",
    "production_backends":["wasmtime","docker"],
    "native_attribution_only":True,
    "new_performance_experiments":False,
    "extrapolation":False,
    "migration":False,
    "statistical_precision_target_pct":2.5,
    "mixed_tenant_evaluation":"WP6_after_homogeneous",
    "remaining_limitations":[
        "RF100 only has integrated tenant-conditioned profiles.",
        "Heldout onboarding and evaluation remain WP6 tasks.",
        "RF100 correction lacks independent corrected validation.",
        "Precision failures are retained.",
        "Updated ingress differs from earlier benchmark binary.",
        "Live functional integration of latest binary remains unverified.",
        "Trusted admission access remains incomplete.",
        "Mixed resource accounting remains WP6 work.",
        "Compute explanation is not an independent selection weight."
    ],
    "source_commit":subprocess.check_output(
        ["git","rev-parse","HEAD"],
        text=True
    ).strip(),
    "sha256":hashes
}

(base/"finalisation/SCHEDULER_CHECKPOINT.json").write_text(
    json.dumps(manifest,indent=2)+"\n"
)

print("SCHEDULER CHECKPOINT SAVED")
PY

echo "[6/6] Upload checkpoint to GitHub"

git add \
COMET_WP5_Finalise.sh \
research_enhancement/scheduler_v2.py

git add -f "$BASE/finalisation"

git commit -m \
"WP5 consolidated scheduler schema, tests and development checkpoint"

git push origin "$(git branch --show-current)"

git log -1 --oneline

echo "========================================"
echo "WP5 CONSOLIDATED RUN COMPLETE"
echo "========================================"
