#!/usr/bin/env bash
# Creates the Secret in the cluster from the local .env (gitignored). Nothing secret is committed.
# PGPASSWORD and CHEF_PASSWORD (the chef's web login, user "kuchar"): generated randomly the first time.
# A simpler password for a local demo:  CHEF_PASSWORD=dobroty scripts/k8s_secret.sh  (when the Secret is created)
# Read the web password with:  kubectl -n restaurant get secret restaurant-secrets -o jsonpath='{.data.CHEF_PASSWORD}' | base64 -d
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a
: "${LITELLM_API_KEY:?LITELLM_API_KEY is missing in .env}"
kubectl get ns restaurant >/dev/null 2>&1 || kubectl create ns restaurant
if kubectl -n restaurant get secret restaurant-secrets >/dev/null 2>&1; then
  # an older Secret without the chef's web password: add only that key, keep the rest
  if ! kubectl -n restaurant get secret restaurant-secrets -o jsonpath='{.data.CHEF_PASSWORD}' | grep -q .; then
    PW="${CHEF_PASSWORD:-$(openssl rand -hex 12)}"
    kubectl -n restaurant patch secret restaurant-secrets -p "{\"stringData\":{\"CHEF_PASSWORD\":\"$PW\"}}" >/dev/null
    echo "Added CHEF_PASSWORD to the existing Secret."
  else
    echo "Secret restaurant-secrets already exists - keeping it (delete it first to change it)."
  fi
  exit 0
fi
PGPASSWORD="${PGPASSWORD:-$(openssl rand -hex 16)}"
kubectl -n restaurant create secret generic restaurant-secrets \
  --from-literal=LITELLM_API_KEY="$LITELLM_API_KEY" \
  --from-literal=PGPASSWORD="$PGPASSWORD" \
  --from-literal=CHEF_PASSWORD="${CHEF_PASSWORD:-$(openssl rand -hex 12)}"
