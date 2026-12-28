#!/usr/bin/env bash
set -Eeuo pipefail

NAMESPACE="self-healing"
DEPLOYMENT="remediation-demo"
SELECTOR="app=remediation-demo"

echo "=== DEMO 2: INJECT CONTROLLED HEALTH-CHECK FAILURE ==="

command -v kubectl >/dev/null || { echo "ERROR: kubectl is not installed."; exit 1; }

kubectl get deployment "$DEPLOYMENT" -n "$NAMESPACE" >/dev/null
PODS=$(kubectl get pods -n "$NAMESPACE" -l "$SELECTOR" \
  --field-selector=status.phase=Running -o jsonpath='{.items[*].metadata.name}')

if [[ -z "$PODS" ]]; then
  echo "ERROR: No running remediation-demo pods found."
  exit 1
fi

echo "Current deployment:"
kubectl get deployment "$DEPLOYMENT" -n "$NAMESPACE"
echo
echo "Injecting HTTP 503 into these pods:"
printf '%s\n' $PODS

read -r -p "Press Enter to inject the failure, or Ctrl+C to cancel..."

for POD in $PODS; do
  echo "Updating $POD ..."
  kubectl exec -n "$NAMESPACE" "$POD" -- sh -c '
    cp /etc/nginx/conf.d/default.conf /tmp/default.conf.original
    sed -i "s|location / {|location / { return 503;|" /etc/nginx/conf.d/default.conf
    nginx -t
    nginx -s reload
  '
done

echo
echo "Failure injected. Check Prometheus probe_success; it should become 0."
echo "The remediation service should then restart the deployment automatically."
echo "Do not manually restart the deployment."
