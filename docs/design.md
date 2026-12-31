# RPi 2B labgrid exporter OS: design

Goal: a Pi 2B (BCM2836, 4x Cortex-A7, 1 GB RAM) attached to exactly one FPGA DUT. It boots fast
into a read-only image whose only job is `labgrid-exporter`, plus the exporter-side tools that
adi-lg drivers run over ssh. Requirements are in `requirements.md`.

## 1. Build approach

| | Buildroot (chosen) | Yocto | Alpine diskless | Trimmed RPi OS Lite (armhf) |
|---|---|---|---|---|
| Boot to exporter | ~10-15 s (est.) | ~10-15 s | ~20 s (apkovl unpack + openrc) | ~30-40 s |
| Image / rootfs | ~100-150 MB rootfs (measured below) | similar | ~150 MB RAM-resident | 1.5-2 GB |
| labgrid stack on armv7 | grpcio 1.70, protobuf 29, pyudev, xmodem, ser2net 4.3.8 all in-tree; 3 small pypi packages added | meta-python has them; more layers | py3-grpcio exists, labgrid via pip into the overlay: fragile | piwheels for grpcio, but pip at runtime |
| Read-only + overlay | native (ro ext4, tmpfs /var factory) | native | native (RAM) | retrofitted (overlayroot) |
| Reproducibility | one defconfig + external tree, pinned tarballs + hashes | strong, heavy | apk repo drift | apt drift |
| OTA | RAUC 1.13 + U-Boot in-tree | RAUC/SWUpdate/Mender layers | swap apkovl/modloop by hand | apt, no A/B |
| Build cost | ~1 h cold on 36 cores, ~10 GB | 3-5 h, 50+ GB | minutes | minutes |

Buildroot gives the smallest, most deterministic image with first-class RAUC/U-Boot and every
labgrid dependency already packaged. Yocto buys nothing extra for a single-purpose appliance
and costs a lot more to maintain. Raspberry Pi OS Lite is the fallback if a Python wheel ever
blocks us.

## 2. Image layout (MBR, 4 partitions)

| # | Partition | Size | Mount |
|---|---|---|---|
| p1 | BOOT vfat | 32 M | bootcode.bin, start_cd.elf, DTB, config.txt, u-boot.bin, boot.scr, uboot.env, one-shot `lg-seed/`. Mounted rw at `/boot/firmware` only for the U-Boot env and the seed. |
| p2 | rootfs A, ext4 | 384 M | `/`, read-only; carries `/boot/zImage` so kernel and userspace update atomically |
| p3 | rootfs B, ext4 | 384 M | `/`, read-only; inactive slot for RAUC |
| p4 | data, ext4 | rest of card (grown on first boot) | `/data`: `etc/labgrid/` (site.env, per-board yaml/env/udev/network), `var/lib/labgrid` (agent state), `ssh/` host keys, `var/lib/rauc` status |

- `/var` is a tmpfs factory.
- The journal is volatile (24 M).
- `/tmp`, `/media` (pmount shim) and `/root` are tmpfs. `/root` has to be writable because
  labgrid's AgentWrapper rsyncs `.labgrid_agent_<hash>.py` into the ssh user's home. Baked
  ssh keys therefore live in `/etc/ssh/lg_authorized_keys`.
- Nothing else writes to the SD card, so wear is limited to `/data` and the occasional update.

## 3. Boot path and expected time

firmware (bootcode.bin → start_cd.elf, `boot_delay=0`, `gpu_mem=16`) → U-Boot (`bootdelay=0`,
RAUC boot counting in `boot.scr`) → kernel 6.6 (bcm2709, `quiet`) → systemd → `lg-site` →
`labgrid-exporter@<board>`.

Estimated times:

| Stage | Time |
|---|---|
| Firmware | 3-4 s |
| U-Boot | ~1 s |
| Kernel | ~2.5 s |
| systemd to `network-online` (DHCP) | ~3 s |
| labgrid-exporter import and coordinator register (Python on A7, `.pyc`-only) | ~3-5 s |
| **Total, power-on to exporter registered** | **≈12-15 s** |

