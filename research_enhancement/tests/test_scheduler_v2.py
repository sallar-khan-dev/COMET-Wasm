import unittest

from research_enhancement.scheduler_v2 import (
    decide,
    interpolate,
    estimate_serving,
    UnsupportedOperatingPoint
)


def example():

    def profile(memory, latency):

        def timing(value):
            return {
                "mean_ns": value,
                "precision_ok": True,
                "coverage_ok": True
            }

        def point(p95):
            return {
                "p95_ms": p95,
                "p95_precision_ok": True,
                "completion_rate": 1.0,
                "error_rate": 0.0,
                "correctness_pass": True,
                "precision_ok": True,
                "request_path": {
                    "isolated_execution_ns": timing(1000),
                    "nonexecution_total_ns": timing(2000),
                    "request_total_ns": timing(3000)
                }
            }

        return {
            "memory_by_tenant": {
                "1": {
                    "mean_mib": memory,
                    "precision_ok": True
                },
                "20": {
                    "mean_mib": memory+20,
                    "precision_ok": True
                }
            },
            "tenant_conditioned_serving": {
                "1": {
                    "100": point(latency),
                    "200": point(latency+1)
                },
                "20": {
                    "100": point(latency+1),
                    "200": point(latency+2)
                }
            },
            "compute": {
                "native_kernel": {
                    "mean_ns": 500,
                    "accepted": True
                },
                "wasmtime_typed_guest_call": {
                    "mean_ns": 1000,
                    "accepted": True
                },
                "wasmtime_to_native_ratio": 2.0
            },
            "interpolation": {
                "p95_correction_factor": 1.05
            }
        }

    return {
        "demo": {
            "wasmtime": profile(40, 3),
            "docker": profile(20, 4)
        }
    }


class TestPolicy(unittest.TestCase):

    def test_memory_first(self):
        result = decide(
            example(), "demo", 100, 1, 100, 10
        )
        self.assertEqual(result["backend"], "docker")

    def test_p95_feasibility(self):
        result = decide(
            example(), "demo", 100, 1, 100, 3.5
        )
        self.assertEqual(result["backend"], "wasmtime")

    def test_rejection(self):
        result = decide(
            example(), "demo", 100, 1, 10, 2
        )
        self.assertFalse(result["admitted"])

    def test_no_extrapolation(self):
        with self.assertRaises(UnsupportedOperatingPoint):
            interpolate({1:2, 20:4}, 21)

    def test_unsupported_load(self):
        result = decide(
            example(), "demo", 400, 1, 100, 10
        )
        self.assertFalse(result["admitted"])

    def test_conservative_interpolation(self):
        p = example()["demo"]["wasmtime"]
        result = estimate_serving(p, 1, 150)
        self.assertAlmostEqual(result["p95_ms"], 3.675)

    def test_measured_anchor_unchanged(self):
        p = example()["demo"]["wasmtime"]
        result = estimate_serving(p, 1, 100)
        self.assertEqual(result["p95_ms"], 3.0)

    def test_error_feasibility(self):
        profiles = example()

        point = profiles["demo"]["docker"][
            "tenant_conditioned_serving"
        ]["1"]["100"]

        point["error_rate"] = 0.01
        point["completion_rate"] = 0.99

        result = decide(
            profiles, "demo", 100, 1, 100, 10
        )

        self.assertEqual(result["backend"], "wasmtime")

    def test_precision_retained(self):
        profiles = example()

        profiles["demo"]["docker"][
            "tenant_conditioned_serving"
        ]["1"]["100"]["precision_ok"] = False

        result = decide(
            profiles, "demo", 100, 1, 100, 10
        )

        docker = next(
            c for c in result["candidates"]
            if c["backend"] == "docker"
        )

        self.assertFalse(
            docker["compute_explanation"]
            ["statistical_precision"]
            ["serving_precision_ok"]
        )


if __name__ == "__main__":
    unittest.main()
