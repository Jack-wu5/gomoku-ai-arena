#!/usr/bin/env python3
"""五子棋对战台的本地服务器：给浏览器看画面，给人类点按钮。

只监听 127.0.0.1，不对外网开放。启动后自动把端口写进 port.txt。
"""
from __future__ import annotations

import json
import signal
import socket
import sys
import threading
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import gomoku_core as core

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "index.html"
PORT_FILE = ROOT / "port.txt"


class Handler(BaseHTTPRequestHandler):
    server_version = "GomokuLive/1.0"
    protocol_version = "HTTP/1.1"

    # 关掉每 350ms 一条的访问日志
    def log_message(self, fmt, *args):
        pass

    # ------------------------------------------------------------ 工具

    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _file(self, path: Path, ctype: str):
        try:
            data = path.read_bytes()
        except OSError:
            self._json({"ok": False, "error": "not_found", "message": "文件不存在"}, 404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _payload(self):
        s = core.tick()
        return {
            "ok": True,
            "state": s,
            "derived": core.derived(s),
            "serverNow": core.now_ms(),
            "root": str(ROOT),
        }

    @staticmethod
    def _key(s, body):
        """页面按颜色操作时，把颜色换算成当前执这一色的选手。"""
        side = body.get("side")
        key = core.key_of_side(s, side) if side else None
        if not key:
            raise core.GameError("no_such_side", f"当前没有选手执 {side} 这一色")
        return key

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    # ------------------------------------------------------------ 路由

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._file(INDEX, "text/html; charset=utf-8")
        elif path == "/api/state":
            self._json(self._payload())
        elif path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._json({"ok": False, "error": "not_found", "message": path}, 404)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        body = self._body()
        try:
            if path == "/api/ready":
                with core.FileLock():
                    s = core.begin_write()
                    core.set_ready(s, self._key(s, body))
                    core.save(s)
            elif path == "/api/reset":
                clear = bool(body.get("clearPlayers"))
                with core.FileLock():
                    s = core.begin_write()
                    core.reset_match(s, keep_players=not clear)
                    core.save(s)
            elif path == "/api/move":
                x, y = int(body.get("x")), int(body.get("y"))
                with core.FileLock():
                    s = core.begin_write()
                    core.apply_move(s, self._key(s, body), x, y, str(body.get("note") or ""))
                    core.save(s)
            elif path == "/api/note":
                with core.FileLock():
                    s = core.begin_write()
                    core.add_note(s, self._key(s, body), str(body.get("text") or ""))
                    core.save(s)
            elif path == "/api/resign":
                with core.FileLock():
                    s = core.begin_write()
                    core.resign(s, self._key(s, body))
                    core.save(s)
            else:
                self._json({"ok": False, "error": "not_found", "message": path}, 404)
                return
            self._json(self._payload())
        except core.GameError as e:
            self._json({"ok": False, "error": e.code, "message": e.msg}, 400)
        except (TypeError, ValueError) as e:
            self._json({"ok": False, "error": "bad_request", "message": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            self._json({"ok": False, "error": "internal", "message": str(e)}, 500)


def port_busy(p: int, timeout: float = 0.12) -> bool:
    """端口上是否已经有服务在监听。

    光靠 bind 判断不够：Windows 下 SO_REUSEADDR 允许两个进程绑同一个端口，
    结果请求被随机分给两个实例（一个可能跑着旧代码），非常难查。
    所以主动连一下，连得上就说明真的有人在听。
    注意：本机对闭端口的 SYN 可能直接被丢弃而不是回 RST，超时时间不能给太长。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex(("127.0.0.1", p)) == 0


def pick_port(start=8765, tries=25):
    for p in range(start, start + tries):
        if port_busy(p):
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            # 允许复用 TIME_WAIT 端口，这样重启后仍能稳定用回 8765
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise SystemExit("8765-8789 端口都被占用了，先关掉别的服务再试")


def read_port_file():
    try:
        p = int(PORT_FILE.read_text(encoding="utf-8").strip())
        return p if 0 < p < 65536 else None
    except (OSError, ValueError):
        return None


def find_running_server():
    """本项目是不是已经有一个服务在跑（用 /api/state 的 root 字段认亲）。

    每次启动都会重置 state，所以绝不能允许第二个实例起来把正在下的棋清空。
    优先查 port.txt 记录的端口（正常情况一次连接就够）；没有记录时才扫整个区间。
    """
    saved = read_port_file()
    ports = [saved] if saved else list(range(8765, 8790))
    for p in ports:
        if not port_busy(p):
            continue
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{p}/api/state", timeout=0.8) as r:
                data = json.loads(r.read().decode("utf-8"))
            if data.get("ok") and str(data.get("root") or "") == str(ROOT):
                return p
        except (OSError, ValueError):
            continue
    return None


def startup_reset() -> dict:
    """每次启动都回到出厂状态（选手、比分、棋盘、历史、备注全部清空）。

    重置之前先把上一场的过程日志落进 records/：已经存过档的场次原样保留，
    绝不删改；没存过的补一份。records/ 是唯一跨启动保留的东西。
    """
    if "--keep" in sys.argv:
        print("  提示：--keep 已取消——服务关闭后不保留终局画面，下次启动一律全新。")
    with core.FileLock():
        s = core.begin_write()
        if not core.has_progress(s):
            return {"reset": False, "archived": None}
        archived = core.save_series_record(s, force=False) if core.has_play(s) else None
        core.reset_match(s, keep_players=False)
        core.save(s)
        return {"reset": True, "archived": archived}


def archive_on_shutdown():
    """关闭服务时再写一次：拿到最终用时/备注，也给中途关闭的场次留底。"""
    try:
        s = core.load()
        if core.has_play(s):
            core.save_series_record(s, force=True)
    except Exception as e:  # noqa: BLE001
        print(f"[记录] 关闭时存档失败：{e}")


def main():
    # 保证状态文件存在且是最新结构（旧版本会自动重建为系列赛）
    core.ensure()

    running = find_running_server()
    if running:
        print("=" * 56)
        print(f"  检测到本项目的服务已经在 {running} 端口运行。")
        print("  每次启动都会清空对局，所以不允许再开第二个实例。")
        print(f"  直接打开 http://127.0.0.1:{running}/ 即可；要重开请先关掉那个窗口。")
        print("=" * 56)
        raise SystemExit(2)

    port = pick_port()
    started = startup_reset()

    # Ctrl+Break 也走正常收尾（Ctrl+C 由 KeyboardInterrupt 处理）
    try:
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    except (AttributeError, ValueError, OSError):
        pass

    PORT_FILE.write_text(str(port), encoding="utf-8")
    url = f"http://127.0.0.1:{port}/"
    print("=" * 56)
    print("  五子棋 AI 对战台已启动")
    print(f"  画面地址：{url}")
    print(f"  对局目录：{ROOT}")
    print("  关闭本窗口即结束服务（打完的系列赛会自动存档到 records/）")
    if port != 8765:
        print(f"  注意：8765 被别的程序占用，本次改用 {port}")
    if started["reset"]:
        if started["archived"]:
            print("  上一场已存档到 records/，本次为全新对局（records/ 原文件不动）")
        else:
            print("  上一场没有落子，已直接重置为全新对局（records/ 不动）")
    print("=" * 56)

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True

    if "--open" in sys.argv or "-o" in sys.argv:
        threading.Timer(0.9, lambda: webbrowser.open(url)).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        archive_on_shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
