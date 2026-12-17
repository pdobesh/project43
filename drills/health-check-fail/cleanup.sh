#!/bin/bash
# health-check-fail, cleanup: remove the flag from every app container, then wait until the
# app has all replicas ready. A container that is between two restarts cannot be reached, so
# the removal is retried for up to 2 minutes; a pod that still cannot be reached is deleted,
# and its replacement starts with a fresh /tmp. Anything already gone is skipped.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

stuck=()
for _ in $(seq 1 24); do
  stuck=()
  for p in $(app_pods); do
    health_flag "$p" clear 2>/dev/null || stuck+=("$p")
  done
  ((${#stuck[@]} == 0)) && break
  sleep 5
done
how=flag-removed
if ((${#stuck[@]} > 0)); then
  kube -n app delete pod "${stuck[@]}" --wait=false >/dev/null
  how=pod-deleted
fi
# The flag is gone: this record's ts is the drill's t_mitigated.
emit mitigated drill health-check-fail how "$how" pods "${stuck[*]:-none}"

rc=0
kube -n app rollout status deploy/app --timeout=180s >/dev/null || rc=$?
ready=$(kube -n app get deploy app -o jsonpath='{.status.readyReplicas}/{.spec.replicas}')
rm -f "$RL_STATE/health-check-fail"
emit cleaned drill health-check-fail app_ready "$ready"
exit "$rc"
