# Postmortem 0003: bad-release — a wrong Service port alerted twice in 1.1 to 1.8 minutes; Flux restored it

- Drill: `bad-release` ([README](../drills/bad-release/README.md))
- Runs: `results/2026-12-16-bad-release-1.json` and, in the second node session,
  `results/2026-12-17-bad-release-2.json`, `-3.json`, `-4.json` (evidence in
  `results/evidence/<run>/`)
- Runbooks followed: [`runbooks/target-down.md`](../runbooks/target-down.md),
  [`runbooks/app-high-error-rate.md`](../runbooks/app-high-error-rate.md)
- Date (UTC): 2026-12-16
- Author: pdobesh (draft by Claude from the evidence)

## Summary

The drill suspended Flux's Kustomization `app` and pointed the app Service at port 8081,
where nothing listens. Every request through the Service failed. In the 2 minutes before
`verify`, loadgen recorded no successful request. `TargetDown` and `AppHighErrorRate`
both fired 108 seconds after the change, inside the maxima (180 and 210 s). Resuming Flux
restored the Service from git. `AppHighErrorRate` resolved 54 seconds later and
`TargetDown` within 84 to 104 seconds, both inside the 150-second maximum. That was one run
(PLAN.md, Phase 7: the shortest version). Three more runs in the second node session
confirmed it: detection took 68.6 to 98.6 seconds and resolution 37.3 to 83.6 seconds, all
inside the maxima, with a healthy cluster and no leftovers after every run.

## Hypothesis against result

Seconds, median and range over 4 runs (run 1 on 2026-12-16, runs 2 to 4 on 2026-12-17):

| Interval | Expected | Max | Result (median, min–max, n) | Within max |
|---|---|---|---|---|
| injected → `TargetDown` firing | 120 | 180 | 86 (69–108, 4) | yes |
| injected → `AppHighErrorRate` firing | 135 | 210 | 93 (86–108, 4) | yes |
| firing → mitigated, without the hold run | — | — | 91 (14–107, 3) | — |
| mitigated → `AppHighErrorRate` resolved | 90 | 150 | 46 (37–54, 4) | yes |
| mitigated → `TargetDown` resolved | 90 | 150 | 76 (67–104, 4) | yes |

`TargetDown` of run 1 (104 s) comes from the polls; the other resolve times come from the
Prometheus history. Run 2 was held for 480 seconds (see below), so its firing-to-mitigated
time (512 s) is the hold, not a response time, and is left out of the third row.

`AppHighErrorRate` was expected 15 seconds after `TargetDown`, because loadgen's error
ratio needs one more scrape. Both went pending at the same evaluation (20:35:51), so
loadgen's errors were visible in its first scrape after the change.

`TargetDown`'s resolve time comes from the polls: it was firing at 20:39:46 and gone at
20:40:06. The `after-alerts` history did not contain it. That history covered 30 minutes,
so all seven runs, and its byte budget cut it before `TargetDown`. The first result file
said `"resolve": false` for that reason. The tool now falls back to the first poll
without the alert, and the history covers 15 minutes without `Watchdog`, firing
intervals first.

Run 2 shared the node with two other drills run by the owner at the same time (the
`drills-confusers` work; only `disk-full-visible-1` has a result file in the repository):
`health-check-fail-1` (20:01 to 20:03) restarted an app pod, so `AppPodRestarting` was
already firing when run 2 began (since 20:01:24, resolved 20:05:20), and
`disk-full-visible-1` (20:11 to 20:13) fired `DrillFilesystemAlmostFull` during the
480-second hold. Both appear in run 2's evidence. They do not touch `AppHighErrorRate` or
`TargetDown`, which went pending at the same second as in runs 3 and 4, so the run 2 times
stand. The tool checks only the drill's own alerts before the inject, so it did not stop
the run. Runs 3 and 4 had the node to themselves.

Other alerts in run 1: `KubePodCrashLooping` was pending from before the inject. It was left over
from the oom-kill runs, which restarted one pod three times, and it cleared at 20:36. No
pod restarted in this drill, as the README expected.

## Timeline (UTC)

| Time | Event | Source |
|---|---|---|
| 20:35:02 | inject started; Flux had applied `main@sha1:bce93c7` | `03-inject.jsonl` |
| 20:35:03 | fault in place: `targetPort` 8081, Flux `app` suspended | `03-inject.jsonl` |
| 20:35:51 | `TargetDown` and `AppHighErrorRate` pending | `poll-firing.jsonl` |
| 20:36:51 | both firing | pending + 1 min |
| 20:36:46 → 20:38:11 | one poll took 85 seconds instead of about 15 | `poll-firing.jsonl` |
| 20:38:11 | the tool sees both firing and runs cleanup | `poll-firing.jsonl` |
| 20:38:22 | mitigated: Flux resumed, `targetPort` back to `http` | `04-cleanup.jsonl` |
| 20:38:33 | `verify`: healthy, endpoints on 8080, no leftovers | `05-verify.jsonl` |
| 20:39:16 | `AppHighErrorRate` resolved | `06-after-alerts.jsonl` history |
| 20:39:46–20:40:06 | `TargetDown` resolved | `poll-resolved.jsonl` |

