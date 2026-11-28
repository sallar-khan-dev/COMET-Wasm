#!/usr/bin/env python3
"""Supervisor Section 6: scaled-model physical tenant density."""

import csv
import fcntl
import hashlib
import json
import os
import signal
import subprocess
import time
import urllib.request
from pathlib import Path

import numpy as np
import COMET_WP2_LR_Controlled_Density as lr

ROOT = Path("/home/sallar/wasiMultitenant")
WP4 = ROOT / "research_enhancement/wp4_compute_crossover"
OUT = ROOT / "research_enhancement/reports/wp4_scaled_controlled_density"
GATE = ROOT / "serving/common_ingress/target/release/comet_common_ingress"

LEVELS = [1, 5, 10, 20, 50, 100, 200]
MIN_REPS, MAX_REPS = 20, 40
CPU = 0

MODELS = {
    "rf_trees_100": ("rf", "comet-wp4-rf-100:latest"),
    "rf_trees_200": ("rf", "comet-wp4-rf-200:latest"),
    "rf_trees_400": ("rf", "comet-wp4-rf-400:latest"),
    "svm_c_0p03": ("svm", "comet-wp4-svm-c-0p03:latest"),
    "svm_c_0p1": ("svm", "comet-wp4-svm-c-0p1:latest"),
    "svm_c_0p3": ("svm", "comet-wp4-svm-c-0p3:latest"),
    "mlp_width_64": ("mlp", "comet-wp4-mlp-64:latest"),
    "mlp_width_128": ("mlp", "comet-wp4-mlp-128:latest"),
    "mlp_width_256": ("mlp", "comet-wp4-mlp-256:latest"),
}

FIELDS = [
    "model", "backend", "tenants", "rep",
    "pss_mib", "rss_mib", "private_mib", "shared_mib",
    "gateway_pss_mib", "backend_pss_mib",
    "docker_helper_pss_mib", "helper_attribution",
    "total_threads", "cpu", "image_id"
]


def require(ok, msg):
    if not ok:
        raise RuntimeError("SAFE STOP: " + msg)


def run(args, timeout=90, check=True):
    p = subprocess.run(
        list(map(str, args)), cwd=ROOT,
        capture_output=True, text=True, timeout=timeout
    )
    if check and p.returncode:
        raise RuntimeError(
            f"{args[0]} failed: {p.stderr[-1000:]}"
        )
    return p.stdout.strip()


def save(path, obj):
    temp = path.with_suffix(path.suffix + ".writing")
    temp.write_text(json.dumps(obj, indent=2) + "\n")
    temp.replace(path)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def memory(pid):
    text = run([
        "sudo", "-n", "cat",
        f"/proc/{pid}/smaps_rollup"
    ])

    values = {}

    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[1].isdigit():
            values[fields[0].rstrip(":")] = int(fields[1])

    required = [
        "Pss", "Rss", "Private_Clean", "Private_Dirty",
        "Shared_Clean", "Shared_Dirty"
    ]

    require(
        all(k in values for k in required),
        f"Incomplete host memory fields for PID {pid}"
    )

    return np.array([
        values["Pss"],
        values["Rss"],
        values["Private_Clean"] + values["Private_Dirty"],
        values["Shared_Clean"] + values["Shared_Dirty"]
    ], dtype=float) / 1024


def resources(pid):
    text = Path(f"/proc/{pid}/status").read_text()
    fields = dict(
        line.split(":", 1)
        for line in text.splitlines() if ":" in line
    )

    require(
        fields["Cpus_allowed_list"].strip() == str(CPU),
        f"Unexpected affinity for PID {pid}"
    )

    return int(fields["Threads"])


def ready():
    deadline = time.monotonic() + 120

    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(
                "http://127.0.0.1:8200/health", timeout=2
            ) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(.2)

    raise RuntimeError("Gateway readiness failed")


def inference(model, backend, tenant, sample, rep, index):
    body = {
        "request_id": f"density-{rep}-{tenant}-{index}",
        "tenant_id": tenant,
        "model": model,
        "features": sample["features"]
    }

    response = lr.http(
        "http://127.0.0.1:8200/infer", body
    )

    require(response.get("backend") == backend,
            "Incorrect served backend")

    require(response.get("prediction") == sample["prediction"],
            "Golden prediction mismatch")

    if backend == "wasmtime":
        require(response.get("worker_id") == tenant,
                "Incorrect physical Wasm worker mapping")


def docker_helper(pid, container_id):
    # Attribute only an identifiable container-owned shim.
    # Never assign the shared Docker daemon to one tenant.
    try:
        status = Path(f"/proc/{pid}/status").read_text()
        parent = int(next(
            x.split()[1] for x in status.splitlines()
            if x.startswith("PPid:")
        ))

        cmd = Path(f"/proc/{parent}/cmdline").read_bytes()
        cmd = cmd.replace(b"\x00", b" ").decode(errors="replace")

        if "containerd-shim" in cmd and container_id in cmd:
            return parent
    except (OSError, StopIteration, ValueError):
        pass

    return None


