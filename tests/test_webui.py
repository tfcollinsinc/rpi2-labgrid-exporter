"""Tests for lg-webui in fake mode (canned command output, files under a temp root).

Run: python3 -m unittest discover -s tests -v   (needs jinja2 and pyyaml)
"""
import sys
sys.dont_write_bytecode = True  # never leave __pycache__ in the rootfs overlay
import base64
import http.client
import importlib.machinery
import importlib.util
import json
import os
import re
import tempfile
import threading
import unittest
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "br2-external", "board", "rpi2-lg", "rootfs-overlay",
                      "usr", "libexec", "lg", "lg-webui")
TMP = tempfile.TemporaryDirectory()
ROOT = TMP.name
os.environ.update(LG_WEBUI_FAKE="1", LG_WEBUI_ROOT=ROOT)

loader = importlib.machinery.SourceFileLoader("lg_webui", SCRIPT)
spec = importlib.util.spec_from_loader("lg_webui", loader)
W = importlib.util.module_from_spec(spec)
loader.exec_module(W)

PASSWORD = "s3cret"
SITE = f"""LG_COORDINATOR=coord.example:20408
LG_DEPLOY_TOKEN=tok-123
LG_WEBUI_PASSWORD={PASSWORD}
"""
YAML = "example:\n  location: bench\n  NetworkService:\n    address: 192.0.2.10\n"


