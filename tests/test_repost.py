"""Run the full matching path with generated videos, without contacting platforms."""
from contextlib import closing
import csv
from http.client import HTTPConnection
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ugvideo import registry as reg, content_check as checks, source_media as source
from ugvideo.video_match import compare, fingerprint, ffmpeg, Unchecked

A = "https://www.bilibili.com/video/BV1234567890"
B = "https://www.douyin.com/video/1234567890123456789"
C = "https://www.youtube.com/watch?v=adBCe012345"
D = "https://www.ixigua.com/1234567890123456789/"


class VideoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cls.files = {name: root / (name + ".mp4")
                     for name in ("base", "repost", "cut", "other", "mute", "flipped")}

        def make(name, *options):
            subprocess.run([ffmpeg(), "-nostdin", "-v", "error", *options, str(cls.files[name])],
                           check=True, timeout=35)

        make("base", "-f", "lavfi", "-i", "testsrc2=s=480x270:r=12:duration=32",
             "-f", "lavfi", "-i",
             "aevalsrc=0.18*sin(2*PI*(250*t+80*sin(2.3*t)+44*sin(4.2*t)))+"
             "0.08*sin(2*PI*(1450*t+170*sin(3*t)+12*sin(10*t))):s=16000:d=32",
             "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest")
        base = str(cls.files["base"])
        make("repost", "-i", base, "-vf", "scale=304:172,drawbox=10:6:58:16:color=white@0.85:t=fill",
             "-r", "15", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
             "-af", "volume=0.45", "-c:a", "aac", "-b:a", "48k")
        make("cut", "-ss", "1.3", "-i", str(cls.files["repost"]),
             "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-c:a", "aac")
        make("other", "-i", base, "-f", "lavfi", "-i", "anoisesrc=c=pink:r=16000:d=32:seed=123",
             "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac")
        make("mute", "-i", base, "-an", "-c:v", "copy")
        make("flipped", "-i", base, "-vf", "hflip", "-c:v", "libx264", "-preset", "ultrafast",
             "-c:a", "copy")
        cls.fp = {k: fingerprint(v) for k, v in cls.files.items()}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "registry.sqlite3"
        with patch.object(reg, "ROOT", self.root):
            reg.setup(self.db)
        self.worker = checks.Worker(self.db, self.root)

    def test_reencode_and_trim(self):
        for key in ("base", "repost", "cut"):
            for left, right in [("base", key), (key, "base")]:
                with self.subTest(left=left, right=right):
                    self.assertEqual(compare(self.fp[left], self.fp[right]).state, "duplicate")

    def test_audio_or_screen_alone_does_not_merge(self):
        a = self.fp["base"]
        self.assertEqual(compare(a, self.fp["other"]).state, "review")
        self.assertEqual(compare(a, self.fp["mute"]).state, "review")
        self.assertIsNone(compare(a, self.fp["flipped"]))

    def test_platform_routes(self):
        self.assertEqual([source.page(u)[0] for u in (A, B, C, D)],
                         ["BiliBili", "Douyin", "Youtube", "Ixigua"])
        self.assertIn("?p=3", source.page(A + "?p=3")[1])
        self.assertFalse(source.media_allowed("http://127.0.0.1/my.mp4"))
        self.assertFalse(source.media_allowed("https://www.bilivideo.com.forged.example/my.mp4"))
        self.assertFalse(source.media_allowed("file:///private.mp4"))
        with self.assertRaises(Unchecked):
            source.page("http://localhost.example/video")

    def test_link_to_video_and_deduplicated_export(self):
        def formats(key, url, **kwargs):
            return [{"url": "https://example.com/" + key}]
        def read(stream, dest, remaining, deadline, stop, **kwargs):
            key = stream["url"].split("/")[-1]
            name = {"BiliBili": "base", "Douyin": "repost", "Youtube": "other"}[key]
            shutil.copyfile(self.files[name], dest)
            return remaining - dest.stat().st_size

        tickets = [reg.submit(self.db, u, name) for u, name in [(A, "甲"), (B, "乙"), (C, "")]]
        with patch.object(source, "streams", side_effect=formats), patch.object(source, "read_stream", side_effect=read):
            for _ in tickets:
                self.assertTrue(self.worker.process_one())
        self.assertFalse(self.worker.process_one())
        self.assertEqual([checks.state_for(self.db, t)["state"] for t in tickets],
                         ["clear", "duplicate", "review"])
        dest = self.root / "links.csv"
        reg.export_csv(self.db, dest)
        with dest.open(encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
            self.assertEqual([r[0] for r in rows[1:]], [A, C])
            self.assertEqual(rows[2][4], A)
        with (self.root / "转载明细_links.csv").open(encoding="utf-8-sig") as f:
            copy = list(csv.reader(f))[1]
            self.assertEqual((copy[0], copy[1], copy[4]), (B, "乙", A))
        self.assertIsNone(reg.submit(self.db, B, "丙"))

    def test_failed_read_recovered_and_first_contributor_restored(self):
        first = reg.submit(self.db, A, "甲")
        second = reg.submit(self.db, B, "乙")
        with patch.object(source, "streams", side_effect=OSError("private details")):
            self.worker.process_one()
        result = checks.state_for(self.db, first)
        self.assertEqual(result["state"], "unavailable")
        self.assertNotIn("private details", result["detail"])
        checks.attach(self.db, B, self.files["repost"])
        self.worker.process_one()
        self.assertEqual(checks.state_for(self.db, second)["state"], "clear")
        checks.attach(self.db, A, self.files["base"])
        self.worker.process_one()
        self.assertEqual(checks.state_for(self.db, first)["state"], "clear")
        self.assertEqual(checks.state_for(self.db, second)["state"], "duplicate")
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("SELECT related FROM checks WHERE url=?", (B,)).fetchone()[0], A)
            self.assertEqual(c.execute("SELECT name FROM links WHERE url=?", (A,)).fetchone()[0], "甲")

    def test_legacy_db_and_local_bv(self):
        other = self.root / "old.sqlite3"
        with closing(sqlite3.connect(other)) as c, c:
            c.execute("CREATE TABLE links(url TEXT PRIMARY KEY, name TEXT, submitted_at TEXT)")
            c.execute("INSERT INTO links VALUES(?,?,?)", (A, "张同学", "2026-12-22"))
        (self.root / "inputs").mkdir()
        shutil.copy(self.files["base"], self.root / "inputs/BV1234567890.mp4")
        with patch.object(reg, "ROOT", self.root):
            reg.setup(other)
            reg.setup(other)
        checks.Worker(other, self.root).process_one()
        with closing(sqlite3.connect(other)) as c:
            rows = c.execute("SELECT state,name,submitted_at FROM links JOIN checks USING(url)").fetchall()
            self.assertEqual(rows, [("clear", "张同学", "2026-12-22")])

    def test_status_http(self):
        import threading
        with patch.object(reg, "ROOT", self.root):
            server = reg.RegistryServer(("127.0.0.1", 0), self.db)
        thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        def request(ticket):
            with closing(HTTPConnection(*server.server_address, timeout=5)) as c:
                c.request("GET", "/api/check/" + ticket)
                with c.getresponse() as r:
                    return r.status, json.loads(r.read())
        ticket = reg.submit(self.db, A, "学生甲")
        self.assertEqual(request(ticket)[1], {"state":"pending", "detail":None})
        checks.attach(self.db, A, self.files["base"])
        self.worker.process_one()
        self.assertEqual(request(ticket), (200, {"state":"clear", "detail":None}))
        self.assertEqual(request("0"*32)[0], 404)

    def test_similar_titles_and_blocked_network(self):
        ticket = reg.submit(self.db, "https://unknown.example/demo.mp4")
        self.worker.process_one()
        self.assertEqual(checks.state_for(self.db, ticket)["state"], "unavailable")
        self.assertEqual(checks.retry(self.db), 1)
        self.assertEqual(checks.state_for(self.db, ticket)["state"], "pending")


if __name__ == "__main__":
    unittest.main()
