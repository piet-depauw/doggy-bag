"""The local web server: security checks, folder listing, running a task."""
import base64
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from doggy_bag.gui import make_server  # noqa: E402
from tests.fixtures_media import JPEG_B64  # noqa: E402


class Gui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.url = make_server(0)
        cls.base = cls.url.split("/?")[0]
        cls.token = cls.url.split("t=")[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.tmp = tempfile.mkdtemp(prefix="doggy-bag-gui-")

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, path, body=None, token=True, host=None):
        req = urllib.request.Request(self.base + path)
        if token:
            req.add_header("X-Token", self.token)
        if host:
            req.add_header("Host", host)
        if body is not None:
            req.data = json.dumps(body).encode()
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_page_needs_token(self):
        self.assertEqual(self.call("/", token=False)[0], 403)
        code, body = self.call("/?t=" + self.token, token=False)
        self.assertEqual(code, 200)
        self.assertIn(self.token.encode(), body)

    def test_api_needs_token_and_local_host(self):
        self.assertEqual(self.call("/api/info", token=False)[0], 403)
        self.assertEqual(self.call("/api/info", host="evil.example:80")[0], 403)
        self.assertEqual(self.call("/api/info")[0], 200)

    def test_only_own_commands(self):
        code, _ = self.call("/api/run", {"args": ["rm", "-rf", "/"]})
        self.assertEqual(code, 400)

    def test_ls_and_mkdir(self):
        code, _ = self.call("/api/mkdir", {"path": os.path.join(self.tmp, "new")})
        self.assertEqual(code, 200)
        with open(os.path.join(self.tmp, "a.zip"), "wb"):
            pass
        code, body = self.call("/api/ls?path=" + urllib.request.quote(self.tmp))
        d = json.loads(body)
        self.assertEqual(d["dirs"], ["new"])
        self.assertEqual(d["archives"], 1)

    @unittest.skipUnless(shutil.which("exiftool"), "exiftool not installed")
    def test_run_task_with_progress(self):
        src = os.path.join(self.tmp, "loose")
        os.makedirs(src)
        jpg = base64.b64decode(JPEG_B64)
        for i in range(3):
            with open(os.path.join(src, f"IMG_2018050{i + 1}_101010.jpg"), "wb") as fh:
                fh.write(jpg[:2] + bytes([0xFF, 0xFE, 0, 3, i]) + jpg[2:])
        lib = os.path.join(self.tmp, "lib")
        code, body = self.call("/api/run", {"args": ["adopt", "--src", src, "--library", lib]})
        self.assertEqual(code, 200, body)
        deadline = time.time() + 30
        while time.time() < deadline:
            j = json.loads(self.call("/api/job?since=0")[1])["job"]
            if j["state"] != "running":
                break
            time.sleep(0.2)
        self.assertEqual(j["state"], "done", j["lines"])
        self.assertEqual(j["progress"]["total"], 3)
        self.assertEqual(j["progress"]["done"], 3)
        self.assertFalse(any(l.startswith("@@progress") for l in j["lines"]))
        self.assertIn("3 file(s) copied", "\n".join(j["lines"]))


if __name__ == "__main__":
    unittest.main()
