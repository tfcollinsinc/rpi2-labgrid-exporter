"""Console status screen (lg-issue) and root password override (lg-rootpw)."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

OVL = Path(__file__).resolve().parent.parent / "br2-external/board/rpi2-lg/rootfs-overlay"
LG = OVL / "usr/libexec/lg"
STUB = """#!/bin/sh
echo "$(basename "$0") $*" >> "$LG_ROOT/calls"
"""
SHADOW = "root:$5$built$in:::::::\ndaemon:*:::::::\n"


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        for d in ("bin", "proc", "run", "etc", "data/etc/labgrid", "data/var/lib/labgrid"):
            (self.root / d).mkdir(parents=True)
        for name in ("agetty", "mount", "umount"):
            self.stub(name, STUB)
        self.stub("mkpasswd", STUB + "read -r p; printf '$6$salt$%s/&\\n' \"$p\"\n")
        (self.root / "proc/cmdline").write_text("quiet rauc.slot=B panic=5\n")
        (self.root / "etc/shadow").write_text(SHADOW)
        (self.root / "proc/mounts").write_text("/dev/root / ext4 ro 0 0\n")

    def stub(self, name, text):
        p = self.root / "bin" / name
        p.write_text(text)
        p.chmod(0o755)

    def site(self, text):
        (self.root / "data/etc/labgrid/site.env").write_text(text)

    def run_script(self, name):
        env = {"PATH": f"{self.root}/bin:/usr/bin:/bin", "LG_ROOT": str(self.root)}
        return subprocess.run(["sh", str(LG / name)], env=env, capture_output=True, text=True)

    def calls(self):
        p = self.root / "calls"
        return p.read_text().splitlines() if p.exists() else []

    def issue(self):
        r = self.run_script("lg-issue")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return (self.root / "run/lg-issue").read_text()

    # status screen

    def test_issue_shows_site(self):
        self.site("LG_COORDINATOR=192.0.2.1:20408\n")
        for b in ("zc706", "zcu102"):
            (self.root / f"data/var/lib/labgrid/{b}.yaml").touch()
        self.assertEqual(self.issue(), "  Boot slot    B\n  Coordinator  192.0.2.1:20408\n"
                                       "  Boards       zc706 zcu102\n\n")
        self.assertIn("agetty --reload", self.calls())

    def test_issue_without_config(self):
        self.assertEqual(self.issue(), "  Boot slot    B\n  Coordinator  not set\n"
                                       "  Boards       none\n\n")

    def test_issue_is_safe_for_agetty_and_80_columns(self):
        self.site("LG_COORDINATOR='a\\n\\4b'\n")
        for i in range(30):
            (self.root / f"data/var/lib/labgrid/board{i}.yaml").touch()
        out = self.issue()
        self.assertNotIn("\\", out)
        self.assertLessEqual(max(map(len, out.splitlines())), 80)

    def test_overlay_links(self):
        wants = OVL / "etc/systemd/system/getty.target.wants/getty@tty1.service"
        self.assertEqual(os.readlink(wants), "/usr/lib/systemd/system/getty@.service")
        self.assertEqual(os.readlink(OVL / "etc/issue.d/lg.issue"), "/run/lg-issue")

    # root password

    def test_password_override(self):
        self.site("LG_ROOT_PASSWORD=bench\n")
        r = self.run_script("lg-rootpw")
        self.assertEqual(r.returncode, 0, r.stderr)
        new = self.root / "run/lg-shadow"
        self.assertEqual(new.read_text(), SHADOW.replace("$5$built$in", "$6$salt$bench/&"))
        self.assertEqual(new.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.root / "etc/shadow").read_text(), SHADOW)
        self.assertEqual([c.split()[0] for c in self.calls()], ["mkpasswd", "mount"])
        self.assertNotIn("bench", "\n".join(self.calls()))  # never on a command line

    def test_no_password_restores_builtin(self):
        for text in ("", "LG_ROOT_PASSWORD=\n"):
            self.site(text)
            self.assertEqual(self.run_script("lg-rootpw").returncode, 0)
        self.assertEqual(self.calls(), [])

    def overridden(self, umount_rc=0):
        """An override from an earlier run is mounted; umount works or fails."""
        (self.root / "proc/mounts").write_text("tmpfs /etc/shadow tmpfs rw 0 0\n")
        self.stub("umount", STUB + ("exit 1\n" if umount_rc else ': > "$LG_ROOT/proc/mounts"\n'))

    def test_removing_the_key_unmounts(self):
        self.overridden()
        self.assertEqual(self.run_script("lg-rootpw").returncode, 0)
        self.assertEqual([c.split()[0] for c in self.calls()], ["umount"])

    def test_rerun_replaces_the_mount(self):
        self.overridden()
        self.site("LG_ROOT_PASSWORD=bench\n")
        self.assertEqual(self.run_script("lg-rootpw").returncode, 0)
        self.assertEqual([c.split()[0] for c in self.calls()], ["mkpasswd", "umount", "mount"])

    def test_failed_unmount_does_not_stack(self):
        self.overridden(umount_rc=1)
        self.site("LG_ROOT_PASSWORD=bench\n")
        self.assertNotEqual(self.run_script("lg-rootpw").returncode, 0)
        self.assertFalse([c for c in self.calls() if c.startswith("mount")])

    def test_failed_hash_keeps_active_override(self):
        self.overridden()
        self.site("LG_ROOT_PASSWORD=bench\n")
        self.stub("mkpasswd", "#!/bin/sh\nexit 1\n")
        self.assertNotEqual(self.run_script("lg-rootpw").returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_password_is_taken_literally(self):
        self.stub("mkpasswd", '#!/bin/sh\ncat > "$LG_ROOT/typed"; echo \'$6$s$h\'\n')
        odd = ["a b", "a&b;c", "$HOME", "$$x", "x(y", "it's", 'q"q', "back\\slash", "#x=y", "`id`", "*"]
        cases = [(v, v) for v in odd] + [(f"'{v}'", v) for v in odd] + [
            ('"a b"', "a b"), ("crlf\r", "crlf"), ("old\nLG_ROOT_PASSWORD=new", "new")]
        for raw, want in cases:
            with self.subTest(raw=raw):
                self.site(f"LG_COORDINATOR=c:1\nLG_ROOT_PASSWORD={raw}\n")
                r = self.run_script("lg-rootpw")
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
                self.assertEqual((self.root / "typed").read_text(), want + "\n")
                self.assertIn("c:1", self.issue())

    def test_nothing_runs_site_env_as_shell(self):
        files = [p for p in LG.iterdir() if p.is_file()] + [OVL.parents[3] / "ci/device_test.py"]
        for p in files:
            self.assertNotRegex(p.read_text(), r"(?m)(^|[;&]\s*)(\.|source)\s+\S*site\.env", p.name)

    def test_hash_failure_keeps_builtin(self):
        self.site("LG_ROOT_PASSWORD=bench\n")
        for body in ("exit 1\n", "echo\n", "echo '!'\n"):
            self.stub("mkpasswd", "#!/bin/sh\n" + body)
            self.assertNotEqual(self.run_script("lg-rootpw").returncode, 0)
        self.assertFalse([c for c in self.calls() if c.startswith("mount")])


if __name__ == "__main__":
    unittest.main()
