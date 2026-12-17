# Drill: disk-full-visible

**Fault:** one large ordinary file fills the 1 GiB drill filesystem at `/var/lib/rl-drill`.
Nothing is deleted or held open.

**Alert:** [`DrillFilesystemAlmostFull`](../../runbooks/drill-filesystem-almost-full.md), the same
alert as [`disk-full`](../disk-full/README.md). This is a *confuser*: the alert and the first
symptom (a full filesystem) look the same, the cause is different.

## What separates it from disk-full

| | disk-full | disk-full-visible |
|---|---|---|
| `du` against `df` | `du` finds almost nothing; `df` is full | `du` finds the space `df` reports |
| `lsof +L1` | a deleted file held open by the holder unit | empty |
| the fix | stop the process that holds the file | remove the file |

## Hypothesis (written before the first run)

| Interval | Expected | Max | Why |
|---|---|---|---|
| inject → alert firing | 105 s | 180 s | node-exporter scrape 30 s + rule evaluation 30 s + `for: 1m` |
| cleanup (`mitigated`) → alert resolved | 45 s | 90 s | next scrape and evaluation; no `for` on the way back |

## Steps

| Step | What it does |
|---|---|
| `inject` | creates the 1 GiB image and mounts it at `/var/lib/rl-drill` (the same as `disk-full`), writes `data-export.tmp` that leaves 4 % free, prints `injected` |
| `verify` | `df`, `du`, the directory listing, `lsof +L1` (empty), then `health` |
| `cleanup` | removes the file (prints `mitigated`), unmounts, removes the image |

The two disk drills share the image and the mount point, so only one of them can be injected
at a time; `inject` refuses with "already injected: run cleanup first".

## Safety

The node's root filesystem only loses the 1 GiB image, and the inject stops if less than
3 GiB are free. Nothing in the cluster uses the drill filesystem.
