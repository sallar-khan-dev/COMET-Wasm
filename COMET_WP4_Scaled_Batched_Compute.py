#!/usr/bin/env python3

import csv
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from scipy.stats import t

ROOT = Path("/home/sallar/wasiMultitenant")

WP4 = ROOT / "research_enhancement/wp4_compute_crossover"

OUT = ROOT / (
    "research_enhancement/reports/"
    "wp4_scaled_batched_compute"
)

OLD = ROOT / (
    "research_enhancement/automated_supervisor_workplan/"
    "wp3_batched_kernel/20261110_202743_847411/harness"
)

HARNESS = OUT / "harness"

MODELS = {
    "rf_trees_100": "rf",
    "rf_trees_200": "rf",
    "rf_trees_400": "rf",
    "svm_c_0p03": "svm",
    "svm_c_0p1": "svm",
    "svm_c_0p3": "svm",
    "mlp_width_64": "mlp",
    "mlp_width_128": "mlp",
    "mlp_width_256": "mlp",
}

MIN_REPS = 20
MAX_REPS = 60
THRESHOLD = 2.5
BATCH = 2000
CPU = "0"

OUT.mkdir(parents=True, exist_ok=True)


def run(cmd, **kwargs):
    print("EXEC:", " ".join(map(str, cmd)), flush=True)
    return subprocess.run(
        list(map(str, cmd)),
        check=True,
        **kwargs
    )


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def precision(values):
    x = np.asarray(values, dtype=float)
    n = len(x)

    if n < 2:
        return {"n": n, "accepted": False}

    mean = float(x.mean())

    if mean <= 0:
        raise RuntimeError("Invalid timing mean")

    half = (
        t.ppf(0.975, n - 1)
        * x.std(ddof=1)
        / np.sqrt(n)
    )

    t_pct = float(100 * half / mean)

    rng = np.random.default_rng(20261128)

    means = rng.choice(
        x, size=(5000, n), replace=True
    ).mean(axis=1)

    lo, hi = np.percentile(means, [2.5, 97.5])

    bootstrap_pct = float(
        100 * max(mean - lo, hi - mean) / mean
    )

    return {
        "n": n,
        "mean_ns": mean,
        "student_t_pct": t_pct,
        "bootstrap_pct": bootstrap_pct,
        "accepted": (
            n >= MIN_REPS
            and max(t_pct, bootstrap_pct) <= THRESHOLD
        ),
    }


def prepare_harness():
    (HARNESS / "src").mkdir(
        parents=True, exist_ok=True
    )

    for name in ("Cargo.toml", "Cargo.lock"):
        shutil.copy2(OLD / name, HARNESS / name)

    original = (OLD / "src/main.rs").read_text()

    start = original.index("fn native(")
    end = original.index("fn main()", start)

    modules = []
    branches = []

    for model, family in MODELS.items():
        source = (
            WP4 / "generated" / model
            / "docker/src/main.rs"
        ).read_text()

        start_native = source.index("const N_")
        end_native = source.index("async fn infer(")

        kernel = source[start_native:end_native]

        # Remove HTTP request/response structures.
        kernel = re.sub(
            r"#\[derive\([^\n]*\)\]\s*"
            r"struct\s+\w+\s*\{[^}]*\}",
            "",
            kernel,
            flags=re.S
        )

        kernel = kernel.replace(
            f"fn predict_{family}(",
            f"pub fn predict_{family}("
        )

        kernel = kernel.rstrip()

        # Remove any attribute belonging to the HTTP handler.
        kernel = re.sub(
            r"(?:#\[[^\n]+\]\s*)+$", "", kernel
        )

        module = model

        modules.append(
            f"mod {module} {{\n{kernel}\n}}\n"
        )

        branches.append(
            f'"{model}" => '
            f'{module}::predict_{family}(x),'
        )

    dispatch = (
        "\n".join(modules)
        + "\nfn native(x: &[f32]) -> i32 {\n"
        + 'match std::env::var("COMET_KERNEL_MODEL")'
        + '.unwrap().as_str() {\n'
        + "\n".join(branches)
        + '\n_ => panic!("Unknown model"),\n}\n}\n'
    )

    source = original[:start] + dispatch + original[end:]

    source = source.replace(
        "item.features.len()!=4",
        "item.features.len()!=30"
    )

    source = source.replace(
        "unexpected LR features",
        "unexpected scaled-model features"
    )

    # Resolve model selection outside the timed loop.
    # Avoid environment lookups during measurement.
    source = source.replace(
        "fn native(x: &[f32]) -> i32 {\n"
        'match std::env::var("COMET_KERNEL_MODEL")'
        ".unwrap().as_str() {",
        "fn select_native() -> fn(&[f32]) -> i32 {\n"
        'match std::env::var("COMET_KERNEL_MODEL")'
        ".unwrap().as_str() {"
    )

    for model, family in MODELS.items():
        source = source.replace(
            f'{model}::predict_{family}(x),',
            f'{model}::predict_{family},'
        )

    source = source.replace(
        "fn main()->Result<()> {",
        "fn main()->Result<()> {\n"
        "let native = select_native();"
    )

    (HARNESS / "src/main.rs").write_text(source)

    run([
        "cargo", "build",
        "--release", "--locked",
        "--manifest-path", HARNESS / "Cargo.toml",
        "--target-dir", HARNESS / "target"
    ])

    return HARNESS / "target/release/comet_wp3_batched_kernel"


