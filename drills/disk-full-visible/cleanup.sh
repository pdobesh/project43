#!/bin/bash
# disk-full-visible, cleanup: remove the file (the space comes back at once), unmount,
# remove the image. Anything already gone is skipped.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"
DISK_FILE="$DISK_MNT/data-export.tmp"

if mountpoint -q "$DISK_MNT"; then
  if [[ -e "$DISK_FILE" ]]; then
    rm -f "$DISK_FILE"
    size=$(df --output=size -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
    avail=$(df --output=avail -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
    # The space is back: this record's ts is the drill's t_mitigated.
    emit mitigated drill disk-full-visible avail_pct "$((avail * 100 / size))"
  fi
  umount "$DISK_MNT" || umount -l "$DISK_MNT"
fi
rmdir "$DISK_MNT" 2>/dev/null || true
rm -f "$DISK_IMG"
emit cleaned drill disk-full-visible mounted "$(mountpoint -q "$DISK_MNT" && echo yes || echo no)" \
  image "$([[ -e "$DISK_IMG" ]] && echo yes || echo no)"