Measure on hardware with `systemd-analyze` plus a coordinator timestamp.

## 4. Runtime services

- **init:** systemd. The adi-lg agent, the `labgrid-exporter@` template unit and journald all
  assume it. udev is required in any case because pyudev needs it, and mdev does not do the job.
- **udev:**
  - Generic rules in the image keep ftdi_sio off Digilent JTAG interface 0 and create `/dev/lg/jtag-digilent-<serial>`.
  - usbsdmux's own rules are installed.
  - Per-DUT `*.rules` files in `/data/etc/labgrid` are copied into `/run/udev/rules.d` at boot.
  - Serial ports are always referenced through `/dev/serial/by-id`.
- **ser2net:** labgrid-exporter spawns ser2net 4.x per serial resource, so it needs no config of its own.
- **labgrid-exporter@&lt;board&gt;.service:** the same unit and name scheme the NetBox agent manages on the
  current exporters: exporter `dut-<board>` serving `/var/lib/labgrid/<board>.yaml`. The wrapper
  advertises the Pi's IPv4 address as the resource host (`--hostname <ip>`) *and* as
  `extra.proxy`, which adi-lg drivers ssh to. labgrid takes `proxy` from `getfqdn()` with no
  CLI override, so the wrapper pins it; this was confirmed in the qemu test. That avoids the bq
  bare-hostname problem without mDNS or DNS, but it needs a DHCP reservation per Pi. An
  upstream `--proxy` option would be cleaner.
- **ssh:** root login with keys only. Fleet keys are baked in, and per-Pi keys come from `/data`.
  Host keys live on `/data` so they survive updates. `AllowTcpForwarding` is on because labgrid
  proxies through ssh.
- **Time:** systemd-timesyncd with DHCP-provided NTP and pool fallback. The Pi 2 has no RTC,
  and with `BR2_REPRODUCIBLE` the clock starts in the past. `lg-enroll` and `lg-update` (HTTPS)
  therefore pull in `systemd-time-wait-sync` and order after `time-sync.target`. The exporter
  does not wait, because the coordinator's gRPC link is plaintext.
- **Logging:** volatile journald plus fluent-bit (systemd input → Loki), enabled only when
  `LOKI_HOST` is set.
- **Consoles:** login prompts on HDMI (`getty@tty1`) and serial (`ttyAMA0`) for bench debugging.
  - Buildroot enables a getty only on `BR2_TARGET_GENERIC_GETTY_PORT` (serial), so the overlay enables tty1.
  - `/etc/issue` is the status screen. agetty fills in hostname, address and version, and redraws
    when the address changes. `lg-issue` adds the slot, coordinator and boards through `/run/lg-issue`.
  - The root password is `analog` unless `site.env` sets `LG_ROOT_PASSWORD`. `lg-rootpw` then
    bind-mounts a modified copy of `shadow` from `/run`, because the root filesystem is read-only.
- **Web UI (`lg-webui`):** a socket-activated page on port 80 for status, logs, config
  edits and actions (restart, update, reboot). It is stdlib Python plus jinja2/pyyaml,
  which labgrid already pulls in. See [Web UI](webui.md).
- **Exporter-side helpers:**
  - openFPGALoader (fleet pin plus XVC server);
  - usbsdmux;
  - `pmount`/`pumount` shims;
  - bmaptool;
  - util-linux and e2fsprogs;
  - python3, for the AgentWrapper TFTP and download agents.

### JTAG: how labgrid drives openFPGALoader on the Pi

- **Exporter side:** the Pi only *exports* the probe, as a `USBDebugger` resource matched by
  `ID_SERIAL_SHORT`. labgrid's udev integration fills in busnum, devnum and serial.
- **Client side:** `OpenFPGALoaderDriver` (adi-lg) runs this on the exporter through labgrid's
  ssh ControlMaster: `openFPGALoader --board zc706 | --cable digilent_hs2 [--fpga-part ..]
  --busdev-num B:D --write-sram <file>`. It stages the bitstream through sftp into `/tmp`, or
  uses `exporter:/path` for files already on the Pi. The existing `openfpgaloader-board|cable`
  and `openfpgaloader-usb-serial` place tags and the `BootOpenFPGALoader` template work
  unchanged. Flash writes still need `allow_flash: true`.