def prepare_trace(model, directory):
    golden = WP4 / "validation" / f"{model}_golden.json"
    data = json.loads(golden.read_text())

    if isinstance(data, dict):
        for key in ("records", "requests", "samples"):
            if key in data:
                data = data[key]
                break

    if not isinstance(data, list) or not data:
        raise RuntimeError(f"Invalid golden data: {golden}")

    requests = []

    for row in data:
        features = row["features"]

        expected = row.get(
            "expected_prediction",
            row.get("prediction")
        )

        if len(features) != 30 or expected is None:
            raise RuntimeError(
                f"Invalid golden record: {model}"
            )

        requests.append({
            "features": features,
            "expected_prediction": int(expected)
        })

    path = directory / "trace.json"
    save(path, {"requests": requests})

    return path


def run_model(model, family, binary):
    directory = OUT / model
    directory.mkdir(exist_ok=True)

    result_path = directory / "RESULT.json"

    if result_path.exists():
        existing = json.loads(result_path.read_text())

        if existing.get("status") in (
            "PRECISION_PASS",
            "PRECISION_LIMIT_REACHED"
        ):
            print("PRESERVED:", model, flush=True)
            return existing

    wasm = (
        WP4 / "generated" / model
        / "wasm/target/wasm32-unknown-unknown/release"
        / f"tenant_{family}_real.wasm"
    )

    if not wasm.is_file():
        raise FileNotFoundError(wasm)

    trace = prepare_trace(model, directory)

    env = dict(os.environ)
    env["COMET_KERNEL_MODEL"] = model

    samples = []

    for path in sorted(directory.glob("rounds_*.csv")):
        if path.name.endswith(".partial.csv"):
            continue

        with path.open() as f:
            samples.extend(csv.DictReader(f))

    while True:
        native = [
            float(r["ns_per_call"])
            for r in samples
            if r["backend"] == "native"
        ]

        wasm_values = [
            float(r["ns_per_call"])
            for r in samples
            if r["backend"] == "wasmtime"
        ]

        if len(native) != len(wasm_values):
            raise RuntimeError(
                f"Unpaired measurements: {model}"
            )

        n = len(native)

        ns = precision(native)
        ws = precision(wasm_values)

        if ns["accepted"] and ws["accepted"]:
            status = "PRECISION_PASS"
            break

        if n >= MAX_REPS:
            status = "PRECISION_LIMIT_REACHED"
            break

        rounds = (
            MIN_REPS - n if n < MIN_REPS
            else min(2, MAX_REPS - n)
        )

        path = directory / (
            f"rounds_{n+1:03d}_{n+rounds:03d}.csv"
        )

        partial = path.with_suffix(".partial.csv")

        print(
            f"RUN {model}: "
            f"repetitions {n+1}-{n+rounds}",
            flush=True
        )

        run([
            "taskset", "-c", CPU,
            binary, wasm, trace,
            BATCH, rounds, partial
        ], env=env)

        with partial.open() as f:
            rows = list(csv.DictReader(f))

        if len(rows) != 2 * rounds:
            raise RuntimeError(
                f"Incomplete batched results: {model}"
            )

        for i in range(0, len(rows), 2):
            if rows[i]["checksum"] != rows[i+1]["checksum"]:
                raise RuntimeError(
                    f"Checksum mismatch: {model}"
                )

        partial.replace(path)
        samples.extend(rows)

        save(result_path, {
            "model": model,
            "status": "RUNNING",
            "completed_repetitions": n + rounds
        })

    result = {
        "model": model,
        "status": status,
        "cpu": CPU,
        "batch_per_input": BATCH,
        "repetitions": n,
        "native_kernel": ns,
        "wasmtime_typed_guest_call": ws,
        "wasmtime_to_native_ratio": (
            ws["mean_ns"] / ns["mean_ns"]
        ),
        "scope": (
            "Native kernel versus Wasmtime typed guest "
            "call with input copy excluded from timing. "
            "Wasmtime measurements include host-call overhead."
        )
    }

    save(result_path, result)

    print(
        "MODEL COMPLETE:",
        json.dumps(result),
        flush=True
    )

    return result


def main():
    if not os.environ.get("TMUX"):
        raise RuntimeError("Run inside tmux")

    locks = []

    for path in [
        ROOT / "research_enhancement/.comet_v2_foundation.lock",
        ROOT / (
            "research_enhancement/"
            "automated_supervisor_workplan/.master.lock"
        ),
        OUT / ".single_runner.lock"
    ]:
        lock = path.open("a")
        fcntl.flock(
            lock, fcntl.LOCK_EX | fcntl.LOCK_NB
        )
        locks.append(lock)

    binary = prepare_harness()

    results = []

    for model, family in MODELS.items():
        results.append(
            run_model(model, family, binary)
        )

    save(OUT / "FINAL_SUMMARY.json", {
        "conditions": len(results) * 2,
        "models": results,
        "precision_passed_models": sum(
            r["status"] == "PRECISION_PASS"
            for r in results
        ),
        "all_precision_passed": all(
            r["status"] == "PRECISION_PASS"
            for r in results
        )
    })

    print(
        "ALL WP4 SCALED BATCHED MEASUREMENTS FINISHED",
        flush=True
    )


if __name__ == "__main__":
    main()
