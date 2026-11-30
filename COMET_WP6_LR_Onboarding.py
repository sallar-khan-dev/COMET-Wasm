#!/usr/bin/env python3

import os
import json
import fcntl
import socket
from pathlib import Path

import COMET_WP5_Tenant_Profile as runner

ROOT = runner.ROOT
BASE = ROOT / "research_enhancement/reports/wp6_final_evaluation"

GOLD = ROOT / "research_enhancement/v2_references/lr_iris_golden_v1.json"

WASM = ROOT / (
    "wasm/tenant_lr_real/target/"
    "wasm32-unknown-unknown/release/tenant_lr_real.wasm"
)

DENSITY = ROOT / (
    "research_enhancement/automated_supervisor_workplan/"
    "wp2_lr_controlled_density_20261121"
)

IMAGE = "comet-wp1cap-lr:latest"

def main():
    runner.require(bool(os.environ.get("TMUX")), "Run inside tmux")

    reference = json.loads(GOLD.read_text())
    samples = reference["records"]

    # Preserve the model identifier used by the golden trace.
    model = reference.get("model", "lr")

    runner.require(
        isinstance(model, str) and bool(model),
        "Invalid LR model identifier"
    )

    runner.MODEL = model
    runner.WASM = WASM
    runner.GOLDEN = GOLD
    runner.REFERENCE = GOLD
    runner.DENSITY = DENSITY
    runner.OUT = BASE / "lr_onboarding"

    runner.OUT.mkdir(parents=True, exist_ok=True)

    runner.LEVELS = (1, 20, 200)
    runner.RATES = (100, 600, 2400)
    runner.BACKENDS = ("wasmtime", "docker")

    runner.MIN_REPS = 20
    runner.MAX_REPS = 60
    runner.TARGET = 2.5

    samples = [
        {
            **s,
            "prediction": s["expected_prediction"]
        }
        for s in samples
    ]

    image_id = runner.fleet.run([
        "docker", "image", "inspect",
        "-f", "{{.Id}}", IMAGE
    ])

    density = json.loads(
        (DENSITY / "manifest.json").read_text()
    )

    runner.require(
        runner.fleet.sha(WASM) == density["wasm_sha256"],
        "LR Wasm provenance mismatch"
    )

    runner.require(
        runner.fleet.sha(GOLD) == density["golden_sha256"],
        "LR golden provenance mismatch"
    )

    runner.require(
        image_id == density["docker_image_id"],
        "LR Docker image provenance mismatch"
    )

    manifest = {
        "model": model,
        "role": "held-out light workload onboarding",
        "tenant_anchors": list(runner.LEVELS),
        "rate_anchors": list(runner.RATES),
        "backends": list(runner.BACKENDS),
        "minimum_repetitions": 20,
        "maximum_repetitions": 60,
        "relative_ci_target_pct": 2.5,
        "duration_seconds": runner.SECONDS,
        "server_cpu": runner.SERVER_CPU,
        "client_cpu": runner.CLIENT_CPU,
        "wasm_sha256": runner.fleet.sha(WASM),
        "golden_sha256": runner.fleet.sha(GOLD),
        "gateway_sha256": runner.fleet.sha(runner.GATE),
        "loadgen_sha256": runner.fleet.sha(runner.GEN),
        "docker_image_id": image_id
    }

    path = runner.OUT / "MANIFEST.json"

    if path.exists():
        runner.require(
            json.loads(path.read_text()) == manifest,
            "LR onboarding configuration changed"
        )
    else:
        runner.save(path, manifest)

    locks = [
        ROOT / "research_enhancement/.comet_v2_foundation.lock",
        ROOT / (
            "research_enhancement/automated_supervisor_workplan/"
            ".master.lock"
        ),
        ROOT / (
            "research_enhancement/reports/"
            "wp4_scaled_controlled_density/.single_runner.lock"
        ),
        BASE / ".single_runner.lock"
    ]

    handles = []
    results = []

    try:
        for path in locks:
            handle = path.open("a+")
            handles.append(handle)
            fcntl.flock(
                handle,
                fcntl.LOCK_EX | fcntl.LOCK_NB
            )

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 8200))

        print("WP6 LR SPARSE ONBOARDING STARTED", flush=True)
        print("MODEL:", model, flush=True)

        for n in runner.LEVELS:
            for backend in runner.BACKENDS:
                results.extend(
                    runner.campaign(
                        n, backend, image_id, samples
                    )
                )

                runner.save(runner.OUT / "STATE.json", {
                    "completed_conditions": len(results),
                    "total_conditions": 18,
                    "results": results
                })

                print(
                    f"WP6 LR ONBOARDING {len(results)}/18",
                    flush=True
                )

        runner.save(runner.OUT / "FINAL_SUMMARY.json", {
            "conditions": len(results),
            "precision_passed": sum(
                r["precision_ok"] for r in results
            ),
            "correctness_passed": sum(
                r["correctness_pass"] for r in results
            ),
            "results": results
        })

        print("WP6 LR ONBOARDING COMPLETE", flush=True)

    finally:
        for handle in reversed(handles):
            handle.close()

if __name__ == "__main__":
    main()
