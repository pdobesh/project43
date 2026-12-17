#!/bin/bash
# health-check-fail, verify (read-only): which app pods hold the flag, the containers' restart
# counts and last termination, the probe events, then the health.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

pod=none
before="?"
if [[ -r "$RL_STATE/health-check-fail" ]]; then
  read -r pod before <"$RL_STATE/health-check-fail"
fi
flagged=()
for p in $(app_pods); do
  if health_flag "$p" test 2>/dev/null; then flagged+=("$p"); fi
done
emit state drill health-check-fail target "$pod" restarts_before "$before" injected "$( ((${#flagged[@]} > 0)) && echo true || echo false)" flagged "${flagged[*]:-none}"

section app-pods head 600 kube -n app get pods -l app.kubernetes.io/name=app --no-headers \
  -o custom-columns='NAME:.metadata.name,READY:.status.containerStatuses[0].ready,RESTARTS:.status.containerStatuses[0].restartCount,LAST:.status.containerStatuses[0].lastState.terminated.reason'
section probe-events tail 700 kube -n app get events --field-selector reason=Unhealthy --no-headers
health
