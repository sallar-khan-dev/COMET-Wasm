#!/usr/bin/env python3

import os
import json
import fcntl
import socket
import signal
import subprocess
import time
import hashlib
import urllib.request
from pathlib import Path

import COMET_WP6_Heldout as heldout
import COMET_WP5_Tenant_Profile as runner

ROOT = runner.ROOT
BASE = heldout.BASE
OUT = BASE/"mixed_tenant"

CONFIG = json.loads(
    (OUT/"MIXED_CONFIG.json").read_text()
)

PROFILES = json.loads(
    (BASE/"WP6_SPARSE_PROFILES.json").read_text()
)["profiles"]

MODELS = tuple(CONFIG["models"])
BACKENDS = ("wasmtime", "docker")

CHECKPOINT = json.loads(
    (heldout.REPORTS/
     "wp5_scheduler_v2/finalisation/"
     "SCHEDULER_CHECKPOINT.json").read_text()
)

scheduler = heldout.import_scheduler(CHECKPOINT)

def save(path, data):
    runner.save(path, data)

def load(path):
    return json.loads(path.read_text())

def post(url, body):
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    with urllib.request.urlopen(
        request, timeout=10
    ) as response:
        return json.loads(response.read())

def memory(pid, container=None):

    try:
        text = Path(
            f"/proc/{pid}/smaps_rollup"
        ).read_text()

    except OSError:

        if not container:
            raise

        text = subprocess.check_output([
            "docker", "exec", "-u", "0",
            container, "cat",
            "/proc/1/smaps_rollup"
        ], text=True, timeout=30)

    fields = {}

    for line in text.splitlines():
        p = line.split()
        if len(p) >= 2 and p[1].isdigit():
            fields[p[0].rstrip(":")] = int(p[1])

    return fields["Pss"]/1024

def snapshot(gateway, containers):

    values = {"gateway": memory(gateway.pid)}

    for name in containers:

        pid = int(runner.fleet.run([
            "docker", "inspect", "-f",
            "{{.State.Pid}}", name
        ]))

        values[name] = memory(pid, name)

    return {
        "application_pss_mib": sum(values.values()),
        "processes": values
    }

def provision(model, tenant, containers):

    name = f"cometwp6mix_{os.getpid()}_{tenant}"

    runner.fleet.run([
        "docker", "run", "-d",
        "--name", name,
        "--network", "bridge",
        "--cpuset-cpus", str(runner.SERVER_CPU),
        "--pids-limit", "16",
        "--memory", "128m",
        "-e", "TOKIO_WORKER_THREADS=1",
        "-p", "127.0.0.1::8085",
        CONFIG["models"][model]["docker_image_id"]
    ])

    containers.append(name)

    port = runner.fleet.run([
        "docker", "port", name, "8085/tcp"
    ]).rsplit(":",1)[-1]

    return f"http://127.0.0.1:{port}/infer"

def predict_marginal(profile, count):

    after = scheduler.estimate_memory(
        profile, count+1
    )["mean_mib"]

    if count == 0:
        return after

    before = scheduler.estimate_memory(
        profile, count
    )["mean_mib"]

    return max(0.0, after-before)

def admit_new(model, tenant, active, gateway,
              containers, rate, budget, sla):

    current = snapshot(gateway, containers)

    used = current["application_pss_mib"]
    remaining = max(0.0, budget-used)

    total_rate = (len(active)+1)*rate

    candidates = []

    for backend in BACKENDS:

        count = sum(
            r["model"] == model
            and r["backend"] == backend
            for r in active.values()
        )

        profile = PROFILES[model][backend]

        marginal = predict_marginal(profile, count)

        predicted_memory = scheduler.estimate_memory(
            profile, count+1
        )["mean_mib"]

        # Translate remaining global application memory
        # into the candidate's homogeneous profile budget.
        effective_budget = (
            predicted_memory + remaining - marginal
        )

        decision = scheduler.decide(
            PROFILES, model, total_rate, count+1,
            max(effective_budget, 1e-9),
            sla, max_error_rate=0.0
        )

        candidate = next(
            c for c in decision["candidates"]
            if c["backend"] == backend
        )

        feasible = (
            candidate["feasible"]
            and marginal <= remaining
        )

        candidates.append({
            "backend": backend,
            "model_backend_count": count,
            "marginal_memory_mib": marginal,
            "predicted_total_load_rps": total_rate,
            "feasible": feasible,
            "reasons": candidate["reasons"],
            "estimated_p95_ms": (
                candidate["estimate"].p95_ms
                if candidate["estimate"] else None
            )
        })

    eligible = [
        c for c in candidates if c["feasible"]
    ]

    result = {
        "tenant": tenant,
        "model": model,
        "memory_before_mib": used,
        "remaining_memory_mib": remaining,
        "memory_budget_mib": budget,
        "sla_p95_ms": sla,
        "candidates": candidates,
        "admitted": False,
        "backend": None
    }

    if not eligible:
        return result

    selected = min(
        eligible,
        key=lambda c: (
            c["marginal_memory_mib"],
            c["estimated_p95_ms"],
            c["backend"]
        )
    )["backend"]

    url = (
        provision(model, tenant, containers)
        if selected == "docker" else None
    )

    route = {
        "model": model,
        "backend": selected,
        "url": url
    }

    response = post(
        "http://127.0.0.1:8200/admitted-route",
        {
            "tenant_id": tenant,
            "route": route
        }
    )

    assert response["cached"] is True
    assert response["backend"] == selected
    assert response["model"] == model
    assert response["tenant_id"] == tenant

    active[tenant] = route

    result.update({
        "admitted": True,
        "backend": selected,
        "route_cached": True,
        "memory_after_mib": snapshot(
            gateway, containers
        )["application_pss_mib"]
    })

    return result