- **What the image provides:** the same binary as the fleet (`39bb588` + XC7Z035), installed
  at `/usr/bin/openFPGALoader`.
  - The udev rule keeps `ftdi_sio` off Digilent interface 0; libftdi detaches it anyway, and
    the UART interfaces keep their tty nodes.
  - The Pi runs no hw_server. The only possible owner conflict is `lg-xvc@` (below): while it
    runs it holds the probe, so stop it before using `OpenFPGALoaderDriver` on the same probe.
- **xsdb-only flows** (PS init, ELF/DDR loads, DCC, MicroBlaze kernel):
  - xsdb has no armv7 build, so it runs on an x86 helper host and reaches the Pi's cable over XVC.
    `lg-xvc@<probe-serial>.service` runs `openFPGALoader --xvc --port 2542`.
  - The port has no authentication: anyone on the lab network can drive the JTAG chain while
    the service runs.
  - The service exits when the probe is unplugged or a transfer fails, and systemd retries every
    2 to 30 s until the probe is back. Two probes need different ports, but `XVC_PORT` in
    `/etc/labgrid/xvc.env` applies to all of them: only one probe per Pi is supported.
  - To start it at boot and when the probe is plugged in, put a rule in `/data/etc/labgrid/<board>.rules`:

    ```
    ACTION!="remove", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{serial}=="<probe-serial>", \
      TAG+="systemd", ENV{SYSTEMD_WANTS}+="lg-xvc@<probe-serial>.service"
    ```

  - adi-lg runs xsdb and power commands on `extra.proxy`. Set `LG_PROXY_ADDRESS=<helper host>` in
    `/data/etc/labgrid/<board>.env` to send those to the helper; the console stays on the Pi.
    The helper needs adi-lg with its power credentials, xsdb and the boot files.
  - `XilinxVivadoTool.xsdb_path` names a wrapper on the helper. It starts a private `hw_server`
    with `-e "set auto-open-servers xilinx-xvc:<pi>:2542"` and points the script's `connect` at it.
  - The board YAML is a Jinja template with line statements: comments must start with `##`.
  - Validated on ADRV9361-Z7035 (Zynq-7000: bitstream, ps7_init, U-Boot download). ZynqMP is not
    validated yet.

## 5. Per-DUT config, enrollment, and the web UI deployment flow

How the deployment system works today (see `labgrid-plugins/coordinator/api/app/routers/deployments.py` and `adi_lg_plugins/agent/*`):

- **Install:** the Deployments page offers a curl|bash installer that pip-installs into a venv
  and writes systemd units. It reports progress to `POST /api/deployments/events`, authenticated
  with a shared bearer token. The deployments table is for display only.
- **Steady state:** `adi-lg-agent.timer` runs every 5 min and pulls the board spec from the
  NetBox `netbox-dut` plugin (keyed by host device name). It renders
  `/var/lib/labgrid/<board>.yaml` from git-checkout templates and runs
  `sudo systemctl restart labgrid-exporter@<board>`, with a `.prev` rollback. It then sets
  place matches and tags through the coordinator REST API and reports back to NetBox.

How a Pi plugs into that:

1. **Provision** with `scripts/provision-card.sh`: flash `sdcard.img` and drop a `lg-seed/`
   directory on the FAT partition. It holds `site.env` (coordinator, deploy API and token,
   Loki, update URL, optional hostname and board), plus an optional `<board>.yaml` and udev rules.
2. **First boot:** `lg-site` moves the seed into `/data` and deletes it from FAT. It then sets
   the hostname (`rpi-lg-<mac>` unless one is given), generates the ssh host key and starts one
   `labgrid-exporter@` per config present. `lg-enroll` posts `first_boot`, then `exporter_ready`
   (or `setup_started` when no config exists yet) to the existing events endpoint. The Pi
   appears on the Deployments page with its IPs and MACs, and no API change is needed.
