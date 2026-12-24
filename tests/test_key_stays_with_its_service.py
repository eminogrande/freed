"""The router's API key (NURI_API_KEY) is only sent to the router's own address.

An address set for another service gets a key only when the config names the variable that holds it.
"""
from __future__ import annotations

import argparse
import json

import pytest

from fake_providers import FakeChat
from fakes import FakeRouter, say
from freehand import cli, connections, session, ui
from freehand.runtime import auth, providers
from freehand.runtime.agent import Agent

ROUTER, OTHER = "sk-router-made-up", "sk-other-made-up"
KEY = providers.Chat.api_key_env


@pytest.fixture()
def keys(monkeypatch):
    monkeypatch.setenv(KEY, ROUTER)
    monkeypatch.setenv("OTHER_API_KEY", OTHER)


def turn(tmp_path, **overrides):
    d = session.create(tmp_path, interactive=True, overrides=overrides)
    agent = Agent(d)
    agent.start()
    return d, agent.submit("hi")


@pytest.mark.parametrize("where", ["environment", "saved"])
def test_an_address_set_by_hand_is_not_sent_the_router_key(tmp_path, monkeypatch, where):
    if where == "environment":
        monkeypatch.setenv(KEY, ROUTER)
    else:
        auth.Store().set_api_key(KEY, ROUTER)
    srv = FakeChat([{"content": "ok"}])
    try:
        d, result = turn(tmp_path, api_base=srv.url)
    finally:
        srv.close()
    assert result == ("replied", "ok")                       # a local server that needs no key still answers
    assert "authorization" not in srv.headers[0] and ROUTER not in json.dumps(srv.headers)
    assert json.loads((d / "config.json").read_text())["api_key_env"] is None


def test_the_key_named_for_an_address_is_the_one_it_is_sent(tmp_path, keys):
    srv = FakeChat([{"content": "ok"}])
    try:
        turn(tmp_path, api_base=srv.url, api_key_env="OTHER_API_KEY")
    finally:
        srv.close()
    assert srv.headers[0]["authorization"] == f"Bearer {OTHER}"


def test_the_router_key_named_on_purpose_for_another_address_is_sent(tmp_path, keys):
    # e.g. a proxy in front of the router: the person said which key, so it is theirs to send
    srv = FakeChat([{"content": "ok"}])
    try:
        turn(tmp_path, api_base=srv.url, api_key_env=KEY)
    finally:
        srv.close()
    assert srv.headers[0]["authorization"] == f"Bearer {ROUTER}"


def test_the_routers_own_address_is_sent_its_key(tmp_path, keys, monkeypatch):
    srv = FakeRouter([[say("ok")]])
    monkeypatch.setattr(providers.Chat, "api_base", srv.url)
    try:
        d = session.create(tmp_path, interactive=True)
        cfg = json.loads((d / "config.json").read_text())
        assert cfg["api_base"] == srv.url and cfg["api_key_env"] == KEY
        agent = Agent(d)
        agent.start()
        assert agent.submit("hi") == ("replied", "ok")
    finally:
        srv.close()
    assert srv.headers[0]["Authorization"] == f"Bearer {ROUTER}"


def test_a_session_saved_by_an_older_version_without_a_key_name_does_not_fall_back_to_the_router_key(tmp_path, keys):
    srv = FakeChat([{"content": "ok"}])
    try:
        d = session.create(tmp_path, interactive=True, overrides={"api_base": srv.url})
        cfg = json.loads((d / "config.json").read_text())
        del cfg["api_key_env"]                               # the runtime's default used to stand in for it
        (d / "config.json").write_text(json.dumps(cfg))
        agent = Agent(d)
        agent.start()
        agent.submit("hi")
    finally:
        srv.close()
    assert "authorization" not in srv.headers[0]


def test_the_routers_own_address_keeps_its_own_key(tmp_path):
    prov = providers.get(providers.CHAT)
    for cfg in ({}, {"api_base": prov.api_base}, {"api_base": prov.api_base + "/"}):
        assert providers.key_env(cfg, prov) == KEY
    assert providers.key_env({"api_base": "https://gateway.example/v1"}, prov) is None
    assert providers.key_env({"api_base": "https://gateway.example/v1", "api_key_env": "GATEWAY_KEY"},
                             prov) == "GATEWAY_KEY"
    assert session.new_config(tmp_path, interactive=True)["api_key_env"] == KEY
    assert session.new_config(tmp_path, interactive=True,
                              overrides={"api_base": "https://gateway.example/v1"})["api_key_env"] is None


def test_a_rejected_request_that_carried_no_key_says_how_to_name_one(tmp_path, keys):
    srv = FakeChat([("error", 401, {"error": {"message": "missing bearer token"}})])
    try:
        _d, (status, said) = turn(tmp_path, api_base=srv.url)
    finally:
        srv.close()
    assert status == "error" and "none was sent" in said and "--api-key-env" in said
    assert KEY not in said and "did not accept" not in said


def test_a_rejected_router_key_says_which_variable_to_check(tmp_path, keys, monkeypatch):
    srv = FakeChat([("error", 401, {"error": {"message": "bad key"}})])
    monkeypatch.setattr(providers.Chat, "api_base", srv.url)
    try:
        _d, (status, said) = turn(tmp_path)
    finally:
        srv.close()
    assert status == "error" and "did not accept the API key" in said and f"Check the key in ${KEY}" in said


