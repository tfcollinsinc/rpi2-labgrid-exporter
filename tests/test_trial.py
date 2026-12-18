"""Trial-boot marker: RAUC post-install handler, deadline reboot, mark-good."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

LG = Path(__file__).resolve().parent.parent / "br2-external/board/rpi2-lg/rootfs-overlay/usr/libexec/lg"
STUB = """#!/bin/sh
echo "$(basename "$0") $*" >> "$LG_ROOT/calls"
exit 0
"""


class TrialTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in ("rauc", "systemctl", "ip"):
            p = self.bin / name
            p.write_text(STUB)
            p.chmod(0o755)
        (self.root / "proc").mkdir()
        self.marker = self.root / "data/var/lib/lg/trial"

    def tearDown(self):
        self._tmp.cleanup()

    def booted(self, slot):
        (self.root / "proc/cmdline").write_text(f"console=ttyAMA0 rauc.slot={slot} panic=5\n")

    def run_script(self, name, env=None):
        e = {"PATH": f"{self.bin}:/usr/bin:/bin", "LG_ROOT": str(self.root)}
        e.update(env or {})
        return subprocess.run(["sh", str(LG / name)], env=e, capture_output=True, text=True)

    def calls(self):
        p = self.root / "calls"
        return p.read_text().splitlines() if p.exists() else []

    def test_handler_writes_target_bootname(self):
        r = self.run_script("lg-rauc-handler", {"RAUC_TARGET_SLOTS": "1", "RAUC_SLOT_BOOTNAME_1": "B"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.marker.read_text().strip(), "B")

    def test_handler_without_bootname_succeeds(self):
        r = self.run_script("lg-rauc-handler", {"RAUC_TARGET_SLOTS": ""})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.marker.exists())

    def test_deadline_reboots_on_unconfirmed_trial(self):
        self.booted("B")
        self.marker.parent.mkdir(parents=True)
        self.marker.write_text("B\n")
        r = self.run_script("lg-trial-deadline")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("systemctl reboot", self.calls())

    def test_deadline_ignores_marker_for_other_slot(self):
        self.booted("A")
        self.marker.parent.mkdir(parents=True)
        self.marker.write_text("B\n")
        self.run_script("lg-trial-deadline")
        self.assertEqual(self.calls(), [])

    def test_deadline_no_marker_no_reboot(self):
        self.booted("B")
        self.run_script("lg-trial-deadline")
        self.assertEqual(self.calls(), [])

    def _healthy_mark_good(self, rc):
        # lg-mark-good's health checks go through systemctl/ip stubs; make ip print an address
        (self.bin / "ip").write_text('#!/bin/sh\necho "2: eth0 inet 192.0.2.10/24"\n')
        self.marker.parent.mkdir(parents=True)
        self.marker.write_text("B\n")
        (self.bin / "rauc").write_text(STUB.replace("exit 0", f"exit {rc}"))
        return self.run_script("lg-mark-good")

    def test_mark_good_clears_marker(self):
        r = self._healthy_mark_good(0)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("rauc status mark-good booted", self.calls())
        self.assertFalse(self.marker.exists())

    def test_failed_mark_good_keeps_marker(self):
        r = self._healthy_mark_good(1)
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(self.marker.exists())


if __name__ == "__main__":
    unittest.main()