def make_trace(folder, tenant, model, rate):

    reference = Path(
        CONFIG["models"][model]["reference"]
    )

    trace = folder/f"tenant_{tenant}_trace.json"

    if not trace.exists():

        subprocess.run([
            os.sys.executable,
            str(runner.TRACEGEN),
            "--golden", str(reference),
            "--output", str(trace),
            "--count", str(rate*runner.SECONDS),
            "--seed", "42",
            "--tenants", str(tenant+1)
        ], check=True, stdout=subprocess.DEVNULL)

        data = load(trace)

        # All requests in this stream target the
        # admitted tenant's global route identifier.
        for request in data["requests"]:
            request["tenant_slot"] = tenant

        save(trace, data)

    return trace, reference

def run_streams(folder, active, rate):

    processes = []
    results = []

    try:

        for tenant, route in sorted(active.items()):

            model = route["model"]
            backend = route["backend"]

            trace, reference = make_trace(
                folder, tenant, model, rate
            )

            prefix = folder/f"tenant_{tenant}"

            log = Path(str(prefix)+".log").open("w")

            process = subprocess.Popen([
                "taskset", "-c",
                str(runner.CLIENT_CPU),
                str(runner.GEN),
                str(trace), str(reference),
                "http",
                "http://127.0.0.1:8200/infer",
                backend,
                str(rate), "3000", "128",
                str(prefix)
            ], cwd=ROOT, stdout=log,
                stderr=subprocess.STDOUT)

            processes.append((
                process, log, prefix, trace,
                tenant, model, backend,
                time.monotonic()
            ))

        for process, log, prefix, trace, tenant, model, \
                backend, started in processes:

            assert process.wait(timeout=180) == 0, prefix

            runner.MODEL = model

            row = runner.analyse_trial(
                prefix,
                load(trace)["requests"],
                backend
            )

            assert row["correctness_pass"], prefix

            row.update({
                "tenant": tenant,
                "model": model,
                "backend": backend,
                "offered_rps": rate,
                "client_wall_elapsed_s":
                    time.monotonic()-started,
                "trace_sha256":
                    hashlib.sha256(
                        trace.read_bytes()
                    ).hexdigest()
            })

            results.append(row)

            raw = Path(str(prefix)+".requests.jsonl")

            if raw.exists():
                runner.compress_raw(raw)

        return results

    finally:

        for process, log, *_ in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
            log.close()

