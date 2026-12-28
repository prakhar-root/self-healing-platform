#!/usr/bin/env bash
set -Eeuo pipefail

NAMESPACE="self-healing"
DEPLOYMENT="remediation-demo"
PROMETHEUS_URL="http://127.0.0.1:19090"
CORRELATION_URL="http://127.0.0.1:18002"
TIMEOUT_SECONDS=240

echo "=== DEMO 2: VERIFY AUTOMATIC RESTART AND INCIDENT RESOLUTION ==="

command -v kubectl >/dev/null || { echo "ERROR: kubectl is not installed."; exit 1; }
command -v curl >/dev/null || { echo "ERROR: curl is not installed."; exit 1; }

curl -fsS "$PROMETHEUS_URL/-/healthy" >/dev/null || {
  echo "ERROR: Prometheus is not reachable at $PROMETHEUS_URL."
  echo "Start: kubectl port-forward -n self-healing svc/prometheus 19090:9090"
  exit 1
}
curl -fsS "$CORRELATION_URL/" >/dev/null 2>&1 || {
  echo "WARNING: Correlation API root did not respond; continuing with Kubernetes/log checks."
}

echo "Waiting for remediation service to log the automatic restart (up to ${TIMEOUT_SECONDS}s)..."
START=$(date +%s)
FOUND=0

while (( $(date +%s) - START < TIMEOUT_SECONDS )); do
  if kubectl logs -n "$NAMESPACE" deployment/remediation-service --since=10m 2>/dev/null \
      | grep -q "Mode=kubernetes: restart for remediation-demo"; then
    FOUND=1
    break
  fi
  sleep 5
done

if [[ "$FOUND" -eq 1 ]]; then
  echo "SUCCESS: Remediation service logged the Kubernetes restart action."
else
  echo "WARNING: Restart log was not found within the wait period."
  echo "Check alert state, Alertmanager delivery, and remediation-service logs."
fi

echo
echo "Deployment rollout status:"
kubectl rollout status "deployment/$DEPLOYMENT" -n "$NAMESPACE" --timeout=180s || true

echo
echo "Deployment and pods:"
kubectl get deployment "$DEPLOYMENT" -n "$NAMESPACE"
kubectl get pods -n "$NAMESPACE" -l app=remediation-demo -o wide

echo
echo "Current service-health probe:"
curl -fsSG "$PROMETHEUS_URL/api/v1/query" \
  --data-urlencode 'query=probe_success{job="service-health"}' \
  | python3 -m json.tool

echo
echo "Auto-resolved incidents:"
curl -fsS "$CORRELATION_URL/incidents?status=auto_resolved" \
  | python3 -m json.tool

echo
echo "Recent remediation logs:"
kubectl logs -n "$NAMESPACE" deployment/remediation-service --since=10m | tail -n 40

echo
echo "Expected final state: probe_success=1, remediation-demo 3/3 ready,"
echo "and a HealthCheckFailed incident with status auto_resolved."
