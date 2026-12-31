# Device test

Every `main` and `v*` tag build can be installed on a real Pi and tested before anyone
relies on it. The `device-test` job in the build workflow copies the new RAUC bundle to a
test Pi over ssh, installs it, reboots, checks the result, and puts the Pi back on the
previous image if anything is wrong. The Pi never needs hands, unless it fails to come
back on *any* image.

## What it checks

After the reboot, the job waits for `lg-mark-good` to commit the new slot (up to 10 min),
then checks:

| Check | Passes when |
|---|---|
| `version` | `IMAGE_VERSION` is the bundle's version |
| `slot` | the Pi booted the other slot |
| `units` | `systemctl --failed` is empty |
| `web:/`, `web:/api/status` | the [web UI](webui.md) answers 200 on the Pi |
| `exporters` | every `labgrid-exporter@<board>` with a config is active (skipped when `LG_COORDINATOR` is empty) |
| `jtag-tool` | `openFPGALoader --scan-usb` runs (the probe count is reported, not required) |
| `watchdog` | the hardware watchdog is armed |
| `modules` | `dm_verity` (needed by RAUC) and the USB serial, storage and `sg` drivers can load |
| `rollback-slot` | the previous slot is still marked good, so it can be rolled back to |
| `busy-hook` | `lg-busy` runs |
| `console` | the HDMI login prompt (`getty@tty1`) is running |

The job summary shows each result. Journals and `rauc status` from the Pi are uploaded as
the `device-test-logs-<sha>` artifact.

## Outcomes

| Outcome | Exit | Meaning |
|---|---|---|
| pass | 0 | the new image runs on the Pi and stays there |
| skipped | 0 | `lg-busy` reported an acquired place on this Pi; nothing was installed |
| fail | 1 | the new image failed; the Pi is back on the previous image |
| needs hands | 2 | the Pi did not come back on any image within 35 min of the reboot |

How a failing image gets rolled back:

- **Boots, commits, fails a check:** the job runs `rauc status mark-bad booted` and reboots.
- **Boots but never commits:** after 5 min, `lg-trial-deadline` reboots it. The job also
  marks it bad if it can still reach it.
- **Hangs:** the hardware watchdog reboots it.
- **Kernel panic:** `panic=5` reboots it.

After three failed boots of the new slot, U-Boot boots the previous one. Before installing,
the job refuses to start if the Pi's current slot is not committed yet, or is still on trial.

## Setup

One-time, by a repo admin:

1. Add the repository to the org runner group **hardware** (LAN runners, public repos
   allowed). The job runs on `[self-hosted, hw, hw-coordinator]`.
2. Create the environment **rpi-test**. Limit it to the `main` branch and `v*` tags, so
   pull requests from forks can never read its secret. Add to it:
    - secret `PI_SSH_KEY`: a CI-only ed25519 private key;
    - variable `PI_HOST`: the test Pi's address;
    - variable `PI_KNOWN_HOSTS`: the Pi's `known_hosts` line (`ssh-keyscan -t ed25519 <ip>`).
      The host key lives on `/data`, so it survives updates.
3. Flash the test Pi with a `main` or tagged image, not a pull request build: an image only
   trusts the key it was signed with. Give it a seed whose `authorized_keys` holds the CI
   public key (plus your own key), and an empty `LG_COORDINATOR` unless it should join a
   coordinator.
4. Set the repo variable `DEVICE_TEST_ENABLED=true`.

The ssh key only ever lives in an `ssh-agent` for the length of the job. Fork pull
requests from outside contributors need approval before any workflow runs.

## Running it by hand

From any host on the Pi's network with the key in your agent:

```sh
python3 ci/device_test.py --host <pi-address> --bundle rpi2-lg-<version>.raucb \
    --logs /tmp/pi-logs
```

`--expect` overrides the version, which is otherwise read from the bundle's file name.
This is also how to test a rollback: build a deliberately broken bundle locally, sign it
with the same key (`LG_RAUC_KEY_DIR`), and expect exit 1 with the Pi back on the previous
version.

## Debugging on the Pi

Images include `strace`, `tcpdump`, `htop`, `lsof`, `lsusb`, `less` and `picocom` next
to `openFPGALoader`. The root filesystem stays read-only. Anything that must survive a
reboot goes under `/data`, and a change to the image itself goes through a new bundle,
which the device test then checks.
