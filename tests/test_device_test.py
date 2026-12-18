"""ci/device_test.py against a simulated Pi (no ssh, instant clock)."""
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).resolve().parent.parent / "ci/device_test.py"
loader = SourceFileLoader("device_test", str(SCRIPT))
dt = module_from_spec(spec_from_loader("device_test", loader))
loader.exec_module(dt)

OLD, NEW = "v0.2.0", "v0.2.0-1-gabc1234"


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.on_sleep = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s
        for f in self.on_sleep:
            f(self.t)


class FakePi:
    """A Pi on slot A running OLD. `scenario` picks what the new image does."""

    def __init__(self, clock, scenario="good"):
        self.clock, self.scenario = clock, scenario
        self.version, self.booted, self.trial, self.marked = OLD, "A", None, True
        self.boot_id, self.up, self.up_at = 1, True, None
        self.busy_place = None
        self.installed = None
        self.calls = []
        self.check_results = None
        clock.on_sleep.append(self._tick)

    # boot simulation -------------------------------------------------------
    def _boot(self, slot, version, delay):
        self.up, self.up_at = False, self.clock.now() + delay
        self._next = (slot, version)

    def _tick(self, t):
        if not self.up and self.up_at is not None and t >= self.up_at:
            self.booted, self.version = self._next
            self.boot_id += 1
            self.up, self.up_at = True, None
            # the new image commits itself unless the scenario says otherwise
            self.marked = not (self.booted != "A" and self.scenario == "never-marked")
            if self.marked:
                self.trial = None

    # interface used by run_test ---------------------------------------------
    def reachable(self):
        return self.up

    def state(self):
        if not self.up:
            raise dt.Unreachable("down")
        return {"version": self.version, "booted": self.booted, "trial": self.trial,
                "marked": self.marked, "boot_id": str(self.boot_id)}

    def busy(self):
        return self.busy_place

    def install(self, bundle):
        self.calls.append("install")
        self.installed, self.trial = bundle, "B"
        return 0, "Installing done."

    def reboot(self):
        self.calls.append("reboot")
        if self.scenario in ("dead", "dead-forever") and self.booted == "A":
            # new slot never comes up; U-Boot falls back to A after 3 tries
            delay = 10_000_000 if self.scenario == "dead-forever" else 3 * 600
            self._boot("A", OLD, delay)
        elif self.booted == "A":
            self._boot("B", NEW if self.scenario != "wrong-version" else "v9.9.9", 60)
        else:
            self._boot("A", OLD, 60)

    def mark_bad_and_reboot(self):
        self.calls.append("mark-bad")
        self._boot("A", OLD, 60)

    def checks(self, expect, previous):
        if self.check_results is not None:
            return self.check_results
        return [("units", True, "no failed units")]

    def collect_logs(self, dest):
        self.calls.append("logs")


class RunTest(unittest.TestCase):
    def run_scenario(self, scenario="good", **kw):
        clock = FakeClock()
        pi = FakePi(clock, scenario)
        for k, v in kw.items():
            setattr(pi, k, v)
        res = dt.run_test(pi, Path("rpi2-lg-x.raucb"), NEW, clock=clock)
        return res, pi

    def test_happy_path_passes(self):
        res, pi = self.run_scenario()
        self.assertEqual(res.outcome, "pass", res.lines())
        self.assertEqual(pi.calls[:2], ["install", "reboot"])
        self.assertNotIn("mark-bad", pi.calls)
        self.assertEqual(pi.version, NEW)

    def test_busy_skips(self):
        res, pi = self.run_scenario(busy_place="dut-a-place")
        self.assertEqual(res.outcome, "skipped")
        self.assertNotIn("install", pi.calls)

    def test_unreachable_preflight_fails_without_install(self):
        res, pi = self.run_scenario(up=False)
        self.assertEqual(res.outcome, "fail")
        self.assertNotIn("install", pi.calls)

    def test_preflight_accepts_other_slot_bad(self):
        # after an earlier rollback the other slot is bad: nothing on A is pending
        res, pi = self.run_scenario(trial=None)
        self.assertEqual(res.outcome, "pass", res.lines())

    def test_preflight_rejects_pending_trial(self):
        res, pi = self.run_scenario(trial="A", marked=False)
        self.assertEqual(res.outcome, "fail")
        self.assertNotIn("install", pi.calls)

    def test_wrong_version_rolls_back(self):
        res, pi = self.run_scenario("wrong-version")
        self.assertEqual(res.outcome, "fail")
        self.assertIn("mark-bad", pi.calls)
        self.assertEqual((pi.booted, pi.version), ("A", OLD))

    def test_failed_check_rolls_back(self):
        res, pi = self.run_scenario(check_results=[("units", False, "x.service failed")])
        self.assertEqual(res.outcome, "fail")
        self.assertIn("mark-bad", pi.calls)
        self.assertEqual(pi.version, OLD)

    def test_not_marked_good_rolls_back(self):
        res, pi = self.run_scenario("never-marked")
        self.assertEqual(res.outcome, "fail")
        self.assertIn("mark-bad", pi.calls)
        self.assertEqual(pi.version, OLD)

    def test_unreachable_waits_for_auto_rollback(self):
        res, pi = self.run_scenario("dead")
        self.assertEqual(res.outcome, "fail")
        self.assertNotIn("mark-bad", pi.calls)
        self.assertEqual(pi.version, OLD)
        self.assertTrue(any("rolled back" in l for l in res.lines()), res.lines())

    def test_never_back_needs_hands(self):
        res, pi = self.run_scenario("dead-forever")
        self.assertEqual(res.outcome, "needs-hands")
        self.assertEqual(dt.EXIT[res.outcome], 2)

    def test_summary_written(self):
        res, pi = self.run_scenario()
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "summary.md"
            dt.write_summary(res, p)
            text = p.read_text()
        self.assertIn("pass", text)
        self.assertIn(NEW, text)
        self.assertIn(OLD, text)


