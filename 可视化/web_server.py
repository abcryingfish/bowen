"""主站静态页面及盘中信号同源接口；计算服务继续仅监听本机。"""
from __future__ import annotations

import argparse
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
from urllib.parse import urlsplit


WEB_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = WEB_ROOT.parent
API_PREFIX = "/api/intraday-signals"
ROUTES = {
    "/status": "GET", "/start": "POST", "/stop": "POST",
    "/market/start": "POST", "/market/stop": "POST", "/signals/selection": "POST",
    "/stocks/preview": "POST", "/stocks/selection": "POST",
}


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, *, directory=WEB_ROOT, intraday_port=8091):
        self.directory = str(directory)
        self.intraday_port = intraday_port
        super().__init__(address, WebHandler)


class WebHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=args[2].directory, **kwargs)

    def _can_control(self) -> bool:
        # 不信任转发头：局域网访问、外部域名和反向代理访问均只读。
        try:
            if not ipaddress.ip_address(self.client_address[0]).is_loopback:
                return False
        except ValueError:
            return False
        host = self.headers.get("Host", "")
        allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        origin = self.headers.get("Origin")
        return host in allowed and (not origin or origin == f"http://{host}")

    def _json(self, status, payload, *, head=False):
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not head:
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def _proxy(self, *, head=False):
        parsed = urlsplit(self.path)
        path = parsed.path[len(API_PREFIX):]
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
        if urlsplit(self.path).path.startswith(API_PREFIX + "/"):
            self._proxy()
        else:
            super().do_GET()

    def do_HEAD(self):
        if urlsplit(self.path).path.startswith(API_PREFIX + "/"):
            self._proxy(head=True)
        else:
            super().do_HEAD()

    def do_POST(self):
        if urlsplit(self.path).path.startswith(API_PREFIX + "/"):
            self._proxy()
        else:
            self._json(404, {"error": "接口不存在"})

    def end_headers(self):
        if not urlsplit(self.path).path.startswith(API_PREFIX + "/"):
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
    with WebServer((args.bind, args.port), intraday_port=args.intraday_port) as server:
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
