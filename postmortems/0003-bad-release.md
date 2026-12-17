# Postmortem 0003: bad-release — a wrong Service port alerted twice in 1.8 minutes; Flux restored it

- Drill: `bad-release` ([README](../drills/bad-release/README.md))
- Runs: `results/2026-12-16-bad-release-1.json` (evidence in
  `results/evidence/2026-12-16-bad-release-1/`)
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
`TargetDown` within 84 to 104 seconds, both inside the 150-second maximum. One run only
(PLAN.md, Phase 7: the shortest version).

## Hypothesis against result

Seconds, one run:

| Interval | Expected | Max | Result (n = 1) | Within max |
|---|---|---|---|---|
| injected → `TargetDown` firing | 120 | 180 | 108 | yes |
| injected → `AppHighErrorRate` firing | 135 | 210 | 108 | yes |
| firing → mitigated | — | — | 91 | — |
| mitigated → `AppHighErrorRate` resolved | 90 | 150 | 54 | yes |
| mitigated → `TargetDown` resolved | 90 | 150 | ≤ 104 (from the polls) | yes |

`AppHighErrorRate` was expected 15 seconds after `TargetDown`, because loadgen's error
ratio needs one more scrape. Both went pending at the same evaluation (20:35:51), so
loadgen's errors were visible in its first scrape after the change.

`TargetDown`'s resolve time comes from the polls: it was firing at 20:39:46 and gone at
20:40:06. The `after-alerts` history did not contain it. That history covered 30 minutes,
so all seven runs, and its byte budget cut it before `TargetDown`. The first result file
said `"resolve": false` for that reason. The tool now falls back to the first poll
without the alert, and the history covers 15 minutes without `Watchdog`, firing
intervals first.

Other alerts: `KubePodCrashLooping` was pending from before the inject. It was left over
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

Not done by hand in this session. The first command of `runbooks/target-down.md` would
have shown `connection refused` for the app's targets, the case the runbook names as
"nothing listens on that port".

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
- One run only: the spread is unknown.

## Action items

| Action | Type (runbook, alert, drill, tool, docs) | Pull request |
|---|---|---|
| Fall back to the polls for the resolve time; history 15 min, without Watchdog, firing first | tool | this PR |
| Record each poll's duration, to explain slow polls | tool | tool-followups |
| Run bad-release twice more in the next node session | drill | |
| Run the pull-request path once (`broken.patch`) and record how CI stopped it | drill, docs | |
| Follow both runbooks by hand in one run while the alerts fire | runbook | |
