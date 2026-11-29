#!/usr/bin/env python3
"""Supervisor Section 4: tenant-conditioned profiling.

Reuses existing validated RF-100 model, controlled fleet
configuration, Rust ingress, loadgen and deterministic trace.
"""

import csv
import fcntl
import gzip
import hashlib
import json
import math
import os
import shutil
import signal
import statistics
import subprocess
import time
from pathlib import Path

from scipy.stats import t

import COMET_WP4_Scaled_Controlled_Density as fleet

ROOT = Path("/home/sallar/wasiMultitenant")

MODEL = "rf_trees_100"
LEVELS = (5, 10, 50, 100)
RATES = (300, 1200)
VALIDATION_POINTS = {5: 300, 10: 1200, 50: 300, 100: 1200}
BACKENDS = ("wasmtime", "docker")

MIN_REPS, MAX_REPS = 20, 60
TARGET = 2.5
SECONDS = 15

SERVER_CPU, CLIENT_CPU = 0, 1

GEN = ROOT / (
    "research_enhancement/v2_loadgen/target/"
    "release/comet_v2_loadgen"
)

GATE = fleet.GATE

TRACEGEN = ROOT / (
    "research_enhancement/v2_workloads/generate_trace.py"
)

WP4 = ROOT / "research_enhancement/wp4_compute_crossover"

WASM = WP4 / (
    "generated/rf_trees_100/wasm/target/"
    "wasm32-unknown-unknown/release/tenant_rf_real.wasm"
)

GOLDEN = WP4 / "validation/rf_trees_100_golden.json"

DENSITY = ROOT / (
    "research_enhancement/reports/"
    "wp4_scaled_controlled_density/rf_trees_100"
)

OLD = ROOT / (
    "research_enhancement/reports/"
    "wp4_scaled_gateway_adaptive/rf_trees_100/"
    "20261126_144403_3036761"
)

REFERENCE = OLD / "rf_trees_100_golden_v2.json"

OUT = ROOT / (
    "research_enhancement/reports/"
    "wp5_scheduler_v2/interpolation_validation/rf_trees_100"
)

OUT.mkdir(parents=True, exist_ok=True)

METRICS = (
    "P50_ms", "P95_ms", "P99_ms",
    "goodput_rps", "completion_rate"
)


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def save(path, value):
    fleet.save(path, value)


def precision(values):
    n = len(values)
    mean = statistics.mean(values)

    half = (
        float(t.ppf(.975, n-1))
        * statistics.stdev(values)
        / math.sqrt(n)
        if n > 1 else None
    )

    pct = (
        100*half/abs(mean)
        if half is not None and mean != 0
        else None
    )

    return {
        "n": n,
        "mean": mean,
        "ci95_halfwidth": half,
        "ci95_relative_pct": pct,
        "precision_ok": (
            n >= MIN_REPS
            and pct is not None
            and pct <= TARGET
        ),
        "zero_observed": all(v == 0 for v in values)
    }


def trace_for(n, rate):
    path = OUT / f"trace_n{n}_rps{rate}.json"

    if not path.exists():
        subprocess.run([
            os.sys.executable, str(TRACEGEN),
            "--golden", str(REFERENCE),
            "--output", str(path),
            "--count", str(rate*SECONDS),
            "--seed", "42",
            "--tenants", str(n)
        ], check=True, cwd=ROOT)

    trace = json.loads(path.read_text())

    require(trace["tenant_count"] == n,
            "Trace tenant mismatch")

    require(trace["request_count"] == rate*SECONDS,
            "Trace request-count mismatch")

    require(
        trace["golden_artifact_sha256"]
        == fleet.sha(REFERENCE),
        "Golden reference mismatch"
    )

    return path, trace["requests"]


def compress_raw(path):
    target = Path(str(path)+".gz")
    temporary = Path(str(target)+".writing")

    with path.open("rb") as src:
        with gzip.open(temporary, "wb", compresslevel=3) as dst:
            shutil.copyfileobj(src, dst)

    def digest(stream):
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
        return h.hexdigest()

    with path.open("rb") as original:
        with gzip.open(temporary, "rb") as compressed:
            require(
                digest(original) == digest(compressed),
                "Compressed raw data verification failed"
            )

    temporary.replace(target)
    path.unlink()

    return target


