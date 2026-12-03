import http.client
import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures as fx  # noqa: E402
from claude_manager.server import make_server  # noqa: E402
from claude_manager.store import Store  # noqa: E402


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="cm-srv-"))
        root = fx.build(cls.tmp / "claude")
        cls.server = make_server(Store(root, cls.tmp / "data"), "127.0.0.1", 0, token="tok")
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Host": "127.0.0.1:%d" % self.port}
        hdrs.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp, raw

    def get_json(self, path):
        resp, raw = self.req("GET", path)
        return resp.status, json.loads(raw)

    def test_index_has_token(self):
        resp, raw = self.req("GET", "/")
        self.assertEqual(resp.status, 200)
        self.assertIn(b'content="tok"', raw)

    def test_static_types(self):
        for name, ctype in (("app.js", "text/javascript"), ("style.css", "text/css"),
                            ("markdown.js", "text/javascript")):
            resp, _ = self.req("GET", "/static/" + name)
            self.assertEqual(resp.status, 200)
            self.assertTrue(resp.getheader("Content-Type").startswith(ctype))
        for bad in ("/static/../server.py", "/static/%2e%2e/server.py", "/static/nope.js", "/etc/passwd"):
            resp, _ = self.req("GET", bad)
            self.assertEqual(resp.status, 404, bad)

    def test_api_reads(self):
        status, ov = self.get_json("/api/overview")
        self.assertEqual(status, 200)
        self.assertEqual(ov["projects"][0]["name"], fx.PROJECT)
        status, data = self.get_json("/api/sessions?project=" + fx.PROJECT)
        self.assertEqual(len(data["sessions"]), 3)
        status, data = self.get_json("/api/session?project=%s&id=%s" % (fx.PROJECT, fx.SID_A))
        self.assertEqual(status, 200)
        self.assertEqual(data["session"]["title"], "Softmax 瓶颈分析")
        status, data = self.get_json("/api/record?project=%s&id=%s&uuid=u-0000-0002" % (fx.PROJECT, fx.SID_A))
        self.assertEqual(len(data["message"]["content"][0]["content"]), len("file_a\nfile_b ") + 7000)
        status, data = self.get_json("/api/search?q=SOFTMAX")
        self.assertEqual(data["results"][0]["id"], fx.SID_A)
        status, data = self.get_json("/api/session?project=..&id=x")
        self.assertEqual(status, 400)
        status, data = self.get_json("/api/session?project=%s&id=%s" % (fx.PROJECT, "0" * 8))
        self.assertEqual(status, 404)

    def test_export(self):
        resp, raw = self.req("GET", "/api/export?project=%s&id=%s&format=md" % (fx.PROJECT, fx.SID_A))
        self.assertEqual(resp.status, 200)
        self.assertIn("attachment", resp.getheader("Content-Disposition"))
        self.assertIn("Softmax 瓶颈分析", raw.decode("utf-8"))
        resp, raw = self.req("GET", "/api/export?project=%s&id=%s&format=jsonl" % (fx.PROJECT, fx.SID_B))
        self.assertIn(b"/clear", raw)

    def test_post_requires_token(self):
        body = {"project": fx.PROJECT, "id": fx.SID_B, "title": "hacked"}
        resp, _ = self.req("POST", "/api/session/rename", body)
        self.assertEqual(resp.status, 403)
        resp, _ = self.req("POST", "/api/session/rename", body, {"X-CM-Token": "wrong"})
        self.assertEqual(resp.status, 403)
        resp, raw = self.req("POST", "/api/session/rename", body, {"X-CM-Token": "tok"})
        self.assertEqual(resp.status, 200, raw)

    def test_dns_rebinding_host_rejected(self):
        resp, _ = self.req("GET", "/api/overview", headers={"Host": "evil.example.com"})
        self.assertEqual(resp.status, 403)
        resp, _ = self.req("GET", "/api/overview", headers={"Host": "localhost:%d" % self.port})
        self.assertEqual(resp.status, 200)

    def test_bad_json_body(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/session/tag", body=b"{not json",
                     headers={"X-CM-Token": "tok", "Content-Type": "application/json"})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 400)
        conn.close()


if __name__ == "__main__":
    unittest.main()
