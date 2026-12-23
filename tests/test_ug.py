import json
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile

from scripts.models import download
from ugvideo import review, worker
from ugvideo.asr import is_prompt_copy, phrases
from ugvideo.fusion import extract_fields, number, field_edits
from ugvideo.index import search, check_value
from ugvideo.io import save, write_rows
from ugvideo.webapp import Handler, bounds
from ugvideo.template import TEMPLATE, workbook
from ugvideo.worker import evidence_paths


def sample_workbook(path):
    names = ("01_视频清单", "02_知识点", "03_工序样本", "04_缺陷对策", "99_枚举字典")
    namespace = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    entries = "".join(f'<sheet name="{name}" r:id="rId{i}"/>' for i, name in enumerate(names, 1))
    links = "".join(
        f'<Relationship Id="rId{i}" Type="{namespace}/worksheet" Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(names) + 1)
    )
    with ZipFile(path, "w") as book:
        book.writestr("xl/workbook.xml", f'<workbook xmlns:r="{namespace}"><sheets>{entries}</sheets></workbook>')
        book.writestr("xl/_rels/workbook.xml.rels", f"<Relationships>{links}</Relationships>")
        for i, name in enumerate(names, 1):
            cell = "AY2" if i == 3 else "A1"
            value = "ap" if i == 3 else "本地录像" if i == 5 else name
            validation = (
                '<dataValidations><dataValidation type="list" sqref="B2">'
                "<formula1>'99_枚举字典'!$A$1:$A$1</formula1></dataValidation></dataValidations>"
                if i == 1 else ""
            )
            book.writestr(
                f"xl/worksheets/sheet{i}.xml",
                f'<worksheet><sheetData><row><c r="{cell}" t="inlineStr"><is><t>{value}</t>'
                f"</is></c></row></sheetData>{validation}</worksheet>",
            )
    return path.read_bytes()


class Logic(unittest.TestCase):
    def test_strict_number(self):
        self.assertEqual(number("３５.０"), 35)
        self.assertIsNone(number("0.6mm"))
        self.assertIsNone(number("20 I"))
        self.assertIsNone(number("08"))

    def test_lock_icon(self):
        line = lambda text, x, r: dict(text=text, zone="panel", bbox=[x, 240, r, 260], score=0.99)
        frame = {"lines": [line("部件余量", 390, 470), line("16", 715, 735)], "width": 415}
        self.assertEqual(extract_fields(frame, {"部件余量": "部件余量"}, 1080), {})
        frame["lines"].insert(1, line("0.12", 560, 608))
        self.assertEqual(extract_fields(frame, {"部件余量": "部件余量"}, 1080)["部件余量"]["value"], 0.12)

    def test_robust_edit(self):
        def state(i, value):
            return {
                "t": i * 0.5,
                "id": str(i),
                "title": "拉伸",
                "module": "NX",
                "fields": {"终止距离": {"value": value, "unit": "mm", "score": 0.99}},
            }

        block = [state(i, v) for i, v in enumerate([25, 25, 2, 25, 25, 30, 30])]
        events = list(field_edits(block))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["commit"], "unknown")
        self.assertEqual(events[0]["before"]["support"], 4)
        self.assertFalse(list(field_edits(block[:6])))
        for frame in block[-2:]:
            frame["t"] += 10
        self.assertFalse(list(field_edits(block)))

    def test_text_tracks_do_not_erase_concurrent_captions(self):
        def line(name, score=0.8):
            return {"zone": name, "score": score, "text": " 每刀切削深度 ", "bbox": [1, 2, 3, 4]}

        rows = [
            {"t": t, "frame": str(n), "lines": lines}
            for n, (t, lines) in enumerate(
                [
                    (1, [line("panel")]),
                    (1.8, [line("panel", 0.93), line("caption", 1)]),
                    (2, [line("panel")]),
                    (3, []),
                    (4, [line("panel")]),
                    (11, [line("panel")]),
                ]
            )
        ]
        hits = search(rows, "每刀 切削")
        self.assertEqual([v["zone"] for v in hits], ["panel", "caption", "panel", "panel"])
        self.assertEqual((hits[0]["frame"], hits[0]["hits"]), ("1", 3))
        self.assertEqual(len(search(rows, "切削", "caption")), 1)
        self.assertFalse(search(rows, " "))

    def test_second_ocr(self):
        obs = {"value": 2, "bbox": [0, 0, 20, 20]}
        for result, status in [("2.000", "match"), ("3", "conflict"), ("20 I", "unread")]:
            self.assertEqual(
                check_value(obs, [{"text": result, "bbox": obs["bbox"], "score": 1}])["status"], status
            )
        self.assertEqual(check_value(obs, [])["status"], "unread")

    def test_prompt_and_punctuation(self):
        phrase = "机床、加工坐标系、毛坯、型腔铣、刀路、刀轨、后处理、斯沃仿真"
        self.assertTrue(is_prompt_copy(phrase, phrase + "、对刀"))
        self.assertFalse(is_prompt_copy("好，选择刀具。", phrase))
        s = "设为 0.25。"
        words = [dict(text=z, start=i / 10, end=(i + 1) / 10) for i, z in enumerate("设为025")]
        self.assertEqual("".join(r["text"] for r in phrases(s, words)), s)

    def test_range(self):
        self.assertEqual(bounds("bytes=2-5", 7), (2, 6))
        self.assertEqual(bounds("bytes=-3", 7), (4, 7))
        self.assertEqual(bounds("bytes=2-", 7), (2, 7))
        with self.assertRaises(ValueError):
            bounds("bytes=8-10", 7)

    def test_explicit_paths(self):
        for x in ("..", "a b", "-r", "/tmp/x", "a/b", "x;echo"):
            with self.assertRaises(ValueError):
                review.valid(x)

    def test_model_download_uses_hf_token_only_for_hugging_face(self):
        with patch.dict(os.environ, {"HF_TOKEN": "sample"}, clear=True), patch("scripts.models.subprocess.run") as run:
            download("https://huggingface.co/model/weights", Path("model.tmp"))
            self.assertNotIn("sample", run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs["input"], 'header = "Authorization: Bearer sample"\n')
            download("https://modelscope.cn/model/weights", Path("model.tmp"))
            self.assertIsNone(run.call_args.kwargs["input"])


