#!/usr/bin/env python3

import os
import json
import fcntl
import socket
import importlib.util
import sys
import dataclasses
from pathlib import Path

import COMET_WP6_Homogeneous as existing
import COMET_WP5_Tenant_Profile as runner

ROOT = runner.ROOT
BASE = existing.BASE
REPORTS = existing.REPORTS

MODELS = ("lr", "rf_trees_400", "svm_c_0p03")
BACKENDS = ("wasmtime", "docker")
HELDOUT = existing.HELDOUT

OUT = BASE/"heldout"
OUT.mkdir(parents=True, exist_ok=True)

def load(path):
    return json.loads(path.read_text())

def save(path, data):
    runner.save(path, data)

def serialise(obj):
    if dataclasses.is_dataclass(obj):
        return dataclasses.asdict(obj)
    raise TypeError(type(obj).__name__)

def configure_lr():

    old = BASE/"lr_onboarding"

    manifest = load(old/"MANIFEST.json")

    runner.MODEL = "lr"

    runner.WASM = ROOT/(
        "wasm/tenant_lr_real/target/"
        "wasm32-unknown-unknown/release/"
        "tenant_lr_real.wasm"
    )

    runner.GOLDEN = ROOT/(
        "research_enhancement/v2_references/"
        "lr_iris_golden_v1.json"
    )

    runner.REFERENCE = runner.GOLDEN

    runner.OUT = BASE/"heldout/lr"
    runner.OUT.mkdir(parents=True, exist_ok=True)

    for path, key in (
        (runner.WASM, "wasm_sha256"),
        (runner.GOLDEN, "golden_sha256"),
        (runner.GATE, "gateway_sha256"),
        (runner.GEN, "loadgen_sha256")
    ):
        assert runner.fleet.sha(path) == manifest[key], key

    image = manifest["docker_image_id"]

    runner.fleet.run([
        "docker", "image", "inspect", image
    ])

    samples = [
        {
            **s,
            "prediction": s["expected_prediction"]
        }
        for s in load(runner.GOLDEN)["records"]
    ]

    config = {
        **manifest,
        "role": "held-out homogeneous evaluation",
        "conditions": HELDOUT
    }

    path = runner.OUT/"MANIFEST.json"

    if path.exists():
        assert load(path) == json.loads(json.dumps(config))
    else:
        save(path, config)

    return image, samples


def import_scheduler(checkpoint):

    candidates = [
        ROOT/p for p in checkpoint["sha256"]
        if Path(p).name == "scheduler_v2.py"
    ]

    assert len(candidates) == 1, candidates

    spec = importlib.util.spec_from_file_location(
        "scheduler_v2_frozen", candidates[0]
    )

    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    return module


def freeze_decisions(scheduler, profiles):

    target = OUT/"PROSPECTIVE_DECISIONS.json"

    if target.exists():
        print("Preserving existing prospective decisions",
              flush=True)
        return load(target)

    scenarios = []
    static = {}

    for model in MODELS:

        # Select one static backend using onboarding data only.
        ranking = {}

        for backend in BACKENDS:

            p = profiles[model][backend]

            memory = [
                v["mean_mib"]
                for v in p["memory_by_tenant"].values()
            ]

            latency = [
                point["p95_ms"]
                for curve in
                p["tenant_conditioned_serving"].values()
                for point in curve.values()
            ]

            ranking[backend] = (
                sum(memory)/len(memory),
                sum(latency)/len(latency),
                backend
            )

        static[model] = min(
            ranking, key=ranking.get
        )

        for n, rates in HELDOUT.items():

            for rate in rates:

                mem = {
                    b: scheduler.estimate_memory(
                        profiles[model][b], n
                    )["mean_mib"]
                    for b in BACKENDS
                }

                lat = {
                    b: scheduler.estimate_serving(
                        profiles[model][b], n, rate
                    )["p95_ms"]
                    for b in BACKENDS
                }

                # Freeze constraints before observing held-out data.
                budgets = {
                    "constrained": min(mem.values())*.9,
                    "selective": sum(mem.values())/2,
                    "relaxed": max(mem.values())*1.25
                }

                slas = {
                    "tight": min(lat.values())*.9,
                    "selective": sum(lat.values())/2,
                    "relaxed": max(lat.values())*1.25
                }

                for budget_name, budget in budgets.items():

                    for sla_name, sla in slas.items():

                        decision = scheduler.decide(
                            profiles, model, rate, n,
                            budget, sla,
                            max_error_rate=0.0
                        )

                        scenarios.append({
                            "model": model,
                            "tenants": n,
                            "offered_rps": rate,
                            "budget_class": budget_name,
                            "sla_class": sla_name,
                            "memory_budget_mib": budget,
                            "sla_p95_ms": sla,
                            "max_error_rate": 0.0,
                            "best_static_backend":
                                static[model],
                            "comet_decision": decision
                        })

    payload = {
        "profile_sha256": runner.fleet.sha(
            BASE/"WP6_SPARSE_PROFILES.json"
        ),
        "heldout_results_used": False,
        "best_static": static,
        "best_static_definition":
            "Lowest mean onboarding application PSS; "
            "mean onboarding P95 breaks ties",
        "scenarios": scenarios
    }

    payload = json.loads(
        json.dumps(payload, default=serialise)
    )

    save(target, payload)

    print("PROSPECTIVE SCENARIOS:",
          len(scenarios), flush=True)

    print("FROZEN BEST-STATIC:",
          static, flush=True)

    return payload


