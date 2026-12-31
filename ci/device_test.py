#!/usr/bin/env python3
"""Install a RAUC bundle on a test Pi over ssh, check it, roll back on failure.

    ci/device_test.py --host <pi-address> --bundle rpi2-lg-<ver>.raucb \
        [--expect <ver>] [--summary FILE] [--logs DIR] [--ssh-opt -oX=Y ...]

The ssh key comes from the caller's ssh-agent. Exit codes: 0 pass or skipped
(an acquired place uses the Pi), 1 fail (the Pi is back on the previous
image), 2 needs hands (the Pi did not come back on any image).

Fault model: the image rolls itself back when the new slot hangs (watchdog),
never commits (lg-trial-deadline) or never boots (U-Boot boot counting). This
script only adds an explicit rollback (mark-bad + reboot) when the new image
boots and commits but fails a check, and verifies that every path ends on
the previous image.
"""
import argparse
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

BACK_TIMEOUT = 5 * 60        # ssh back after the reboot
MARK_TIMEOUT = 10 * 60       # lg-mark-good commits the slot
ROLLBACK_TIMEOUT = 35 * 60   # automatic rollback, counted from the reboot
MIN_ROLLBACK_WAIT = 10 * 60  # after an explicit mark-bad
POLL = 10
EXIT = {"pass": 0, "skipped": 0, "fail": 1, "needs-hands": 2}
REMOTE_BUNDLE = "/data/lg-device-test.raucb"

# Install, then put the target slot on trial. Images from this repo do the
# latter in their RAUC post-install handler; writing it here as well covers
# installs from older images (v0.1.0) whose RAUC has no handler, so the new
# image's lg-trial-deadline still guards its first boot.
INSTALL_SH = r"""
B=${LG_BUNDLE:-%s}
# --mount: images before the mountprefix fix default to /mnt/rauc on the
# read-only root, where RAUC cannot create its mount points
rauc --mount=/run/rauc install "$B"; rc=$?; rm -f "$B"
[ $rc = 0 ] || exit $rc
case $(sed -n 's/.*rauc\.slot=\([^ ]*\).*/\1/p' "${LG_ROOT:-}/proc/cmdline") in
  A) t=B ;; B) t=A ;; *) exit 0 ;;
esac
M=${LG_ROOT:-}/data/var/lib/lg/trial
mkdir -p "${M%%/*}" && echo $t > "$M" && sync
""" % REMOTE_BUNDLE


class Unreachable(Exception):
    pass


class Clock:
    now = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)


STATE_SH = r"""
. /etc/os-release; echo "VERSION=${IMAGE_VERSION:-unknown}"
echo "BOOTED=$(sed -n 's/.*rauc\.slot=\([^ ]*\).*/\1/p' /proc/cmdline)"
echo "TRIAL=$(cat /data/var/lib/lg/trial 2>/dev/null)"
echo "MARK=$(systemctl show -P Result lg-mark-good.service) $(systemctl show -P ExecMainExitTimestampMonotonic lg-mark-good.service)"
echo "BOOT_ID=$(cat /proc/sys/kernel/random/boot_id)"
"""

