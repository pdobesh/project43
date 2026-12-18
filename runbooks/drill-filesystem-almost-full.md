# DrillFilesystemAlmostFull

**Severity:** warning. **Golden signal:** saturation.

## Meaning

The filesystem mounted at `/var/lib/rl-drill` on the node has had less than 10 % of its
space available for 1 minute, as node-exporter reports it (`node_filesystem_*`).

```promql
node_filesystem_avail_bytes{mountpoint="/var/lib/rl-drill"}
  / node_filesystem_size_bytes{mountpoint="/var/lib/rl-drill"} < 0.10
```

This filesystem exists only during the `disk-full` drill: a 1 GiB image file, so the
drill never fills the node's root filesystem. The chart's `NodeFilesystem*` alerts watch
the other filesystems.

## Impact

Writes to this filesystem fail once it is full. Nothing in the cluster uses it. On a real
node the same pattern (a deleted file that is still open) fills `/` or `/var` and breaks
logging, image pulls and pods.

## Diagnose

Commands run on the node; see [Getting to the cluster](README.md#getting-to-the-cluster).

1. How full is it, and does `du` agree with `df`?

   ```bash
   df -h /var/lib/rl-drill
   sudo du -sh /var/lib/rl-drill
   ```

   `df` showing much more used than `du` means the space is held by files that were
   deleted but are still open. In the hand-followed run `df` showed 96 % used and `du`
   showed 20 KB.

2. Which process holds deleted files open?

   ```bash
   sudo lsof -nP -a +L1 /var/lib/rl-drill
   ```

   Without `-a`, `lsof` ORs its filters and lists every deleted-but-open file on the
   node, such as `memfd` entries of `dbus-broker`. Those are not the problem. Look for the
   entry whose path is under `/var/lib/rl-drill` and whose size is close to what `df`
   shows (here 963 MB, held by a `sleep` process).

3. Which unit owns that process?

   ```bash
   sudo systemctl status rl-drill-holder --no-pager
   ```

   Use `sudo`: without it the journal part is cut with "some journal files were not
   opened due to insufficient permissions". In this drill the unit is transient: after
   `systemctl stop` it is gone and `status` answers "could not be found", which is the
   expected end state, not an error.

## Mitigate

- Deleted but open files: stop or restart the process that holds them (here
  `sudo systemctl stop rl-drill-holder`). Deleting more files does not help: the space
  comes back only when the last descriptor is closed.
- Real files: remove what is not needed, or grow the filesystem.
- During the drill, its cleanup step stops the unit, unmounts the filesystem and removes
  the image.

## Verify

`df -h /var/lib/rl-drill` shows free space again, or the mount is gone after cleanup.
The alert resolves on the next evaluation; when the mount is removed its series end and
the alert resolves as well.

## Known causes

- **Drill `disk-full`**: a systemd unit opens a file on the drill filesystem, fills it,
  deletes it and keeps the descriptor open, so `du` shows nothing while `df` shows the
  filesystem full.