def analyse_trial(prefix, requests, backend):
    summary = json.loads(
        Path(str(prefix)+".summary.json").read_text()
    )

    raw = Path(str(prefix)+".requests.jsonl")
    compressed = Path(str(raw)+".gz")

    opener = gzip.open if compressed.exists() else open
    source = compressed if compressed.exists() else raw

    seen = set()
    successful = 0
    mismatches = 0

    with opener(source, "rt") as f:
        for line in f:
            r = json.loads(line)
            seq = r["sequence"]

            require(
                0 <= seq < len(requests)
                and seq not in seen,
                "Invalid or duplicate request sequence"
            )

            seen.add(seq)
            expected = requests[seq]

            require(
                r["request_id"] == expected["request_id"]
                and r["tenant_slot"] == expected["tenant_slot"]
                and r["expected_prediction"]
                    == expected["expected_prediction"]
                and r["model"] == MODEL,
                "Request trace identity mismatch"
            )

            if r.get("success") is True:
                successful += 1

                if (
                    r.get("served_backend") != backend
                    or r.get("actual_prediction")
                    != expected["expected_prediction"]
                ):
                    mismatches += 1

            elif (
                r.get("actual_prediction") is not None
                and r["actual_prediction"]
                    != expected["expected_prediction"]
            ):
                mismatches += 1

            if (
                r.get("served_backend") is not None
                and r["served_backend"] != backend
            ):
                mismatches += 1

    offered = len(requests)

    require(len(seen) == offered,
            "Incomplete request evidence")

    require(summary["offered_requests"] == offered,
            "Offered count mismatch")

    require(
        summary["successful_requests"] == successful,
        "Completion count mismatch"
    )

    return {
        "offered": offered,
        "successful": successful,
        "failed": summary["failed_requests"],
        "timeouts": summary["timed_out_requests"],
        "drops": summary["dropped_requests"],
        "correctness_pass": mismatches == 0,
        "identity_or_prediction_mismatches": mismatches,
        "completion_rate": successful/offered,
        "error_rate": 1-successful/offered,
        "goodput_rps": successful/SECONDS,
        "P50_ms": summary["p50_latency_ms"],
        "P95_ms": summary["p95_latency_ms"],
        "P99_ms": summary["p99_latency_ms"]
    }


def process_status(pid):
    base = Path(f"/proc/{pid}")

    status = dict(
        line.split(":", 1)
        for line in (base/"status").read_text().splitlines()
        if ":" in line
    )

    fields = (base/"stat").read_text().rsplit(")", 1)[1].split()

    return {
        "threads": int(status["Threads"]),
        "cpu_affinity": status["Cpus_allowed_list"].strip(),
        "cpu_ticks": int(fields[11])+int(fields[12])
    }


def loadgen(arguments, log, pids, resource_path):
    samples = []

    with log.open("w") as stream:
        process = subprocess.Popen(
            ["taskset", "-c", str(CLIENT_CPU)]
            + list(map(str, arguments)),
            cwd=ROOT,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True
        )

        started = time.monotonic()

        try:
            while process.poll() is None:
                sample = {"elapsed_s": time.monotonic()-started}

                for name, pid in {
                    **pids, "loadgen": process.pid
                }.items():
                    try:
                        sample[name] = process_status(pid)
                    except OSError:
                        sample[name] = {"unavailable": True}

                samples.append(sample)

                if time.monotonic()-started > 180:
                    raise RuntimeError("Load generator timeout")

                time.sleep(.25)

            require(process.returncode == 0,
                    f"Loadgen failed: {log}")

        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()

            save(resource_path, samples)