3. **Config through the agent (target state):** an operator creates the NetBox device with
   the Pi's hostname and links the board (`exporter_host`), as for any exporter. The agent runs
   on the Pi with its state in `/data/var/lib/labgrid`. This needs these adi-lg changes:
   - Make the agent importable without heavy dependencies. Measured: `import
     adi_lg_plugins.agent.cli` needs click, pysnmp, tqdm and pyvesync (with aiohttp), because
     the package `__init__` imports every driver. A lazy import of drivers fixes it.
   - Use `systemctl --runtime enable` (or a start-only mode), because `/etc` is read-only.
     The agent also calls `sudo -n systemctl ...` literally, so it needs either a no-sudo mode
     when it runs as root or the `sudo` package with the default `root ALL` rule.
   - Ship the templates with the agent package, or serve them from the API, instead of a
     git checkout in `LG_EXPORTER_CONFIGS`.
4. **Until then,** the seed `<board>.yaml` (rendered once with
   `adi-lg agent render` or `exporter_configs/templates`) is the whole config.

What the web UI needs for a smooth Pi fleet (proposed, not built):

- A "Pi image" card on Deployments showing the current bundle version and channel, and a
  per-host image version. The version already goes in the `first_boot` message.
- Per-host enrollment tokens to replace the single shared deployment token.
- An endpoint that serves `stable.json` and `.raucb` bundles, or a link to a CI artifact store.

## 6. Updates across many Pis

- **Mechanism:** RAUC A/B with U-Boot boot counting (3 attempts per slot). Bundles are signed
  (verity format) and verified against `/etc/rauc/keyring.pem`. RAUC streams the bundle over
  HTTP straight into the inactive slot, so no local copy is needed on a 1 GB Pi.
- **Trigger:** `lg-update.timer` runs every 6 h with jitter. It fetches
  `LG_UPDATE_URL/<channel>.json` = `{"version", "url"}`, installs, and reboots, deferring while
  the exporter is busy: `lg-busy` asks the coordinator REST API (`GET /api/places`) whether a
  place matching one of this Pi's `dut-*` exporters is acquired. No coordinator, or one that
  can't be reached, counts as free.
- **Health gate:** `lg-mark-good` marks the slot good once the *OS* is healthy: network-online,
  sshd and a global IPv4 address. It retries every 30 s. It deliberately does not depend on the
  coordinator, so a coordinator outage cannot push the fleet onto the other slot. Fresh cards
  boot with `BOOT_ORDER=A` only, so an empty slot B is never tried.
- **Self-recovery:** every failure mode of a new slot ends in a reboot, and three reboots
  without `mark-good` make U-Boot boot the previous slot:
    - kernel panic: `panic=5`;
    - hang: systemd arms the BCM2835 hardware watchdog (`RuntimeWatchdogSec=10s`,
      `RebootWatchdogSec=2min`);
    - boots but never healthy: RAUC's post-install handler (`lg-rauc-handler`) writes
      `/data/var/lib/lg/trial`; `lg-trial-deadline.timer` reboots 5 min after boot if the
      marker still names the booted slot. `lg-mark-good` removes it. Boots of a committed slot
      have no marker, so a network outage never makes a Pi reboot itself.
- **Device test:** CI installs every `main` and tag build on a test Pi and rolls it back on
  failure; see [Device test](device-test.md).
- **Coverage:** RAUC replaces the rootfs slot (userspace + kernel). Firmware, U-Boot, `boot.scr`
  and the DTBs on the FAT partition are not A/B. Changing them needs a separate, rarer, guarded
  step: a RAUC `boot` slot of type vfat, or a re-flash.
- **Rollout:** channels `canary` (one Pi) → `stable`. Bundles are built by CI from this repo
  with the production signing key kept outside git. `rauc-hawkbit-updater` is in-tree if a real
  update server is ever wanted.
- **Config is not part of the image:** `/data` is preserved across updates. Agent-managed
  config keeps flowing independently of OS updates.

## 7. Pi 2B constraints to keep in mind

