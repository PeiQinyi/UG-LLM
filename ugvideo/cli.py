"""Line-oriented agent CLI. Progress is written to stderr."""

import argparse
import json
import subprocess
import sys
from . import review, worker
from .io import records


def parser():
    p = argparse.ArgumentParser(prog="ug", description="UG 视频提取与证据审核 · JSON / JSONL")
    subs = p.add_subparsers(dest="cmd", required=True)

    def command(name, help, *args):
        sub = subs.add_parser(name, help=help)
        for a in args:
            sub.add_argument(a)
        return sub

    command("fetch", "本机经 Edge 下载指定的单个视频首 P", "bvid")
    run = command("run", "批处理 inputs/ 下的 MP4，默认复用已完成阶段")
    run.add_argument("files", nargs="+")
    run.add_argument("--force", action="store_true", help="重新推理全部阶段")
    run.add_argument("--full", action="store_true", help="取回全部原始 JPEG 与 WAV")
    command("status", "列出本地视频、各阶段耗时、审核与任务状态")
    serve = command("serve", "启动本机审核台")
    serve.add_argument("--port", type=int, default=8765)
    ls = command("list", "列出候选", "video")
    ls.add_argument("--kind", choices=review.KINDS)
    ls.add_argument("--state", choices=review.STATES)
    ls.add_argument("--limit", type=int)
    ls.add_argument("--needs-check", action="store_true")
    command("show", "单条候选、原文和审核历史", "video", "id")
    find = command("search", "按画面文字查找关键帧，返回时间与原始坐标", "video", "query")
    find.add_argument("--zone", default="all")
    rev = command("review", "写入一条带版本检查的审核记录", "video", "id")
    rev.add_argument("decision", choices=review.STATES)
    rev.add_argument("--rev", type=int, required=True)
    rev.add_argument("--hash", dest="evidence", required=True)
    rev.add_argument("--correction", default="")
    rev.add_argument("--note", default="")
    rev.add_argument("--actor", default="agent")
    command("export", "仅导出已通过或已修正的知识 JSONL", "video")
    return p


def emit(data):
    print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def main():
    args = parser().parse_args()
    c = args.cmd
    if c == "serve":
        from .webapp import serve

        serve(args.port)
    elif c == "status":
        emit({"job": worker.status(), "videos": review.catalog()})
    elif c == "fetch":
        emit(worker.fetch(args.bvid))
    elif c == "run":
        emit(worker.execute(args.files, args.force, args.full))
    elif c == "list":
        items = [
            e
            for e in review.candidates(args.video)
            if (not args.kind or e["kind"] == args.kind)
            and (not args.state or e["state"] == args.state)
            and (not args.needs_check or e["stale"] or e.get("check") in ("conflict", "unread"))
        ]
        for e in items[: args.limit]:
            emit(e)
    elif c == "show":
        e = review.event(args.video, args.id)
        utterances = records(review.folder(args.video) / "asr.jsonl")
        emit(
            {
                "event": e,
                "speech": [s for s in utterances if s["id"] in e["speech"]],
                "history": review.history(args.video, args.id),
            }
        )
    elif c == "search":
        for row in review.find_frames(args.video, args.query, args.zone):
            emit(row)
    elif c == "review":
        emit(
            review.decide(
                args.video,
                args.id,
                args.decision,
                args.rev,
                args.evidence,
                args.correction,
                args.note,
                args.actor,
            )
        )
    elif c == "export":
        for row in review.approved(args.video):
            emit(row)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        pass
    except (OSError, ValueError, review.Conflict, subprocess.CalledProcessError) as exc:
        print(
            json.dumps(
                {
                    "error": str(exc),
                    "log": "logs/run.log" if isinstance(exc, subprocess.CalledProcessError) else None,
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        sys.exit(1)