def measure(model, backend, n, rep, info, folder):
    names = []
    pids = []
    helpers = set()
    gateway = None
    gateway_log = None
    routes = {}

    try:
        for tenant in range(n):
            route = {"model": model, "backend": backend}

            if backend == "docker":
                name = (
                    f"cometwp4density_{os.getpid()}_"
                    f"{model}_{n}_{rep}_{tenant}"
                )

                names.append(name)

                cid = run([
                    "docker", "run", "-d",
                    "--name", name,
                    "--network", "bridge",
                    "--cpuset-cpus", str(CPU),
                    "--pids-limit", "16",
                    "--memory", "128m",
                    "-e", "TOKIO_WORKER_THREADS=1",
                    "-p", "127.0.0.1::8085",
                    info["image_id"]
                ])

                port = run([
                    "docker", "port", name, "8085/tcp"
                ]).rsplit(":", 1)[-1]

                pid = int(run([
                    "docker", "inspect", "-f",
                    "{{.State.Pid}}", name
                ]))

                pids.append(pid)

                helper = docker_helper(pid, cid)
                if helper is not None:
                    helpers.add(helper)

                route["url"] = (
                    f"http://127.0.0.1:{port}/infer"
                )

            routes[str(tenant)] = route

        routes_path = folder / "current_routes.json"
        save(routes_path, routes)

        env = dict(os.environ)
        env.update({
            "COMET_INGRESS_WORKERS": "1",
            "COMET_WASM_WORKERS": str(n),
            f"COMET_{model.upper()}_WASM_PATH":
                str(info["wasm"]),
        })

        gateway_log = (
            folder / "gateway.log"
        ).open("a")

        gateway = subprocess.Popen([
            "taskset", "-c", str(CPU),
            str(GATE), str(routes_path)
        ], cwd=ROOT, env=env,
            stdout=gateway_log,
            stderr=subprocess.STDOUT,
            start_new_session=True)

        ready()

        samples = info["samples"]

        for tenant in range(n):
            for index, offset in enumerate((0, 7)):
                sample = samples[
                    (rep + tenant + offset) % len(samples)
                ]
                inference(
                    model, backend, tenant,
                    sample, rep, index
                )

        total_threads = resources(gateway.pid)
        total_threads += sum(resources(pid) for pid in pids)

        gateway_samples = []
        backend_samples = []
        helper_samples = []

        for _ in range(3):
            gateway_samples.append(memory(gateway.pid))

            backend_samples.append(
                sum((memory(pid) for pid in pids),
                    np.zeros(4))
            )

            if backend == "docker" and len(helpers) == n:
                helper_samples.append(
                    sum(memory(pid)[0] for pid in helpers)
                )

            time.sleep(.15)

        gm = np.mean(gateway_samples, axis=0)
        bm = np.mean(backend_samples, axis=0)
        total = gm + bm

        helper_pss = (
            float(np.mean(helper_samples))
            if helper_samples else None
        )

        return dict(zip(FIELDS, [
            model, backend, n, rep,
            *map(float, total),
            float(gm[0]), float(bm[0]),
            helper_pss,
            (
                "identified_container_shims_only"
                if helper_pss is not None else
                "unavailable" if backend == "docker"
                else "not_applicable"
            ),
            total_threads, CPU,
            info["image_id"] if backend == "docker"
            else "N/A"
        ]))

    finally:
        if gateway is not None and gateway.poll() is None:
            os.killpg(gateway.pid, signal.SIGTERM)
            try:
                gateway.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(gateway.pid, signal.SIGKILL)
                gateway.wait()

        if gateway_log:
            gateway_log.close()

        if names:
            run(
                ["docker", "rm", "-f", *names],
                timeout=180, check=False
            )


def precision(rows, n, backend):
    return lr.precision([
        float(row["pss_mib"]) for row in rows
        if int(row["tenants"]) == n
        and row["backend"] == backend
    ])


