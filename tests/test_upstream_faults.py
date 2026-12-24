"""Faulty upstream replies: a reply that is not a finished response is retried, never kept, and what a transcript
cannot send (e.g. left by such a reply in an older session) stays out of the request."""
from __future__ import annotations

import json

from fake_providers import _Server
from fakes import load_runtime, make_session, meta, send_json, transcript


def fast(h):
    mod = load_runtime(h)
    mod.RETRY_DELAY_S = 0.01
    return mod


def chat_session(tmp_path, url, monkeypatch):
    monkeypatch.setenv("FH_CHAT_KEY", "k")
    return make_session(tmp_path, url, provider="openai-chat", api_base=url + "/v1", api_key_env="FH_CHAT_KEY",
                        model="some-model")


def test_chat_json_replies_that_are_not_finished_are_retried(tmp_path, monkeypatch):
    done = {"model": "m", "usage": {"prompt_tokens": 10, "completion_tokens": 2}, "choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}]}
    replies = [{"error": "upstream timed out"},
               {"model": "m", "choices": [{"index": 0, "finish_reason": None,
                                           "message": {"role": "assistant", "content": "partial"}}]},
               {"model": "m", "choices": []},
               done]
    srv = _Server(lambda handler, k, body: send_json(handler, 200, replies[k]))
    try:
        h = chat_session(tmp_path, srv.url, monkeypatch)
        assert fast(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 4 and meta(h)["status"] == "done"
    assert not any("partial" in json.dumps(i) for i in transcript(h))


def test_chat_requests_leave_out_empty_assistant_messages(tmp_path, monkeypatch):
    h = chat_session(tmp_path, "http://127.0.0.1:9", monkeypatch)
    agent = load_runtime(h).Agent(h)
    agent.start()
    agent.items = [{"role": "user", "content": "task"},
                   {"role": "assistant", "content": None, "reasoning_content": "cut off"},
                   {"role": "assistant", "content": ""},
                   {"role": "assistant", "content": "ok"},
                   {"role": "user", "content": "continue"}]
    sent = agent.provider.body(agent)["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert sent[2]["content"] == "ok"
