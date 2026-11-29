"""COMET-Wasm V2 admission-time backend selection."""

import json
import urllib.request
import urllib.error

from research_enhancement.scheduler_v2 import decide


def admit(
    profiles,
    tenant_id,
    model,
    offered_rps,
    tenants,
    memory_budget_mib,
    sla_p95_ms,
    docker_url=None,
    max_error_rate=0.0
):
    decision = decide(
        profiles,
        model,
        offered_rps,
        tenants,
        memory_budget_mib,
        sla_p95_ms,
        max_error_rate=max_error_rate
    )

    result = {
        "tenant_id": tenant_id,
        "model": model,
        "admitted": False,
        "backend": decision["backend"],
        "route_cached": False,
        "decision": decision
    }

    if not decision["admitted"]:
        result["status"] = "REJECTED_INFEASIBLE"
        return result

    backend = decision["backend"]

    if backend == "docker" and not docker_url:
        result["status"] = "DOCKER_NOT_PROVISIONED"
        return result

    payload = {
        "tenant_id": tenant_id,
        "route": {
            "backend": backend,
            "model": model,
            "url": (
                docker_url
                if backend == "docker"
                else None
            )
        }
    }

    request = urllib.request.Request(
        "http://127.0.0.1:8200/admitted-route",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    try:
        with urllib.request.urlopen(
            request, timeout=10
        ) as response:
            cached = json.loads(response.read())

    except urllib.error.HTTPError as exc:
        result["status"] = "ROUTE_REGISTRATION_REJECTED"
        result["http_status"] = exc.code
        return result

    except (urllib.error.URLError, TimeoutError) as exc:
        result["status"] = "ROUTE_REGISTRATION_UNCONFIRMED"
        result["error"] = str(exc)
        return result

    if (
        cached.get("cached") is not True
        or cached.get("backend") != backend
        or cached.get("model") != model
        or cached.get("tenant_id") != tenant_id
    ):
        raise RuntimeError(
            "Ingress admission response mismatch"
        )

    result["admitted"] = True
    result["route_cached"] = True
    result["status"] = "ADMITTED"
    result["route_response"] = cached

    return result
