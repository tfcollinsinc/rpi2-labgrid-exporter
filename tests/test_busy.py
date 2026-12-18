"""lg-busy: is a coordinator place that uses this Pi's exporters acquired?"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).resolve().parent.parent / "br2-external/board/rpi2-lg/rootfs-overlay/usr/libexec/lg/lg-busy"


def load():
    loader = SourceFileLoader("lg_busy", str(SCRIPT))
    mod = module_from_spec(spec_from_loader("lg_busy", loader))
    loader.exec_module(mod)
    return mod


def place(name, exporter, acquired=None):
    return {"name": name, "acquired": acquired,
            "matches": [{"exporter": exporter, "group": "G", "cls": "*", "name": None}]}


class BusyFunc(unittest.TestCase):
    def setUp(self):
        self.m = load()

    def test_acquired_match_is_busy(self):
        self.assertEqual(self.m.busy([place("p1", "dut-a", "host/user")], {"dut-a"}), "p1")

    def test_free_place_not_busy(self):
        self.assertIsNone(self.m.busy([place("p1", "dut-a")], {"dut-a"}))

    def test_other_exporter_not_busy(self):
        self.assertIsNone(self.m.busy([place("p1", "dut-x", "host/user")], {"dut-a"}))

    def test_wildcard_exporter_match_is_busy(self):
        self.assertEqual(self.m.busy([place("p1", "*", "host/user")], {"dut-a"}), "p1")


class BusyCli(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "var/lib/labgrid").mkdir(parents=True)
        (self.root / "var/lib/labgrid/a.yaml").write_text("a: {}\n")
        (self.root / "etc/labgrid").mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, site_env):
        (self.root / "etc/labgrid/site.env").write_text(site_env)
        env = {"PATH": os.environ["PATH"], "LG_ROOT": str(self.root)}
        return subprocess.run([sys.executable, "-B", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30)

    def serve(self, places):
        body = json.dumps(places).encode()

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == "/api/places" else 404)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def test_busy_exit_0(self):
        url = self.serve([place("p1", "dut-a", "host/user")])
        r = self.run_cli(f"LG_COORDINATOR=127.0.0.1:20408\nLG_COORDINATOR_API={url}\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("p1", r.stdout)

    def test_free_exit_1(self):
        url = self.serve([place("p1", "dut-a")])
        r = self.run_cli(f"LG_COORDINATOR=127.0.0.1:20408\nLG_COORDINATOR_API={url}\n")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_unreachable_coordinator_is_free(self):
        r = self.run_cli("LG_COORDINATOR=127.0.0.1:20408\nLG_COORDINATOR_API=http://127.0.0.1:9\n")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("unreachable", r.stdout)

    def test_no_coordinator_is_free(self):
        r = self.run_cli("LG_COORDINATOR=\n")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_api_defaults_to_port_8000_on_coordinator_host(self):
        m = load()
        self.assertEqual(m.api_url({"LG_COORDINATOR": "192.0.2.41:20408"}), "http://192.0.2.41:8000")
        self.assertEqual(m.api_url({"LG_COORDINATOR": "ws://192.0.2.41:20408/ws"}), "http://192.0.2.41:8000")
        self.assertIsNone(m.api_url({"LG_COORDINATOR": ""}))


if __name__ == "__main__":
    unittest.main()
