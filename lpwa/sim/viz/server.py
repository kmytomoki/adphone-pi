# -*- coding: utf-8 -*-
"""
sim/viz/server.py  ―  可視化画面のための小さな HTTP サーバー（標準ライブラリだけ）

接続はスレッドで受ける（ブラウザは何も送らない接続を先に開くことがあり、1 本ずつ処理すると
そこで止まるため）。シミュレーションの操作だけは 1 本の作業スレッドで順に実行する（送信箱の
SQLite は作ったスレッドでしか使えず、シミュレータも同時に触らないため）。
手元の PC だけで開く前提で、127.0.0.1 にだけ待ち受け、Host が手元でないリクエストは断る。
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import queue
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .session import METHODS, ROLES, ActionError, LiveSession, presets

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")
_MAX_BODY = 4 * 1024 * 1024


class Worker:
    """渡された関数を 1 本のスレッドで順に実行する。"""

    def __init__(self):
        self._jobs: queue.Queue = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            fn, done, box = self._jobs.get()
            try:
                box["result"] = fn()
            except Exception as e:      # 呼び出し元のスレッドで投げ直す
                box["error"] = e
            done.set()

    def call(self, fn):
        done, box = threading.Event(), {}
        self._jobs.put((fn, done, box))
        done.wait()
        if "error" in box:
            raise box["error"]
        return box["result"]


class App:
    """画面からの操作を LiveSession へ振り分ける。"""

    def __init__(self):
        self.worker = Worker()
        self.session = self.worker.call(LiveSession)

    def _payload(self, cursor: int) -> dict:
        s = self.session
        return {"t": s.now, "events": s.trace.since(cursor), "cursor": len(s.trace)}

    def new_session(self, body: dict) -> dict:
        self.session = LiveSession(body)
        return {"snapshot": self.session.snapshot(), **self._payload(0)}

    def advance(self, body: dict) -> dict:
        self.session.advance(float(body["until"]))
        return self._payload(int(body.get("cursor", 0)))

    def step(self, body: dict) -> dict:
        self.session.step()
        return self._payload(int(body.get("cursor", 0)))

    def action(self, body: dict) -> dict:
        s, op = self.session, body.get("op")
        ops = {
            "send": lambda: s.send(body["src"], body["dest"]),
            "stop": lambda: s.stop_node(body["addr"]),
            "start": lambda: s.start_node(body["addr"]),
            "cut": lambda: s.cut_link(body["a"], body["b"], body.get("duration")),
            "restore": lambda: s.restore_link(body["a"], body["b"]),
            "isolate": lambda: s.isolate(body["addr"], body.get("duration")),
            "rejoin": lambda: s.rejoin(body["addr"]),
            "move": lambda: s.move_node(body["addr"], body["x"], body["y"]),
            "wire": lambda: s.toggle_wire(body["a"], body["b"]),
            "unwire": s.clear_wires,
            "role": lambda: s.set_role(body["addr"], body["role"]),
            "traffic": lambda: s.set_traffic(bool(body["on"]), body.get("interval")),
        }
        if op not in ops:
            raise ActionError("操作 {} はありません".format(op))
        ops[op]()
        return {"snapshot": s.snapshot(), **self._payload(int(body.get("cursor", 0)))}

    def routes(self) -> dict:
        return {
            "/api/session": self.new_session, "/api/advance": self.advance,
            "/api/step": self.step, "/api/action": self.action,
        }


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        timeout = 30                            # 何も送ってこない接続はそのうち閉じる

        def log_message(self, fmt, *args):      # アクセスログは毎秒何本も出るので出さない
            pass

        def _local(self) -> bool:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host in _LOCAL_HOSTS:
                return True
            self._json(403, {"error": "手元の PC（localhost）から開いてください"})
            return False

        def _json(self, code: int, obj) -> None:
            data = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self._local():
                return
            url = urlparse(self.path)
            q = parse_qs(url.query)
            try:
                if url.path == "/api/meta":
                    self._json(200, {"presets": presets(), "roles": ROLES,
                                     "methods": [{"name": k, "label": v["label"]} for k, v in METHODS.items()]})
                elif url.path == "/api/node":
                    self._json(200, app.worker.call(lambda: app.session.node_detail(int(q["addr"][0]))))
                elif url.path == "/api/summary":
                    self._json(200, app.worker.call(lambda: app.session.summary()))
                else:
                    self._static(url.path)
            except (ActionError, KeyError, ValueError) as e:
                self._json(400, {"error": str(e)})

        def do_POST(self):
            if not self._local():
                return
            route = app.routes().get(urlparse(self.path).path)
            if route is None:
                self._json(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > _MAX_BODY:
                self._json(413, {"error": "too large"})
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                self._json(200, app.worker.call(lambda: route(body)))
            except (ActionError, KeyError, TypeError, ValueError) as e:
                self._json(400, {"error": str(e)})

        def _static(self, path: str) -> None:
            name = "index.html" if path == "/" else path.lstrip("/")
            full = os.path.normpath(os.path.join(STATIC, name))
            if not full.startswith(STATIC + os.sep) or not os.path.isfile(full):
                self._json(404, {"error": "not found"})
                return
            with open(full, "rb") as f:
                data = f.read()
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

    return Handler


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m sim.viz", description="シミュレータの可視化画面を開く")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true", help="既定のブラウザで開く")
    args = ap.parse_args(argv)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(App()))
    server.daemon_threads = True
    url = "http://127.0.0.1:{}/".format(args.port)
    print("可視化画面: {}  （止めるときは Ctrl+C）".format(url), flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
