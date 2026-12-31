"""lg-xvc@.service must keep openFPGALoader's stdin open and silent."""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

UNIT = (Path(__file__).parents[1] / "br2-external/board/rpi2-lg/rootfs-overlay"
        / "etc/systemd/system/lg-xvc@.service")

# Like openFPGALoader --xvc: exits early if stdin is readable (input or EOF).
STUB = """#!/usr/bin/env python3
import select, sys
print("ARGS", *sys.argv[1:])
sys.exit(3 if select.select([0], [], [], 0.5)[0] else 0)
"""


class XvcUnit(unittest.TestCase):
    def test_server_keeps_running(self):
        text = UNIT.read_text()
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "openFPGALoader"
            stub.write_text(STUB)
            stub.chmod(0o755)
            os.mkfifo(Path(tmp) / "stdin", 0o600)
            self.assertRegex(text, r"(?m)^ExecStartPre=/usr/bin/mkfifo -m 600 /run/lg-xvc-%i/stdin$")
            cmd = re.search(r"(?m)^ExecStart=/bin/sh -c '(.*)'$", text).group(1)
            cmd = (cmd.replace("/usr/bin/openFPGALoader", str(stub))
                   .replace("/run/lg-xvc-%i", tmp).replace("%i", "SER123"))
            r = subprocess.run(["sh", "-c", cmd], stdin=subprocess.DEVNULL, text=True, timeout=20,
                               capture_output=True,
                               env={**os.environ, "OFL_CABLE": "digilent_hs2", "XVC_PORT": "2542"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--usb-serial-num SER123 --xvc --port 2542", r.stdout)


if __name__ == "__main__":
    unittest.main()
