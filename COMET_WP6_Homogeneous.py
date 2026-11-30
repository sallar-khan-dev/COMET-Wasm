#!/usr/bin/env python3

import os
import json
import fcntl
import socket
from pathlib import Path

import COMET_WP5_Tenant_Profile as runner

ROOT = Path("/home/sallar/wasiMultitenant")
REPORTS = ROOT/"research_enhancement/reports"

BASE = REPORTS/"wp6_final_evaluation"
BASE.mkdir(parents=True,exist_ok=True)

MODELS = (
    "rf_trees_400",
    "svm_c_0p03"
)

BACKENDS = ("wasmtime","docker")

ANCHORS = {
    1:(100,600,2400),
    20:(100,600,2400),
    200:(100,600,2400)
}

HELDOUT = {
    5:(300,),
    10:(1200,),
    50:(300,),
    100:(1200,)
}

def save(path,data):
    runner.save(path,data)

def configure(model,phase):

    density = (
        REPORTS/"wp4_scaled_controlled_density"/model
    )

    manifest = json.loads(
        (density/"manifest.json").read_text()
    )

    generated = runner.WP4/"generated"/model

    candidates = list(
        (generated/"wasm/target/"
         "wasm32-unknown-unknown/release").glob("*.wasm")
    )

    matching = [
        p for p in candidates
        if runner.fleet.sha(p)
        == manifest["wasm_sha256"]
    ]

    assert len(matching)==1,model

    golden = (
        runner.WP4/"validation"/f"{model}_golden.json"
    )

    assert runner.fleet.sha(golden)==manifest["golden_sha256"]

    references = sorted(
        (REPORTS/"wp4_scaled_gateway_adaptive"/model)
        .glob(f"*/{model}_golden_v2.json")
    )

    assert references,model

    reference = references[-1]

    image = manifest["docker_image_id"]

    runner.fleet.run([
        "docker","image","inspect",image
    ])

    runner.MODEL = model
    runner.WASM = matching[0]
    runner.GOLDEN = golden
    runner.REFERENCE = reference
    runner.DENSITY = density

    runner.OUT = BASE/phase/model
    runner.OUT.mkdir(parents=True,exist_ok=True)

    config = {
        "model":model,
        "phase":phase,
        "wasm_sha256":runner.fleet.sha(runner.WASM),
        "golden_sha256":runner.fleet.sha(golden),
        "reference_sha256":runner.fleet.sha(reference),
        "gateway_sha256":runner.fleet.sha(runner.GATE),
        "previous_density_gateway_sha256":
            manifest["gateway_sha256"],
        "loadgen_sha256":runner.fleet.sha(runner.GEN),
        "docker_image_id":image,
        "minimum_repetitions":runner.MIN_REPS,
        "maximum_repetitions":runner.MAX_REPS,
        "relative_ci_target_pct":runner.TARGET,
        "duration_seconds":runner.SECONDS,
        "server_cpu":runner.SERVER_CPU,
        "client_cpu":runner.CLIENT_CPU,
        "conditions":(
            ANCHORS if phase=="onboarding"
            else HELDOUT
        )
    }

    mf = runner.OUT/"MANIFEST.json"

    if mf.exists():
        assert json.loads(mf.read_text())==json.loads(
            json.dumps(config)
        ),"Campaign configuration changed"
    else:
        save(mf,config)

    samples=json.loads(golden.read_text())["records"]

    return image,samples

def main():

    assert os.environ.get("TMUX"),"Run inside tmux"

    frozen = json.loads((
        REPORTS/"wp5_scheduler_v2/finalisation/"
        "SCHEDULER_CHECKPOINT.json"
    ).read_text())

    assert frozen["scheduler_logic_frozen"]

    for path,expected in frozen["sha256"].items():
        assert runner.fleet.sha(ROOT/path)==expected,(
            "Frozen artifact changed",path
        )

    locks = [
        ROOT/"research_enhancement/.comet_v2_foundation.lock",
        ROOT/("research_enhancement/"
              "automated_supervisor_workplan/.master.lock"),
        runner.fleet.OUT/".single_runner.lock",
        BASE/".single_runner.lock"
    ]

    handles=[]
    all_results=[]

    try:
        for lock in locks:
            h=lock.open("a+")
            handles.append(h)

            fcntl.flock(
                h,fcntl.LOCK_EX|fcntl.LOCK_NB
            )

        with socket.socket() as sock:
            sock.bind(("127.0.0.1",8200))

        for model in MODELS:

            image,samples=configure(
                model,"onboarding"
            )

            results=[]

            for n,rates in ANCHORS.items():

                runner.RATES=rates

                for backend in BACKENDS:

                    results.extend(
                        runner.campaign(
                            n,backend,image,samples
                        )
                    )

                    save(runner.OUT/"STATE.json",{
                        "completed_conditions":len(results),
                        "total_conditions":18,
                        "results":results
                    })

                    print(
                        f"WP6 ONBOARDING {model} "
                        f"{len(results)}/18",
                        flush=True
                    )

            save(runner.OUT/"FINAL_SUMMARY.json",{
                "model":model,
                "conditions":len(results),
                "precision_passed":sum(
                    r["precision_ok"] for r in results
                ),
                "results":results
            })

            all_results.extend(results)

        save(BASE/"ONBOARDING_SUMMARY.json",{
            "models":list(MODELS),
            "conditions":len(all_results),
            "precision_passed":sum(
                r["precision_ok"] for r in all_results
            ),
            "results":all_results,
            "heldout_started":False
        })

        print(
            "WP6 SCALED MODEL ONBOARDING COMPLETE",
            flush=True
        )

    finally:
        for h in reversed(handles):
            h.close()

if __name__=="__main__":
    main()
