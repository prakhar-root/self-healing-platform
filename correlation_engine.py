from fastapi import FastAPI, Response, HTTPException
from pydantic import BaseModel
from datetime import datetime, timedelta, timezone
import uuid

import benchmark_store as benchmark

app = FastAPI()


@app.get("/")
def home():
    return {"message": "Correlation Engine is running"}


incidents = {}


class Alert(BaseModel):
    alertname: str
    resource_id: str
    severity: str


class BenchmarkRequest(BaseModel):
    mode: str
    scenario: str
    resource_id: str


CORRELATION_WINDOW = timedelta(minutes=5)


def severity_rank(severity):
    return {"warning": 1, "critical": 2}.get(severity, 0)


def receive_alert(alert: Alert):
    now = datetime.utcnow()

    for inc in incidents.values():
        if (
            inc["resource_id"] == alert.resource_id
            and inc["status"] == "open"
            and now - inc["last_seen"] <= CORRELATION_WINDOW
        ):
            if alert.alertname not in inc["alerts"]:
                inc["alerts"].append(alert.alertname)
            inc["last_seen"] = now
            if severity_rank(alert.severity) > severity_rank(inc["severity"]):
                inc["severity"] = alert.severity

            benchmark.record_detection(
                alert.resource_id, alert.alertname, inc["incident_id"]
            )
            return {"incident_id": inc["incident_id"], "action": "merged"}

    incident_id = f"inc-{uuid.uuid4().hex[:8]}"
    incidents[incident_id] = {
        "incident_id": incident_id,
        "resource_id": alert.resource_id,
        "alerts": [alert.alertname],
        "severity": alert.severity,
        "status": "open",
        "first_seen": now,
        "last_seen": now,
    }

    benchmark.record_detection(
        alert.resource_id, alert.alertname, incident_id
    )
    return {"incident_id": incident_id, "action": "created"}


@app.post("/alerts")
def alerts(alert: Alert):
    return receive_alert(alert)


@app.get("/incidents")
def list_incidents(status: str = "open"):
    return [inc for inc in incidents.values() if inc["status"] == status]


@app.post("/incidents/{incident_id}/resolve")
def resolve_incident(incident_id: str, status: str):
    if incident_id not in incidents:
        raise HTTPException(status_code=404, detail="incident not found")
    if status not in ("auto_resolved", "escalated", "manual_resolved"):
        raise HTTPException(
            status_code=400,
            detail="status must be auto_resolved, manual_resolved or escalated",
        )
    incidents[incident_id]["status"] = status
    return incidents[incident_id]


@app.post("/benchmarks")
def create_benchmark(request: BenchmarkRequest):
    try:
        run_id = benchmark.create_run(
            request.mode, request.scenario, request.resource_id
        )
        return {"run_id": run_id, "status": "running"}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))


@app.get("/benchmarks")
def benchmark_results():
    return benchmark.get_runs()


@app.get("/benchmarks/export.csv")
def benchmark_csv():
    return Response(
        content=benchmark.export_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=benchmark-results.csv"},
    )


@app.post("/benchmarks/{run_id}/detected")
def benchmark_detected(run_id: str):
    try:
        benchmark.manual_event(run_id, "detected")
        return {"run_id": run_id, "event": "detected"}
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error))


@app.post("/benchmarks/{run_id}/recovery-start")
def benchmark_recovery_start(run_id: str):
    try:
        benchmark.manual_event(run_id, "recovery-start")
        return {"run_id": run_id, "event": "recovery-start"}
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error))


@app.post("/benchmarks/{run_id}/complete")
def benchmark_complete(run_id: str, outcome: str):
    try:
        benchmark.finish_manual(run_id, outcome)
        return {"run_id": run_id, "outcome": outcome}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))


@app.get("/benchmarks/manual-active")
def benchmark_manual_active(resource_id: str):
    return {"active": benchmark.manual_active(resource_id)}


@app.post("/benchmarks/incidents/{incident_id}/remediation-start")
def benchmark_remediation_start(incident_id: str):
    benchmark.record_remediation_start(incident_id)
    return {"incident_id": incident_id, "recorded": True}


@app.post("/benchmarks/incidents/{incident_id}/complete")
def benchmark_incident_complete(incident_id: str, outcome: str):
    if outcome not in ("success", "failed", "escalated"):
        raise HTTPException(status_code=400, detail="Invalid outcome")
    benchmark.finish_incident(incident_id, outcome)
    return {"incident_id": incident_id, "outcome": outcome}


def _prometheus_escape(value):
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace('"', '\\"')
    )


@app.get("/metrics")
def prometheus_metrics():
    lines = [
        "# HELP self_healing_incidents Number of incidents by status.",
        "# TYPE self_healing_incidents gauge",
    ]

    statuses = ("open", "auto_resolved", "escalated", "manual_resolved")

    for status in statuses:
        count = sum(
            1 for incident in incidents.values()
            if incident["status"] == status
        )
        lines.append(f'self_healing_incidents{{status="{status}"}} {count}')

    lines.extend([
        "# HELP self_healing_incident_info Incident details.",
        "# TYPE self_healing_incident_info gauge",
        "# HELP self_healing_incident_first_seen_timestamp_seconds Incident creation time.",
        "# TYPE self_healing_incident_first_seen_timestamp_seconds gauge",
    ])

    for incident in incidents.values():
        for alertname in incident["alerts"]:
            labels = {
                "incident_id": incident["incident_id"],
                "resource_id": incident["resource_id"],
                "alertname": alertname,
                "severity": incident["severity"],
                "status": incident["status"],
            }
            label_text = ",".join(
                f'{key}="{_prometheus_escape(value)}"'
                for key, value in labels.items()
            )
            lines.append(f"self_healing_incident_info{{{label_text}}} 1")

            first_seen = incident["first_seen"].replace(
                tzinfo=timezone.utc
            ).timestamp()
            lines.append(
                f"self_healing_incident_first_seen_timestamp_seconds"
                f"{{{label_text}}} {first_seen}"
            )

    lines.append(benchmark.prometheus_metrics())

    return Response(
        content="\n".join(lines) + "\n",
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
