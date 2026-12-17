#!/bin/bash
# disk-full-visible, verify (read-only): df against du on the drill filesystem, the file
# that fills it, the deleted files still open (none), then the node and cluster health.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"
DISK_FILE="$DISK_MNT/data-export.tmp"

if mountpoint -q "$DISK_MNT"; then
  size=$(df --output=size -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
  avail=$(df --output=avail -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
  emit state drill disk-full-visible injected true avail_pct "$((avail * 100 / size))" \
    file "$([[ -e "$DISK_FILE" ]] && echo present || echo absent)"
  section df head 300 df -h "$DISK_MNT"
  section du head 200 du -sh "$DISK_MNT"
  section files head 400 ls -la "$DISK_MNT"
  section deleted-open-files head 600 lsof -nP -a +L1 "$DISK_MNT"
else
  emit state drill disk-full-visible injected false
fi
health
