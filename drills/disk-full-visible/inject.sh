#!/bin/bash
# disk-full-visible, inject: the same 1 GiB ext4 image at /var/lib/rl-drill as disk-full, filled
# by one ordinary file that stays on the filesystem. df shows it full and du finds the space;
# lsof +L1 lists nothing deleted. Deleting the file gives the space back at once. The node's
# root filesystem only loses the 1 GiB image.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"
DISK_FILE="$DISK_MNT/data-export.tmp"

if mountpoint -q "$DISK_MNT" || [[ -e "$DISK_IMG" ]] || systemctl is-active --quiet "$DISK_UNIT"; then
  emit error reason "already injected: run cleanup first"
  exit 1
fi
root_avail=$(df --output=avail -B1 / | tail -n 1 | tr -d ' ')
if ((root_avail < 3 * 1024 * 1024 * 1024)); then
  emit error reason "less than 3 GiB free on /" avail_bytes "$root_avail"
  exit 1
fi

fallocate -l 1G "$DISK_IMG"
chmod 0600 "$DISK_IMG"
# -m 0: no blocks reserved for root, so "available" really reaches the fill level.
mkfs.ext4 -q -F -m 0 -L rl-drill "$DISK_IMG"
install -d -m 0755 "$DISK_MNT"
mount -o loop,nodev,nosuid,noexec "$DISK_IMG" "$DISK_MNT"

size=$(df --output=size -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
avail=$(df --output=avail -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
# Leave 4 % free: below the alert's 10 %, and the filesystem still accepts writes.
fill=$((avail - size * 4 / 100))
emit inject_start drill disk-full-visible mount "$DISK_MNT" size_bytes "$size" fill_bytes "$fill"

fallocate -l "$fill" "$DISK_FILE"
avail=$(df --output=avail -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
if ((avail * 100 >= size * 10)); then
  emit error reason "not filled" avail_bytes "$avail"
  exit 1
fi
# From here the alert's condition holds: this record's ts is the drill's t_inject.
emit injected drill disk-full-visible avail_bytes "$avail" size_bytes "$size" \
  avail_pct "$((avail * 100 / size))" file_bytes "$fill"