def repetition(rep):

    folder = OUT/f"rep{rep:02d}"
    folder.mkdir(exist_ok=True)

    target = folder/"RESULT.json"

    if target.exists():
        return load(target)

    containers = []
    gateway = None

    # Bootstrap one independent Wasmtime tenant per
    # workload to preload all three model adapters.
    active = {
        i: {
            "model": model,
            "backend": "wasmtime",
            "url": None
        }
        for i,model in enumerate(MODELS)
    }

    routes = folder/"routes.json"

    save(routes, {
        str(k): v for k,v in active.items()
    })

    env = os.environ.copy()

    env.update({
        "COMET_INGRESS_WORKERS": "1",
        "COMET_WASM_WORKERS": "1"
    })

    for model in MODELS:
        env[f"COMET_{model.upper()}_WASM_PATH"] = (
            CONFIG["models"][model]["wasm"]
        )

    phases = []

    gateway_log = (folder/"gateway.log").open("a")

    try:

        gateway = subprocess.Popen([
            "taskset", "-c", str(runner.SERVER_CPU),
            str(runner.GATE), str(routes)
        ], cwd=ROOT, env=env,
            stdout=gateway_log,
            stderr=subprocess.STDOUT,
            start_new_session=True)

        runner.fleet.ready()

        initial = snapshot(gateway, containers)

        initial_pss = initial["application_pss_mib"]

        # Predeclared phase headroom in MiB.
        headroom = {1: 25.0, 2: 10.0, 3: 0.01}

        tenant = len(active)

        for phase in CONFIG["phases"]:

            phase_id = phase["phase"]
            rate = phase["offered_rps_per_tenant"]

            phase_dir = folder/f"phase{phase_id}"
            phase_dir.mkdir(exist_ok=True)

            before_routes = dict(active)

            before_memory = snapshot(
                gateway, containers
            )

            budget = (
                before_memory["application_pss_mib"]
                + headroom[phase_id]
            )

            # SLA derived from sparse onboarding only.
            sla = max(
                point["p95_ms"]
                for model in MODELS
                for backend in BACKENDS
                for curve in PROFILES[model][backend][
                    "tenant_conditioned_serving"
                ].values()
                for point in curve.values()
            )*1.25

            admissions = []

            for model in MODELS:

                decision = admit_new(
                    model, tenant, active,
                    gateway, containers,
                    rate, budget, sla
                )

                admissions.append(decision)
                tenant += 1

            for old_id, route in before_routes.items():
                assert active[old_id] == route

            save(phase_dir/"ADMISSIONS.json", admissions)

            serving_before = snapshot(
                gateway, containers
            )

            streams = run_streams(
                phase_dir, active, rate
            )

            serving_after = snapshot(
                gateway, containers
            )

            pss = max(
                serving_before["application_pss_mib"],
                serving_after["application_pss_mib"]
            )

            phase_result = {
                "phase": phase_id,
                "rate_per_tenant": rate,
                "total_offered_rps": len(active)*rate,
                "memory_budget_mib": budget,
                "sla_p95_ms": sla,
                "application_pss_mib": pss,
                "memory_violation": pss > budget,
                "admissions": admissions,
                "routes": {
                    str(k): v for k,v in active.items()
                },
                "streams": streams,
                "mean_p95_ms": sum(
                    r["P95_ms"] for r in streams
                )/len(streams),
                "goodput_rps": sum(
                    r["goodput_rps"] for r in streams
                ),
                "completion_rate": (
                    sum(r["successful"] for r in streams)
                    /sum(r["offered"] for r in streams)
                ),
                "sla_violations": sum(
                    r["P95_ms"] > sla
                    for r in streams
                ),
                "no_migration": True,
                "correctness_pass": all(
                    r["correctness_pass"]
                    for r in streams
                )
            }

            phases.append(phase_result)

            save(
                phase_dir/"RESULT.json",
                phase_result
            )

            print(
                f"MIXED REP={rep} PHASE={phase_id} "
                f"TENANTS={len(active)} "
                f"PSS={pss:.4f} MiB "
                f"COMPLETION="
                f"{phase_result['completion_rate']:.6f}",
                flush=True
            )

        result = {
            "repetition": rep,
            "initial_pss_mib": initial_pss,
            "phases": phases
        }

        save(target, result)

        return result

    finally:

        if gateway and gateway.poll() is None:

            os.killpg(gateway.pid, signal.SIGTERM)

            try:
                gateway.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(gateway.pid, signal.SIGKILL)
                gateway.wait()

        gateway_log.close()

        if containers:
            runner.fleet.run([
                "docker", "rm", "-f", *containers
            ], timeout=180, check=False)

def assess(results):

    summary = {}

    for phase in (1,2,3):

        rows = [
            r["phases"][phase-1] for r in results
        ]

        metrics = {}

        for key in (
            "application_pss_mib",
            "mean_p95_ms",
            "goodput_rps",
            "completion_rate"
        ):
            metrics[key] = runner.precision([
                r[key] for r in rows
            ])

        summary[str(phase)] = metrics

    accepted = all(
        stat["precision_ok"]
        for metrics in summary.values()
        for stat in metrics.values()
    )

    return summary, accepted

def main():

    assert os.environ.get("TMUX")

    for path, digest in CHECKPOINT["sha256"].items():
        assert runner.fleet.sha(ROOT/path) == digest

    assert runner.fleet.sha(
        BASE/"WP6_SPARSE_PROFILES.json"
    ) == CONFIG["profile_sha256"]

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

        for rep in range(1,61):

            results.append(repetition(rep))

            precision, accepted = assess(results)

            save(OUT/"STATE.json", {
                "completed_repetitions": len(results),
                "precision": precision,
                "accepted": accepted
            })

            print(
                f"MIXED PRECISION REP={rep} "
                f"ACCEPTED={accepted}",
                flush=True
            )

            if accepted or rep == 60:

                save(OUT/"FINAL_SUMMARY.json", {
                    "repetitions": len(results),
                    "precision_passed": accepted,
                    "precision": precision,
                    "migration_allowed": False,
                    "results": results
                })

                print(
                    "WP6 MIXED-TENANT EVALUATION COMPLETE",
                    flush=True
                )

                break

    finally:
        for h in reversed(handles):
            h.close()

if __name__ == "__main__":
    main()
