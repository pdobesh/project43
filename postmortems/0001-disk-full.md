# Postmortem 0001: disk-full — the drill filesystem alerted in 1.5 minutes, three times out of three

- Drill: `disk-full` ([README](../drills/disk-full/README.md))
- Runs: `results/2026-12-16-disk-full-1.json`, `-2.json`, `-3.json` (evidence in
  `results/evidence/<run>/`)
- Runbook followed: [`runbooks/drill-filesystem-almost-full.md`](../runbooks/drill-filesystem-almost-full.md)
- Date (UTC): 2026-12-16
- Author: pdobesh (draft by Claude from the evidence)

## Summary

The drill filled the 1 GiB loop filesystem `/var/lib/rl-drill` to 3 % free and kept a
process holding it. `DrillFilesystemAlmostFull` fired 84 to 92 seconds after the fill in
all three runs, inside the 180-second maximum. Stopping the holder and removing the image
freed the space, and the alert resolved 9 to 13 seconds later. `verify` reported a
healthy cluster with no leftovers after every run.

## Hypothesis against result

Seconds, median and range over 3 runs:

| Interval | Expected | Max | Result (median, min–max, n) | Within max |
|---|---|---|---|---|
| injected → alert firing | 105 | 180 | 89 (84–92, 3) | yes |
| firing → mitigated | — | — | 18 (9–19, 3) | — |
| mitigated → alert resolved | 45 | 90 | 11 (9–13, 3) | yes |

Detection was faster than the hypothesis (105 s): the fill happens just before a
node-exporter scrape often enough, and every alert went pending at the same second of the
minute (`hh:mm:51`), the rule group's evaluation tick. The time to detect is mostly
"wait for the next evaluation after the next scrape" plus the 60-second `for`.

Run 4 (second node session, outside the table above): injected → firing 75.2 s, mitigated
→ resolved 23.1 s, both inside the maxima. The resolve time is longer than runs 1 to 3
(9 to 13 s), a single value, with no cause found. A neighbouring drill ran on the same
node later in the day (`disk-full-visible-1`, owner's run), but not during run 4.

Other alerts during the runs: the chart's `NodeFilesystemAlmostOutOfSpace` went pending in
all three runs and never fired (its `for` is longer than the time the disk stayed full).
That is expected: it watches every filesystem, ours included.

## Timeline (UTC, run 1)

| Time | Event | Source |
|---|---|---|
| 20:13:18 | inject started (fill 963 MB of 1,021 MB) | `03-inject.jsonl` |
| 20:13:19 | fault in place: 3 % free, holder active | `03-inject.jsonl` |
| 20:13:51 | `DrillFilesystemAlmostFull` pending | `poll-firing.jsonl` |
| 20:14:08 | chart `NodeFilesystemAlmostOutOfSpace` pending (seen) | `poll-firing.jsonl` |
| 20:14:51 | `DrillFilesystemAlmostFull` firing | pending + 1 min |
| 20:15:09 | mitigated: holder stopped, 98 % free | `04-cleanup.jsonl` |
| 20:15:21 | `DrillFilesystemAlmostFull` resolved | `06-after-alerts.jsonl` history |
| 20:15:21 | `verify`: healthy, no leftovers | `05-verify.jsonl` |

## Detection

The alert fired for the right reason: its labels name the drill mountpoint, and the
summary points at the drill runbook. Nothing fired in the minutes before the inject (the
`before-alerts` evidence shows only `Watchdog`).

## Diagnosis with the runbook

Runs 1 to 3 were an automated loop (PLAN.md, Phase 7). In the second node session,
run 4 (`results/2026-12-17-disk-full-4.json`, `--hold`) was followed by hand in a Session
Manager shell on the node, while the alert fired:

| Step | What happened |
|---|---|
| 1. `df` against `du` | `df` 96 % used, `du` 20 KB: matches the runbook's reading ("deleted but still open"). |
| 2. `lsof +L1` | Showed the deleted `/var/lib/rl-drill/fill` (963 MB, held by a `sleep` process), but also unrelated deleted files such as `dbus-broker`'s `memfd`. Without `-a` the mount path is ORed with `+L1`, not ANDed. |
| 3. `systemctl status rl-drill-holder` | Worked, but warned "some journal files were not opened due to insufficient permissions": it needs `sudo`. |

All three commands led to the right cause. The hold ended at its 480-second maximum, so `held_seconds` (480.1) is the
timeout, not a response time. Run 4 therefore says nothing about how fast the owner
reacts. The runbook now uses `lsof -nP -a +L1`, `sudo systemctl`, and notes that the unit
is transient (it disappears after `stop`).

## Mitigation and recovery

`cleanup` stopped the holder, unmounted the filesystem and removed the image. The alert
resolved at the next scrape and evaluation (no `for` on the way back). `health` found no
leftover unit, mount or image.

## What went well

- Three of three detections inside the maximum, with a spread of only 8 seconds.
- Cleanup is complete and fast: resolved 9 to 13 seconds after the fix.

## What went wrong or was surprising

- The firing-to-mitigated interval (9 to 19 s) is the tool's polling, not a person: it is
  not a response time and says nothing about how fast someone would react.
- The chart rule `NodeFilesystemAlmostOutOfSpace` also matches the drill filesystem. If a
  run kept the disk full longer, it would page as a second, real-looking alert.

## Action items

| Action | Type (runbook, alert, drill, tool, docs) | Pull request |
|---|---|---|
| Follow the runbook by hand in one run while the alert fires, and note what is unclear (done in run 4: `lsof -a`, `sudo`, transient unit) | runbook | this PR |
| Decide whether the chart's filesystem rules should ignore `/var/lib/rl-drill` | alert | |
