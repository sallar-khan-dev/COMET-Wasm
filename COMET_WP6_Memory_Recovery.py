#!/usr/bin/env python3

import os
import json
import fcntl
import socket
import subprocess
from pathlib import Path

import COMET_WP6_Heldout as heldout
import COMET_WP5_Tenant_Profile as runner

ROOT = runner.ROOT
BASE = heldout.BASE
OUT = BASE/"memory_recovery"
OUT.mkdir(parents=True, exist_ok=True)

BACKENDS = ("wasmtime", "docker")
MODELS = ("lr", "rf_trees_400", "svm_c_0p03")

def save(path, data):
    runner.save(path, data)

def load(path):
    return json.loads(path.read_text())

def read_memory(name, pid, n):

    try:
        text = Path(
            f"/proc/{pid}/smaps_rollup"
        ).read_text()

    except OSError:

        if not name.startswith("docker_"):
            raise

        tenant = int(name.split("_")[-1])

        container = (
            f"cometwp5_{os.getpid()}_{n}_{tenant}"
        )

        text = subprocess.check_output([
            "docker", "exec", "-u", "0",
            container, "cat",
            "/proc/1/smaps_rollup"
        ], text=True, timeout=30)

    fields = {}

    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].isdigit():
            fields[parts[0].rstrip(":")] = int(parts[1])

    required = (
        "Pss", "Rss",
        "Private_Clean", "Private_Dirty",
        "Shared_Clean", "Shared_Dirty"
    )

    assert all(k in fields for k in required), name

    return {
        "pss_mib": fields["Pss"]/1024,
        "rss_mib": fields["Rss"]/1024,
        "private_mib": (
            fields["Private_Clean"] +
            fields["Private_Dirty"]
        )/1024,
        "shared_mib": (
            fields["Shared_Clean"] +
            fields["Shared_Dirty"]
        )/1024
    }


def snapshot(pids, n):

    processes = {
        name: read_memory(name, pid, n)
        for name, pid in pids.items()
    }

    return {
        "application_pss_mib": sum(
            v["pss_mib"]
            for v in processes.values()
        ),
        "processes": processes
    }


def memory_condition(n, backend, rate, folder, pids):

    target = folder/f"rps{rate}_RESULT.json"

    if target.exists():
        return load(target)

    trace, requests = runner.trace_for(n, rate)

    rows = []

    for rep in range(1, runner.MAX_REPS+1):

        prefix = folder/f"rps{rate}_memory_rep{rep:02d}"

        record = Path(str(prefix)+".memory.json")

        if record.exists():

            row = load(record)

        else:

            # Fail immediately if memory is inaccessible.
            before = snapshot(pids, n)

            print(
                f"MEMORY RUN {runner.MODEL} {backend} "
                f"N={n} RPS={rate} REP={rep}",
                flush=True
            )

            heldout.original_loadgen([
                runner.GEN, trace, runner.REFERENCE,
                "http",
                "http://127.0.0.1:8200/infer",
                backend, rate, "3000", "128", prefix
            ],
                Path(str(prefix)+".log"),
                pids,
                Path(str(prefix)+".resources.json")
            )

            after = snapshot(pids, n)

            validation = runner.analyse_trial(
                prefix, requests, backend
            )

            assert validation["correctness_pass"]

            row = {
                "repetition": rep,
                "before": before,
                "after": after,
                "pss_mib": max(
                    before["application_pss_mib"],
                    after["application_pss_mib"]
                ),
                "correctness_pass": True
            }

            raw = Path(str(prefix)+".requests.jsonl")

            if raw.exists():
                runner.compress_raw(raw)

            save(record, row)

        rows.append(row)

        stats = runner.precision([
            r["pss_mib"] for r in rows
        ])

        print(
            f"MEMORY PRECISION N={n} {backend} "
            f"RPS={rate} REP={rep} "
            f"PSS={stats['mean']:.4f} MiB "
            f"CI={stats['ci95_relative_pct']} "
            f"accepted={stats['precision_ok']}",
            flush=True
        )

        if stats["precision_ok"] or rep == runner.MAX_REPS:

            result = {
                "model": runner.MODEL,
                "backend": backend,
                "physical_tenants": n,
                "offered_rps": rate,
                "repetitions": len(rows),
                "memory_statistics": stats,
                "precision_ok": stats["precision_ok"],
                "scope": "Matched-load resident PSS snapshots",
                "peak_memory_measured": False,
                "runs": rows
            }

            save(target, result)

            return result


def main():

    assert os.environ.get("TMUX")

    checkpoint = load(
        heldout.REPORTS/
        "wp5_scheduler_v2/finalisation/"
        "SCHEDULER_CHECKPOINT.json"
    )

    for path, expected in checkpoint["sha256"].items():
        assert runner.fleet.sha(ROOT/path) == expected

    runner.run_condition = memory_condition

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

        for model in MODELS:

            if model == "lr":
                image, samples = heldout.configure_lr()
            else:
                image, samples = heldout.existing.configure(
                    model, "heldout"
                )

            runner.OUT = OUT/model
            runner.OUT.mkdir(parents=True, exist_ok=True)

            for n, rates in heldout.HELDOUT.items():

                runner.RATES = rates

                for backend in BACKENDS:

                    results.extend(
                        runner.campaign(
                            n, backend, image, samples
                        )
                    )

                    save(OUT/"STATE.json", {
                        "completed_conditions": len(results),
                        "total_conditions": 24,
                        "results": results
                    })

                    print(
                        f"WP6 MEMORY RECOVERY {len(results)}/24",
                        flush=True
                    )

        save(OUT/"FINAL_SUMMARY.json", {
            "conditions": len(results),
            "precision_passed": sum(
                r["precision_ok"] for r in results
            ),
            "total_repetitions": sum(
                r["repetitions"] for r in results
            ),
            "results": results
        })

        print("WP6 MEMORY RECOVERY COMPLETE", flush=True)

    finally:

        for h in reversed(handles):
            h.close()


if __name__ == "__main__":
    main()
