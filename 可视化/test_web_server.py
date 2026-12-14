from __future__ import annotations

from contextlib import contextmanager
import http.client
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

import pytest

from web_server import API_PREFIX, MODEL_UNLOCK_PATH, STATUS_PATH, WebServer


class Backend(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.calls.append(("GET", self.path, b""))
        self.reply({"count": 2, "market_collection_managed": True})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.server.calls.append(("POST", self.path, body))
        self.reply({"enabled": self.path.endswith("/start"), "message": "操作完成"})

    def reply(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


def request(server, path, method="GET", headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


@pytest.fixture
def servers(tmp_path):
    (tmp_path / "index.html").write_text("静态页面", encoding="utf-8")
    backend = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
    backend.calls = []
    with running(backend), running(WebServer(("127.0.0.1", 0), directory=tmp_path,
                                            intraday_port=backend.server_port)) as web:
        yield web, backend


def test_static_page_and_status_share_origin(servers):
    web, backend = servers
    status, headers, body = request(web, "/index.html")
    assert status == 200 and body.decode("utf-8") == "静态页面"
    assert headers["Cache-Control"] == "no-cache"
    status, headers, body = request(web, API_PREFIX + "/status")
    assert status == 200 and json.loads(body)["can_control"] is True
    assert headers["Cache-Control"] == "no-store"
    assert backend.calls[-1][:2] == ("GET", "/api/status")


def test_model_details_require_matching_password(servers, monkeypatch):
    web, backend = servers
    password = "test-fixture-password"
    monkeypatch.setattr("web_server.MODEL_PASSWORD_DIGEST", hashlib.sha256(password.encode()).hexdigest())

    def unlock(model, password):
        return request(web, MODEL_UNLOCK_PATH, "POST", body=json.dumps({"model": model, "password": password}))

    assert unlock("market-ep", "wrong")[0] == 403
    assert request(web, MODEL_UNLOCK_PATH, "POST", body=b"{}")[0] == 400
    assert unlock("../market-ep", password)[0] == 404
    status, headers, body = unlock("market-ep", password)
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert 'id="ep-chart"' in json.loads(body)["html"]
    assert not backend.calls
    monkeypatch.setattr("web_server.MODEL_PASSWORD_DIGEST", "")
    assert unlock("market-ep", password)[0] == 503


def test_status_date_query_is_forwarded(servers):
    web, backend = servers
    status, _, _ = request(web, API_PREFIX + "/status?day=2026-09-24")
    assert status == 200
    assert backend.calls[-1][:2] == ("GET", "/api/status?day=2026-09-24")


@pytest.mark.parametrize("headers,can_control", [({}, True), ({"Host": "bowenquant.yishida.online"}, False)])
def test_status_outside_api_prefix_preserves_history_and_permissions(servers, headers, can_control):
    web, backend = servers
    status, response_headers, body = request(web, STATUS_PATH + "?day=2026-09-24", headers=headers)
    assert status == 200 and json.loads(body)["can_control"] is can_control
    assert response_headers["Cache-Control"] == "no-store"
    assert backend.calls[-1][:2] == ("GET", "/api/status?day=2026-09-24")
    status, response_headers, body = request(web, STATUS_PATH, "HEAD", headers)
    assert status == 200 and body == b""
    assert response_headers["Cache-Control"] == "no-store"
    before = len(backend.calls)
    assert request(web, STATUS_PATH, "POST", headers, b"{}")[0] == 404
    assert request(web, "/intraday-signals/start", "POST", headers, b"{}")[0] == 404
    assert len(backend.calls) == before


def test_external_viewer_can_read_but_cannot_control(servers):
    web, backend = servers
    headers = {"Host": "signals.example", "Origin": "https://signals.example",
               "X-Forwarded-For": "127.0.0.1"}
    status, _, body = request(web, API_PREFIX + "/status", headers=headers)
    assert status == 200 and json.loads(body)["can_control"] is False
    before = len(backend.calls)
    for action in ("/start", "/stop", "/market/start", "/market/stop", "/signals/selection", "/stocks/preview", "/stocks/selection"):
        assert request(web, API_PREFIX + action, "POST", headers=headers)[0] == 403
    assert len(backend.calls) == before


@pytest.mark.parametrize("action", ["/start", "/stop", "/market/start", "/market/stop", "/signals/selection", "/stocks/preview", "/stocks/selection"])
def test_local_actions_forward_exact_body(servers, action):
    web, backend = servers
    payload = json.dumps({"signals": ["total_buy_signal"]}).encode()
    headers = {"Origin": f"http://127.0.0.1:{web.server_port}", "Content-Type": "application/json"}
    assert request(web, API_PREFIX + action, "POST", headers, payload)[0] == 200
    assert backend.calls[-1] == ("POST", "/api" + action, payload)


def test_reject_foreign_origin_unknown_routes_and_large_body(servers):
    web, backend = servers
    assert request(web, API_PREFIX + "/start", "POST", {"Origin": "https://unrelated.example"})[0] == 403
    assert request(web, API_PREFIX + "/start")[0] == 405
    assert request(web, API_PREFIX + "/../../api/start", "POST")[0] == 404
    assert request(web, "/api/start", "POST")[0] == 404
    assert request(web, API_PREFIX + "/signals/selection", "POST", body=b"x" * 4097)[0] == 400
    assert backend.calls == []


def test_unavailable_backend_does_not_break_static_site(tmp_path):
    (tmp_path / "index.html").write_text("still available", encoding="utf-8")
    with running(WebServer(("127.0.0.1", 0), directory=tmp_path, intraday_port=0)) as web:
        status, _, body = request(web, API_PREFIX + "/status")
        assert status == 503 and "error" in json.loads(body)
        assert request(web, STATUS_PATH)[0] == 503
        assert request(web, "/index.html")[0] == 200


def test_pool_payload_has_its_own_bounded_size_limit(servers):
    web, backend = servers
    payload = json.dumps({"mode": "custom", "text": "000001 " * 1000}).encode()
    assert request(web, API_PREFIX + "/stocks/preview", "POST", body=payload)[0] == 200
    assert backend.calls[-1] == ("POST", "/api/stocks/preview", payload)
    assert request(web, API_PREFIX + "/stocks/selection", "POST", body=b"x" * 262145)[0] == 400
