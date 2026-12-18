# Postmortem 0002: oom-kill — restarts alerted within the maximum, but the clock started late

- Drill: `oom-kill` ([README](../drills/oom-kill/README.md))
- Runs: `results/2026-12-16-oom-kill-1.json`, `-2.json`, `-3.json` (evidence in
  `results/evidence/<run>/`)
- Runbook followed: [`runbooks/app-pod-restarting.md`](../runbooks/app-pod-restarting.md)
- Date (UTC): 2026-12-16
- Author: pdobesh (draft by Claude from the evidence)

## Summary

The drill made one app pod allocate memory until the kernel killed it (`OOMKilled`, exit
137). All three runs hit the same pod, so it went from 0 to 3 restarts. `AppPodRestarting`
fired 84 to 109 seconds after the `injected` event and resolved 173 to 195 seconds after
it. Both are inside the maxima (180 and 300 s). The second replica kept serving, and
`verify` reported a healthy cluster with no leftovers after every run.

## Hypothesis against result

Seconds, median and range over 3 runs. `resolve_from: injected`: the restart has to leave
the rule's 3-minute window, which cleanup cannot speed up.

| Interval | Expected | Max | Result (median, min–max, n) | Within max |
|---|---|---|---|---|
| injected → alert firing | 105 | 180 | 89 (84–109, 3) | yes |
| firing → mitigated | — | — | 18 (11–27, 3) | — |
| injected → alert resolved | 210 | 300 | 175 (173–195, 3) | yes |
| *kill → alert firing* | — | — | 101 (85–131, 3) | — |
| *kill → alert resolved* | — | — | 188 (174–218, 3) | — |

The `injected` event comes after the pod is ready again, not at the kill. The kubelet's
back-off grows with each restart, so the gap from kill to `injected` grew from 1 to 12 to
22 seconds. Measured from `killed_at` (the container's termination time), run 3 took
131 seconds to alert. That is still inside 180, but the reported 109 understated it.
Since then `expected.json` counts both maxima from the kill (`detect_from` and
`resolve_from: killed`), and the result files were recomputed: the kill-based numbers
above are now the checked ones (`checked` in each result), all inside the maxima.

Other alerts during the runs, all from the chart and all pending only:

- `KubePodNotReady` and `KubeDeploymentReplicasMismatch` (runs 1 and 3) while the pod
  restarted;
- `TargetDown` (runs 2 and 3): Prometheus' scrape found the restarting pod down;
- `KubePodCrashLooping` (run 3) after the third restart. It was still pending when the
  next drill, bad-release, started.

None fired: their `for` clauses (15 minutes for the chart rules, 1 minute for ours) were
longer than the outage. That is the intended split: `AppPodRestarting` pages for restarts,
the others would only page for a lasting problem.

## Timeline (UTC, run 3)

| Time | Event | Source |
|---|---|---|
| 20:30:39 | inject started, target pod had 2 restarts | `03-inject.jsonl` |
| 20:30:40 | container killed: `OOMKilled`, exit 137 (`killed_at`) | `03-inject.jsonl` |
| 20:31:02 | `injected`: pod ready again, 3 restarts | `03-inject.jsonl` |
| 20:31:05 | `TargetDown` pending (seen) | `poll-firing.jsonl` |
| 20:31:21 | `KubePodCrashLooping`, `KubePodNotReady`, `KubeDeploymentReplicasMismatch` pending (seen) | `poll-firing.jsonl` |
| 20:31:51 | `AppPodRestarting` pending | `poll-firing.jsonl` |
| 20:32:51 | `AppPodRestarting` firing | pending + 1 min |
| 20:33:02 | mitigated: injector removed, app 2/2 ready | `04-cleanup.jsonl` |
| 20:33:08 | `verify`: healthy, no leftovers | `05-verify.jsonl` |
| 20:34:18 | `AppPodRestarting` resolved | `06-after-alerts.jsonl` history |

## Detection

The alert named the right pod and the reason (`OOMKilled` in the runbook's first command).
There was no false alert before the first inject. Before runs 2 and 3, `AppPodRestarting`
had resolved, so the "already active" check passed. The README's wait of about 3.5
minutes between kills was enough.

## Diagnosis with the runbook

Runs 1 to 3 were an automated loop (PLAN.md). Run 4 of the second node session
(`results/2026-12-17-oom-kill-4.json`, started with `--hold`) was followed by hand in a
Session Manager shell:

- `get pods -o wide`, seconds after the kill: the app pod showed `RESTARTS 1 (39s ago)`,
  and a pod `rl-oom-injector` with status `Completed` was listed, the "one-off pod" of
  the runbook's step 4.
- `lastState.terminated` of that pod: `reason: OOMKilled`, `exitCode: 137`, `finishedAt`
  19:43:53, the same second as `killed_at`. This was read after cleanup, which is fine:
  the container's last state stays until the next restart.
- `logs --previous`: only the start-up line (`service listening on :8080`). An OOM kill
  leaves no log line, so the log does not explain it. The runbook now says so.

Run 4 also hit a tool bug: `held_seconds` is 0.0, because an Enter pressed while the tool
waited for the alert stayed in the terminal's input and ended the hold at once, before the
alert had fired. The tool now discards input typed before the hold starts (a test uses a
pseudo-terminal). The hand-followed diagnosis above was not affected: the fault itself is
a one-shot kill, and the alert fired 91.2 s after it (maximum 180), resolved 177.0 s after
it (maximum 300).

## Mitigation and recovery

There is nothing to fix for a single OOM kill: the kubelet restarts the container and the
Service keeps sending traffic to the other replica. `cleanup` only removed the injector.
The alert resolved when the restart left the 3-minute window, as the hypothesis said.

## What went well

- Three of three detections and resolutions inside the maxima.
- The shorter 3-minute window (PR 13) let three runs fit in about 11 minutes.
- The chart's restart and readiness rules stayed pending: no duplicate pages.

## What went wrong or was surprising

- Detection is measured from `injected`, up to 22 seconds after the real fault. The
  numbers look better than they are, and the gap grows with the restart back-off.
- Every run picked the same pod. Its restart count (3) and `KubePodCrashLooping` carried
  over into the next drill.

## Action items

| Action | Type (runbook, alert, drill, tool, docs) | Pull request |
|---|---|---|
| Measure oom-kill detection from `killed_at` (`detect_from: killed`) | drill, tool | tool-followups |
| Follow the runbook by hand in one run while the alert fires (done in run 4; step 2, memory, was not run) | runbook | this PR |
| Discard input typed before the hold starts (`held_seconds` was 0 in run 4) | tool | this PR |
| Wait until `KubePodCrashLooping` has resolved before the next drill, or note it in the run | drill | |
