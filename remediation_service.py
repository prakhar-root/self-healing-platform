from contextlib import asynccontextmanager
from datetime import datetime
import os
import subprocess
import threading
import time

from fastapi import FastAPI
import requests

CORRELATION_ENGINE = os.environ.get(
    "CORRELATION_ENGINE", "http://localhost:8001"
)
REMEDIATION_MODE = os.environ.get("REMEDIATION_MODE", "docker").lower()

CHECK_INTERVAL = 10
SETTLE_SECONDS = 15

REMEDIATION_MAP = {
    "HighCPU": "scale",
    "ContainerCrash": "restart",
    "HealthCheckFailed": "restart",
}

run_lock = threading.Lock()


def benchmark_event(path, params=None):
    try:
        response = requests.post(
            f"{CORRELATION_ENGINE}{path}",
            params=params,
            timeout=10,
        )
        response.raise_for_status()
    except requests.RequestException as error:
        print(f"Benchmark recording warning: {error}")


def manual_benchmark_active(resource_id):
    try:
        response = requests.get(
            f"{CORRELATION_ENGINE}/benchmarks/manual-active",
            params={"resource_id": resource_id},
            timeout=5,
        )
        response.raise_for_status()
        return response.json().get("active", False)
    except requests.RequestException as error:
        print(f"Manual benchmark check warning: {error}")
        return False


def mark_incident(incident_id, status):
    response = requests.post(
        f"{CORRELATION_ENGINE}/incidents/{incident_id}/resolve",
        params={"status": status},
        timeout=10,
    )
    response.raise_for_status()


def run_docker_remediation(action, resource_id):
    playbook = {
        "scale": "scale_service.yml",
        "restart": "restart_container.yml",
    }[action]

    result = subprocess.run(
        [
            "ansible-playbook",
            playbook,
            "-e",
            f"resource_id={resource_id}",
        ],
        timeout=120,
    )

    return result.returncode == 0, playbook


def run_kubernetes_remediation(action, resource_id):
    from kubernetes_remediation import (
        restart_deployment,
        scale_deployment,
    )

    if action == "restart":
        result = restart_deployment(resource_id)
    else:
        result = scale_deployment(resource_id)

    return result.get("status") == "success", result


def remediate_open_incidents(min_age_seconds=0):
    with run_lock:
        incidents = requests.get(
            f"{CORRELATION_ENGINE}/incidents",
            timeout=10,
        ).json()

        results = []

        for inc in incidents:
            incident_id = inc["incident_id"]
            resource_id = inc["resource_id"]

            # Do not automatically repair a manual benchmark experiment.
            if manual_benchmark_active(resource_id):
                print(f"Manual benchmark active for {resource_id}; skipping")
                continue

            age = (
                datetime.utcnow()
                - datetime.fromisoformat(inc["last_seen"])
            ).total_seconds()

            if age < min_age_seconds:
                continue

            action = None
            for alertname in inc["alerts"]:
                if alertname in REMEDIATION_MAP:
                    action = REMEDIATION_MAP[alertname]
                    break

            if action is None:
                print(f"No known fix for {resource_id} - escalating")
                mark_incident(incident_id, "escalated")
                benchmark_event(
                    f"/benchmarks/incidents/{incident_id}/complete",
                    {"outcome": "escalated"},
                )
                results.append({
                    "incident_id": incident_id,
                    "action": "escalated",
                    "reason": "No known remediation",
                })
                continue

            try:
                benchmark_event(
                    f"/benchmarks/incidents/{incident_id}/remediation-start"
                )

                print(
                    f"Mode={REMEDIATION_MODE}: "
                    f"{action} for {resource_id}"
                )

                if REMEDIATION_MODE == "kubernetes":
                    success, details = run_kubernetes_remediation(
                        action, resource_id
                    )
                elif REMEDIATION_MODE == "docker":
                    success, details = run_docker_remediation(
                        action, resource_id
                    )
                else:
                    raise ValueError(
                        f"Unsupported remediation mode: {REMEDIATION_MODE}"
                    )

                if success:
                    mark_incident(incident_id, "auto_resolved")
                    benchmark_event(
                        f"/benchmarks/incidents/{incident_id}/complete",
                        {"outcome": "success"},
                    )

                    if REMEDIATION_MODE == "docker":
                        results.append({
                            "incident_id": incident_id,
                            "action": "auto_resolved",
                            "playbook": details,
                        })
                    else:
                        results.append({
                            "incident_id": incident_id,
                            "action": "auto_resolved",
                            "details": details,
                        })
                else:
                    mark_incident(incident_id, "escalated")
                    benchmark_event(
                        f"/benchmarks/incidents/{incident_id}/complete",
                        {"outcome": "failed"},
                    )

                    if REMEDIATION_MODE == "docker":
                        results.append({
                            "incident_id": incident_id,
                            "action": "escalated",
                            "reason": "playbook failed",
                            "playbook": details,
                        })
                    else:
                        results.append({
                            "incident_id": incident_id,
                            "action": "escalated",
                            "details": details,
                        })

            except Exception as error:
                print(f"Remediation failed: {error}")
                try:
                    mark_incident(incident_id, "escalated")
                finally:
                    benchmark_event(
                        f"/benchmarks/incidents/{incident_id}/complete",
                        {"outcome": "failed"},
                    )
                results.append({
                    "incident_id": incident_id,
                    "action": "escalated",
                    "reason": str(error),
                })

        return results


def auto_remediation_loop():
    while True:
        try:
            remediate_open_incidents(min_age_seconds=SETTLE_SECONDS)
        except Exception as error:
            print(f"Auto-remediation check failed: {error}")

        time.sleep(CHECK_INTERVAL)


@asynccontextmanager
async def lifespan(app):
    threading.Thread(
        target=auto_remediation_loop,
        daemon=True,
    ).start()
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/")
def home():
    return {
        "message": "Remediation Service is running",
        "mode": REMEDIATION_MODE,
    }


@app.get("/check")
def check_incidents():
    incidents = requests.get(
        f"{CORRELATION_ENGINE}/incidents",
        timeout=10,
    ).json()
    return incidents


@app.get("/remediate")
def remediate():
    return remediate_open_incidents(min_age_seconds=0)
