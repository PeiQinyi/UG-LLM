"""Use the original frame selection stage without contacting the GPU node."""
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import threading
import time
from . import io, review, library

ROOT=Path(__file__).resolve().parents[1]
_LOCK=threading.Lock()
_job={"running":False, "testing":True}

def status():
    with _LOCK:
        return dict(_job)


def scan_one(name, progress=lambda *args:None):
    from .scan import scan
    from .fusion import signature
    source=review.source(name)
    out=review.folder(name)
    sha=io.digest(source)
    managed=library.access(name)
    if name in managed and (not managed[name] or managed[name][0]!=sha):
        raise review.Conflict("视频内容已变化，请重新核对。")
    if out.exists():
        if (out/"run.json").exists() and io.load(out/"run.json").get("sha256")==sha and (out/"frames.jsonl").exists():
            return
        raise review.Conflict("已有处理目录，请核对视频版本。")
    layout=io.load(ROOT/"config/layout.json")
    out.parent.mkdir(exist_ok=True)
    if shutil.disk_usage(out.parent).free<1024**3:
        raise ValueError("可用空间不足 1 GB。")
    key=signature([sha,layout,[io.digest(ROOT/"ugvideo"/(m+".py")) for m in ("scan","io")]])
    begin=time.perf_counter()
    with TemporaryDirectory(dir=out.parent,prefix=".scan-") as tmp:
        work=Path(os.path.relpath(tmp))/"result"
        info=scan(source,work,layout,progress=progress)
        meta=io.load(ROOT/"config/sources.json").get(name,{})
        io.save(work/"run.json",dict(source=source.name,sha256=sha,meta=meta,
               stages={"scan":{"key":key,"seconds":round(time.perf_counter()-begin,3),**info}},
               updated=["scan"],pending=["ocr","asr","fusion","mineru","index"]))
        review.source(name)
        work.rename(out)


def submit(names):
    if not isinstance(names,list) or not 1<=len(names)<=100 or not all(isinstance(v,str) for v in names) or len(set(names))!=len(names):
        raise ValueError("请选择 1 到 100 条视频。")
    for name in names:
        review.source(name)
    with _LOCK:
        if _job.get("running"):
            raise review.Conflict("正在提取关键帧。")
        _job.update(running=True,videos=names,phase="正在准备关键帧")

    def run():
        result="关键帧已就绪"
        try:
            for index,name in enumerate(names,1):
                def report(t,total):
                    with _LOCK:
                        _job.update(phase=f"提取关键帧 {index}/{len(names)} · {name} · {min(99,int(100*t/max(1,total)))}%")
                report(0,1)
                scan_one(name,report)
        except ImportError:
            result="缺少视频解码组件，请安装 requirements/local.txt 中的依赖。"
        except (review.Conflict,ValueError) as e:
            result=str(e)
        except Exception as e:
            result="关键帧提取失败，请检查视频及可用空间。"
            print("scan failure",type(e).__name__,file=sys.stderr)
        finally:
            with _LOCK:
                _job.update(running=False,videos=[],phase=result)
    threading.Thread(target=run,name="UG-frame-scan",daemon=True).start()
    return {"started":names}
