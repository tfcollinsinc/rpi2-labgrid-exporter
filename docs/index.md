# RPi 2B labgrid exporter OS

A minimal, read-only [Buildroot](https://buildroot.org) image that turns a
Raspberry Pi 2B (BCM2836, quad Cortex-A7, 1 GB) into a
[labgrid](https://labgrid.readthedocs.io) exporter for one FPGA board.

!!! warning "Proof of concept"
    The image builds and its binaries were checked under qemu-arm. Among other
    things, the target's labgrid exporter registered with a throwaway local
    coordinator. It has **not** been booted on real Pi hardware yet, so boot time,
    the U-Boot slot switching, udev rules and RAUC rollback are still unverified.
    See [PoC status](design.md#8-poc-status-2026-12-17).

## What's in the image

| Component | Purpose |
|---|---|
| labgrid 26.0.1 (exporter only) | exports serial, JTAG, SD mux, TFTP and network resources to the coordinator |
| ser2net 4.3 | serial consoles, spawned by the exporter |
| openFPGALoader (`39bb588` + XC7Z035) | bitstream loads over Digilent/FTDI probes; XVC server for xsdb on x86 |
| usbsdmux, pmount, bmaptool | USB SD mux and mass-storage flows |
| RAUC 1.13 + U-Boot boot counting | signed A/B rootfs updates with automatic fallback |
| systemd (networkd, timesyncd, journald) | init, networking, time |
| fluent-bit | optional journal shipping to Loki |
| OpenSSH (key-only) | the channel labgrid drivers use to run commands on the exporter |

## Measured sizes

| Artifact | Size |
|---|---|
| `sdcard.img.xz` | 54 MB (864 MB raw) |
| rootfs contents | 154 MB in a 320 MB slot |
| RAUC bundle | 71 MB |
| Expected boot to exporter registered | 12–15 s (estimate, not measured) |

## Design at a glance

- **Read-only root** in two slots (A/B). Writable state lives on `/data`, and
  `/var`, `/tmp`, `/media` and `/root` are tmpfs.
- **Per-Pi config** comes from a seed folder on the FAT boot partition. It is
  imported into `/data` on first boot, then deleted.
- **One exporter unit per DUT**, `labgrid-exporter@<board>`. It advertises the Pi's IP,
  not its hostname.
- **Enrollment:** the Pi reports `first_boot` and `exporter_ready` to the labgrid web
  UI's deployments events API.
- **Updates:** a timer pulls signed RAUC bundles from an update channel. A slot is
  marked good only when the OS itself is healthy.

Read [Getting started](getting-started.md) to build and flash an image, and see
[Requirements](requirements.md) and [Design](design.md) for the reasoning.
