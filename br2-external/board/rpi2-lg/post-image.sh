#!/bin/bash
# $BINARIES_DIR set by Buildroot
set -euo pipefail
BOARD_DIR=$(dirname "$0")
KEYS=${LG_RAUC_KEY_DIR:-$BASE_DIR/rauc-keys}

cp "$BOARD_DIR/config.txt" "$BINARIES_DIR/rpi-firmware/config.txt"

GENIMAGE_TMP="$BUILD_DIR/genimage.tmp"
rm -rf "$GENIMAGE_TMP"
genimage --rootpath "$TARGET_DIR" --tmppath "$GENIMAGE_TMP" \
	--inputpath "$BINARIES_DIR" --outputpath "$BINARIES_DIR" \
	--config "$BOARD_DIR/genimage.cfg"

# RAUC bundle (verity format) carrying only the rootfs slot image
VER=$(sed -n 's/^IMAGE_VERSION=//p' "$TARGET_DIR/usr/lib/os-release")
B="$BUILD_DIR/rauc-bundle"
rm -rf "$B" && mkdir -p "$B"
cp "$BINARIES_DIR/rootfs.ext4" "$B/rootfs.ext4"
cat > "$B/manifest.raucm" <<MANIFEST
[update]
compatible=rpi2-labgrid-exporter
version=$VER

[bundle]
format=verity

[image.rootfs]
filename=rootfs.ext4
MANIFEST
rm -f "$BINARIES_DIR/rpi2-lg-$VER.raucb"
"$HOST_DIR/bin/rauc" bundle --cert "$KEYS/cert.pem" --key "$KEYS/key.pem" \
	"$B" "$BINARIES_DIR/rpi2-lg-$VER.raucb"
xz -T0 -kf "$BINARIES_DIR/sdcard.img"