def run_condition(n, backend, rate, folder, pids):
    result_path = folder / f"rps{rate}_RESULT.json"

    if result_path.exists():
        print("PRESERVE COMPLETED", result_path, flush=True)
        return json.loads(result_path.read_text())

    trace, requests = trace_for(n, rate)
    rows = []

    rep = 0

    while len(rows) < MAX_REPS:
        rep += 1

        prefix = folder / f"rps{rate}_rep{rep:02d}"

        summary = Path(str(prefix)+".summary.json")
        raw = Path(str(prefix)+".requests.jsonl")
        compressed = Path(str(raw)+".gz")
        log = Path(str(prefix)+".log")

        if summary.exists() and (
            raw.exists() or compressed.exists()
        ):
            print("RECOVER", prefix, flush=True)

        elif (
            summary.exists() or raw.exists()
            or compressed.exists() or log.exists()
        ):
            print("PRESERVE INCOMPLETE", prefix, flush=True)
            continue

        else:
            print(
                f"RUN {MODEL} {backend} N={n} "
                f"RPS={rate} REP={rep}",
                flush=True
            )

            loadgen([
                GEN, trace, REFERENCE, "http",
                "http://127.0.0.1:8200/infer",
                backend, rate, "3000", "128", prefix
            ], log, pids,
                Path(str(prefix)+".resources.json"))

        row = analyse_trial(prefix, requests, backend)
        row["repetition"] = rep

        if raw.exists() and not compressed.exists():
            compress_raw(raw)

        save(Path(str(prefix)+".validated.json"), row)

        rows.append(row)

        require(
            row["correctness_pass"],
            "Prediction/backend correctness failed"
        )

        stats = {
            key: precision([r[key] for r in rows])
            for key in METRICS
        }

        error_stats = precision([
            r["error_rate"] for r in rows
        ])

        # Zero observed errors have no meaningful
        # relative CI; retain that fact explicitly.
        error_precision_ok = (
            error_stats["precision_ok"]
            or (
                len(rows) >= MIN_REPS
                and error_stats["zero_observed"]
            )
        )

        accepted = (
            all(v["precision_ok"] for v in stats.values())
            and error_precision_ok
        )

        print(
            f"PRECISION N={n} {backend} RPS={rate} "
            f"runs={len(rows)} "
            f"P95_CI={stats['P95_ms']['ci95_relative_pct']} "
            f"accepted={accepted}",
            flush=True
        )

        if accepted or len(rows) == MAX_REPS:
            result = {
                "model": MODEL,
                "backend": backend,
                "physical_tenants": n,
                "offered_rps": rate,
                "repetitions": len(rows),
                "precision": stats,
                "error_statistics": error_stats,
                "precision_ok": accepted,
                "correctness_pass": True,
                "completion_rate": stats["completion_rate"]["mean"],
                "error_rate": error_stats["mean"],
                "lost_requests": sum(
                    r["offered"]-r["successful"]
                    for r in rows
                ),
                "status": (
                    "PRECISION_PASS" if accepted
                    else "PRECISION_LIMIT_REACHED"
                ),
                "runs": rows
            }

            save(result_path, result)
            return result


def campaign(n, backend, image_id, samples):
    folder = OUT / f"n{n}" / backend
    folder.mkdir(parents=True, exist_ok=True)

    completed = [
        folder / f"rps{rate}_RESULT.json"
        for rate in (VALIDATION_POINTS[n],)
    ]

    if all(p.exists() for p in completed):
        return [
            json.loads(p.read_text())
            for p in completed
        ]

    containers = []
    pids = {}
    routes = {}
    gateway = None
    gateway_log = None

    try:
        for tenant in range(n):
            route = {
                "backend": backend,
                "model": MODEL
            }

            if backend == "docker":
                name = (
                    f"cometwp5_{os.getpid()}_{n}_{tenant}"
                )

                containers.append(name)

                fleet.run([
                    "docker", "run", "-d",
                    "--name", name,
                    "--network", "bridge",
                    "--cpuset-cpus", str(SERVER_CPU),
                    "--pids-limit", "16",
                    "--memory", "128m",
                    "-e", "TOKIO_WORKER_THREADS=1",
                    "-p", "127.0.0.1::8085",
                    image_id
                ])

                port = fleet.run([
                    "docker", "port", name, "8085/tcp"
                ]).rsplit(":", 1)[-1]

                route["url"] = (
                    f"http://127.0.0.1:{port}/infer"
                )

                pids[f"docker_{tenant}"] = int(
                    fleet.run([
                        "docker", "inspect", "-f",
                        "{{.State.Pid}}", name
                    ])
                )

            routes[str(tenant)] = route

        routes_path = folder / "routes.json"
        save(routes_path, routes)

        env = os.environ.copy()
        env.update({
            "COMET_INGRESS_WORKERS": "1",
            "COMET_WASM_WORKERS": str(n),
            f"COMET_{MODEL.upper()}_WASM_PATH": str(WASM)
        })

        gateway_log = (folder/"gateway.log").open("a")

        gateway = subprocess.Popen([
            "taskset", "-c", str(SERVER_CPU),
            str(GATE), str(routes_path)
        ], cwd=ROOT, env=env,
            stdout=gateway_log,
            stderr=subprocess.STDOUT,
            start_new_session=True)

        fleet.ready()

        pids["gateway"] = gateway.pid

        # Validate the actual physical fleet.
        for tenant in range(n):
            for index, offset in enumerate((0, 7)):
                fleet.inference(
                    MODEL, backend, tenant,
                    samples[(tenant+offset) % len(samples)],
                    0, index
                )

        save(folder/"baseline_resources.json", {
            name: {
                "threads": fleet.resources(pid),
                **process_status(pid)
            }
            for name, pid in pids.items()
        })

        # Existing no-op headroom calibration.
        noop = folder/"noop"

        if not (folder/"noop.summary.json").exists():
            loadgen([
                GEN, "noop",
                "http://127.0.0.1:8200/noop",
                "4800", str(14900/4800),
                "3000", "512", noop
            ], folder/"noop.log", pids,
                folder/"noop.resources.json")
        else:
            print("Reusing completed no-op calibration", flush=True)

        no = json.loads(
            (folder/"noop.summary.json").read_text()
        )

        require(
            no["offered_requests"] == 14900
            and no["successful_requests"] == 14900,
            "No-op headroom failed"
        )

        return [
            run_condition(n, backend, rate, folder, pids)
            for rate in (VALIDATION_POINTS[n],)
        ]

    finally:
        if gateway and gateway.poll() is None:
            os.killpg(gateway.pid, signal.SIGTERM)

            try:
                gateway.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(gateway.pid, signal.SIGKILL)
                gateway.wait()

        if gateway_log:
            gateway_log.close()

        if containers:
            fleet.run([
                "docker", "rm", "-f", *containers
            ], timeout=180, check=False)


