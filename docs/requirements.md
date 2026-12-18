# What our FPGA places need from an exporter

Sources: [labgrid-plugins](https://github.com/tfcollins/labgrid-plugins) (adi-lg: `exporter_configs/templates/*`, `examples/*`,
`adi_lg_plugins/drivers/*`) and the lab's rig inventory.
Read on 2026-12-17; nothing on the live coordinator or exporters was touched.

## Places and what each one uses

| Place (host) | DUT | Console | JTAG | Boot media | Power |
|---|---|---|---|---|---|
| tron | ADRV9009-ZU11EG / ADRV2CRR | RawSerialPort `/dev/ttyUSB0`, raw TCP | Digilent HS2 `<serial>`; openFPGALoader `cable: digilent_hs2`; xsdb mini-SPL JTAG boot (BootZynqMPJTAG) | USB SD mux (BootFPGASoC) | Home Assistant outlet |
| lablp | ADRV9361-Z7035 / ADRV1CRR; also VPK180+AD9084 | RawSerialPort over FT4232H if01/if03 (VPK180 SC and UART) | Digilent HS2 `<serial>` (XC7Z035, needs the patched IDCODE) | SD auto-boot | Home Assistant outlet; VPK180 resets through its SC only |
| nemo | ADRV9009 / ZC706 | serial by-id | on-board Digilent `<serial>`, `board: zc706`; xsdb recovery | TFTP (BootFPGASoCTFTP) + `/srv/recovery` | labgrid |
| bq | ADRV9371 / ZC706 | rfc2217 (bare hostname, see the note) | on-board Digilent `<serial>` | TFTP | HomeAssistantPowerDriver |
| mini2 | AD9081 / ZCU102 | CP2108 if00 by-id | on-board `<serial>`, `board: zcu102` (raw .bin) | USB SD mux `/dev/sg0` + USBMassStorage | labgrid |
| nuc | VCU118 + FMCDAQ3 | CP2105 if01 by-id | FT232H `<serial>`, `board: vcu118`; xsdb MicroBlaze kernel load (BootFabric) | none | VeSync (cloud, runs on the client) |

## Resources the exporter has to export

- **Serial consoles:** `RawSerialPort` and `USBSerialPort`, through ser2net, which labgrid-exporter spawns itself. The adapters are FTDI FT232/FT230X/FT4232H, CP2104/2105/2108 and PL2303. Ports must be named through `/dev/serial/by-id`, never `ttyUSBn`.
- **NetworkService:** the DUT's IP. On every rig today the DUT sits on the lab LAN. If a DUT ever gets its own isolated network, the Pi needs a USB NIC.
- **USBSDMuxDevice + MassStorageDevice/USBMassStorage:** the client runs `usbsdmux /dev/sg*` on the exporter, then `pmount`/`pumount`/`mountpoint`/`mkdir` and stages files over ssh.
- **TFTPServerResource:** the driver loads a pure-Python agent onto the exporter through labgrid `AgentWrapper` (`python3` over ssh) and binds UDP/69, so it needs root or `CAP_NET_BIND_SERVICE`.
- **JTAG** (`USBDebugger`, `XilinxDeviceJTAG`, `XilinxVivadoTool`):
  - Bitstream SRAM/flash loads use `OpenFPGALoaderDriver`, which runs `openFPGALoader` on the exporter over ssh, picks the probe by `--busdev-num` or `--usb-serial-num`, and stages the bitstream into the exporter's `/tmp`.
- **Power:** HomeAssistantOutlet, Kasa, VeSync, APC/CyberPower SNMP and others. All of these are *network* calls made from the client or coordinator, so the exporter needs nothing local. GPIO, relay and YKUSH templates exist but no current place uses them.
- **Generic needs on the exporter:**
  - sshd with ControlMaster, port forwarding and sftp;
  - `python3` for the AgentWrapper agents;
  - `test`, `mountpoint`, `findmnt`, `dd`/`bmaptool` for USBStorageDriver;
  - a writable `/tmp`, `/media` and TFTP root;
  - an address that clients can resolve. bq's bare-hostname rfc2217 problem shows why advertising an IP matters.

## JTAG on armv7: what works and what doesn't

- **Works:** openFPGALoader. Every exporter already runs upstream `39bb588` plus a one-line XC7Z035 IDCODE patch (`0x23732093`), and SRAM loads were verified on all six places on 2026-11-07 (PR #187). It builds for armv7 from source with libftdi1, libusb and hidapi, and the PoC packages exactly that build.
- **Does not work:** hw_server, xsdb and Vivado have no armv7 build. These flows need more than a bitstream load: `ps7_init`/`psu_init` Tcl, ELF/U-Boot download into OCM/DDR, the DCC console, or a MicroBlaze `simpleImage` download.
  - BootZynqMPJTAG (tron)
  - BootZynq7000JTAGRecovery (zc706)
  - BootFabric kernel load (nuc VCU118)
  - XilinxJTAGDriver's xsdb paths in general
- **Bridge for those flows:** openFPGALoader 39bb588 has an XVC *server* (`ENABLE_XILINX_VIRTUAL_CABLE_SERVER`, `--xvc`). The Pi exports the probe as XVC on TCP 2542, and hw_server/xsdb on the x86 test runner connects to it with `xsdb: connect -xvc-url TCP:<pi>:2542`. Nothing in adi-lg drives this yet, and nobody has checked XVC throughput over FT232H for 100 MB+ payloads. **This is the main blocker.**
- **Alternative for Zynq-7000 PS only:** OpenOCD on armv7 can drive the Cortex-A9 DAP: `ps7_init` as a Tcl port, `load_image`, `resume`. ZynqMP A53 bring-up and MicroBlaze through OpenOCD are not practical.
