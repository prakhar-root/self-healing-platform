#!/usr/bin/env bash
set -Eeuo pipefail

API="http://127.0.0.1:18002"
RESOURCE="correlation-demo"

echo "=== DEMO 3: TWO ALERTS MERGED INTO ONE INCIDENT ==="

command -v curl >/dev/null || { echo "ERROR: curl is not installed."; exit 1; }
command -v python3 >/dev/null || { echo "ERROR: python3 is not installed."; exit 1; }

curl -fsS "$API/" >/dev/null 2>&1 || {
  echo "ERROR: Correlation API is not reachable at $API."
  echo "In another terminal run:"
  echo "kubectl port-forward -n self-healing svc/correlation-engine 18002:8001"
  exit 1
}

echo "Sending first alert: HighCPU (warning) ..."
FIRST=$(curl -fsS -X POST "$API/alerts" \
  -H "Content-Type: application/json" \
  -d "{\"alertname\":\"HighCPU\",\"resource_id\":\"$RESOURCE\",\"severity\":\"warning\"}")

printf '%s\n' "$FIRST" | python3 -m json.tool
INCIDENT_ID=$(printf '%s' "$FIRST" | python3 -c \
  'import json,sys; print(json.load(sys.stdin)["incident_id"])')

echo
echo "Sending second alert: HealthCheckFailed (critical) for the same resource ..."
SECOND=$(curl -fsS -X POST "$API/alerts" \
  -H "Content-Type: application/json" \
  -d "{\"alertname\":\"HealthCheckFailed\",\"resource_id\":\"$RESOURCE\",\"severity\":\"critical\"}")

printf '%s\n' "$SECOND" | python3 -m json.tool
SECOND_ID=$(printf '%s' "$SECOND" | python3 -c \
  'import json,sys; print(json.load(sys.stdin)["incident_id"])')

if [[ "$INCIDENT_ID" != "$SECOND_ID" ]]; then
  echo "ERROR: The two alerts returned different incident IDs."
  exit 1
fi

echo
echo "SUCCESS: Both alerts returned the same incident ID: $INCIDENT_ID"
echo
echo "Incident details:"
curl -fsS "$API/incidents?status=open" \
  | python3 -c '
import json,sys
items=json.load(sys.stdin)
for item in items:
    if item.get("incident_id") == sys.argv[1]:
        print(json.dumps(item, indent=2))
        if set(item.get("alerts", [])) >= {"HighCPU","HealthCheckFailed"} and item.get("severity") == "critical":
            print("\nVERIFIED: one incident, two alerts, critical severity.")
            sys.exit(0)
        print("\nERROR: incident contents or severity did not match expected result.")
        sys.exit(1)
print("ERROR: expected incident was not found in the open incidents list.")
sys.exit(1)
' "$INCIDENT_ID"

echo
echo "Pause here to show the result to your examiner."
read -r -p "Press Enter to clean up this synthetic test incident (mark escalated)..."

echo "Administrative cleanup:"
curl -fsS -X POST \
  "$API/incidents/$INCIDENT_ID/resolve?status=escalated" \
  | python3 -m json.tool

echo
echo "Demo 3 complete. The synthetic incident has been removed from the open list."
echo "Note: this escalation is test cleanup, not a real remediation failure."
