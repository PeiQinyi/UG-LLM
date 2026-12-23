"""Tests use an isolated registry and never resolve real links."""
import csv
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier, Thread
import unittest
from unittest.mock import patch

from ugvideo import registry as reg

ID = "BV1234567890"
URL = "https://www.bilibili.com/video/" + ID


class RegistryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "registry.sqlite3"
        with patch.object(reg, "ROOT", self.root):
            reg.setup(self.db)

    def rows(self):
        with closing(sqlite3.connect(self.db)) as c:
            return c.execute("SELECT url,name FROM links ORDER BY rowid").fetchall()

    def test_first_name_wins(self):
        self.assertTrue(reg.register(self.db, "  " + ID, "  张三  "))
        self.assertFalse(reg.register(self.db, URL + "/?p=1&t=58&spm_id_from=1", "李四"))
        self.assertFalse(reg.register(self.db, URL.replace("www.", "m.") + "/#a"))
        self.assertEqual(self.rows(), [(URL, "张三")])

    def test_anonymous_distinct_parts(self):
        reg.register(self.db, ID, "   ")
        self.assertFalse(reg.register(self.db, ID, "李四"))
        self.assertTrue(reg.register(self.db, URL + "?p=2&t=4"))
        self.assertEqual(self.rows(), [(URL, None), (URL + "?p=2", None)])

    def test_generic_link(self):
        url = "https://example.org/watch?id=2"
        reg.register(self.db, "https://EXAMPLE.org:443/watch?id=2&utm_source=xy")
        self.assertFalse(reg.register(self.db, url))
        self.assertTrue(reg.register(self.db, url + "0"))
        self.assertEqual(self.rows()[0], (url, None))

    @patch.object(reg, "expand_b23")
    def test_short_link(self, expand):
        expand.return_value = URL + "/?p=3&share_source=copy"
        self.assertEqual(reg.canonical("https://b23.tv/abc"), URL + "?p=3")
        expand.return_value = "https://unknown.example/video/" + ID
        with self.assertRaises(ValueError):
            reg.register(self.db, "https://b23.tv/abc")
        self.assertEqual(self.rows(), [])

    def test_invalid_input(self):
        for bad in ["", [], "file://x.y/video", "https://example.org", "not a url",
                    "https://user:password@example.com/video", URL + "?p=0", URL + "?p=2&p=3"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                reg.register(self.db, bad)
        with self.assertRaises(ValueError):
            reg.register(self.db, URL, "A" * 41)
        self.assertEqual(self.rows(), [])

    def test_existing_source_on_startup(self):
        (self.root / "inputs").mkdir()
        (self.root / "inputs" / (ID + ".mp4")).touch()
        with patch.object(reg, "ROOT", self.root):
            reg.setup(self.db)
        self.assertFalse(reg.register(self.db, ID, "张三"))
        self.assertTrue(reg.register(self.db, URL + "?p=2"))
        self.assertEqual(self.rows()[0], (URL, None))

    def test_export(self):
        reg.register(self.db, URL, "张三")
        reg.register(self.db, URL + "?p=2")
        reg.register(self.db, URL + "?p=3", "=1+1")
        dest = self.root / "report.csv"
        reg.export_csv(self.db, dest)
        with dest.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual([r[1] for r in rows], ["姓名", "张三", "", "'=1+1"])
        self.assertEqual(rows[1][0], URL)

    def start(self):
        with patch.object(reg, "ROOT", self.root):
            server = reg.RegistryServer(("127.0.0.1", 0), self.db)
        thread = Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def http(self, path, body=None, origin=None):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=15)) as client:
            if body is None:
                client.request("GET", path)
            else:
                headers = {"Content-Type": "application/json",
                           "Origin": origin or f"http://127.0.0.1:{self.port}"}
                client.request("POST", path, json.dumps(body), headers=headers)
            with client.getresponse() as response:
                return response.status, response.read()

    def test_concurrent_http(self):
        self.start()
        sync = Barrier(20)

        def submit(i):
            sync.wait(timeout=10)
            status, result = self.http("/api/links", {"name": str(i), "url": URL + f"?t={i}"})
            self.assertEqual(json.loads(result)["added"], status == 201)
            if status == 201:
                self.assertRegex(json.loads(result)["ticket"], r"^[a-f0-9]{32}$")
            return status

        with ThreadPoolExecutor(max_workers=20) as pool:
            statuses = list(pool.map(submit, range(20)))
        self.assertEqual(statuses.count(201), 1)
        self.assertEqual(statuses.count(200), 19)
        self.assertEqual(self.rows(), [(URL, str(statuses.index(201)))])

    def test_registration_page_and_privacy(self):
        self.start()
        for asset in reg.ASSETS:
            status, body = self.http(asset)
            self.assertEqual(status, 200)
            self.assertTrue(body)
        for private in ["/api/links", "/api/export", "/outputs/registry.sqlite3", "/api/run"]:
            self.assertEqual(self.http(private)[0], 404)
        self.assertEqual(self.http("/api/links", {"url": ID}, "http://elsewhere.example")[0], 403)
        self.assertEqual(self.http("/api/links", {"url": ""})[0], 400)
        self.assertEqual(self.http("/api/links", {"url": ID})[0], 201)
        status, result = self.http("/api/links", {"url": URL, "name": "张三"})
        self.assertEqual((status, json.loads(result)), (200, {"added": False}))
        self.assertEqual(self.rows(), [(URL, None)])


if __name__ == "__main__":
    unittest.main()