class Journal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = Path.cwd()
        os.chdir(self.tmp.name)
        template_env = patch.dict(os.environ)
        template_env.start()
        self.addCleanup(template_env.stop)
        os.environ.pop("UG_TEMPLATE_PATH", None)
        Path("inputs").mkdir()
        Path("inputs/v.mp4").write_bytes(b"0123456789")
        self.root = Path("outputs/v")
        self.root.mkdir(parents=True)
        save(self.root / "run.json", {"pending": [], "sha256": "sample", "meta": {}})
        self.row = dict(
            source="v",
            id="abc",
            kind="change",
            title="切深",
            summary="切深变化",
            t=1.5,
            frame="F00002",
            before={"frame": "F00001"},
            after={"frame": "F00002"},
            speech=[],
            evidence_hash="first",
        )
        write_rows(self.root / "candidates.jsonl", [self.row])
        write_rows(self.root / "asr.jsonl", [])

    def tearDown(self):
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def test_transcript_does_not_depend_on_candidates(self):
        save(self.root / "video.json", {"duration": 120})
        write_rows(self.root / "frames.jsonl", [])
        transcript = [
            {"id": "A0", "start": 0, "end": 0.2, "text": "好。"},
            {"id": "A1", "start": 1, "end": 3, "text": "设置切深。"},
            {"id": "A2", "start": 110, "end": 113, "text": "最后保存。"},
        ]
        write_rows(self.root / "asr.jsonl", transcript)
        for events in [[{**self.row, "speech": ["A1"]}], []]:
            write_rows(self.root / "candidates.jsonl", events)
            self.assertEqual(review.bundle("v")["speech"], transcript)

    def test_review_versions(self):
        self.assertEqual(evidence_paths([self.row]), {"frames/F00001.jpg", "frames/F00002.jpg"})
        self.assertFalse(list(review.approved("v")))
        review.decide("v", "abc", "approved", 0, "first")
        with self.assertRaises(review.Conflict):
            review.decide("v", "abc", "rejected", 0, "first")
        with self.assertRaises(ValueError):
            review.decide("v", "abc", "corrected", 1, "first")
        review.decide("v", "abc", "corrected", 1, "first", "修正文本")
        item = next(review.approved("v"))
        self.assertEqual(item["text"], "修正文本")
        self.assertEqual(item["machine_evidence"]["summary"], "切深变化")
        write_rows(self.root / "candidates.jsonl", [{**self.row, "evidence_hash": "later"}])
        self.assertTrue(review.event("v", "abc")["stale"])
        self.assertFalse(list(review.approved("v")))
        with self.assertRaises(review.Conflict):
            review.decide("v", "abc", "approved", 2, "first")
        review.decide("v", "abc", "rejected", 2, "later")
        self.assertFalse(list(review.approved("v")))
        self.assertEqual(len(review.history("v", "abc")), 3)

    def test_template_is_read_only(self):
        with self.assertRaises(ValueError):
            workbook()
        local_template = Path("custom-template.xlsx")
        original = sample_workbook(local_template)
        with patch.dict(os.environ, {"UG_TEMPLATE_PATH": str(local_template)}):
            sheets = workbook()["sheets"]
        self.assertEqual(
            [s["name"] for s in sheets],
            ["01_视频清单", "02_知识点", "03_工序样本", "04_缺陷对策", "99_枚举字典"],
        )
        self.assertEqual([len(s["rows"][0]) for s in sheets], [1, 1, 51, 1, 1])
        self.assertEqual(sheets[2]["rows"][1][50], "ap")
        platform = sheets[0]["lists"][1]
        self.assertEqual(sheets[-1]["rows"][platform["first"]][platform["col"]], "本地录像")
        self.assertEqual(local_template.read_bytes(), original)
        TEMPLATE.write_bytes(b"broken")
        with self.assertRaises(ValueError):
            workbook()

    def test_remote_environment_and_sync_allowlist(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "UG_REMOTE_HOST"):
                worker.remote_settings()
        Path("config").mkdir()
        save(Path("config/remote.json"), {"host": "old-worker", "path": "/srv/old-worker", "workers": 4})
        Path("ugvideo").mkdir()
        Path("ugvideo/pipeline.py").touch()
        Path("ugvideo/.env").touch()
        env = {"UG_REMOTE_HOST": "gpu-worker.example", "UG_REMOTE_ROOT": "/srv/ug-test/", "UG_ASR_BATCH": "8"}
        with patch.dict(os.environ, env, clear=True):
            settings = worker.remote_settings()
            self.assertEqual(settings["host"], env["UG_REMOTE_HOST"])
            self.assertEqual(settings["path"], "/srv/ug-test")
            self.assertEqual((settings["workers"], settings["batch"]), (4, 8))
            with patch("ugvideo.worker.subprocess.run", side_effect=subprocess.CalledProcessError(1, "rsync")) as run:
                with self.assertRaises(subprocess.CalledProcessError):
                    worker.execute(["v"])
                command = run.call_args.args[0]
        self.assertIn("ugvideo/pipeline.py", command)
        self.assertIn("config/layout.json", command)
        self.assertNotIn("config/remote.json", command)
        self.assertNotIn("ugvideo/.env", command)
        self.assertNotIn("config", command)

    def test_review_scripts_have_executable_content_types(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
            thread.start()
            try:
                for name in ("app.js", "template.js", "speech.js"):
                    with self.subTest(name=name), urlopen(f"http://127.0.0.1:{server.server_port}/{name}") as r:
                        self.assertEqual(r.headers.get_content_type(), "text/javascript")
                        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
                        self.assertTrue(r.read())
            finally:
                server.shutdown()
                thread.join()

    def test_http_and_cli_share_history(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                sample_workbook(TEMPLATE)
                with patch("ugvideo.webapp.subprocess.run") as native:
                    with urlopen(url + "/api/template") as r:
                        self.assertEqual(len(json.load(r)["sheets"]), 5)
                    old = Request(
                        url + "/api/template/open",
                        data=b"{}",
                        headers={"Content-Type": "application/json", "Origin": url},
                    )
                    with self.assertRaises(HTTPError) as error:
                        urlopen(old)
                    self.assertEqual(error.exception.code, 404)
                    native.assert_not_called()
                with urlopen(Request(url + "/api/video?id=v", headers={"Range": "bytes=2-4"})) as r:
                    self.assertEqual((r.status, r.read()), (206, b"234"))
                payload = json.dumps(
                    dict(video="v", id="abc", decision="approved", evidence_hash="first", rev=0)
                ).encode()
                req = Request(
                    url + "/api/review", data=payload, headers={"Content-Type": "application/json"}
                )
                with self.assertRaises(HTTPError) as error:
                    urlopen(req)
                self.assertEqual(error.exception.code, 403)
                req.add_header("Origin", url)
                with urlopen(req) as r:
                    self.assertEqual(json.load(r)["state"], "approved")

                def cli(*args):
                    output = subprocess.check_output(
                        [sys.executable, "-m", "ugvideo.cli", *args],
                        env={**os.environ, "PYTHONPATH": str(self.cwd)},
                    )
                    return json.loads(output)

                self.assertEqual(cli("export", "v")["text"], "切深变化")
                cli(
                    "review",
                    "v",
                    "abc",
                    "corrected",
                    "--rev",
                    "1",
                    "--hash",
                    "first",
                    "--correction",
                    "修正后",
                )
                with urlopen(url + "/api/export?id=v") as r:
                    self.assertEqual(json.loads(r.read())["text"], "修正后")
                with self.assertRaises(HTTPError) as error:
                    urlopen(req)
                self.assertEqual(error.exception.code, 409)
            finally:
                server.shutdown()
