"""Streaming, usage reporting, retry boundaries and credentials, against fake servers."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler

import pytest

from fakes import FakeRouter, call, reply_chunks, say, load_runtime, make_session, meta, send_json, send_chunks
from test_runtime import serve


def test_requests_stream_and_the_last_chunk_carries_the_usage(tmp_path):
    srv = FakeRouter([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2
    assert all(r["stream"] is True and r["stream_options"] == {"include_usage": True} for r in srv.requests)
    assert meta(h)["auth"] == "none" and meta(h)["input_tokens"] == 2001 and meta(h)["cost_known"]


def test_stream_off_sends_one_plain_request(tmp_path):
    srv = FakeRouter([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, stream=False)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.requests[0]["stream"] is False and "stream_options" not in srv.requests[0]
    assert meta(h)["status"] == "done" and meta(h)["input_tokens"] == 1000


def test_usage_limit_is_not_retried(tmp_path):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            send_json(self, 429, {"error": {"code": "subscription_sharing_usage_limit_exceeded",
                                            "message": "usage limit"}}, {"Retry-After": "0"})

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        assert load_runtime(h).Agent(h).run() == 1
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 1
    m = meta(h)
    assert m["status"] == "error" and "HTTP 429" in m["finish_summary"] and "limit" in m["finish_summary"]


@pytest.mark.parametrize("code, retried", [("subscription_sharing_usage_unavailable", True),
                                           ("subscription_sharing_usage_limit_exceeded", False)])
def test_failure_inside_the_stream(tmp_path, code, retried):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            if len(hits) == 1:                       # an error inside a stream that answered HTTP 200
                send_chunks(self, [{"error": {"code": code, "message": "x"}}])
            else:
                send_chunks(self, reply_chunks([say("ok")], 1))

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        rc = mod.Agent(h).run()
    finally:
        server.shutdown()
        server.server_close()
    if retried:
        assert rc == 0 and len(hits) == 2 and meta(h)["status"] == "done"
    else:
        assert rc == 1 and len(hits) == 1 and meta(h)["status"] == "error"


def test_a_stream_that_ends_early_is_retried(tmp_path):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            chunks = reply_chunks([say("ok")], len(hits))
            send_chunks(self, chunks[:-3] if len(hits) == 1 else chunks)       # first stream ends before its last chunk

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 2 and meta(h)["model_calls"] == 1


def test_a_named_api_key_signs_requests(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_TEST_KEY", "key-1")
    srv = FakeRouter([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, api_key_env="FREEHAND_TEST_KEY", max_output_tokens=500)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.headers[0]["Authorization"] == "Bearer key-1" and srv.requests[0]["max_tokens"] == 500
    assert meta(h)["auth"] == "api_key"


def test_a_stream_without_content_type_is_read_as_a_stream(tmp_path):
    """Seen live behind a proxy (2026-10-11): 200, no Content-Type header, an SSE body."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            send_chunks(self, reply_chunks([say("ok")]), content_type=None)

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()
    assert meta(h)["status"] == "done" and meta(h)["model_calls"] == 1


def test_an_unreadable_response_is_retried_once_then_reported(tmp_path):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            data = b"<html>not json</html>"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, stream=False)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 1
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 2
    assert meta(h)["status"] == "error" and "could not be parsed" in meta(h)["finish_summary"]


def test_an_https_request_reaches_the_network_on_every_python():
    # Every request to a real service is HTTPS. A closed local port must give a connection error, not a failure of
    # the handler itself (Python 3.12 removed what it once passed on: every HTTPS call failed there).
    import socket
    import urllib.error
    from freehand.runtime import providers
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    opener = providers._abortable_opener(providers._SocketTracker(None))
    with pytest.raises(urllib.error.URLError) as failed:
        opener.open(f"https://127.0.0.1:{port}/v1/chat/completions", timeout=5)
    assert isinstance(failed.value.reason, ConnectionRefusedError)
