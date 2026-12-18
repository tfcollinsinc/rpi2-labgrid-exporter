# Web UI

Each Pi serves a small management page at `http://<pi-address>/`.

![lg-webui dashboard](webui.png)

## What it shows and does

| Area | Anyone on the LAN | Logged in |
|---|---|---|
| System: image version, booted slot, address, MAC, coordinator, uptime, memory, `/data`, temperature, time sync | yes | yes |
| Exporters: one row per `labgrid-exporter@<board>`, with state and restart count | yes | plus **restart** |
| Updates: RAUC slots, boot status, bundle version | yes | plus **check for update now**, **install bundle from URL**, **reboot** |
| Services: state of the image's own units | yes | yes |
| Logs: last 300 journal lines for any listed unit, or the whole boot | yes | yes |
| USB devices and `/dev/serial/by-id`, `/dev/lg` links (handy when writing configs and udev rules) | yes | yes |
| Config files: `<board>.yaml`, `*.env`, `*.rules`, `*.network` | view (secrets in `*.env` shown as `********`) | **edit**, **create** |

There is also `GET /api/status`, which returns the same status as JSON for scripts.

## Logging in

Set a password in `site.env` (seed or the web UI itself):

```sh
LG_WEBUI_PASSWORD=choose-something
```

Then use **Log in** at the top right. Any user name works; only the password is
checked. With no password set, the page is read-only and nobody can make changes
through it.

!!! warning "Plain HTTP"
    The page is served over plain HTTP, so the password crosses the lab network
    unencrypted. Use it only on a trusted lab LAN and don't reuse a valuable password.

## Editing config

The editor always edits the **live** files:

- `<board>.yaml` in `/var/lib/labgrid/`, the file `labgrid-exporter@<board>` actually serves
- everything else in `/etc/labgrid/`

Before writing, it checks that YAML parses to a mapping of resource groups and that
`.env` files contain only `KEY=VALUE` lines. The previous version of a file is kept
as `<name>.prev`.

With **apply now** ticked (the default), saving also applies the change:

| File | What runs |
|---|---|
| `<board>.yaml`, `<board>.env` | restart `labgrid-exporter@<board>` (this also starts a new board) |
| `site.env` | re-run `lg-site`, then restart all exporters |
| `*.rules`, `*.network` | re-run `lg-site` (udev reload, networkd config); `networkctl reload` for `.network` |
| `xvc.env` | nothing; it's read when `lg-xvc@` starts |

!!! note
    If the adi-lg NetBox agent manages a board, its next run overwrites manual edits
    to that board's YAML.

## Updates from the page

- **Check for update now** runs `lg-update` immediately, the same as the 6-hourly
  timer. It needs `LG_UPDATE_URL`.
- **Install bundle** streams a `.raucb` from any http(s) URL (for example a
  [release](https://github.com/tfcollinsinc/rpi2-labgrid-exporter/releases) asset)
  into the inactive slot. Follow it with the `lg-webui-install.service` log, then
  reboot. The bundle must be signed by the key the running image trusts.
- **Reboot** asks you to confirm that nothing is using the exporter, because a
  reboot drops every place this Pi serves.

## How it runs

- `lg-webui.socket` listens on port 80 and starts `lg-webui.service` on the first
  request. It adds nothing to boot time and uses no memory until someone opens the page.
- It is one Python file (`/usr/libexec/lg/lg-webui`) using only the standard library,
  plus jinja2 and pyyaml, which labgrid already needs. It doesn't import labgrid.
- It runs as root because it calls `systemctl` and `rauc` and writes `/data`.
  `MemoryMax=96M` caps it.
- Changes need a POST with the login, a per-process form token and a same-site
  `Origin`, so other web pages can't trigger them through your browser.
- To turn the page off, create `/etc/labgrid/webui.disabled` (it lives on `/data`) and
  reboot.

## Development

The page runs on a PC with canned command output:

```sh
LG_WEBUI_FAKE=1 LG_WEBUI_ROOT=/tmp/webroot LG_WEBUI_LISTEN=127.0.0.1:8080 \
    br2-external/board/rpi2-lg/rootfs-overlay/usr/libexec/lg/lg-webui
python3 -m unittest discover -s tests -v
```

`LG_WEBUI_ROOT` prefixes `/etc/labgrid`, `/var/lib/labgrid`, `/sys` and `/dev`, so
tests can use a temporary tree.
