#!/usr/bin/env bash
# The chef's command in the cluster, as a one-off Job:  scripts/chef.sh show | status | approve [--set ID=QTY] | reject
set -euo pipefail
cd "$(dirname "$0")/.."
[ $# -ge 1 ] || { echo "usage: $0 show|status|approve [--set ID=QTY ...]|reject" >&2; exit 2; }
NAME="chef-$1-$(date +%s)"
ARGS=$(printf '"%s", ' "$@"); ARGS="[${ARGS%, }]"
sed -e "s/chef-COMMAND/$NAME/" -e "s|args: \[ARGS\]|args: $ARGS|" k8s/50-chef-job.yaml | kubectl apply -f - >/dev/null
# wait until the Job has finished, whether it succeeded or failed (a refused command is a normal "failed")
for _ in $(seq 1 300); do
  [ "$(kubectl -n restaurant get "job/$NAME" -o jsonpath='{.status.succeeded}{.status.failed}')" != "" ] && break
  sleep 2
done
kubectl -n restaurant logs "job/$NAME"
kubectl -n restaurant get "job/$NAME" -o jsonpath='{.status.succeeded}' | grep -q 1
