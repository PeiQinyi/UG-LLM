"""Exercise streaming with real video bytes and offline HTTP responses."""
from contextlib import chdir, closing
from email.message import Message
from io import BytesIO
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ugvideo import (content_check, library, manual_review, quick_check, registry,
                     review, source_media, video_match, hls_video, review_media)

A = "https://example.org/first"
B = "https://example.org/second"
BASE = "https://example.org/"


class Response(BytesIO):
    status = 200

    def __init__(self, url, data):
        super().__init__(data)
        self.url = url
        self.size = len(data)
        self.count = 0
        self.headers = Message()
        self.headers["Content-Type"] = "video/mp4"
        self.headers["Content-Length"] = str(self.size)

    def geturl(self):
        return self.url

    def read(self, *args):
        data = super().read(*args)
        self.count += len(data)
        return data


class StreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        folder = Path(tmp.name)

        def make(name, *args):
            subprocess.run([video_match.ffmpeg(), "-nostdin", "-v", "error",
                            *args, name], cwd=folder, check=True, timeout=45)

        make("base.mp4", "-f", "lavfi", "-i", "testsrc2=s=480x270:r=15:duration=60",
             "-f", "lavfi", "-i",
             "aevalsrc=0.18*sin(2*PI*(250*t+80*sin(2.3*t)+44*sin(4.2*t)))+"
             "0.08*sin(2*PI*(1450*t+170*sin(3*t)+12*sin(10*t))):s=16000:d=60",
             "-c:v", "libx264", "-g", "30", "-preset", "ultrafast",
             "-c:a", "aac", "-movflags", "+faststart", "-shortest")
        cls.fp = video_match.fingerprint(folder/"base.mp4")
        for name, track in [("picture.mp4", "0:v"), ("sound.m4a", "0:a")]:
            make(name, "-i", "base.mp4", "-map", track, "-c", "copy", "-movflags", "+faststart")
        make("changed.mp4", "-i", "base.mp4", "-vf", "hflip=enable='gte(t,6)'",
             "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "copy", "-movflags", "+faststart")
        make("ending.mp4", "-i", "base.mp4", "-vf", "hflip=enable='gte(t,20)'",
             "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "copy", "-movflags", "+faststart")
        make("tail-header.mp4", "-i", "base.mp4", "-c", "copy")
        make("other.mp4", "-i", "base.mp4", "-f", "lavfi", "-i", "anoisesrc=r=16000:d=60:seed=77",
             "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-movflags", "+faststart")
        make("stream.m3u8", "-i", "base.mp4", "-c", "copy", "-f", "hls",
             "-hls_time", "2", "-hls_list_size", "0")
        cls.media = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root/"outputs"/"registry.sqlite3"
        with patch.object(registry, "ROOT", self.root):
            registry.setup(self.db)
        registry.submit(self.db, A)
        quick_check.remember(self.db, A, "first", 60)
        content_check.save_print(self.db, A, None, self.fp)
        with closing(sqlite3.connect(self.db)) as c, c:
            # The reference is already processed and has no pending archive job.
            c.execute("UPDATE resources SET job='ready',sha=? WHERE url=?", (self.fp.digest,A))
        registry.submit(self.db, B)
        self.worker = content_check.Worker(self.db, self.root)
        self.archive = library.Archiver(self.db, self.root)
        self.requests = []

    def open(self, request, timeout):
        url = request.full_url
        r = Response(url, self.media[url.split("/")[-1]])
        self.requests.append(r)
        return r

    def process(self, *names, title="second", duration=60):
        formats = [{"url": BASE+name, "vcodec": "none" if i else "h264"}
                   for i, name in enumerate(names or ["base.mp4"])]
        formats[0].update(page_title=title, duration=duration)
        with patch.object(source_media, "streams", return_value=formats), \
                patch.object(source_media, "media_opener", return_value=self), \
                patch.object(hls_video, "media_opener", return_value=self):
            self.assertTrue(self.worker.process_one())
        return self.item()

    def item(self):
        return library.listing(self.db, self.root)["items"][0]

    def command(self, action):
        library.command(self.archive, {"code": "UG000002", "action": action})

    def assert_early(self, row):
        self.assertEqual((row["state"], row["quick"]), ("duplicate", 3), row)
        self.assertIn("前 30%", row["detail"])
        with closing(sqlite3.connect(self.db)) as c:
            self.assertIsNone(c.execute("SELECT url FROM fingerprints WHERE url=?", (B,)).fetchone())
        self.assertFalse(library.source_path(self.root, row["code"]).exists())

    def test_muxed_stop_override_and_catalog(self):
        self.assert_early(self.process())
        self.assertEqual(len(self.requests), 1)
        response = self.requests[0]
        self.assertLess(response.count, response.size*.65)
        self.assertTrue(response.closed)
        self.command("include")
        with self.assertRaises(ValueError):
            self.command("include")
        self.assertEqual(self.item()["state"], "pending")
        row = self.process()
        self.assertEqual((row["state"], row["job"]), ("kept", "ready"), row)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[1].count, response.size)
        self.assertFalse(self.archive.process_one())
        self.assertEqual(manual_review.pairs(self.db)["items"][0]["action"], "keep")
        with chdir(self.root):
            self.assertEqual(review.catalog()[0]["id"], "UG000002")
            self.assertEqual(video_match.fingerprint(review.source("UG000002")).seconds, 60)

    def test_split_streams_stop_and_force_full_check(self):
        names = ("picture.mp4", "sound.m4a")
        self.assert_early(self.process(*names))
        self.assertEqual(len(self.requests), 2)
        for r in self.requests:
            self.assertLess(r.count, r.size)
        self.command("verify")
        row = self.process(*names)
        self.assertEqual((row["state"], row["quick"]), ("duplicate", 2), row)
        self.assertEqual(len(self.requests), 4)
        self.assertTrue(all(r.count == r.size for r in self.requests[2:]))
        self.command("include")
        self.assertEqual(self.item()["state"], "kept")

    def test_hls_stops_before_end(self):
        self.assert_early(self.process("stream.m3u8", duration=None))
        self.assertLess(len(self.requests), 22)

    def test_shared_intro_then_different_picture(self):
        row = self.process("changed.mp4")
        self.assertEqual((row["state"], row["job"]), ("clear", "ready"), row)
        self.assertFalse(self.archive.process_one())
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].count, self.requests[0].size)

    def test_same_first_thirty_percent_different_ending(self):
        self.assert_early(self.process("ending.mp4",duration=None))
        self.assertLess(self.requests[0].count,self.requests[0].size)
        self.command("verify")
        row = self.process("ending.mp4")
        self.assertEqual(row["state"],"review",row)
        tickets=manual_review.record(self.db, {"action":"duplicate", "id":2, "ref":1, "revision":0})
        previews=review_media.Previews(self.db,self.root)
        for ticket in tickets:
            previews.discard(ticket)
        self.assertFalse((review_media.cache(self.db,tickets[1])/"source.mp4").exists())
        self.command("include")
        with patch.object(source_media, "streams", return_value=[{"url":BASE+"ending.mp4"}]), \
                patch.object(source_media,"media_opener",return_value=self):
            self.assertTrue(self.archive.process_one())
        self.assertEqual(self.item()["job"], "ready")

    def test_nonstreamable_header_falls_back(self):
        row = self.process("tail-header.mp4", duration=None)
        self.assertEqual((row["state"],row["quick"]), ("duplicate",0),row)
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.requests[0].count,self.requests[0].size)

    def test_override_after_unreadable_source_can_use_local_file(self):
        self.assert_early(self.process())
        self.command("include")
        with patch.object(source_media,"streams",side_effect=video_match.Unchecked("无法访问")):
            self.worker.process_one()
        self.assertEqual(self.item()["state"],"unavailable")
        path=self.root/"replacement.mp4"
        path.write_bytes(self.media["base.mp4"])
        content_check.attach(self.db,B,path)
        self.worker.process_one()
        self.assertTrue(self.archive.process_one())
        self.assertEqual((self.item()["state"],self.item()["job"]),("kept","ready"))

    def test_different_audio_then_approval_uses_same_file(self):
        row = self.process("other.mp4")
        self.assertEqual(row["state"], "review", row)
        self.assertEqual(self.requests[0].count, self.requests[0].size)
        manual_review.record(self.db, {"action":"keep", "id":2, "ref":1, "revision":0})
        with patch.object(source_media, "streams", side_effect=AssertionError):
            self.assertTrue(self.archive.process_one())
        self.assertEqual(self.item()["job"], "ready")

    def test_same_title_override(self):
        row = self.process(title="first")
        self.assertEqual(row["quick"], 1)
        self.assertEqual(len(self.requests), 0)
        self.command("include")
        self.assertEqual(self.process(title="first")["job"], "ready")
        self.assertEqual(len(self.requests), 1)

    def test_highest_quality_selected(self):
        with patch.object(source_media, "extractor_class"), patch.object(source_media, "extract", return_value={
            "formats": [{"url":BASE+str(n), "height":n} for n in (360,1080,720)]}):
            for archive in (True, False):
                self.assertEqual(source_media.streams(None, A, archive=archive)[0]["height"],1080)