CHECKS_SH = r"""
c() { if [ "$2" = 0 ]; then echo "CHECK $1 ok $3"; else echo "CHECK $1 fail $3"; fi; }
f=$(systemctl --failed --plain --no-legend | awk '{print $1}' | tr '\n' ' ')
[ -z "$f" ]; c units $? "${f:-no failed units}"
for p in / /api/status; do
  code=$(python3 -c 'import sys, urllib.request
try: print(urllib.request.urlopen("http://127.0.0.1" + sys.argv[1], timeout=20).status)
except Exception as e: print(getattr(e, "code", type(e).__name__))' "$p")
  [ "$code" = 200 ]; c "web:$p" $? "GET $p -> $code"
done
# not sourced: an odd password would abort the checks and trigger a rollback
LG_COORDINATOR=$(sed -n 's/^LG_COORDINATOR=//p' /etc/labgrid/site.env 2>/dev/null | tr -d '"' | tr -d "'")
n=0; bad=
for y in /var/lib/labgrid/*.yaml; do
  [ -e "$y" ] || continue; b=$(basename "$y" .yaml); n=$((n+1))
  systemctl is-active -q "labgrid-exporter@$b" || bad="$bad $b"
done
if [ -z "${LG_COORDINATOR:-}" ]; then
  c exporters 0 "skipped: no coordinator configured ($n configs)"
else
  [ -z "$bad" ]; c exporters $? "${bad:+inactive:$bad}${bad:-$n active}"
fi
o=$(openFPGALoader --scan-usb 2>&1); r=$?
# report-only (a bare Pi has no probe); fail only if the tool is missing
[ $r -lt 126 ]; c jtag-tool $? "openFPGALoader --scan-usb exit $r, $(echo "$o" | grep -c -i -E 'ftdi|digilent|0403:') probe line(s)"
w=$(systemctl show -P RuntimeWatchdogUSec)
[ -e /dev/watchdog0 ] && [ -n "$w" ] && [ "$w" != 0 ] && [ "$w" != infinity ]; c watchdog $? "RuntimeWatchdog=$w"
o=$(rauc status --detailed --output-format=json 2>&1 | python3 -c 'import json, sys
text = sys.stdin.read()
try:
    d = json.loads(text[text.index("{"):])
except ValueError:
    print("rauc status JSON unavailable:", text.strip().splitlines()[-1] if text.strip() else "no output")
    sys.exit()
for s in d["slots"]:
    for v in s.values():
        if v.get("bootname") and v["bootname"] != d["booted"]:
            print(v["bootname"], v.get("boot_status"))')
case "$o" in *" good") r=0 ;; *) r=1 ;; esac; c rollback-slot $r "other slot: $o"
bad=; for m in dm_verity ftdi_sio cp210x pl2303 usb_storage sg; do modprobe -n -q $m || bad="$bad $m"; done
[ -z "$bad" ]; c modules $? "${bad:+cannot load:$bad}${bad:-dm_verity ftdi_sio cp210x pl2303 usb_storage sg loadable}"
[ -x /usr/libexec/lg/lg-busy ] && { /usr/libexec/lg/lg-busy >/dev/null; [ $? -le 1 ]; }; c busy-hook $? "lg-busy runs"
systemctl is-active -q getty@tty1; c console $? "HDMI login prompt (getty@tty1)"
"""

LOGS = {
    "journal-warnings.txt": "journalctl -b -p warning --no-pager",
    "journal-lg.txt": "journalctl -b --no-pager -u 'lg-*' -u 'labgrid-exporter@*' -u rauc",
    "rauc-status.json": "rauc status --detailed --output-format=json",
    "failed-units.txt": "systemctl --failed --no-pager",
}


def parse_state(text):
    kv = dict(l.split("=", 1) for l in text.splitlines() if "=" in l)
    result, _, ts = kv.get("MARK", "").partition(" ")
    return {"version": kv.get("VERSION", "unknown"), "booted": kv.get("BOOTED", ""),
            "trial": kv.get("TRIAL") or None,
            # lg-mark-good finished successfully this boot (a restart resets the
            # exit timestamp to 0) and the slot is no longer on trial
            "marked": (result == "success" and ts.strip() not in ("", "0")
                       and kv.get("TRIAL", "") != kv.get("BOOTED", "")),
            "boot_id": kv.get("BOOT_ID", "")}


def parse_checks(text):
    out = []
    for m in re.finditer(r"^CHECK (\S+) (ok|fail) ?(.*)$", text, re.M):
        out.append((m[1], m[2] == "ok", m[3]))
    return out


def bundle_version(path):
    m = re.fullmatch(r"rpi2-lg-(.+)\.raucb", Path(path).name)
    if not m:
        raise ValueError(f"cannot read a version from {path}; pass --expect")
    return m[1]


