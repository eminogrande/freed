"""A resumed session given --model gets the new model's context window for this run only (upstream 8c4ca37, 217ec77)."""
from __future__ import annotations

import json

from freed import cli, session

BIG = "resume-window-big"
SMALL = "resume-window-small"


def windows(monkeypatch, big=1_000_000, small=272_000):
    monkeypatch.setattr(session, "context_window", lambda model, **_: {BIG: big, SMALL: small}.get(model))


def test_a_new_model_brings_its_own_window_and_output_limit(monkeypatch):
    windows(monkeypatch)
    config = {"model": BIG, "context_window": 1_000_000, "max_output_tokens": 1, "reasoning_effort": "low"}
    session.apply_run_overrides(config, {"model": SMALL})
    assert config["model"] == SMALL and config["context_window"] == 272_000


def test_repeating_the_saved_model_keeps_the_sessions_settings(monkeypatch):
    windows(monkeypatch)
    config = {"model": SMALL, "context_window": 1, "max_output_tokens": 1, "reasoning_effort": "high"}
    session.apply_run_overrides(config, {"model": SMALL})
    assert config["context_window"] == 1 and config["max_output_tokens"] == 1
    assert config["reasoning_effort"] == "high"


def test_an_explicit_effort_is_not_refitted_but_an_inherited_one_follows_the_model(monkeypatch):
    windows(monkeypatch)
    config = {"model": BIG, "reasoning_effort": "high"}
    session.apply_run_overrides(config, {"model": SMALL, "reasoning_effort": "low"})
    assert config["reasoning_effort"] == "low"


def test_headless_resume_with_model_uses_the_new_window_for_this_run_only(tmp_path, isolated_home, monkeypatch):
    from fakes import FakeRouter, say

    windows(monkeypatch)
    monkeypatch.chdir(tmp_path)
    d = session.create(tmp_path, interactive=False, overrides={"model": BIG})
    saved = json.loads((d / "config.json").read_text())
    srv = FakeRouter([[say("ok")]])
    (d / "config.json").write_text(json.dumps({**saved, "context_window": 1, "max_output_tokens": 1,
                                                 "api_base": srv.url, "api_key_env": None}))
    seen = {}
    original = session.credentials_problem

    def capture(cfg):
        seen.update(context_window=cfg.get("context_window"), model=cfg.get("model"))
        return original(cfg)

    monkeypatch.setattr(session, "credentials_problem", capture)
    try:
        assert cli.main(["-c", "-p", "hi", "--resume", d.name, "--model", SMALL]) == 0
    finally:
        srv.close()
    assert seen == {"context_window": 272_000, "model": SMALL}
    assert srv.requests[0]["model"] == SMALL
    after = json.loads((d / "config.json").read_text())
    assert after["model"] == BIG   # for this run only, not saved as the default
