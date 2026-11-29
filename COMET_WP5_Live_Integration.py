import os
import json
import time
import signal
import socket
import fcntl
import subprocess
import urllib.request
import urllib.error
from pathlib import Path
from dataclasses import asdict, is_dataclass

import COMET_WP4_Scaled_Controlled_Density as fleet

from research_enhancement.admission_v2 import admit
from research_enhancement.scheduler_v2 import decide

ROOT = Path("/home/sallar/wasiMultitenant")
MODEL = "rf_trees_100"

BASE = ROOT / "research_enhancement/reports/wp5_scheduler_v2"
OUT = BASE / "live_integration"
OUT.mkdir(exist_ok=True)

manifest = json.loads(
    (BASE/"tenant_profiling"/MODEL/"MANIFEST.json").read_text()
)

profiles = json.loads(
    (BASE/"profiles_v2_partial.json").read_text()
)["profiles"]

wasm = (
    fleet.WP4/"generated"/MODEL/"wasm"/"target"
    /"wasm32-unknown-unknown"/"release"
    /"tenant_rf_real.wasm"
)

golden = fleet.WP4/"validation"/f"{MODEL}_golden.json"

samples = json.loads(golden.read_text())["records"]

fleet.require(
    fleet.sha(wasm) == manifest["wasm_sha256"],
    "Wasm artifact mismatch"
)

density_manifest = json.loads(
    (fleet.OUT/MODEL/"manifest.json").read_text()
)

fleet.require(
    fleet.sha(golden) == density_manifest["golden_sha256"],
    "Golden artifact mismatch"
)

image_id = fleet.run([
    "docker", "image", "inspect",
    "-f", "{{.Id}}", manifest["docker_image_id"]
])

fleet.require(
    image_id == manifest["docker_image_id"],
    "Docker image mismatch"
)

def http(path, body):
    req = urllib.request.Request(
        "http://127.0.0.1:8200"+path,
        data=json.dumps(body).encode(),
        headers={"Content-Type":"application/json"}
    )

    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())

def serialise(obj):
    if is_dataclass(obj):
        return asdict(obj)
    raise TypeError(type(obj).__name__)

locks = []
gateway = None
containers = []
results = []

try:
    for path in [
        ROOT/"research_enhancement/.comet_v2_foundation.lock",
        ROOT/"research_enhancement/automated_supervisor_workplan/.master.lock",
        fleet.OUT/".single_runner.lock"
    ]:
        h = path.open("a+")
        locks.append(h)
        fcntl.flock(h, fcntl.LOCK_EX | fcntl.LOCK_NB)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1",8200))

    for expected_backend in ("docker", "wasmtime"):

        print(
            "\nLIVE INTEGRATION:", expected_backend,
            flush=True
        )

        # Illustrative software-test contexts.
        sla = 5.0 if expected_backend == "docker" else 2.1

        decision = decide(
            profiles, MODEL, 100, 1, 1024, sla
        )

        fleet.require(
            decision["backend"] == expected_backend,
            "Unexpected development decision"
        )

        # Bootstrap the embedded adapter using the
        # existing static route mechanism.
        routes = {
            "0": {
                "model": MODEL,
                "backend": "wasmtime"
            }
        }

        routes_path = OUT/"bootstrap_routes.json"
        fleet.save(routes_path, routes)

        env = dict(os.environ)
        env.update({
            "COMET_INGRESS_WORKERS":"1",
            "COMET_WASM_WORKERS":"1",
            f"COMET_{MODEL.upper()}_WASM_PATH":str(wasm)
        })

        docker_url = None
        name = None

        if expected_backend == "docker":
            name = f"comet_wp5_integration_{os.getpid()}"
            containers.append(name)

            fleet.run([
                "docker","run","-d",
                "--name",name,
                "--network","bridge",
                "--cpuset-cpus","0",
                "--pids-limit","16",
                "--memory","128m",
                "-e","TOKIO_WORKER_THREADS=1",
                "-p","127.0.0.1::8085",
                image_id
            ])

            port = fleet.run([
                "docker","port",name,"8085/tcp"
            ]).rsplit(":",1)[-1]

            docker_url = f"http://127.0.0.1:{port}/infer"

            pid = int(fleet.run([
                "docker","inspect","-f",
                "{{.State.Pid}}",name
            ]))

            fleet.resources(pid)


            # RF100 Docker exposes /infer only.
            # Common ingress readiness and golden inference
            # verification follow the existing WP5 mechanism.

        with (OUT/f"{expected_backend}_gateway.log").open("w") as log:

            gateway = subprocess.Popen([
                "taskset","-c","0",
                str(fleet.GATE),str(routes_path)
            ],cwd=ROOT,env=env,
                stdout=log,stderr=subprocess.STDOUT,
                start_new_session=True)

            fleet.ready()
            fleet.resources(gateway.pid)

            result = admit(
                profiles=profiles,
                tenant_id=1,
                model=MODEL,
                offered_rps=100,
                tenants=1,
                memory_budget_mib=1024,
                sla_p95_ms=sla,
                docker_url=docker_url
            )

            fleet.require(
                result["admitted"]
                and result["route_cached"]
                and result["backend"] == expected_backend,
                f"Admission failed: {result}"
            )

            predictions = []

            for i,sample in enumerate(samples[:20]):

                body = {
                    "request_id":f"integration-{i}",
                    "tenant_id":1,
                    "model":MODEL,
                    "features":sample["features"]
                }

                response = http("/infer",body)

                fleet.require(
                    response["backend"] == expected_backend,
                    "Incorrect served backend"
                )

                fleet.require(
                    response["prediction"] == sample["prediction"],
                    "Golden prediction mismatch"
                )

                predictions.append({
                    "request_id":body["request_id"],
                    "expected":sample["prediction"],
                    "actual":response["prediction"],
                    "served_backend":response["backend"],
                    "worker_id":response.get("worker_id")
                })

            print(
                "SELECTED BACKEND:",result["backend"]
            )
            print("ROUTE CACHED:",result["route_cached"])
            print("CORRECT PREDICTIONS:",len(predictions),"/20")

            results.append({
                "backend":expected_backend,
                "admission":result,
                "predictions":predictions
            })

            os.killpg(gateway.pid,signal.SIGTERM)
            gateway.wait(timeout=15)
            gateway = None

        if name:
            fleet.run(["docker","rm","-f",name])
            containers.remove(name)

    payload = {
        "status":"PASS",
        "scope":"functional_scheduler_ingress_integration",
        "performance_experiment":False,
        "original_gateway_sha256":manifest["gateway_sha256"],
        "updated_gateway_sha256":fleet.sha(fleet.GATE),
        "results":results
    }

    (OUT/"RESULT.json").write_text(
        json.dumps(
            payload,default=serialise,
            indent=2,allow_nan=False
        )+"\n"
    )

    print("\nWP5 LIVE INTEGRATION COMPLETE",flush=True)

finally:
    if gateway is not None and gateway.poll() is None:
        os.killpg(gateway.pid,signal.SIGTERM)
        try:
            gateway.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(gateway.pid,signal.SIGKILL)
            gateway.wait()

    if containers:
        fleet.run(
            ["docker","rm","-f",*containers],
            check=False
        )

    for h in reversed(locks):
        h.close()