class Pi:
    def __init__(self, host, ssh_opts=(), user="root"):
        self.target = f"{user}@{host}"
        self.opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                     "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3", *ssh_opts]

    def run(self, cmd, timeout=60, stdin=None):
        try:
            p = subprocess.run(["ssh", *self.opts, self.target, cmd], stdin=stdin,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=timeout, text=True)
            return p.returncode, p.stdout
        except subprocess.TimeoutExpired:
            return 255, f"timed out after {timeout}s: {cmd[:60]}"

    def reachable(self):
        return self.run("true", timeout=30)[0] == 0

    def state(self):
        rc, out = self.run(STATE_SH, timeout=30)
        if rc != 0:
            raise Unreachable(out.strip())
        return parse_state(out)

    def busy(self):
        rc, out = self.run("[ -x /usr/libexec/lg/lg-busy ] || exit 1; /usr/libexec/lg/lg-busy", timeout=30)
        return out.strip() if rc == 0 else None

    def install(self, bundle):
        with open(bundle, "rb") as f:
            rc, out = self.run(f"cat > {REMOTE_BUNDLE}", timeout=900, stdin=f)
        if rc != 0:
            self.run(f"rm -f {REMOTE_BUNDLE}")
            return rc, "copy failed: " + out
        return self.run(INSTALL_SH, timeout=1800)

    def reboot(self):
        # delayed, so the ssh session closes cleanly before the network goes
        self.run("systemd-run --on-active=2 --unit=lg-device-test-reboot systemctl reboot", timeout=30)

    def mark_bad_and_reboot(self):
        self.run("rauc status mark-bad booted && "
                 "systemd-run --on-active=2 --unit=lg-device-test-reboot systemctl reboot", timeout=60)

    def checks(self, expect, previous):
        rc, out = self.run(CHECKS_SH, timeout=180)
        got = parse_checks(out)
        return got or [("checks", False, f"check script failed (exit {rc}): {out.strip()[-300:]}")]

    def collect_logs(self, dest):
        dest.mkdir(parents=True, exist_ok=True)
        tag = self.run("echo \"$(. /etc/os-release; echo $IMAGE_VERSION)\"", timeout=30)[1].strip() or "unknown"
        for name, cmd in LOGS.items():
            rc, out = self.run(cmd, timeout=120)
            (dest / f"{tag}-{name}").write_text(out)


@dataclass
class Result:
    expect: str
    outcome: str = "pass"
    before: dict = field(default_factory=dict)
    after: dict = field(default_factory=dict)
    checks: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def note(self, msg):
        self.notes.append(msg)
        print(msg, flush=True)

    def lines(self):
        out = [f"outcome: {self.outcome}",
               f"before: {self.before.get('version')} on slot {self.before.get('booted')}",
               f"expected: {self.expect}",
               f"after: {self.after.get('version')} on slot {self.after.get('booted')}"]
        out += [f"[{'ok' if ok else 'FAIL'}] {n}: {d}" for n, ok, d in self.checks]
        return out + self.notes


def _wait(clock, deadline, probe):
    while True:
        v = probe()
        if v is not None:
            return v
        if clock.now() >= deadline:
            return None
        clock.sleep(POLL)


def _state_or_none(pi):
    try:
        return pi.state()
    except Unreachable:
        return None


def _new_boot(pi, boot_id):
    s = _state_or_none(pi)
    return s if s and s["boot_id"] != boot_id else None


def _back_on_previous(pi, clock, res, deadline):
    """Wait for the Pi to be up on the previous image; set outcome."""
    prev = res.before
    s = _wait(clock, deadline, lambda: (lambda s: s if s and s["version"] == prev["version"]
                                        and s["booted"] == prev["booted"] else None)(_state_or_none(pi)))
    if s:
        res.after = s
        res.outcome = "fail"
        res.note(f"rolled back: Pi is on {s['version']} (slot {s['booted']}) again")
    else:
        res.after = _state_or_none(pi) or {}
        res.outcome = "needs-hands"
        res.note("Pi did not come back on the previous image: needs hands (serial console / reflash)")
    return res


