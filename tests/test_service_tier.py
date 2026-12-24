"""Explicit Responses tiers survive configuration without changing authentication or effort."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler

import pytest

from fakes import FakeResponses, load_runtime, make_session, meta, say, send_json
from freehand.runtime import providers
from test_provider_conformance import _dummy_agent
from test_runtime import serve


@pytest.mark.parametrize("tier", [None, "auto", "default", "priority", "flex", "fast", "scale",
                                 "ultrafast", "future-tier"])
def test_responses_tier_is_explicit_and_independent(tier):
    agent = _dummy_agent("custom-model", effort="high")
    agent.cfg.update(stream=False, max_output_tokens=123, request_extra={"service_tier": "ignored"})
    original = providers.Responses().body(agent)
    assert "service_tier" not in original
    agent.cfg["service_tier"] = tier
    body = providers.Responses().body(agent)
    assert body == (original if tier is None else {**original, "service_tier": tier})
    assert body["model"] == "custom-model" and body["reasoning"] == {"effort": "high"}
    assert body["store"] is False and body["stream"] is False and body["max_output_tokens"] == 123


def test_other_providers_do_not_take_the_responses_tier():
    agent = _dummy_agent("claude-opus-5-5")
    chat, anthropic = providers.Chat().body(agent), providers.Anthropic().params(agent)
    agent.cfg["service_tier"] = "priority"
    assert providers.Chat().body(agent) == chat
    assert providers.Anthropic().params(agent) == anthropic


@pytest.mark.parametrize("tier", [None, "priority"])
def test_tier_reaches_the_wire(tmp_path, monkeypatch, tier):
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, auth="api_key", service_tier=tier, reasoning_effort="high",
                         stream=False, max_output_tokens=123, api_key_env="OPENAI_API_KEY")
        mod = load_runtime(h)
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-api-key")
        agent = mod.Agent(h)
        agent.start()
        assert agent.submit("hello") == ("replied", "ok")
    finally:
        srv.close()
    assert len(srv.requests) == 1
    body = srv.requests[0]
    assert ("service_tier" in body) is (tier is not None)
    if tier is not None:
        assert body["service_tier"] == tier
    assert body["reasoning"] == {"effort": "high"} and body["model"] == "fake"
    assert body["max_output_tokens"] == 123 and body["stream"] is False
    assert body["store"] is False and agent.meta["auth"] == "api_key"


def test_rejected_tier_does_not_retry_or_downgrade(tmp_path, monkeypatch):
    requests, headers = [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            headers.append(self.headers["Authorization"])
            send_json(self, 400, {"error": {"type": "invalid_request_error", "param": "service_tier",
                                           "message": "service_tier priority is not supported"}})

    srv, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, auth="api_key", service_tier="priority", api_key_env="OPENAI_API_KEY")
        mod = load_runtime(h)
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-api-key")
        assert mod.Agent(h).run() != 0
    finally:
        srv.shutdown()
        srv.server_close()
    assert len(requests) == 1 and requests[0]["service_tier"] == "priority"
    assert headers == ["Bearer fixture-api-key"]
    assert json.loads((h / "config.json").read_text())["service_tier"] == "priority"
    assert "service_tier priority is not supported" in meta(h)["finish_summary"]