def test_listing_models_at_another_address_does_not_send_the_router_key(keys, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(auth, "list_models", lambda token, base, **kw: asked.append((token, base)) or [])
    session.save_setting("api_base", "https://models.example/v1")
    cli.cmd_models(argparse.Namespace(provider=None, sync=False))
    assert asked and asked[0] == (None, "https://models.example/v1")
    session.save_setting("api_key_env", "OTHER_API_KEY")
    cli.cmd_models(argparse.Namespace(provider=None, sync=False))
    assert asked[-1] == (OTHER, "https://models.example/v1")
    capsys.readouterr()


def test_listing_the_routers_models_sends_its_key(keys, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(auth, "list_models", lambda token, base, **kw: asked.append((token, base)) or [])
    assert cli.cmd_models(argparse.Namespace(provider=None, sync=False)) == 0
    assert asked == [(ROUTER, providers.Chat.api_base)]
    capsys.readouterr()


def test_a_saved_connection_to_another_address_does_not_borrow_the_router_key(tmp_path, keys):
    session.save_setting("connections", {"local": {"name": "Local", "config": {
        "api_base": "http://127.0.0.1:9/v1", "model": "some-model"}}})
    cfg = connections.picker_config("local", tmp_path)
    assert cfg["api_key_env"] is None
    status = connections.credential(cfg)
    assert status["variable"] == "" and not status["ready"]


@pytest.mark.parametrize("overrides, shown", [
    ({"api_base": "http://127.0.0.1:4000/v1"}, "http://127.0.0.1:4000/v1 · no API key"),
    ({"api_base": "http://127.0.0.1:4000/v1", "api_key_env": KEY}, f"http://127.0.0.1:4000/v1 · {KEY} in the environment"),
    ({}, f"{providers.Chat.api_base} · {KEY} in the environment"),
])
def test_the_banner_does_not_name_a_key_that_is_not_sent(tmp_path, keys, overrides, shown):
    agent = Agent(session.create(tmp_path, interactive=True, overrides=overrides))
    agent.start()
    assert ui.plan_text(agent) == shown


def test_a_key_typed_for_another_address_is_not_saved_over_the_router_key(keys):
    auth.Store().set_api_key(KEY, ROUTER)
    custom = {"api_base": "https://models.example/v1", "model": "some-model"}
    saved = connections.mutate({"operation": "save", "name": "Example", "key": OTHER, "config": custom})
    kept = auth.Store().api_keys()
    assert kept[KEY] == ROUTER                              # a connection of its own keeps a key of its own
    assert kept[f"FREEHAND_CONNECTION_{saved['id'].upper()}_API_KEY"] == OTHER
    # the settings in use have no name of their own to save it under: asked for, not borrowed from the router
    with pytest.raises(connections.WorkbenchError, match="Name the environment variable"):
        connections.mutate({"operation": "save", "id": "current", "name": "Current", "key": OTHER, "config": custom})
    assert auth.Store().api_keys()[KEY] == ROUTER


@pytest.mark.parametrize("source", ["saved", "environment"])
def test_key_whitespace_is_trimmed_for_requests(tmp_path, monkeypatch, source):
    value = "  " + OTHER + "\r\n"
    monkeypatch.delenv("OTHER_API_KEY", raising=False)
    if source == "saved":
        monkeypatch.setattr(auth.Store, "api_keys", lambda self: {"OTHER_API_KEY": value})
    else:
        monkeypatch.setenv("OTHER_API_KEY", value)
    srv = FakeChat([{"content": "ok"}])
    try:
        _, result = turn(tmp_path, api_base=srv.url, api_key_env="OTHER_API_KEY")
        assert result == ("replied", "ok")
        assert srv.headers[0]["authorization"] == f"Bearer {OTHER}"
    finally:
        srv.close()


def test_invalid_selected_key_is_not_echoed(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OTHER_API_KEY", OTHER + "\ninvalid")
    srv = FakeChat([])
    try:
        result = cli.main(["--api-base", srv.url, "--api-key-env", "OTHER_API_KEY", "-p", "hi"])
        output = capsys.readouterr()
        assert result != 0 and not srv.requests
        assert "OTHER_API_KEY" in output.err
        assert OTHER not in output.out + output.err and "Traceback" not in output.err
    finally:
        srv.close()


def test_an_invalid_unrelated_key_does_not_block_the_router(monkeypatch):
    monkeypatch.setenv("OTHER_API_KEY", OTHER + "\ninvalid")
    monkeypatch.setenv(KEY, ROUTER)
    assert session.credentials_problem({"provider": providers.CHAT}) is None


def test_model_discovery_rejects_an_invalid_selected_key(monkeypatch):
    monkeypatch.setenv("OTHER_API_KEY", OTHER + "\ninvalid")
    monkeypatch.setattr(auth, "list_models", lambda *args: pytest.fail("unexpected model list request"))
    with pytest.raises(auth.NeedLogin, match="OTHER_API_KEY") as error:
        ui._fetch_models({"provider": providers.CHAT, "api_key_env": "OTHER_API_KEY"})
    assert OTHER not in str(error.value)