- **One USB 2.0 bus.** 10/100 Ethernet (LAN9514) shares a single USB 2.0 bus with JTAG, UART,
  SD mux and mass storage. Network-staged SD writes top out around 10 MB/s, so a 2 GB Kuiper
  image takes about 3-4 min. That is acceptable for one DUT.
- **RAM for staged bitstreams.** They land in tmpfs `/tmp`; a 15 MB ZynqMP .bin is fine, but
  multi-GB images must stream (bmaptool or dd from ssh) and not be staged.
- **Boot-time power for USB probes.** On-board Digilent probes enumerate only while the DUT is
  powered, which the existing 10 s `openfpgaloader-power-settle` already handles. The Pi itself
  needs a 2.5 A supply, or a powered hub if an SD mux and HDD-class storage are both attached.

## 8. PoC status (2026-12-17)

`make` built cleanly with Buildroot 2025.02.9, the Bootlin armv7 glibc toolchain and 12
parallel jobs. Most of the cold-build time was spent on grpcio and the kernel.

| Artifact | Size |
|---|---|
| rootfs contents | 154 MB, of which Python 3.12 plus site-packages is 43 MB (grpc 13 MB), kernel modules 15 MB, systemd 9.4 MB. Stored in a 320 MB ro ext4 slot. |
| zImage | 7.1 MB |
| u-boot.bin | 0.5 MB |
| boot.vfat | 32 MB |
| sdcard.img | 864 MB raw, **54 MB `.xz`**; 4 partitions, data grows on first boot |
| RAUC update bundle (verity, signed with a dev key) | **71 MB** |

Checked with qemu-arm user-mode against the target rootfs (no hardware yet):
- `import labgrid.remote.exporter, grpc (1.70.0), protobuf, pyudev, usb, serial, xmodem` works.
- `labgrid-exporter --help` and `usbsdmux --help` work.
- ser2net 4.3.8 and rauc 1.13 run.
- openFPGALoader:
  - lists the `digilent_hs2`/`jtag-smt2-nc` cables and the `zc706`/`zcu102`/`vcu118` boards;
  - contains `xc7z035`;
  - `--xvc --port 2542` starts and fails cleanly with no probe attached.
- `systemd-analyze verify` on the custom units and `sh -n` on the scripts pass.

Runtime check without hardware: the *target* `labgrid-exporter` (armv7 grpcio) ran under
qemu-arm against a throwaway local coordinator (`127.0.0.1:20999`, scratch venv labgrid
26.0.1). It registered `dut-qemu` with RawSerialPort, NetworkService, TFTPServerResource,
MassStorageDevice and XilinxDeviceJTAG. The adi-lg-only classes export without adi_lg_plugins
installed, and `proxy`/`host` show the pinned IP.

Verified on a Pi 2B (2026-12-18, with `ci/device_test.py`):
- U-Boot `boot.scr` slot selection and `saveenv` to FAT; first-boot growdata (`/data` grew
  to 12.8 GB on a 16 GB card).
- RAUC install A → B, commit, and all device-test checks (web UI, watchdog, module loading,
  `openFPGALoader --scan-usb`).
- Rollback after a failed check (`mark-bad` + reboot), and automatic rollback of an image
  that never commits (sshd masked): three 5-minute trial boots, then U-Boot boots the previous
  slot, 17 min from install to recovery with no help.
- Root filesystem 184 MB of 290 MB used; about 30 MB RAM in use after boot.

The first boots on hardware found four bugs that emulation had missed, all fixed: RAUC's
mount prefix on the read-only root, an empty `modules.dep` (xz-compressed modules), the
`eth0` hostname lookup (the NIC is `enu1u1`), and RAUC built without JSON output.

Not yet verified:
- boot time (no `systemd-analyze` in the image);
- udev and Digilent unbind with a probe attached;
- a real exporter registering with a coordinator.

Trims not yet done:
- `BR2_PACKAGE_PYTHON3` modules: the full stdlib is included, about 10-15 MB could go.
- Kernel modules: bcm2709 builds everything as a module, so a trimmed defconfig would save
  about 10 MB.
- Setuptools, pulled in at runtime by grpcio, is 6 MB.
