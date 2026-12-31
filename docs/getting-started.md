# Getting started

## Build

The build uses Buildroot 2025.02.9 LTS out of tree and needs about 10 GB of disk.
Install the usual Buildroot host packages first (`build-essential`, `bc`, `cpio`,
`file`, `rsync`, `unzip`, `wget`, `python3`, `openssl`).

```sh
git clone https://github.com/tfcollinsinc/rpi2-labgrid-exporter
cd rpi2-labgrid-exporter
make                 # clones buildroot, applies the defconfig, builds
make sizes
```

| Variable | Default | Meaning |
|---|---|---|
| `WORK` | `.cache/` | where buildroot, downloads and `output/` go (also settable in an untracked `local.mk`) |
| `JOBS` | `12` | parallel jobs |
| `LG_AUTHORIZED_KEYS` | none | public key file installed as root's authorized keys. Without it, only keys from the seed work |
| `LG_RAUC_KEY_DIR` | none | directory with `cert.pem`/`key.pem` for bundle signing. Without it, a throwaway development key is generated |
| `LG_IMAGE_VERSION` | `git describe` | version stamped into `/etc/os-release` and the bundle name |

```sh
LG_AUTHORIZED_KEYS=~/.ssh/fleet.pub LG_RAUC_KEY_DIR=/secure/rauc make
```

Outputs, in `$WORK/output/images/`:

- `sdcard.img` and `sdcard.img.xz`: the full card image
- `rpi2-lg-<version>.raucb`: the signed update bundle for the A/B slots

### Prebuilt images

The [Build image](https://github.com/tfcollinsinc/rpi2-labgrid-exporter/actions/workflows/build.yml)
workflow publishes to [GitHub Releases](https://github.com/tfcollinsinc/rpi2-labgrid-exporter/releases):

| Release | When | Signing key |
|---|---|---|
| `development` (prerelease) | replaced on every push to `main` | release key from the `RAUC_CERT` / `RAUC_KEY` secrets |
| `vX.Y.Z` | pushing a `v*` tag (tags with a `-`, like `v0.2.0-rc1`, become prereleases) | release key from the `RAUC_CERT` / `RAUC_KEY` secrets, or a throwaway key with a warning if they aren't set |

Each release has `sdcard.img.xz`, the `rpi2-lg-<version>.raucb` bundle and `SHA256SUMS`.
Pull requests and other branches only upload a workflow artifact.

!!! note
    Pull request builds can't read the secrets, so they are signed with a throwaway
    key generated for that build, and the image trusts only that key. Never flash or
    install one on a Pi you want to keep updating: it will refuse every later bundle.

The release key in the secrets today is a long-lived **development** key
(`CN=release-dev`, valid until 2036). Every `main` and tagged image trusts it, so
any of their bundles installs on any other. Each `main` build is also installed
and tested on a real Pi when the [device test](device-test.md) is enabled. Before Pis go into the fleet, replace it
with a production key kept offline, and update both secrets.

To cut a release:

```sh
git tag -a v0.1.0 -m "v0.1.0"
git push origin v0.1.0
```

## Prepare a seed

Each Pi gets its configuration from a seed folder. Start from
[`examples/seed-example/`](https://github.com/tfcollinsinc/rpi2-labgrid-exporter/tree/main/examples/seed-example):

| File | Required | Contents |
|---|---|---|
| `site.env` | yes | site settings (see below) |
| `<board>.yaml` | no | labgrid exporter config. Each one starts `labgrid-exporter@<board>` |
| `<board>.env` | no | per-board overrides for that exporter instance |
| `*.rules` | no | udev rules for stable `/dev/lg/*` names |
| `*.network` | no | systemd-networkd config, for example a USB NIC facing the DUT |
| `authorized_keys` | no | extra ssh keys for root |
| `xvc.env` | no | `OFL_CABLE` / `XVC_PORT` for the XVC server |

`site.env` keys:

| Key | Meaning |
|---|---|
| `LG_COORDINATOR` | coordinator `host:port` |
| `LG_HOSTNAME` | hostname. Default: `rpi-lg-<last 3 MAC bytes>` |
| `LG_EXPORTER_NAME` | exporter name. Default: `dut-<board>` |
| `LG_EXPORTER_ADDRESS` | address advertised to clients. Default: the IPv4 address of the default route |
| `LG_DEPLOY_API`, `LG_DEPLOY_TOKEN` | web UI deployments API for enrollment events (optional) |
| `LG_UPDATE_URL`, `LG_UPDATE_CHANNEL` | update server and channel (`<url>/<channel>.json`); empty turns updates off |
| `LOKI_HOST`, `LOKI_PORT` | Loki endpoint for journal shipping; empty turns it off |
| `LG_WEBUI_PASSWORD` | password for changes in the [web UI](webui.md); empty makes the web UI read-only |
| `LG_ROOT_PASSWORD` | root password for the HDMI and serial [consoles](#console). Default: `analog` |

!!! tip
    Point new Pis at a **test** coordinator until they have been checked out.

## Flash and boot

```sh
scripts/provision-card.sh sdcard.img.xz /dev/sdX path/to/seed
```

The script writes the image, copies the seed to `lg-seed/` on the FAT partition and
asks for confirmation before overwriting the card. You can also copy the folder onto
the boot partition by hand from any PC.

On first boot:

1. **Grow `/data`:** `lg-growdata` expands `/data` to fill the card.
2. **Import the seed:** `lg-site` copies the seed into `/data/etc/labgrid`, deletes
   it from the FAT partition, then sets the hostname, the ssh host key and the udev
   and network config.
3. **Start exporters:** one `labgrid-exporter@<board>` starts for each `<board>.yaml`
   and registers with `LG_COORDINATOR`.
4. **Enroll:** `lg-enroll` reports `first_boot` and `exporter_ready` to
   `LG_DEPLOY_API`, if it is set.
5. **Confirm the slot:** `lg-mark-good` marks the slot good once the network and
   sshd are healthy.

## Console

For debugging, plug in an HDMI monitor and a USB keyboard. The screen shows the hostname,
IP address, image version, boot slot, coordinator and boards above a login prompt. The
same prompt is on the serial console (GPIO14/15, 115200 baud).

Log in as `root` with the password `analog`, or the one set as `LG_ROOT_PASSWORD` in
`site.env`. Put the value in single quotes if it has spaces or symbols. ssh accepts keys
only, whatever the password.

!!! warning
    `analog` is a public default. Set `LG_ROOT_PASSWORD` if people you don't trust can
    reach the Pi.

!!! note
    On cards flashed with v0.1.0 or older, a monitor plugged in after boot may stay blank.
    Updates don't touch the boot partition, so add `hdmi_force_hotplug=1` to
    `/boot/firmware/config.txt` and reboot.

## Changing config later

The seed is imported only once. After that, the files live in two places:

| File | Live location | Applied by |
|---|---|---|
| `<board>.yaml` | `/var/lib/labgrid/` (on `/data`) | restarting `labgrid-exporter@<board>` |
| `site.env`, `<board>.env`, `*.rules`, `*.network`, `xvc.env` | `/etc/labgrid/` (on `/data`) | a reboot, or re-running `lg-site` and restarting the exporters |

!!! warning
    The seed copy of `<board>.yaml` in `/etc/labgrid/` is used only when the
    live copy doesn't exist yet. Editing it afterwards has no effect: edit
    `/var/lib/labgrid/<board>.yaml`. If the adi-lg agent manages the board, it
    rewrites that file on every run.

The easiest way is the [web UI](webui.md), which edits the live files and applies
them.
