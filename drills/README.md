# Drills

Each drill is a folder with one script per step, run on the node as root by
[`node/drill.sh`](../node/drill.sh) through the SSM document `project43-rl-drill`:

```
drills/<drill>/inject.sh    cause the fault
drills/<drill>/verify.sh    show its effect (read-only)
drills/<drill>/cleanup.sh   undo it; every step tolerates "already gone"
drills/<drill>/expected.json   the alert and the detection time expected
drills/<drill>/README.md    hypothesis, steps, what to look at
```

| Drill | Fault | Expected alert |
|---|---|---|
| `disk-full` | a deleted file held open fills a 1 GiB drill filesystem at `/var/lib/rl-drill` | `DrillFilesystemAlmostFull` |
| `oom-kill` | a one-off pod drives one app container over its memory limit | `AppPodRestarting` |
| `bad-release` | a merged change points the app Service at a port nothing listens on | `AppHighErrorRate`, `TargetDown` |

The steps are written in Phase 5 (PLAN.md). Until then `drill.sh` answers every step
with exit code 3, "step not implemented".

Scripts print JSON lines (`emit` in [`node/lib.sh`](../node/lib.sh)) with UTC
timestamps from the node's clock, and nothing secret: their output is published as
drill evidence after `tools/redact.py`.