def run_model(model, info):
    folder = OUT / model
    folder.mkdir(parents=True, exist_ok=True)

    manifest = {
        "model": model,
        "levels": LEVELS,
        "cpu": CPU,
        "minimum_reps": MIN_REPS,
        "maximum_reps": MAX_REPS,
        "precision_target_pct": 2.5,
        "confidence_level": .95,
        "precision_methods": ["student_t", "bootstrap"],
        "wasm_sha256": sha(info["wasm"]),
        "golden_sha256": sha(info["golden"]),
        "gateway_sha256": sha(GATE),
        "runner_sha256": sha(Path(__file__).resolve()),
        "precision_source_sha256": sha(
            Path(lr.__file__).resolve()
        ),
        "docker_image_id": info["image_id"],
        "memory_snapshots": 3,
        "warmup_predictions_per_tenant": 2,
        "application_pss_includes_common_ingress": True
    }

    mf = folder / "manifest.json"

    if mf.exists():
        require(
            json.loads(mf.read_text()) == manifest,
            f"Manifest changed for {model}"
        )
    else:
        save(mf, manifest)

    raw = folder / "trials.csv"

    rows = []
    if raw.exists():
        with raw.open(newline="") as f:
            rows = list(csv.DictReader(f))

    seen = {
        (r["backend"], int(r["tenants"]), int(r["rep"]))
        for r in rows
    }

    require(len(seen) == len(rows), "Duplicate repetitions")

    print(f"MODEL START {model}", flush=True)

    for n in LEVELS:
        for rep in range(1, MAX_REPS + 1):

            status = {
                b: precision(rows, n, b)
                for b in ("wasmtime", "docker")
            }

            if all(s["accepted"] for s in status.values()):
                break

            order = (
                ("wasmtime", "docker") if rep % 2
                else ("docker", "wasmtime")
            )

            for backend in order:
                if (backend, n, rep) in seen:
                    continue

                if status[backend]["accepted"]:
                    continue

                available = next(
                    int(x.split()[1])
                    for x in Path("/proc/meminfo")
                    .read_text().splitlines()
                    if x.startswith("MemAvailable:")
                )

                require(available > 2_000_000,
                        "Available RAM below safety threshold")

                print(
                    f"RUN {model} {backend} N={n} REP={rep}",
                    flush=True
                )

                row = measure(
                    model, backend, n, rep, info, folder
                )

                with raw.open("a", newline="") as f:
                    writer = csv.DictWriter(
                        f, fieldnames=FIELDS
                    )
                    if f.tell() == 0:
                        writer.writeheader()
                    writer.writerow(row)
                    f.flush()
                    os.fsync(f.fileno())

                rows.append(row)
                seen.add((backend, n, rep))

                stats = precision(rows, n, backend)

                print(
                    f"PSS={row['pss_mib']:.4f} MiB "
                    f"CI={stats}",
                    flush=True
                )

        results = {
            str(level): {
                b: precision(rows, level, b)
                for b in ("wasmtime", "docker")
            } for level in LEVELS
        }

        save(folder / "RESULT.json", {
            "model": model,
            "precision_by_density": results,
            "all_accepted": all(
                s["accepted"]
                for v in results.values()
                for s in v.values()
            )
        })

        print(f"LEVEL COMPLETE {model} N={n}", flush=True)


def main():
    require(bool(os.environ.get("TMUX")),
            "Execute inside tmux")

    require(CPU in os.sched_getaffinity(0),
            "Required CPU unavailable")

    require(GATE.is_file(), "Missing compiled common ingress")

    run(["sudo", "-n", "-v"])

    OUT.mkdir(parents=True, exist_ok=True)

    plan = {}

    for model, (tag, image) in MODELS.items():
        wasm = (
            WP4 / "generated" / model / "wasm" / "target"
            / "wasm32-unknown-unknown" / "release"
            / f"tenant_{tag}_real.wasm"
        )

        golden = WP4 / "validation" / f"{model}_golden.json"

        require(wasm.is_file(), f"Missing {wasm}")
        require(golden.is_file(), f"Missing {golden}")

        samples = json.loads(golden.read_text())["records"]

        require(
            len(samples) >= 20 and all(
                type(s.get("prediction")) is int
                and len(s.get("features", [])) == 30
                for s in samples
            ),
            f"Invalid golden references for {model}"
        )

        image_id = run([
            "docker", "image", "inspect",
            "-f", "{{.Id}}", image
        ])

        plan[model] = {
            "wasm": wasm,
            "golden": golden,
            "samples": samples,
            "image_id": image_id
        }

    locks = [
        ROOT / "research_enhancement/.comet_v2_foundation.lock",
        ROOT / "research_enhancement/automated_supervisor_workplan/.master.lock",
        OUT / ".single_runner.lock"
    ]

    handles = []

    try:
        for path in locks:
            handle = path.open("a+")
            handles.append(handle)
            fcntl.flock(
                handle, fcntl.LOCK_EX | fcntl.LOCK_NB
            )

        # Do not interfere with another common ingress.
        import socket

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 8200))

        for model, info in plan.items():
            run_model(model, info)

        print(
            "ALL WP4 SCALED DENSITY CAMPAIGNS FINISHED",
            flush=True
        )

    finally:
        for handle in reversed(handles):
            handle.close()


if __name__ == "__main__":
    main()
