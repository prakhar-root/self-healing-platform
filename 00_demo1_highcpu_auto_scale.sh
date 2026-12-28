#!/usr/bin/env bash
set -Eeuo pipefail

NAMESPACE="self-healing"
DEPLOYMENT="remediation-demo"
PROMETHEUS_URL="http://127.0.0.1:19090"
CORRELATION_URL="http://127.0.0.1:18002"
RESOURCE="remediation-demo"
CPU_PID_FILE="/tmp/viva-highcpu-demo.pid"
CPU_LOG_FILE="/tmp/viva-highcpu-demo.log"
TIMEOUT_SECONDS=300
POD=""

cleanup() {
  if [[ -n "${POD:-}" ]]; then
    echo
    echo "Stopping the CPU load in $POD ..."
    kubectl exec -n "$NAMESPACE" "$POD" -- sh -c \
      "if [ -f '$CPU_PID_FILE' ]; then kill \$(cat '$CPU_PID_FILE') 2>/dev/null || true; rm -f '$CPU_PID_FILE'; fi" \
      >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT INT TERM

echo "=== DEMO 1: HIGHCPU ALERT -> AUTOMATIC SCALE-OUT ==="

for cmd in kubectl curl python3; do
  command -v "$cmd" >/dev/null || { echo "ERROR: $cmd is required."; exit 1; }
done

kubectl get deployment "$DEPLOYMENT" -n "$NAMESPACE" >/dev/null
curl -fsS "$PROMETHEUS_URL/-/healthy" >/dev/null || {
  echo "ERROR: Prometheus is not reachable at $PROMETHEUS_URL."
  echo "Start: kubectl port-forward -n self-healing svc/prometheus 19090:9090"
  exit 1
}

echo
echo "1) Preparing the demo with two replicas ..."
kubectl scale "deployment/$DEPLOYMENT" -n "$NAMESPACE" --replicas=2
kubectl rollout status "deployment/$DEPLOYMENT" -n "$NAMESPACE" --timeout=180s
kubectl get deployment "$DEPLOYMENT" -n "$NAMESPACE"

POD=$(kubectl get pods -n "$NAMESPACE" -l app=remediation-demo \
  --field-selector=status.phase=Running \
  -o jsonpath='{.items[0].metadata.name}')

if [[ -z "$POD" ]]; then
  echo "ERROR: No running remediation-demo pod found."
  exit 1
fi

echo
echo "2) Starting controlled CPU load in pod: $POD"
kubectl exec -n "$NAMESPACE" "$POD" -- sh -c \
  "if [ -f '$CPU_PID_FILE' ]; then kill \$(cat '$CPU_PID_FILE') 2>/dev/null || true; fi
   nohup sh -c 'while :; do :; done' >/dev/null 2>&1 &
   echo \$! > '$CPU_PID_FILE'
   cat '$CPU_PID_FILE'"

echo
echo "3) Waiting for HighCPU alert and automatic remediation (up to ${TIMEOUT_SECONDS}s)..."
echo "Prometheus rule has a 60-second pending period, so allow time for it to fire."
START=$(date +%s)
RESOLVED=0

while (( $(date +%s) - START < TIMEOUT_SECONDS )); do
  INCIDENTS=$(curl -fsS "$CORRELATION_URL/incidents?status=auto_resolved" 2>/dev/null || echo '[]')
  if printf '%s' "$INCIDENTS" | python3 -c '
import json,sys
try:
    items=json.load(sys.stdin)
except Exception:
    sys.exit(1)
sys.exit(0 if any(
    x.get("resource_id") == "remediation-demo"
    and "HighCPU" in x.get("alerts", [])
    for x in items
) else 1)
'; then
    RESOLVED=1
    break
  fi
  sleep 5
done

echo
echo "4) Current deployment state:"
kubectl get deployment "$DEPLOYMENT" -n "$NAMESPACE"
kubectl get pods -n "$NAMESPACE" -l app=remediation-demo -o wide

echo
echo "5) HighCPU alert state:"
curl -fsSG "$PROMETHEUS_URL/api/v1/query" \
  --data-urlencode 'query=ALERTS{alertname="HighCPU"}' \
  | python3 -m json.tool

echo
echo "6) Recent remediation logs:"
kubectl logs -n "$NAMESPACE" deployment/remediation-service --since=10m | tail -n 50

echo
echo "7) Auto-resolved incidents:"
curl -fsS "$CORRELATION_URL/incidents?status=auto_resolved" \
  | python3 -m json.tool

if [[ "$RESOLVED" -eq 1 ]]; then
  echo
  echo "SUCCESS: Found an auto-resolved HighCPU incident for remediation-demo."
  echo "Expected behavior: replicas scaled from 2 to 3 and readiness was verified."
else
  echo
  echo "WARNING: Did not observe the expected auto-resolved HighCPU incident within the timeout."
  echo "Review the alert state, Alertmanager, correlation logs, and remediation logs above."
fi

echo
echo "The CPU load will now be stopped by the script's cleanup handler."