def write(rel, text):
    p = os.path.join(ROOT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as fh:
        fh.write(text)
    return p


class WebUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        write("etc/os-release", 'PRETTY_NAME="test"\nIMAGE_VERSION=v9.9.9\n')
        dev = os.path.join(ROOT, "sys/bus/usb/devices/1-1.3")
        os.makedirs(dev)
        for k, v in dict(idVendor="0403", idProduct="6014", manufacturer="Digilent",
                         product="Digilent USB Device", serial="210000000001",
                         busnum="1", devnum="5").items():
            write(f"sys/bus/usb/devices/1-1.3/{k}", v + "\n")
        cls.srv = W.Server(("127.0.0.1", 0), W.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        write("etc/labgrid/site.env", SITE)
        write("var/lib/labgrid/example.yaml", YAML)
        W.FAKE_ACTIONS.clear()

    def req(self, method, path, body=None, auth=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = dict(headers or {})
        if auth:
            h["Authorization"] = "Basic " + base64.b64encode(f"admin:{auth}".encode()).decode()
        if body is not None:
            body = urllib.parse.urlencode(body)
            h["Content-Type"] = "application/x-www-form-urlencoded"
        c.request(method, path, body, h)
        r = c.getresponse()
        data = r.read().decode()
        c.close()
        return r, data

    def csrf(self):
        _, page = self.req("GET", "/", auth=PASSWORD)
        return re.search(r'name="csrf" value="([^"]+)"', page).group(1)

    # read-only views
    def test_index_anonymous(self):
        r, page = self.req("GET", "/")
        self.assertEqual(r.status, 200)
        self.assertIn("v9.9.9", page)
        self.assertIn("dut-example", page)
        self.assertIn("210000000001", page)
        self.assertIn("192.0.2.55/24", page)
        self.assertNotIn('name="csrf"', page)  # no forms without login
        self.assertIn("Log in", page)

    def test_index_authed_has_forms(self):
        _, page = self.req("GET", "/", auth=PASSWORD)
        self.assertIn('name="csrf"', page)
        self.assertIn("logged in", page)

    def test_wrong_password_is_anonymous(self):
        _, page = self.req("GET", "/", auth="nope")
        self.assertNotIn('name="csrf"', page)

    def test_api_status(self):
        r, data = self.req("GET", "/api/status")
        d = json.loads(data)
        self.assertEqual(d["system"]["version"], "v9.9.9")
        self.assertEqual(d["rauc"]["booted"], "A")
        self.assertEqual(d["exporters"][0]["board"], "example")
        self.assertNotIn("tok-123", data)

    def test_env_redacted_for_anonymous(self):
        _, page = self.req("GET", "/edit/site.env")
        self.assertNotIn("tok-123", page)
        self.assertNotIn(PASSWORD, page)
        self.assertIn("coord.example", page)
        _, page = self.req("GET", "/edit/site.env", auth=PASSWORD)
        self.assertIn("tok-123", page)

    def test_bad_names_rejected(self):
        for p in ("/edit/../../etc/passwd", "/edit/foo.sh", "/edit/a%2Fb.yaml", "/edit/.env"):
            r, _ = self.req("GET", p, auth=PASSWORD)
            self.assertEqual(r.status, 404, p)

    def test_log_allowed_units_only(self):
        _, page = self.req("GET", "/?log=labgrid-exporter@example.service")
        self.assertIn("fake journal for: journalctl -u labgrid-exporter@example.service", page)
        _, page = self.req("GET", "/?log=evil.service")
        self.assertIn("Not an allowed unit", page)
        self.assertNotIn("fake journal", page)

    def test_html_escaped(self):
        write("var/lib/labgrid/example.yaml", "example:\n  location: '<script>x</script>'\n")
        _, page = self.req("GET", "/edit/example.yaml")
        self.assertNotIn("<script>x", page)
        self.assertIn("&lt;script&gt;", page)

    # changes
    def test_post_requires_auth(self):
        r, _ = self.req("POST", "/action", {"action": "reboot", "csrf": "x"})
        self.assertEqual(r.status, 401)
        self.assertEqual(W.FAKE_ACTIONS, [])

    def test_no_password_means_read_only(self):
        write("etc/labgrid/site.env", "LG_COORDINATOR=x:1\n")
        r, _ = self.req("POST", "/action", {"action": "update", "csrf": "x"}, auth="")
        self.assertEqual(r.status, 401)
        r, _ = self.req("GET", "/login")
        self.assertEqual(r.status, 403)

    def test_csrf_and_origin(self):
        r, _ = self.req("POST", "/action", {"action": "update", "csrf": "wrong"}, auth=PASSWORD)
        self.assertEqual(r.status, 403)
        tok = self.csrf()
        r, _ = self.req("POST", "/action", {"action": "update", "csrf": tok}, auth=PASSWORD,
                        headers={"Origin": "http://evil.example"})
        self.assertEqual(r.status, 403)
        self.assertEqual(W.FAKE_ACTIONS, [])
        r, _ = self.req("POST", "/action", {"action": "update", "csrf": tok}, auth=PASSWORD,
                        headers={"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(r.status, 303)
        self.assertEqual(W.FAKE_ACTIONS, [["systemctl", "start", "--no-block", "lg-update.service"]])

    def test_restart_unknown_board(self):
        r, _ = self.req("POST", "/action", {"action": "restart", "board": "nope", "csrf": self.csrf()},
                        auth=PASSWORD)
        self.assertEqual(r.status, 400)
        r, _ = self.req("POST", "/action", {"action": "restart", "board": "example", "csrf": self.csrf()},
                        auth=PASSWORD)
        self.assertEqual(r.status, 303)
        self.assertIn("labgrid-exporter@example.service", W.FAKE_ACTIONS[0])

    def test_install_url_validated(self):
        r, _ = self.req("POST", "/action", {"action": "install", "url": "file:///etc/shadow",
                                            "csrf": self.csrf()}, auth=PASSWORD)
        self.assertEqual(r.status, 400)
        r, _ = self.req("POST", "/action", {"action": "install", "url": "https://x.example/b.raucb",
                                            "csrf": self.csrf()}, auth=PASSWORD)
        self.assertEqual(r.status, 303)
        self.assertEqual(W.FAKE_ACTIONS[0][-3:], ["rauc", "install", "https://x.example/b.raucb"])

    def test_save_yaml_validates_and_keeps_prev(self):
        path = os.path.join(ROOT, "var/lib/labgrid/example.yaml")
        r, page = self.req("POST", "/edit/example.yaml", {"text": "a: [1,", "csrf": self.csrf()},
                           auth=PASSWORD)
        self.assertEqual(r.status, 400)
        self.assertIn("YAML error", page)
        with open(path) as fh:
            self.assertEqual(fh.read(), YAML)
        new = YAML.replace("bench", "rack-2")
        r, _ = self.req("POST", "/edit/example.yaml", {"text": new, "apply": "1", "csrf": self.csrf()},
                        auth=PASSWORD)
        self.assertEqual(r.status, 303)
        with open(path) as fh:
            self.assertEqual(fh.read(), new)
        with open(path + ".prev") as fh:
            self.assertEqual(fh.read(), YAML)
        self.assertEqual(W.FAKE_ACTIONS,
                         [["systemctl", "restart", "--no-block", "labgrid-exporter@example.service"]])

    def test_save_yaml_template_not_parsed(self):
        text = "example:\n  NetworkService:\n    address: {{ env['DUT_IP'] }}\n"
        r, _ = self.req("POST", "/edit/example.yaml", {"text": text, "csrf": self.csrf()}, auth=PASSWORD)
        self.assertEqual(r.status, 303)

    def test_save_env_validates_and_is_private(self):
        r, _ = self.req("POST", "/edit/example.env", {"text": "not an env line", "csrf": self.csrf()},
                        auth=PASSWORD)
        self.assertEqual(r.status, 400)
        r, _ = self.req("POST", "/edit/example.env", {"text": "# c\nLG_EXPORTER_NAME=dut-x\n",
                                                       "csrf": self.csrf()}, auth=PASSWORD)
        self.assertEqual(r.status, 303)
        st = os.stat(os.path.join(ROOT, "etc/labgrid/example.env"))
        self.assertEqual(st.st_mode & 0o777, 0o600)
        self.assertEqual(W.FAKE_ACTIONS, [])  # apply unchecked

    def test_new_file_redirect(self):
        r, _ = self.req("GET", "/new?n=board2.yaml", auth=PASSWORD)
        self.assertEqual((r.status, r.getheader("Location")), (303, "/edit/board2.yaml"))
        r, _ = self.req("GET", "/new?n=../x.yaml", auth=PASSWORD)
        self.assertEqual(r.status, 400)
        r, _ = self.req("GET", "/new?n=board2.yaml")
        self.assertEqual(r.status, 400)


if __name__ == "__main__":
    unittest.main()
