"""Run the local registration page with separate test records."""
from datetime import datetime
from contextlib import chdir
from http.server import ThreadingHTTPServer
from threading import Thread
from pathlib import Path
import sys
import webbrowser

from . import registry


def main():
    folder = registry.ROOT / "测试记录"
    folder.mkdir(exist_ok=True)
    db = folder / "test.sqlite3"
    stop = folder / "stop.request"
    address = ("127.0.0.1", 8766)
    action = sys.argv[1] if len(sys.argv) > 1 else "open"
    if action == "stop":
        stop.touch()
        return
    if action == "export":
        if not db.exists():
            raise SystemExit("请先启动本机测试。")
        dest = folder / datetime.now().strftime("测试登记_%Y%m%d_%H%M%S_%f.csv")
        registry.export_csv(db, dest)
        print("已导出", dest)
        return

    from .start_registry import prepare
    prepare()
    url = "http://127.0.0.1:8766/"
    try:
        server = registry.RegistryServer(address, db)
    except OSError:
        if action == "open":
            from urllib.request import urlopen
            with urlopen(url, timeout=3) as response:
                if "教学视频登记" in response.read().decode("utf-8"):
                    webbrowser.open(url)
                    return
        raise
    with server, chdir(folder):
        from .webapp import Handler
        try:
            downstream = ThreadingHTTPServer(("127.0.0.1",8765),Handler)
        except OSError:
            downstream = None
            print("8765 端口已被占用，暂不启动本机知识审核台。", flush=True)
        if downstream:
            downstream.test_library = True
            Thread(target=downstream.serve_forever,daemon=True).start()
            server.archive.review_online = True
        stop.unlink(missing_ok=True)
        server.timeout = 0.5
        server.worker.start()
        server.archive.start()
        try:
            print("本机测试", url, flush=True)
            if action == "open":
                webbrowser.open(url)
            while not stop.exists():
                server.handle_request()
        except KeyboardInterrupt:
            pass
        finally:
            if downstream:
                downstream.shutdown()
                downstream.server_close()
            server.archive.stop()
            server.worker.stop()
            stop.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
