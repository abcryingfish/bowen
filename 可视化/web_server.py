"""主站静态页面及盘中信号同源接口；计算服务继续仅监听本机。"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


WEB_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = WEB_ROOT.parent
API_PREFIX = "/api/intraday-signals"
# 外网站点可能将 /api/ 整体交给 8000；只读状态跟随页面走 8086。
STATUS_PATH = "/intraday-signals/status"
MODEL_UNLOCK_PATH = "/quant-models/unlock"
IKA_NOTES_PREFIX = "/ika-notes/"
MODEL_VIEWS = {"market-ep": PROJECT_ROOT / "量化模型详情" / "market-ep.html"}
# Keep the local model password digest outside the static web root and Git.
MODEL_PASSWORD_FILE = PROJECT_ROOT / ".model-password.sha256"
try:
    MODEL_PASSWORD_DIGEST = MODEL_PASSWORD_FILE.read_text(encoding="ascii").strip()
except (OSError, UnicodeError):
    MODEL_PASSWORD_DIGEST = ""
ROUTES = {
    "/status": "GET", "/start": "POST", "/stop": "POST",
    "/market/start": "POST", "/market/stop": "POST", "/signals/selection": "POST",
    "/stocks/preview": "POST", "/stocks/selection": "POST",
}


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, *, directory=WEB_ROOT, intraday_port=8091, handler=None, notes_origin_port=None):
        self.directory = str(directory)
        self.intraday_port = intraday_port
        self.notes_origin_port = notes_origin_port
        super().__init__(address, handler or WebHandler)


class WebHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=args[2].directory, **kwargs)

    def _can_control(self, *, origin_port=None) -> bool:
        # 不信任转发头：局域网访问、外部域名和反向代理访问均只读。
        try:
            if not ipaddress.ip_address(self.client_address[0]).is_loopback:
                return False
        except ValueError:
            return False
        host = self.headers.get("Host", "")
        allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        origin = self.headers.get("Origin")
        if host not in allowed:
            return False
        if not origin or origin == f"http://{host}":
            return True
        return origin_port is not None and origin == f"http://{host.split(':', 1)[0]}:{origin_port}"

    def _json(self, status, payload, *, head=False, headers=None):
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if not head:
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def _proxy(self, *, head=False):
        parsed = urlsplit(self.path)
        path = "/status" if parsed.path == STATUS_PATH else parsed.path[len(API_PREFIX):]
        method = "GET" if head else self.command
        if path not in ROUTES:
            self._json(404, {"error": "盘中信号接口不存在"}, head=head)
            return
        if method != ROUTES[path]:
            self._json(405, {"error": "请求方法不支持"}, head=head)
            return
        if method == "POST" and not self._can_control():
            self._json(403, {"error": "当前为只读访问，请在服务器本机控制采集和计算"})
            return
        body = None
        if method == "POST":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                limit = 262144 if path in ("/stocks/preview", "/stocks/selection") else 4096
                if not 0 <= length <= limit or self.headers.get("Transfer-Encoding"):
                    raise ValueError
                self.connection.settimeout(10)
                body = self.rfile.read(length)
                if len(body) != length:
                    raise ValueError
            except (ValueError, OSError):
                self._json(400, {"error": "请求内容无效或过大"})
                return
        connection = http.client.HTTPConnection("127.0.0.1", self.server.intraday_port, timeout=10)
        try:
            # 固定本机上游和明确路由，不转发访客 Host、Origin 或任意目标地址。
            connection.request(method, "/api" + path + ("?" + parsed.query if parsed.query else ""), body=body,
                               headers={"Content-Type": "application/json"} if body is not None else {})
            response = connection.getresponse()
            payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("invalid upstream payload")
            if path == "/status" and response.status == 200:
                payload["can_control"] = self._can_control()
            self._json(response.status, payload, head=head)
        except (OSError, ValueError, http.client.HTTPException):
            self._json(503, {"error": "盘中计算服务暂不可用，请在服务器启动盘中信号服务"}, head=head)
        finally:
            connection.close()

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/ths-881/curves", "/ths-secondary/curves"):
            from ths_secondary_curve import sector_curves
            params = parse_qs(urlsplit(self.path).query)
            try:
                result = sector_curves(
                    *(params.get(key, [""])[0] for key in ("stock", "interval", "from", "to")),
                    prefix="881" if path == "/ths-881/curves" else "884",
                )
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except (OSError, KeyError, RuntimeError) as exc:
                self._json(503, {"error": f"读取同花顺板块成分失败：{exc}"})
            else:
                self._json(200, result)
        elif path.startswith(IKA_NOTES_PREFIX):
            from ika_notes import serve
            serve(self)
        elif path == STATUS_PATH or path.startswith(API_PREFIX + "/"):
            self._proxy()
        else:
            super().do_GET()

    def do_HEAD(self):
        path = urlsplit(self.path).path
        if path.startswith(IKA_NOTES_PREFIX):
            from ika_notes import serve
            serve(self)
        elif path == STATUS_PATH or path.startswith(API_PREFIX + "/"):
            self._proxy(head=True)
        else:
            super().do_HEAD()

    def _unlock_model(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096 or self.headers.get("Transfer-Encoding"):
                raise ValueError
            self.connection.settimeout(10)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict) or not all(isinstance(payload.get(key), str) for key in ("model", "password")):
                raise ValueError
            digest = hashlib.sha256(payload["password"].encode("utf-8")).hexdigest()
        except (ValueError, OSError, RecursionError):
            self._json(400, {"error": "解锁请求无效"})
            return
        if len(MODEL_PASSWORD_DIGEST) != 64:
            self._json(503, {"error": "本机尚未正确配置模型密码，请查看项目 README.md"})
            return
        if not hmac.compare_digest(digest, MODEL_PASSWORD_DIGEST):
            self._json(403, {"error": "密码错误，请重新输入"})
            return
        view = MODEL_VIEWS.get(payload["model"])
        if view is None:
            self._json(404, {"error": "模型不存在"})
            return
        try:
            html = view.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            self._json(503, {"error": "模型详情暂时无法读取"})
            return
        self._json(200, {"html": html})

    def do_POST(self):
        path = urlsplit(self.path).path
        if path.startswith(IKA_NOTES_PREFIX):
            from ika_notes import serve
            serve(self)
        elif path in ("/local-research/chat", "/local-research/model-test"):
            from local_research_chat import answer_chat, verify_model
            if path.endswith("/model-test") and not self._can_control():
                self._json(403, {"error": "请在本机 8086 页面添加模型配置"})
                return
            if self.headers.get_content_type() != "application/json" or self.headers.get("Sec-Fetch-Site") == "cross-site":
                self._json(403, {"error": "请从本站助手发送消息"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 131072 or self.headers.get("Transfer-Encoding"):
                    raise ValueError("消息过长或请求格式无效")
                self.connection.settimeout(12)
                payload = json.loads(self.rfile.read(length))
                answer = verify_model(payload) if path.endswith("/model-test") else answer_chat(payload, self.server.intraday_port)
            except (ValueError, UnicodeError, RecursionError) as exc:
                self._json(400, {"error": str(exc) or "消息格式无效"})
            except (OSError, RuntimeError, http.client.HTTPException) as exc:
                self._json(503, {"error": str(exc) or "本地助手暂时无法回复"})
            else:
                self._json(200, answer)
        elif path == MODEL_UNLOCK_PATH:
            self._unlock_model()
        elif path.startswith(API_PREFIX + "/"):
            self._proxy()
        else:
            self._json(404, {"error": "接口不存在"})

    def do_OPTIONS(self):
        if urlsplit(self.path).path.startswith(IKA_NOTES_PREFIX):
            from ika_notes import serve
            serve(self)
        else:
            self.send_error(501, "Unsupported method")

    def end_headers(self):
        path = urlsplit(self.path).path
        if path not in (STATUS_PATH, MODEL_UNLOCK_PATH) and not path.startswith((API_PREFIX + "/", IKA_NOTES_PREFIX)):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, format, *args):
        if len(args) > 1 and str(args[1]) in {"200", "304"}:
            return
        super().log_message(format, *args)


def intraday_ready(port):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/api/status")
        response = connection.getresponse()
        payload = json.loads(response.read())
        return response.status == 200 and isinstance(payload, dict) and "market_collection_managed" in payload
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def ensure_intraday_service(port):
    if intraday_ready(port):
        return
    log_dir = PROJECT_ROOT / "outputs" / "intraday_signal_web"
    log_dir.mkdir(parents=True, exist_ok=True)
    with (log_dir / "backend_stdout.log").open("ab") as out, (log_dir / "backend_stderr.log").open("ab") as err:
        child = subprocess.Popen(
            [sys.executable, "-u", str(PROJECT_ROOT / "实盘环境/实时因子/盘中信号网页服务.py"), "--port", str(port)],
            cwd=PROJECT_ROOT, stdout=out, stderr=err,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    for _ in range(40):
        if intraday_ready(port):
            return
        if child.poll() is not None:
            break
        time.sleep(0.25)
    print("[WARN] 盘中计算服务尚未就绪，其他页面继续提供服务；详情见 outputs/intraday_signal_web/backend_stderr.log", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8086)
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--intraday-port", type=int, default=8091)
    parser.add_argument("--no-start-intraday", action="store_true")
    parser.add_argument("--ika-notes-from-port", type=int, help="允许另一个本机主站端口使用笔记接口")
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args()
    page_url = f"http://127.0.0.1:{args.port}/盘中信号/index.html"
    if args.open_browser:
        connection = http.client.HTTPConnection("127.0.0.1", args.port, timeout=3)
        try:
            connection.request("GET", API_PREFIX + "/status")
            response = connection.getresponse()
            payload = json.loads(response.read())
            if response.status == 200 and isinstance(payload, dict) and "can_control" in payload:
                webbrowser.open(page_url)
                return
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            connection.close()
    # 先绑定主站端口，避免重复启动主站时误启动后台任务。
    with WebServer((args.bind, args.port), intraday_port=args.intraday_port,
                   notes_origin_port=args.ika_notes_from_port) as server:
        if not args.no_start_intraday:
            ensure_intraday_service(args.intraday_port)
        print(f"[READY] http://127.0.0.1:{server.server_port}/盘中信号/index.html", flush=True)
        if args.open_browser:
            webbrowser.open(page_url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        # 主站退出不关闭既有行情与计算任务，重启主站后可重新连接。


if __name__ == "__main__":
    main()
