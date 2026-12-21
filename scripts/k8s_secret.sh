#!/usr/bin/env bash
# Creates the Secret in the cluster from the local .env (gitignored). Nothing secret is committed.
# PGPASSWORD: taken from the environment, or generated randomly the first time.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a
: "${LITELLM_API_KEY:?LITELLM_API_KEY is missing in .env}"
kubectl get ns restaurant >/dev/null 2>&1 || kubectl create ns restaurant
if kubectl -n restaurant get secret restaurant-secrets >/dev/null 2>&1; then
  echo "Secret restaurant-secrets already exists - keeping it (delete it first to change it)."; exit 0
fi
PGPASSWORD="${PGPASSWORD:-$(openssl rand -hex 16)}"
kubectl -n restaurant create secret generic restaurant-secrets \
  --from-literal=LITELLM_API_KEY="$LITELLM_API_KEY" \
  --from-literal=PGPASSWORD="$PGPASSWORD"
