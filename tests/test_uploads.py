"""Exercise file submission, per-browser access, recovery and restart."""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from urllib.parse import quote
from unittest.mock import patch

from ugvideo import registry
from ugvideo.video_match import ffmpeg


class UploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        movie = Path(temp.name) / "sample.mp4"
        subprocess.run([ffmpeg(), "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=s=320x180:r=10:duration=16", "-f", "lavfi", "-i",
                        "aevalsrc=0.18*sin(2*PI*(250*t+80*sin(2.3*t)+44*sin(4.2*t))):s=16000:d=16",
                        "-c:v", "libx264",
                        "-preset", "ultrafast", "-c:a", "aac", str(movie)], check=True)
        cls.movie = movie.read_bytes()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "reg.sqlite3"
        with patch.object(registry, "ROOT", self.db.parent):
            server = registry.RegistryServer(("127.0.0.1", 0), self.db)
        thread = threading.Thread(target=server.serve_forever, args=(.03,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.server = server

    def call(self, path="/api/results", body=None, browser="a", host="class.test", **extra):
        with closing(HTTPConnection(*self.server.server_address, timeout=10)) as client:
            host = host + ":" + str(self.server.server_port)
            headers = {"Host": host, "Origin": "http://" + host, "Cookie": "ug_device=" + browser * 48}
            if isinstance(body, dict):
                headers["Content-Type"] = "application/json"
                body = json.dumps(body).encode()
            headers.update(extra)
            client.request("GET" if body is None else "POST", path, body, headers=headers)
            with client.getresponse() as r:
                return r.status, json.loads(r.read())

    def upload(self, ticket="", browser="a", file="教程.mp4", data=None):
        return self.call("/api/uploads", self.movie if data is None else data, browser,
                         **{"X-Check-Ticket": ticket, "X-File-Name": quote(file),
                            "X-Student-Name": quote("小李"), "Content-Type": "video/mp4"})

    def test_standalone_file_and_private_history(self):
        self.assertEqual(self.upload()[0], 201)
        self.assertTrue(self.server.worker.process_one())
        self.assertEqual(self.call(browser="b")[1]["items"], [])
        first = self.call()[1]["items"][0]
        self.assertNotIn("name", first)
        self.assertNotIn("local_path", first)
        self.assertEqual(first["filename"], "教程.mp4")
        self.assertEqual(self.call(host="127.0.0.1")[1]["items"][0]["name"], "小李")
        self.assertEqual(self.upload(file="另一文件名.mp4", browser="b")[0], 201)
        self.server.worker.process_one()
        copy = self.call(browser="b")[1]["items"][0]
        self.assertEqual(copy["state"], "duplicate")
        self.assertIsNone(copy["related"])
        with patch.object(registry, "ROOT", self.db.parent):
            registry.setup(self.db)
        result = self.call(host="127.0.0.1")[1]
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["items"][0]["related"], first["url"])

    def test_attach_after_inaccessible_link(self):
        link = "https://unsupported.example/lesson/1"
        status, data = self.call("/api/links", {"url": link, "name": "小张"})
        self.assertEqual(status, 201)
        self.server.worker.process_one()
        record = self.call()[1]["items"][0]
        self.assertEqual(record["state"], "unavailable")
        ticket = data["ticket"]
        self.assertEqual(self.upload(ticket, browser="b")[0], 400)
        self.assertEqual(self.upload(ticket)[0], 201)
        self.server.worker.process_one()
        result = self.call(host="127.0.0.1")[1]
        self.assertEqual(result["total"], 1)
        current = result["items"][0]
        self.assertEqual(current["url"], link)
        self.assertEqual(current["ticket"], ticket)
        self.assertEqual(current["name"], "小张")
        self.assertEqual(current["submitted_at"], record["submitted_at"])
        self.assertEqual(current["state"], "clear")
        self.assertEqual(self.upload(ticket)[0], 400)
        self.assertEqual(len(list((self.db.parent / "上传视频").iterdir())), 1)

    def test_reject_bad_upload(self):
        self.assertEqual(self.upload(file="../bad.mp4", data=b"bad")[0], 400)
        self.assertEqual(self.upload(data=b"not a movie")[0], 400)
        self.assertEqual(self.upload(data=b"")[0], 413)
        self.assertEqual(self.call()[1]["total"], 0)
        self.assertFalse(list((self.db.parent / "上传视频").glob("*")))

    def test_legacy_result_after_refresh(self):
        registry.register(self.db, "BV1234567890", "张三")
        self.assertEqual(self.call()[1]["total"], 0)
        for _ in range(2):
            result = self.call(host="127.0.0.1")[1]
            self.assertEqual(result["total"], 1)
            self.assertIn("BV1234567890", result["items"][0]["url"])


if __name__ == "__main__":
    unittest.main()