def main():
    require(bool(os.environ.get("TMUX")),
            "Run inside tmux")

    for path in (GEN, GATE, WASM, GOLDEN, REFERENCE):
        require(path.is_file(), f"Missing artifact: {path}")

    density_manifest = json.loads(
        (DENSITY/"manifest.json").read_text()
    )

    image_id = density_manifest["docker_image_id"]

    require(
        fleet.sha(WASM) == density_manifest["wasm_sha256"],
        "Wasm artifact changed since density campaign"
    )

    require(
        fleet.sha(GOLDEN) == density_manifest["golden_sha256"],
        "Golden artifact changed"
    )

    require(
        fleet.sha(GATE) == density_manifest["gateway_sha256"],
        "Ingress binary changed"
    )

    fleet.run(["docker", "image", "inspect", image_id])

    manifest = {
        "model": MODEL,
        "role": "interpolation_validation",
        "tenant_anchors": LEVELS,
        "validation_points": VALIDATION_POINTS,
        "backends": BACKENDS,
        "min_repetitions": MIN_REPS,
        "max_repetitions": MAX_REPS,
        "relative_ci_target_pct": TARGET,
        "duration_seconds": SECONDS,
        "server_cpu": SERVER_CPU,
        "client_cpu": CLIENT_CPU,
        "wasm_sha256": fleet.sha(WASM),
        "gateway_sha256": fleet.sha(GATE),
        "loadgen_sha256": fleet.sha(GEN),
        "reference_sha256": fleet.sha(REFERENCE),
        "docker_image_id": image_id
    }

    mf = OUT/"MANIFEST.json"

    if mf.exists():
        require(
            json.loads(mf.read_text())
            == json.loads(json.dumps(manifest)),
            "Campaign configuration changed"
        )
    else:
        save(mf, manifest)

    samples = json.loads(GOLDEN.read_text())["records"]

    locks = [
        ROOT/"research_enhancement/.comet_v2_foundation.lock",
        ROOT/(
            "research_enhancement/"
            "automated_supervisor_workplan/.master.lock"
        ),
        OUT/".single_runner.lock"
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

        import socket

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 8200))

        for n in LEVELS:
            for backend in BACKENDS:
                results.extend(
                    campaign(n, backend, image_id, samples)
                )

                save(OUT/"STATE.json", {
                    "completed_conditions": len(results),
                    "total_conditions": 8,
                    "results": results
                })

                print(
                    f"WP5 VALIDATION PROGRESS {len(results)}/8",
                    flush=True
                )

        save(OUT/"FINAL_SUMMARY.json", {
            "conditions": len(results),
            "precision_passed": sum(
                r["precision_ok"] for r in results
            ),
            "results": results
        })

        print("WP5 RF100 INTERPOLATION VALIDATION COMPLETE",
              flush=True)

    finally:
        for handle in reversed(handles):
            handle.close()


if __name__ == "__main__":
    main()
