# rpi2-labgrid-exporter

Minimal, read-only Buildroot image that turns a Raspberry Pi 2B into a labgrid
exporter for one FPGA DUT: labgrid 26.0.1 exporter, ser2net, openFPGALoader
(fleet pin 39bb588 + XC7Z035, with the XVC server), usbsdmux, RAUC A/B updates.

Docs: https://tfcollinsinc.github.io/rpi2-labgrid-exporter/

- `docs/requirements.md`: what our places need from an exporter, JTAG on armv7
- `docs/design.md`: build-system choice, layout, boot, enrollment, updates
- `br2-external/`: Buildroot external tree (`rpi2_lg_exporter_defconfig`)
- `.../usr/libexec/lg/lg-webui`: small management page on port 80 (status, logs, config, update, reboot)
- `scripts/provision-card.sh`: flash + per-Pi seed
- `examples/seed-example/`: placeholder seed (not a live config)

Build (Buildroot 2025.02.9 LTS; work dirs default to `.cache/`, override with `WORK=` or `local.mk`):

    make                     # clones buildroot, configures, builds
    make sizes
    LG_AUTHORIZED_KEYS=~/.ssh/fleet.pub LG_RAUC_KEY_DIR=/secure/rauc make

Outputs: `output/images/sdcard.img(.xz)` and `rpi2-lg-<version>.raucb`.
Without `LG_RAUC_KEY_DIR`, a throwaway development signing key is generated in
the build directory.

CI: `.github/workflows/build.yml` builds the image on every push, pull request and
`v*` tag (doc-only changes are skipped). Pushes to `main` replace the rolling
`development` prerelease; `v*` tags create a release. Both attach `sdcard.img.xz`,
the RAUC bundle and `SHA256SUMS`. `main` and tagged builds are signed with the
`RAUC_CERT`/`RAUC_KEY` secrets; pull requests use a throwaway key. When enabled,
a `device-test` job installs each `main`/tag build on a test Pi over ssh, checks
it and rolls it back on failure (`ci/device_test.py`, see the docs).

## License

Apache-2.0, see `LICENSE`. Packages built into the image keep their own licenses;
`make legal-info` in the Buildroot output lists them.
