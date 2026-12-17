#!/bin/bash
# health-check-fail, inject: the app's drill flag file is created inside one app container
# (kubectl exec, by pod name; the image has python and no shell). /health answers 503 from then
# on, the liveness probe fails three times in a row and the kubelet restarts the container.
# The flag lives in the pod's emptyDir /tmp, which survives a container restart: the restarts
# go on until cleanup. Memory stays far below the limit and the kernel kills nothing, so the
# alert is the one of oom-kill and the cause is not. The step waits for the first restart and
# reports when it happened.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

for p in $(app_pods); do
  if health_flag "$p" test 2>/dev/null; then
    emit error reason "already injected: run cleanup first" pod "$p"
    exit 1
  fi
done

# The target: the first ready app pod by name.
target=$(kube -n app get pods -l app.kubernetes.io/name=app \
  -o jsonpath='{range .items[*]}{.metadata.name} {.status.containerStatuses[?(@.name=="app")].ready} {.status.containerStatuses[?(@.name=="app")].restartCount}{"\n"}{end}' |
  awk '$2 == "true"' | sort | head -n 1)
read -r pod _ restarts <<<"$target"
if [[ ! "${pod:-}" =~ ^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$ ]]; then
  emit error reason "no ready app pod"
  exit 1
fi

install -d -m 0700 "$RL_STATE"
printf '%s %s\n' "$pod" "$restarts" >"$RL_STATE/health-check-fail"
emit inject_start drill health-check-fail target "$pod" restarts_before "$restarts"
health_flag "$pod" set

now=$restarts
for _ in $(seq 1 120); do
  now=$(kube -n app get pod "$pod" -o jsonpath='{.status.containerStatuses[?(@.name=="app")].restartCount}' 2>/dev/null || echo "$restarts")
  ((now > restarts)) && break
  sleep 1
done
if ((now <= restarts)); then
  emit error reason "app container not restarted within 120 s" target "$pod"
  exit 1
fi
last=$(kube -n app get pod "$pod" \
  -o jsonpath='{.status.containerStatuses[?(@.name=="app")].lastState.terminated.reason} {.status.containerStatuses[?(@.name=="app")].lastState.terminated.exitCode} {.status.containerStatuses[?(@.name=="app")].lastState.terminated.finishedAt}')
read -r reason code finished <<<"$last"
# killed_at is the container's termination as the kubelet recorded it (second precision); the
# alert counts from there, as in oom-kill.
emit injected drill health-check-fail target "$pod" reason "${reason:-?}" exit_code "${code:-?}" \
  killed_at "${finished:-?}" restarts_before "$restarts" restarts_after "$now"
section probe-events tail 700 kube -n app get events --field-selector "involvedObject.name=$pod,reason=Unhealthy" --no-headers