def run_test(pi, bundle, expect, clock=Clock, logs=None):
    res = Result(expect)

    def fail(msg):
        res.outcome = "fail"
        res.note(msg)
        return res

    # preflight
    s0 = _state_or_none(pi) if pi.reachable() else None
    if not s0:
        return fail("preflight: Pi unreachable; nothing installed")
    res.before = s0
    if not s0["marked"] or s0["trial"] == s0["booted"]:
        return fail(f"preflight: slot {s0['booted']} is not committed yet (lg-mark-good); nothing installed")
    place = pi.busy()
    if place:
        res.outcome = "skipped"
        res.note(f"skipped: exporter busy ({place})")
        return res

    # install + reboot
    rc, out = pi.install(bundle)
    if rc != 0:
        return fail(f"rauc install failed (exit {rc}); Pi left on {s0['version']}:\n{out.strip()[-2000:]}")
    res.note(f"installed {Path(bundle).name}; rebooting")
    t_reboot = clock.now()
    pi.reboot()

    s = _wait(clock, t_reboot + BACK_TIMEOUT, lambda: _new_boot(pi, s0["boot_id"]))
    if not s:
        res.note(f"not reachable {BACK_TIMEOUT // 60} min after the reboot; waiting for automatic rollback")
        s = _wait(clock, t_reboot + ROLLBACK_TIMEOUT, lambda: _new_boot(pi, s0["boot_id"]))
        if not s:
            return _back_on_previous(pi, clock, res, clock.now())
        if s["version"] == s0["version"] and s["booted"] == s0["booted"]:
            res.after = s
            return fail(f"new image never came up; rolled back automatically to {s['version']}")

    # commit
    t_up = clock.now()
    s = _wait(clock, t_up + MARK_TIMEOUT,
              lambda: (lambda x: x if x and x["marked"] else None)(_state_or_none(pi)))
    if not s:
        res.note(f"new slot not committed within {MARK_TIMEOUT // 60} min; rolling back")
        if logs:
            pi.collect_logs(logs)
        cur = _state_or_none(pi)
        if cur and cur["booted"] != s0["booted"]:
            pi.mark_bad_and_reboot()
        return _back_on_previous(pi, clock, res,
                                 max(t_reboot + ROLLBACK_TIMEOUT, clock.now() + MIN_ROLLBACK_WAIT))
    res.after = s

    # checks
    res.checks = [("version", s["version"] == expect, f"{s['version']} (expected {expect})"),
                  ("slot", s["booted"] != s0["booted"], f"booted {s['booted']} (was {s0['booted']})")]
    res.checks += pi.checks(expect, s0["version"])
    if logs:
        pi.collect_logs(logs)
    if all(ok for _, ok, _ in res.checks):
        res.outcome = "pass"
        res.note(f"pass: {s['version']} running on slot {s['booted']}")
        return res
    res.note("checks failed; marking the new slot bad and rebooting")
    pi.mark_bad_and_reboot()
    return _back_on_previous(pi, clock, res, clock.now() + MIN_ROLLBACK_WAIT)


def write_summary(res, path):
    icon = {"pass": "✅", "skipped": "⏭️", "fail": "❌", "needs-hands": "🚨"}[res.outcome]
    rows = "\n".join(f"| {n} | {'ok' if ok else '**FAIL**'} | {d} |" for n, ok, d in res.checks)
    text = (f"## Device test: {icon} {res.outcome}\n\n"
            f"- before: `{res.before.get('version')}` on slot {res.before.get('booted')}\n"
            f"- expected: `{res.expect}`\n"
            f"- after: `{res.after.get('version')}` on slot {res.after.get('booted')}\n\n")
    if rows:
        text += "| check | result | detail |\n|---|---|---|\n" + rows + "\n\n"
    if res.notes:
        text += "```\n" + "\n".join(res.notes) + "\n```\n"
    with open(path, "a") as f:
        f.write(text)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", required=True)
    ap.add_argument("--bundle", required=True, type=Path)
    ap.add_argument("--expect", help="IMAGE_VERSION the bundle installs (default: from the file name)")
    ap.add_argument("--summary", type=Path)
    ap.add_argument("--logs", type=Path)
    ap.add_argument("--ssh-opt", action="append", default=[], help="extra ssh option, e.g. -oUserKnownHostsFile=x")
    a = ap.parse_args(argv)
    expect = a.expect or bundle_version(a.bundle)
    res = run_test(Pi(a.host, a.ssh_opt), a.bundle, expect, logs=a.logs)
    print("\n".join(res.lines()))
    if a.summary:
        write_summary(res, a.summary)
    return EXIT[res.outcome]


if __name__ == "__main__":
    sys.exit(main())
