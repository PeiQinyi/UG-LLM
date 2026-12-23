import csv
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from ugvideo import registry, manual_review, review_media

A = "https://example.org/original"
B = "https://example.org/copy"


class ManualReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name)/"reg.sqlite3"
        with patch.object(registry, "ROOT", self.db.parent):
            self.server = registry.RegistryServer(("127.0.0.1", 0), self.db)
        t = Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
        t.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_port
        self.tickets = []
        for url in (A,B):
            self.tickets.append(registry.submit(self.db, url, "同学"))
            with closing(sqlite3.connect(self.db)) as c, c:
                c.execute("INSERT INTO fingerprints VALUES(?,?,100,?,?)", (url,url,b"p",b"s"))
                c.execute("UPDATE checks SET state='clear' WHERE url=?", (A,))
                c.execute("UPDATE checks SET state='review',related=?,detail='画面相似' WHERE url=?", (A,B))
        for key in self.tickets:
            folder = review_media.cache(self.db,key)
            folder.mkdir(parents=True)
            (folder/"preview.mp4").write_bytes(bytes(range(100)))
        self.body = {"id":2,"ref":1,"revision":0,"note":"已对照讲解"}

    def call(self, url="/api/reviews", body=None, host="127.0.0.1", extra=None):
        host = f"{host}:{self.port}"
        headers = {"Host":host, "Content-Type":"application/json", "Origin":"http://"+host, **(extra or {})}
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as client:
            client.request("GET" if body is None else "POST",url,
                           None if body is None else json.dumps(body), headers)
            with client.getresponse() as response:
                data = response.read()
                return response.status, json.loads(data) if response.getheader("Content-Type", "").startswith("application/json") else data

    def test_defer_duplicate_reopen_keep(self):
        for i,(action,pending) in enumerate([("defer",1),("duplicate",0),("reopen",1),("keep",0)]):
            body = {**self.body,"action":action,"revision":i}
            self.assertEqual(self.call(body=body)[0],200)
            self.assertEqual(self.call(body=body)[0],409)
            state = self.call()[1]
            self.assertEqual(state["pending"],pending)
            self.assertEqual(state["items"][0]["revision"],i+1)
            path = self.db.parent/f"export{i}.csv"
            registry.export_csv(self.db, path)
            with path.open(encoding="utf-8-sig") as f:
                rows = list(csv.reader(f))
            self.assertEqual(len(rows),2 if action == "duplicate" else 3)
            if action == "defer":
                self.assertTrue(review_media.cache(self.db,self.tickets[0]).exists())
            if action == "duplicate":
                self.assertFalse(review_media.cache(self.db,self.tickets[0]).exists())
                with path.with_name("转载明细_"+path.name).open(encoding="utf-8-sig") as f:
                    self.assertEqual(list(csv.reader(f))[1][-4],"确认重复")
        registry.setup(self.db)
        self.assertEqual(manual_review.pairs(self.db)["items"][0]["state"],"kept")
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM manual_reviews").fetchone()[0],4)

    def test_intervals_and_export(self):
        body = {**self.body, "action":"partial"}
        for bad in [[], [[0,101]], [[9,8]], [[0,100]], [[1,5],[4,8]], [[0,False]]]:
            self.assertEqual(self.call(body={**body,"intervals":bad})[0],400)
        self.assertEqual(self.call(body={**body,"intervals":[[9,11],[0,3.5]]})[0],200)
        path = self.db.parent/"partial.csv"
        registry.export_csv(self.db,path)
        with path.open(encoding="utf-8-sig") as f:
            row = list(csv.reader(f))[2]
        self.assertEqual(row[-4],"部分重复")
        self.assertIn("00:00:03.50",row[-3])
        self.assertIn("00:00:11.00",row[-3])
        self.assertEqual(row[-2],"已对照讲解")

    def test_media_ranges_and_authorization(self):
        path = "/api/review-media/2/a/preview.mp4"
        self.assertEqual(self.call(path,extra={"Range":"bytes=5-11"}),(206,bytes(range(5,12))))
        self.assertEqual(self.call(path,extra={"Range":"bytes=-3"}),(206,bytes(range(97,100))))
        self.assertEqual(self.call(path,extra={"Range":"bytes=100-300"})[0],416)
        for url in [path,"/review","/api/reviews"]:
            self.assertEqual(self.call(url,host="class.example")[0],403)
        for headers in ({"Origin":"http://other.example"},{"Host":"class.example"}):
            self.assertEqual(self.call(body={**self.body,"action":"keep"}, extra=headers)[0],403)
        self.assertEqual(self.call(body={**self.body,"action":"keep","ref":88})[0],409)
        self.assertEqual(self.call()[1]["pending"],1)
