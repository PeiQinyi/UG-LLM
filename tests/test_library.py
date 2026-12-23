"""Exercise the real registry, MP4 hand-off and original review/export contract."""
from contextlib import chdir, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import io
import sqlite3
import subprocess
import unittest
import numpy as np

from ugvideo import content_check, library, manual_review, registry, review, submissions, video_match, quick_check
from ugvideo.io import save,write_rows,digest


class LibraryTests(unittest.TestCase):
    def setUp(self):
        d=TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root=Path(d.name)
        self.db=self.root/"outputs"/"registry.sqlite3"
        with patch.object(registry,"ROOT",self.root):
            registry.setup(self.db)
        self.archiver=library.Archiver(self.db,self.root)

    def test_local_upload_to_review_and_origin(self):
        file=self.root/"test.mp4"
        subprocess.run([video_match.ffmpeg(),"-nostdin","-loglevel","error","-f","lavfi","-i",
                        "testsrc2=s=320x180:r=10:d=18","-f","lavfi","-i",
                        "aevalsrc=0.18*sin(2*PI*(250*t+80*sin(2.3*t)+44*sin(4.2*t))):s=16000:d=18",
                        "-c:v","libx264","-preset","ultrafast","-c:a","aac",str(file)],check=True)
        raw=file.read_bytes()
        submissions.accept_upload(self.db,io.BytesIO(raw),len(raw),{"X-File-Name":"student.mp4"},"browser",True)
        self.assertTrue(content_check.Worker(self.db,self.root).process_one())
        self.assertTrue(self.archiver.process_one())
        item=library.listing(self.db,self.root)["items"][0]
        self.assertEqual(item["job"],"ready",str(item))
        self.assertTrue(item["low"])
        self.assertEqual((item["width"],item["height"]),(320,180))
        name=item["code"]
        with chdir(self.root):
            self.assertEqual(review.catalog()[0]["id"],name)
            self.assertEqual(digest(review.source(name)),library.access(name)[name][0])
        self.assertFalse(self.archiver.process_one())
        library.command(self.archiver,{"action":"quality","flagged":True,"code":name})
        with patch.object(registry,"ROOT",self.root):
            registry.setup(self.db)
        self.assertEqual(library.listing(self.db,self.root)["items"][0]["flagged"],1)
        self.assertEqual(len(list((self.db.parent/"上传视频").glob("*.mp4"))),1)
        library.command(self.archiver,{"action":"delete","code":name})
        self.assertEqual(library.listing(self.db,self.root)["items"][0]["job"],"deleted")
        self.assertEqual(submissions.history(self.db,"browser",True,1)["total"],0)
        with chdir(self.root):
            self.assertEqual(review.catalog(),[])
            with self.assertRaises(review.Conflict):
                review.source(name)
        library.command(self.archiver,{"action":"restore","code":name})
        with chdir(self.root):
            self.assertEqual(review.catalog()[0]["id"],name)
        self.assertEqual(submissions.history(self.db,"browser",True,1)["total"],1)

    def test_first_download_only_once(self):
        import shutil
        from ugvideo import source_media
        file=self.root/"first.mp4"
        subprocess.run([video_match.ffmpeg(),"-nostdin","-loglevel","error","-f","lavfi","-i",
                        "testsrc2=s=320x180:r=10:d=18","-f","lavfi","-i",
                        "aevalsrc=0.18*sin(2*PI*(250*t+80*sin(2.3*t)+44*sin(4.2*t))):s=16000:d=18",
                        "-c:v","libx264","-preset","ultrafast","-c:a","aac",str(file)],check=True)
        url="https://example.org/video"
        registry.submit(self.db,url)
        worker=content_check.Worker(self.db,self.root,previews=object())
        def read(stream,dest,remaining,*args):
            shutil.copyfile(file,dest)
            return remaining-file.stat().st_size
        with patch.object(source_media,"streams",return_value=[{"page_title":"NX 仿真","duration":18}]) as formats, \
                patch.object(source_media,"read_stream",side_effect=read) as download, \
                patch.object(video_match,"fingerprint",wraps=video_match.fingerprint) as fp:
            worker.process_one()
            formats.assert_called_once_with(None,url,archive=True)
            self.assertEqual((download.call_count,fp.call_count),(1,1))
        self.assertFalse(self.archiver.process_one())
        self.assertEqual(library.listing(self.db,self.root)["items"][0]["job"],"ready")

    def test_title_duration_shortcut_and_correction(self):
        from ugvideo import source_media
        self.pair()
        a,b="https://example.org/a","https://example.org/b"
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute("DELETE FROM fingerprints WHERE url=?",(b,))
            c.execute("UPDATE checks SET state='pending',related=NULL WHERE url=?",(b,))
        quick_check.remember(self.db,a,"NX 仿真",100)
        quick_check.remember(self.db,b,"NX 仿真",103)
        self.assertFalse(quick_check.check(self.db,b))
        worker=content_check.Worker(self.db,self.root)
        with patch.object(source_media,"streams",return_value=[{"page_title":"nx  仿真","duration":100.5}]), \
             patch.object(source_media,"read_stream") as download:
            self.assertTrue(worker.process_one())
            download.assert_not_called()
        row=library.listing(self.db,self.root)["items"][0]
        self.assertEqual((row["state"],row["quick"]),("duplicate",1))
        library.command(self.archiver,{"action":"verify","code":row["code"]})
        self.assertFalse(quick_check.check(self.db,b))
        self.assertEqual(library.listing(self.db,self.root)["items"][0]["state"],"pending")

    def test_distinct_parts_and_removed_reference(self):
        url="https://www.bilibili.com/video/BV1234567890"
        other=url+"?p=2"
        for item in (url,other,"https://example.org/c"):
            registry.submit(self.db,item)
            quick_check.remember(self.db,item,"同一节课",100)
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute("INSERT INTO fingerprints VALUES (?,?,100,?,?)",(url,url,b"p",b"s"))
            c.execute("UPDATE checks SET state='clear' WHERE url=?",(url,))
        self.assertFalse(quick_check.check(self.db,other))
        library.command(self.archiver,{"action":"delete","code":"UG000001"})
        self.assertFalse(quick_check.check(self.db,"https://example.org/c"))
        with self.assertRaisesRegex(ValueError,"回收站"):
            registry.submit(self.db,url)

    def pair(self):
        a,b="https://example.org/a","https://example.org/b"
        for url in (a,b):
            registry.submit(self.db,url)
        with closing(sqlite3.connect(self.db)) as c,c:
            c.executemany("INSERT INTO fingerprints VALUES (?,?,100,?,?)",
                          [(u,u,b"p",b"s") for u in (a,b)])
            c.execute("UPDATE checks SET state='clear' WHERE url=?",(a,))
            c.execute("UPDATE checks SET state='review',related=? WHERE url=?",(a,b))
        self.body={"id":2,"ref":1,"revision":0,"action":"partial"}

    def test_threshold_and_reopen(self):
        self.pair()
        manual_review.record(self.db,{**self.body,"intervals":[[0,50],[60,90]]})
        result=manual_review.pairs(self.db)["items"][0]
        self.assertEqual(result["action"],"duplicate")
        self.assertEqual(result["intervals"],[[0,50],[60,90]])
        self.assertEqual(library.listing(self.db,self.root)["items"][0]["job"],"excluded")
        manual_review.record(self.db,{**self.body,"action":"reopen","revision":1})
        manual_review.record(self.db,{**self.body,"intervals":[[0,79.99]],"revision":2})
        self.assertEqual(manual_review.pairs(self.db)["items"][0]["state"],"partial")

    def test_start_manual_comparison(self):
        self.pair()
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute("UPDATE checks SET state='clear',related=NULL")
        body={"action":"compare","code":"UG000002","ref":"UG000001"}
        with self.assertRaises(ValueError):
            library.command(self.archiver,{**body,"ref":"UG000002"})
        self.assertEqual(library.command(self.archiver,body)["review"],2)
        self.assertEqual(manual_review.pairs(self.db)["pending"],1)
        with self.assertRaises(ValueError):
            library.command(self.archiver,body)

    def test_automatic_exclusion_is_reversible(self):
        self.pair()
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute("UPDATE checks SET state='duplicate' WHERE state='review'")
        self.assertEqual(manual_review.pairs(self.db)["items"][0]["revision"],0)
        manual_review.record(self.db,{**self.body,"action":"reopen"})
        self.assertEqual(manual_review.pairs(self.db)["pending"],1)
        manual_review.record(self.db,{**self.body,"action":"keep","revision":1})
        self.assertEqual(library.listing(self.db,self.root)["items"][0]["job"],"queued")

    def test_server_batch_allowlist(self):
        from ugvideo import webapp
        self.pair()
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute("UPDATE resources SET job='ready',sha='example'")
        (self.root/"inputs").mkdir()
        for code in ("UG000001","UG000002"):
            library.source_path(self.root,code).write_bytes(b"sample")
        with patch.object(library,"can_run",return_value=True), patch.object(webapp,"submit") as submit:
            with self.assertRaises(ValueError):
                library.command(self.archiver,{"action":"run","codes":["UG000001","UG000002"]})
            submit.assert_not_called()
            library.command(self.archiver,{"action":"run","codes":["UG000001"]})
            submit.assert_called_once_with(["UG000001"])
            test_worker=library.Archiver(self.root/"test.sqlite3",self.root)
            with self.assertRaises(ValueError):
                library.command(test_worker,{"action":"run","codes":["UG000001"]})
            self.assertEqual(submit.call_count,1)

    def test_partial_export_and_reopen(self):
        self.pair()
        manual_review.record(self.db,{**self.body,"intervals":[[10,20]]})
        with chdir(self.root):
            name="UG000002"
            with closing(sqlite3.connect(self.db)) as c,c:
                c.execute("UPDATE resources SET job='ready',sha='sha' WHERE code=?",(name,))
            Path("inputs").mkdir()
            Path("inputs/UG000002.mp4").write_bytes(b"input")
            folder=review.folder(name)
            folder.mkdir()
            save(folder/"run.json",{"sha256":"sha","pending":[],"meta":{}})
            write_rows(folder/"asr.jsonl",[{"id":"a","start":19,"end":22}])
            rows=[{"id":str(t),"t":t,"start":t,"end":t+1,"kind":"change","summary":"NX",
                "evidence_hash":str(t),"speech":["a"] if t==21 else []} for t in (1,10,15,20,21,30)]
            write_rows(folder/"candidates.jsonl",rows)
            for row in rows:
                review.decide(name,row["id"],"approved",0,row["evidence_hash"])
            self.assertEqual([e["t"] for e in review.approved(name)],[1,20,30])
            self.assertTrue(review.catalog()[0]["ready"])
            self.assertEqual(library.listing(self.db,self.root)["items"][0]["job"],"done")
            manual_review.record(self.db,{**self.body,"action":"reopen","revision":1})
            self.assertEqual(review.catalog(),[])
            with self.assertRaises(review.Conflict):
                list(review.approved(name))
            with self.assertRaises(review.Conflict):
                review.source(name)
            self.assertTrue(Path("inputs/UG000002.mp4").is_file())

    def test_joint_coverage_vs_duration(self):
        rng=np.random.default_rng(123)
        v=rng.integers(0,255,size=(320,14,24),dtype=np.uint8)
        s=rng.choice([-38,38],size=(640,10)).astype(np.int8)
        orig=video_match.Print("a",v,s)
        for intro,state in [(19,"duplicate"),(20,"duplicate"),(21,"review"),(100,"review")]:
            new=video_match.Print("b",np.pad(v,((intro*4,0),(0,0),(0,0))),np.pad(s,((intro*8,0),(0,0))))
            self.assertEqual(video_match.compare(new,orig).state,state)
        # Two equal-length videos with only a short shared passage.
        other=video_match.Print("c",v.copy(),s.copy())
        other.picture[80:]=255-v[80:]
        other.sound[160:]=rng.choice([-38,38],size=(480,10))
        result=video_match.compare(other,orig)
        self.assertIsNotNone(result)
        self.assertEqual(result.state,"review")
