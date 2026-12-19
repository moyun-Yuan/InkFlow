"""End-to-end checks against an isolated loopback workspace. No provider or API key required."""
import base64
import http.client
import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENTRY = ROOT / "系统源码" / "启动" / "web_app.py"


class InkFlowTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="InkFlow check ")
        self.home = Path(tmp.name)
        self.addCleanup(tmp.cleanup)

    def start(self, demo=False):
        cmd = [sys.executable, "-I", "-S", "-B", str(ENTRY), "--home", str(self.home),
               "--no-browser", "--port", "0"]
        if demo:
            cmd.append("--demo")
        self.proc = subprocess.Popen(cmd, cwd=self.home, stdout=subprocess.DEVNULL)
        self.addCleanup(self.stop)
        folder = self.home / "演示" if demo else self.home
        marker = folder / "data" / "oneclick-web.port"
        for _ in range(250):
            self.assertIsNone(self.proc.poll(), "Server exited during startup")
            if marker.is_file():
                self.port = int(marker.read_text("ascii"))
                return
            time.sleep(.05)
        self.fail("Startup timed out")

    def stop(self):
        if self.proc.poll() is None:
            try:
                self.rpc("exitInkFlow")
                self.assertEqual(self.proc.wait(timeout=8), 0)
            finally:
                if self.proc.poll() is None:
                    self.proc.terminate()
                    self.proc.wait(timeout=8)

    def request(self, method, args, origin=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            c.request("POST", "/api", json.dumps(dict(method=method, args=args)), {
                "Content-Type": "application/json", "X-OneClick-Client": "browser",
                "Origin": origin or f"http://127.0.0.1:{self.port}"})
            r = c.getresponse()
            return r.status, json.load(r)
        finally:
            c.close()

    def rpc(self, method, **args):
        status, payload = self.request(method, args)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"], payload.get("error"))
        return payload["data"]

    def test_local_workflow(self):
        self.start()
        initial = self.rpc("bootstrap")
        self.assertFalse(initial["mock"])
        self.assertFalse(initial["books"])
        self.assertNotIn("machine", initial)
        self.assertNotIn("activated", initial)
        self.assertTrue(self.rpc("providerHub")["hub"]["providers"])
        self.assertEqual(self.request("bootstrap", {}, "https://example.invalid")[0], 403)
        story = "第1章 旧信\n\n风把一封旧信吹进了钟楼。门外有脚步声。\n\n第2章 来客\n\n来人递出一枚钥匙，转身走入了雨里。"
        result = self.rpc("smartImportTxt", text=story, title="钟楼", work_type="novel", is_completed=False)
        pid = result["project"]["id"]
        self.assertIn("旧信", self.rpc("exportReader", pid=pid)["text"])
        word = self.rpc("exportFanqieDocx", pid=pid)
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(word["contents"]))) as z:
            self.assertIsNone(z.testzip())
            self.assertIn("钥匙", z.read("word/document.xml").decode())
        self.stop()
        self.start()
        self.assertEqual(self.rpc("bootstrap")["books"][0]["id"], pid)
        self.stop()
        self.start(demo=True)
        demo = self.rpc("bootstrap")
        self.assertTrue(demo["mock"])
        self.assertFalse(demo["books"])
        draft = self.rpc("create", preset_id="clocktower")
        self.assertEqual(draft["title"], "钟楼的第十三封信")
        self.assertTrue((self.home / "data" / "chapterdesk.sqlite3").is_file())


if __name__ == "__main__":
    unittest.main()
