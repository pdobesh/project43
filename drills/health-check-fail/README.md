# Drill: health-check-fail

**Fault:** the app's liveness probe fails, so the kubelet restarts the container. Memory is
far below the limit and the kernel kills nothing.

**Alert:** [`AppPodRestarting`](../../runbooks/app-pod-restarting.md), the same alert as
[`oom-kill`](../oom-kill/README.md). This is a *confuser*: the alert and the first symptom (a
restart) look the same, the cause is different.

## What separates it from oom-kill

| | oom-kill | health-check-fail |
|---|---|---|
| last state of the container | `OOMKilled`, exit code 137 | `Completed`, exit code 0 (the kubelet sends SIGTERM and the app exits cleanly; seen in the CI run in kind) |
| kernel log | `Memory cgroup out of memory: Killed process …` | no OOM line |
| memory | at the limit (128 MiB) | far below it |
| events | `BackOff` | `Unhealthy`: `Liveness probe failed: HTTP probe failed with statuscode: 503` |

## Hypothesis (written before the first run)

| Interval | Expected | Max | Why |
|---|---|---|---|
| first restart (`killed_at`, `detect_from: killed`) → alert firing | 105 s | 180 s | kube-state-metrics scrape 30 s + rule evaluation 30 s + `for: 1m` |
| cleanup (`mitigated`) → alert resolved | 180 s | 300 s | the flag survives restarts, so the container restarts about every 30 s until cleanup; the last restart leaves the `increase(...[3m])` window about 3 minutes later |

The other app replica keeps serving, so `AppHighErrorRate` is not expected.

## Steps

| Step | What it does |
|---|---|
| `inject` | picks the first ready app pod; creates the flag file `/tmp/health-fail` in its container with `kubectl exec` (python, the image has no shell); waits up to 120 s for the first restart and prints `injected` with the termination time recorded by the kubelet |
| `verify` | which pods hold the flag, restart counts and last termination, the `Unhealthy` events, then `health` |
| `cleanup` | removes the flag from every app container (retried for 2 minutes while the container restarts; a pod that cannot be reached is deleted and replaced), waits until the app has all replicas ready |

## What to look at

- `kubectl describe pod` (the owner's shell): `Last State: Terminated, Reason: Completed`, exit code 0,
  and the events `Liveness probe failed`.
- `node_kernel` evidence: no OOM line. Memory graph: flat and low.
- The runbook: its first question is why the container stopped last time.

## Safety

The flag is honoured only with `DRILL_HOOKS=on` (the same switch as `/debug/alloc`); the app
has no Service outside the cluster. `kubectl exec` runs on the node as root through SSM,
like every drill step. One replica is affected at a time; the other keeps serving.