original_loadgen = runner.loadgen

def memory_snapshot(pids):

    processes = {}

    for name, pid in pids.items():

        try:
            values = runner.fleet.memory(pid)

            processes[name] = {
                "pss_mib": float(values[0]),
                "rss_mib": float(values[1]),
                "private_mib": float(values[2]),
                "shared_mib": float(values[3])
            }

        except Exception as exc:

            processes[name] = {
                "unavailable": str(exc)
            }

    complete = all(
        "pss_mib" in v for v in processes.values()
    )

    return {
        "complete": complete,
        "application_pss_mib": (
            sum(v["pss_mib"] for v in processes.values())
            if complete else None
        ),
        "processes": processes
    }


def measured_loadgen(arguments, log, pids, resource_path):

    inference = "/infer" in " ".join(
        map(str, arguments)
    )

    if not inference:
        return original_loadgen(
            arguments, log, pids, resource_path
        )

    before = memory_snapshot(pids)

    original_loadgen(
        arguments, log, pids, resource_path
    )

    after = memory_snapshot(pids)

    path = resource_path.with_name(
        resource_path.name.replace(
            ".resources.json", ".memory.json"
        )
    )

    save(path, {
        "before": before,
        "after": after,
        "scope": "Resident application PSS snapshots "
                 "before and after live serving",
        "peak_memory_measured": False
    })


def main():

    assert os.environ.get("TMUX")

    checkpoint = load(
        REPORTS/"wp5_scheduler_v2/finalisation/"
        "SCHEDULER_CHECKPOINT.json"
    )

    assert checkpoint["scheduler_logic_frozen"]

    for path, expected in checkpoint["sha256"].items():
        assert runner.fleet.sha(ROOT/path) == expected, path

    profiles = load(
        BASE/"WP6_SPARSE_PROFILES.json"
    )["profiles"]

    scheduler = import_scheduler(checkpoint)

    runner.loadgen = measured_loadgen

    locks = [
        ROOT/"research_enhancement/.comet_v2_foundation.lock",
        ROOT/(
            "research_enhancement/"
            "automated_supervisor_workplan/.master.lock"
        ),
        runner.fleet.OUT/".single_runner.lock",
        BASE/".single_runner.lock"
    ]

    handles = []
    results = []

    try:

        for path in locks:
            h = path.open("a+")
            handles.append(h)
            fcntl.flock(
                h, fcntl.LOCK_EX | fcntl.LOCK_NB
            )

        with socket.socket() as sock:
            sock.bind(("127.0.0.1",8200))

        freeze_decisions(scheduler, profiles)

        print("WP6 HOMOGENEOUS HELDOUT STARTED",
              flush=True)

        for model in MODELS:

            if model == "lr":
                image, samples = configure_lr()
            else:
                image, samples = existing.configure(
                    model, "heldout"
                )

            model_results = []

            for n, rates in HELDOUT.items():

                runner.RATES = rates

                for backend in BACKENDS:

                    completed = runner.campaign(
                        n, backend, image, samples
                    )

                    model_results.extend(completed)
                    results.extend(completed)

                    save(OUT/"STATE.json", {
                        "completed_conditions": len(results),
                        "total_conditions": 24,
                        "results": results
                    })

                    print(
                        f"WP6 HELDOUT {len(results)}/24",
                        flush=True
                    )

            save(runner.OUT/"FINAL_SUMMARY.json", {
                "model": model,
                "conditions": len(model_results),
                "results": model_results
            })

        save(OUT/"FINAL_SUMMARY.json", {
            "conditions": len(results),
            "precision_passed": sum(
                r["precision_ok"] for r in results
            ),
            "correctness_passed": sum(
                r["correctness_pass"] for r in results
            ),
            "results": results
        })

        print("WP6 HOMOGENEOUS HELDOUT COMPLETE",
              flush=True)

    finally:

        for h in reversed(handles):
            h.close()


if __name__ == "__main__":
    main()
