"""An API call must use the configured endpoint, not a redirect destination."""
from __future__ import annotations

import urllib.error
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest

from freehand.runtime import auth, providers
from test_runtime import reply, serve


@pytest.fixture(scope="module")
def api():
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            paths.append(self.path)
            if self.path == "/direct":
                reply(self, 200, {"ok": True})
                return
            self.send_response(int(self.path[1:]))
            self.send_header("Location", "/direct")
            self.end_headers()

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.do_GET()

    server, url = serve(Handler)
    try:
        yield url, paths
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("request_kind", ["get", "model"])
def test_api_requests_require_the_final_url(api, status, request_kind):
    url, paths = api
    agent = SimpleNamespace(cfg={}, user_agent="Freehand")

    def send(path):
        if request_kind == "get":
            return auth.get_json(url + path, timeout=2)
        return providers._post(agent, url + path, {}, {}, None)

    assert send("/direct") == {"ok": True}
    paths.clear()
    if request_kind == "model":
        with pytest.raises(providers.HTTPStatusError) as error:
            send(f"/{status}")
        assert error.value.status == status
        assert "final API address" in error.value.body
    else:
        with pytest.raises(urllib.error.HTTPError) as error:
            send(f"/{status}")
        assert error.value.code == status
        error.value.close()
    assert paths == [f"/{status}"]