## Detection

Both alerts fired for the right reason and pointed at the same cause from two sides: one
from Prometheus' own scrape (`TargetDown`, job `app`) and one from the users' view
(`AppHighErrorRate`, from loadgen). The pods stayed ready, so no pod or readiness alert
fired: only alerts that look at the Service saw the fault. That is the drill's lesson.

The pull-request path of the same change, where CI's `flux` check is expected to stop it,
was not run in this session (README, "Once, by hand").

## Diagnosis with the runbook

Run 1 was automated. Run 2 (`--hold`) was followed by hand with both runbooks in a
Session Manager shell, starting about a minute after the change and before the alerts
fired. What each step showed:

| Runbook step | Result |
|---|---|
| `target-down` 1: unhealthy targets | Both app pods' `scrapeUrl` ended in `:8081`. The error column was empty, not `connection refused` as the runbook promised: the target was probably too new to have an error. The port in the URL pointed at the cause. |
| `target-down` 2: pods | All `1/1 Running`: no pod alert, as the drill intends. One pod had 4 restarts, from another drill (see below). |
| `target-down` 3: Service port | `targetPort` was `8081`, not `http`. Found the cause. |
| `app-high-error-rate` 1: results by code | `error` 0.60/s next to `200` 0.97/s: the 1-minute window still held requests from before the change. |
| `app-high-error-rate` 2: endpoint slices | Both endpoints on port 8081. |
| `app-high-error-rate` 3: Flux | `gitrepository` and all five Kustomizations `True`, applied revision `f4fd0bc`. This does **not** show that Flux's `app` Kustomization is suspended, which is how the drill keeps Flux from undoing the change: the default columns have no suspend flag. |

Both runbooks led to the right cause (the Service port) in step 3 and 2 respectively. The
runbooks now say to read the port when the error is empty and to run the query again when
`200` and `error` appear together.

## Mitigation and recovery

The fix was to resume Flux, which applied git's Service again. `mitigated` came half a
second after `cleanup` started (`waited_s: 0`: the Service was already right at the
first check), 11 seconds after the tool saw the alerts firing, most of it SSM delivery. Nothing was repaired by hand. `health` found Flux reconciled and nothing
left suspended.

## What went well

- Both alerts inside their maxima, and recovery came from git, not from a hand-made fix.
- Two independent signals agreed on one cause.

## What went wrong or was surprising

- The `after-alerts` history was cut and lost `TargetDown`, so the first result was a false
  "not resolved in time". Found by comparing the result with the polls.
- One poll took 85 seconds. The firing-to-mitigated interval (91 s) is almost all that
  wait. The tool records no time per SSM call, so the cause (SSM delivery, the node, the
  network) is unknown.
- Run 4 was slow in the tool's own polling: polls took 50, 34 and 77 seconds, so the tool
  saw both alerts firing only at 20:38:11, 107 to 137 seconds after they fired
  (20:36:24 and 20:35:54), and ran cleanup then. The alert times themselves come from
  Prometheus and are not affected, but firing-to-mitigated (107 s) is the tool's lag, not
  a response time. The cause of the long polls is still unknown (SSM delivery, node load,
  or network).
- Detection spread: 69 to 108 seconds across four runs, 39 seconds, wider than the 8
  seconds of disk-full. Evaluation timing and the scrape interval explain some of it.
- Another drill on the same node left an alert firing at the start of run 2 and the tool
  did not notice, because it checks only its own alerts.

## Action items

| Action | Type (runbook, alert, drill, tool, docs) | Pull request |
|---|---|---|
| Fall back to the polls for the resolve time; history 15 min, without Watchdog, firing first | tool | PR 14 |
| Record each poll's duration, to explain slow polls (done; run 4 shows 50 to 77 s polls) | tool | PR 15 |
| Run bad-release twice more in the next node session (done: runs 3 and 4) | drill | this PR |
| Run the pull-request path once (`broken.patch`) and record how CI stopped it | drill, docs | |
| Follow both runbooks by hand in one run while the alerts fire (done in run 2) | runbook | this PR |
| Find why a poll takes up to 77 s (time the SSM call and the node command separately) | tool | |
| Do not start a run next to an alert that is not the drill's own: wait for a clean start (`Watchdog` firing, nothing else in the 15-minute history) | tool | `fb6363e` |
| Add a Flux suspend check (`.spec.suspend` of Kustomization `app`) to the app-high-error-rate runbook, and test it on the node | runbook | |