class InstallScript(unittest.TestCase):
    """INSTALL_SH run locally with a stub rauc and a fake /proc/cmdline."""

    def run_install(self, booted, rauc_rc=0):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "bin").mkdir()
            (root / "bin/rauc").write_text(f"#!/bin/sh\necho \"$*\" > {root}/rauc-args\nexit {rauc_rc}\n")
            (root / "bin/rauc").chmod(0o755)
            (root / "proc").mkdir()
            (root / "proc/cmdline").write_text(f"root=/dev/mmcblk0p2 rauc.slot={booted} panic=5\n")
            bundle = root / "b.raucb"
            bundle.write_text("x")
            r = subprocess.run(["sh", "-c", dt.INSTALL_SH], capture_output=True, text=True,
                               env={"PATH": f"{root}/bin:/usr/bin:/bin", "LG_ROOT": str(root),
                                    "LG_BUNDLE": str(bundle)})
            marker = root / "data/var/lib/lg/trial"
            self.rauc_args = (root / "rauc-args").read_text().split()
            return r.returncode, (marker.read_text().strip() if marker.exists() else None), bundle.exists()

    def test_install_marks_other_slot_on_trial(self):
        self.assertEqual(self.run_install("A"), (0, "B", False))
        self.assertEqual(self.run_install("B"), (0, "A", False))

    def test_install_mounts_under_run(self):
        self.run_install("A")
        self.assertEqual(self.rauc_args[:2], ["--mount=/run/rauc", "install"])

    def test_failed_install_leaves_no_marker(self):
        self.assertEqual(self.run_install("A", rauc_rc=1), (1, None, False))


class Parsing(unittest.TestCase):
    def test_parse_state(self):
        text = ("VERSION=v0.2.0\nBOOTED=B\nTRIAL=\nMARK=success 123456\n"
                "BOOT_ID=0f0e-11\n")
        s = dt.parse_state(text)
        self.assertEqual(s, {"version": "v0.2.0", "booted": "B", "trial": None,
                             "marked": True, "boot_id": "0f0e-11"})

    def test_parse_state_trial_marker_means_not_committed(self):
        # mark-good may have succeeded on an older image that never clears the marker
        s = dt.parse_state("VERSION=v\nBOOTED=B\nTRIAL=B\nMARK=success 99\nBOOT_ID=x\n")
        self.assertFalse(s["marked"])

    def test_parse_state_marker_for_other_slot_is_committed(self):
        s = dt.parse_state("VERSION=v\nBOOTED=A\nTRIAL=B\nMARK=success 99\nBOOT_ID=x\n")
        self.assertTrue(s["marked"])

    def test_parse_state_not_marked(self):
        s = dt.parse_state("VERSION=v0.1.0\nBOOTED=A\nTRIAL=\nMARK=success 0\nBOOT_ID=x\n")
        self.assertFalse(s["marked"])
        self.assertIsNone(s["trial"])

    def test_parse_checks(self):
        out = "CHECK units ok no failed units\nCHECK web fail / -> 500\nnoise\n"
        self.assertEqual(dt.parse_checks(out),
                         [("units", True, "no failed units"), ("web", False, "/ -> 500")])

    def test_version_from_bundle_name(self):
        self.assertEqual(dt.bundle_version(Path("/x/rpi2-lg-v0.2.0-3-gabc.raucb")), "v0.2.0-3-gabc")


if __name__ == "__main__":
    unittest.main()
