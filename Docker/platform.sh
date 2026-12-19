#!/bin/bash
set -e

echo "===== Starting Platform Deployment ====="

# Create network only if it does not exist
docker network inspect platform-net >/dev/null 2>&1 || \
docker network create platform-net

# Remove old application containers
docker rm -f correlation-engine alert-ingestion remediation-service \
  >/dev/null 2>&1 || true

# Deploy Correlation Engine
docker run -d --name correlation-engine \
  --network platform-net \
  --restart unless-stopped \
  -p 8001:8001 \
  self-healing/correlation-engine:latest

# Deploy Alert Ingestion
docker run -d --name alert-ingestion \
  --network platform-net \
  --restart unless-stopped \
  -e CORRELATION_ENGINE=http://correlation-engine:8001 \
  -p 8000:8000 \
  self-healing/alert-ingestion:latest

# Deploy Remediation Service
docker run -d --name remediation-service \
  --network platform-net \
  --restart unless-stopped \
  -e CORRELATION_ENGINE=http://correlation-engine:8001 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -p 8002:8002 \
  self-healing/remediation-service:latest

echo "===== Deployment Completed ====="

docker ps --filter name=correlation-engine \
  --filter name=alert-ingestion \
  --filter name=remediation-service
