#!/bin/bash
# Flash an image to an SD card and drop the per-Pi seed onto the FAT partition.
#   provision-card.sh <sdcard.img[.xz]> </dev/sdX> <seed-dir>
# seed-dir holds site.env and optionally <board>.yaml, <board>.env, *.rules,
# *.network, authorized_keys. lg-site imports it into /data on first boot and
# deletes it from the FAT partition.
set -euo pipefail
IMG=$1 DEV=$2 SEED=$3
[ -b "$DEV" ] || { echo "$DEV is not a block device" >&2; exit 1; }
[ -f "$SEED/site.env" ] || { echo "$SEED/site.env missing" >&2; exit 1; }
lsblk -no NAME,SIZE,MODEL,TRAN "$DEV"
read -rp "Overwrite $DEV? [y/N] " ok; [ "$ok" = y ] || exit 1
case "$IMG" in
	*.xz) xz -dc "$IMG" | sudo dd of="$DEV" bs=4M conv=fsync status=progress ;;
	*) sudo dd if="$IMG" of="$DEV" bs=4M conv=fsync status=progress ;;
esac
sudo partprobe "$DEV"; sleep 1
MNT=$(mktemp -d)
sudo mount "${DEV}1" "$MNT" 2>/dev/null || sudo mount "${DEV}p1" "$MNT"
sudo mkdir -p "$MNT/lg-seed"
sudo cp -r "$SEED"/. "$MNT/lg-seed/"
sudo umount "$MNT"; rmdir "$MNT"
echo "done: boot the Pi; it reports first_boot to LG_DEPLOY_API"
