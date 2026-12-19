from datetime import datetime
from unittest.mock import Mock

from fastapi.testclient import TestClient

import alert_ingestion
import correlation_engine
import remediation_service


# -------------------------------
# Alert Ingestion Tests
# -------------------------------

def test_alert_ingestion_forwards_alert(monkeypatch):
    monkeypatch.setattr(
        alert_ingestion,
        "forward_to_correlation_engine",
        lambda data: {"incident_id": "inc-test123", "action": "created"},
    )

    client = TestClient(alert_ingestion.app)

    response = client.post(
        "/webhook/alert",
        json={
            "alertname": "HighCPU",
            "resource_id": "payment-service",
            "severity": "critical",
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "forwarded"


def test_alertmanager_ignores_resolved_alerts(monkeypatch):
    calls = []

    monkeypatch.setattr(
        alert_ingestion,
        "forward_to_correlation_engine",
        lambda data: calls.append(data),
    )

    client = TestClient(alert_ingestion.app)

    response = client.post(
        "/webhook/alertmanager",
        json={
            "alerts": [
                {
                    "status": "resolved",
                    "labels": {"alertname": "HighCPU"},
                }
            ]
        },
    )

    assert response.status_code == 200
    assert response.json()["forwarded"] == []
    assert len(calls) == 0


def test_alertmanager_forwards_firing_alert(monkeypatch):
    calls = []

    monkeypatch.setattr(
        alert_ingestion,
        "forward_to_correlation_engine",
        lambda data: calls.append(data) or {"action": "created"},
    )

    client = TestClient(alert_ingestion.app)

    response = client.post(
        "/webhook/alertmanager",
        json={
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "HighCPU",
                        "resource_id": "payment-service",
                        "severity": "critical",
                    },
                }
            ]
        },
    )

    assert response.status_code == 200
    assert len(calls) == 1
    assert calls[0]["resource_id"] == "payment-service"


# -------------------------------
# Correlation Engine Tests
# -------------------------------

def setup_function():
    correlation_engine.incidents.clear()


def test_incident_creation():
    client = TestClient(correlation_engine.app)

    response = client.post(
        "/alerts",
        json={
            "alertname": "HighCPU",
            "resource_id": "payment-service",
            "severity": "warning",
        },
    )

    assert response.status_code == 200
    assert response.json()["action"] == "created"


def test_alerts_are_merged_into_same_incident():
    client = TestClient(correlation_engine.app)

    first = client.post(
        "/alerts",
        json={
            "alertname": "HighCPU",
            "resource_id": "payment-service",
            "severity": "warning",
        },
    )

    second = client.post(
        "/alerts",
        json={
            "alertname": "HighLatency",
            "resource_id": "payment-service",
            "severity": "critical",
        },
    )

    assert first.json()["incident_id"] == second.json()["incident_id"]
    assert second.json()["action"] == "merged"

    incidents = client.get("/incidents").json()

    assert len(incidents) == 1
    assert incidents[0]["severity"] == "critical"
    assert len(incidents[0]["alerts"]) == 2


def test_incident_resolution():
    client = TestClient(correlation_engine.app)

    created = client.post(
        "/alerts",
        json={
            "alertname": "HighCPU",
            "resource_id": "payment-service",
            "severity": "critical",
        },
    )

    incident_id = created.json()["incident_id"]

    response = client.post(
        f"/incidents/{incident_id}/resolve",
        params={"status": "auto_resolved"},
    )

    assert response.json()["status"] == "auto_resolved"


# -------------------------------
# Remediation Service Tests
# -------------------------------

def mock_incident(alertname, resource_id="payment-service"):
    return {
        "incident_id": "inc-test123",
        "resource_id": resource_id,
        "alerts": [alertname],
        "severity": "critical",
        "status": "open",
        "last_seen": datetime.utcnow().isoformat(),
    }


def test_unknown_alert_is_escalated(monkeypatch):
    incident = mock_incident("UnknownAlert")

    fake_response = Mock()
    fake_response.json.return_value = [incident]

    monkeypatch.setattr(
        remediation_service.requests,
        "get",
        lambda *args, **kwargs: fake_response,
    )

    marked = []
    monkeypatch.setattr(
        remediation_service,
        "mark_incident",
        lambda incident_id, status: marked.append(status),
    )

    result = remediation_service.remediate_open_incidents()

    assert result[0]["action"] == "escalated"
    assert marked == ["escalated"]


def test_known_alert_runs_playbook(monkeypatch):
    incident = mock_incident("ContainerCrash")

    fake_response = Mock()
    fake_response.json.return_value = [incident]

    monkeypatch.setattr(
        remediation_service.requests,
        "get",
        lambda *args, **kwargs: fake_response,
    )

    monkeypatch.setattr(
        remediation_service.subprocess,
        "run",
        lambda *args, **kwargs: Mock(returncode=0),
    )

    marked = []
    monkeypatch.setattr(
        remediation_service,
        "mark_incident",
        lambda incident_id, status: marked.append(status),
    )

    result = remediation_service.remediate_open_incidents()

    assert result[0]["action"] == "auto_resolved"
    assert result[0]["playbook"] == "restart_container.yml"
    assert marked == ["auto_resolved"]


def test_failed_playbook_escalates(monkeypatch):
    incident = mock_incident("HighCPU")

    fake_response = Mock()
    fake_response.json.return_value = [incident]

    monkeypatch.setattr(
        remediation_service.requests,
        "get",
        lambda *args, **kwargs: fake_response,
    )

    monkeypatch.setattr(
        remediation_service.subprocess,
        "run",
        lambda *args, **kwargs: Mock(returncode=1),
    )

    marked = []
    monkeypatch.setattr(
        remediation_service,
        "mark_incident",
        lambda incident_id, status: marked.append(status),
    )

    result = remediation_service.remediate_open_incidents()

    assert result[0]["action"] == "escalated"
    assert result[0]["reason"] == "playbook failed"
    assert marked == ["escalated"]
