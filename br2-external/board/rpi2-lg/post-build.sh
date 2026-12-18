#!/bin/sh
# $1 = TARGET_DIR
set -eu
TARGET=$1
BOARD_DIR=$(dirname "$0")
KEYS=${LG_RAUC_KEY_DIR:-$BASE_DIR/rauc-keys}

# Every exporter driver (USB serial, storage, dm-verity for RAUC) is a module:
# an empty modules.dep means none of them can load on the Pi.
for d in "$TARGET"/lib/modules/*/; do
	[ -s "$d/modules.dep" ] || { echo "ERROR: empty $d/modules.dep" >&2; exit 1; }
	for m in dm-verity ftdi_sio cp210x usb-storage sg; do
		grep -q "/${m}\.ko:" "$d/modules.dep" || grep -q "/$(echo $m | tr _ -)\.ko:" "$d/modules.dep" || { echo "ERROR: $m missing from $d/modules.dep" >&2; exit 1; }
	done
done

# Image version stamped into os-release (read by lg-enroll / lg-update)
VER=${LG_IMAGE_VERSION:-$(git -C "$BR2_EXTERNAL_RPI2_LG_PATH" describe --always --dirty 2>/dev/null || echo dev)}
sed -i '/^IMAGE_VERSION=/d;/^IMAGE_ID=/d' "$TARGET/usr/lib/os-release"
printf 'IMAGE_ID=rpi2-labgrid-exporter\nIMAGE_VERSION=%s\n' "$VER" >> "$TARGET/usr/lib/os-release"

# Root ssh keys baked into the image (fleet-wide CI/agent keys). Per-Pi keys
# can be added later via /data/etc/labgrid/authorized_keys.

if [ -n "${LG_AUTHORIZED_KEYS:-}" ] && [ -f "$LG_AUTHORIZED_KEYS" ]; then
	install -m 0600 "$LG_AUTHORIZED_KEYS" "$TARGET/etc/ssh/lg_authorized_keys"
else
	echo "WARNING: LG_AUTHORIZED_KEYS not set; image has no baked ssh keys" >&2
	: > "$TARGET/etc/ssh/lg_authorized_keys"
fi

# RAUC signing: development keys are generated per build dir if none given.
# Production keys must come from LG_RAUC_KEY_DIR and never live in git.
if [ ! -f "$KEYS/cert.pem" ]; then
	mkdir -p "$KEYS"
	openssl req -x509 -newkey rsa:4096 -nodes -days 3650 \
		-keyout "$KEYS/key.pem" -out "$KEYS/cert.pem" \
		-subj "/O=rpi2-labgrid-exporter/CN=development" 2>/dev/null
fi
install -D -m 0644 "$KEYS/cert.pem" "$TARGET/etc/rauc/keyring.pem"

# Read-only root: no ssh-keygen -A into /etc at boot (keys live on /data)
mkdir -p "$TARGET/data" "$TARGET/boot/firmware" "$TARGET/media"

# Things a headless exporter never needs at boot
for u in systemd-hwdb-update.service systemd-firstboot.service \
	 systemd-journal-remote.service systemd-journal-remote.socket \
	 systemd-journal-upload.service; do
	ln -sfn /dev/null "$TARGET/etc/systemd/system/$u"
done

# empty machine-id: systemd mounts a transient one on the read-only root
: > "$TARGET/etc/machine-id"

# bytecode left in the overlay by local test runs must not ship
find "$TARGET/usr/libexec/lg" -name __pycache__ -prune -exec rm -rf {} +
