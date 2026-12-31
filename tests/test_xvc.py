"""lg-xvc@.service: runs the server directly and recovers when it fails."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
UNIT = ROOT / "br2-external/board/rpi2-lg/rootfs-overlay/etc/systemd/system/lg-xvc@.service"
PATCHES = ROOT / "br2-external/package/openfpgaloader-adi"


class XvcUnit(unittest.TestCase):
    def setUp(self):
        self.unit = dict(re.findall(r"(?m)^(\w+)=(.*)$", UNIT.read_text()))

    def test_no_shell_between_env_file_and_server(self):
        self.assertEqual(
            self.unit["ExecStart"],
            "/usr/bin/openFPGALoader --cable ${OFL_CABLE} --usb-serial-num %i --xvc --port ${XVC_PORT}")

    def test_keeps_retrying_after_a_failure(self):
        self.assertEqual(self.unit["Restart"], "on-failure")
        self.assertEqual(self.unit["StartLimitIntervalSec"], "0")
        self.assertGreater(int(self.unit["RestartSec"]), 0)

    def test_server_patch_is_shipped(self):
        # Without it the server quits at once: a service has no stdin.
        text = "".join(p.read_text() for p in PATCHES.glob("*.patch"))
        self.assertIn("+			if (getchar() != EOF)", text)


if __name__ == "__main__":
    unittest.main()
