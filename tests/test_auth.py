"""The credential store keeps API keys only, and the model lists of both API shapes are read."""
from __future__ import annotations

import stat

from freehand.runtime import auth


def test_list_models_shows_only_listed_models_and_reads_api_key_lists(monkeypatch):
    monkeypatch.setattr(auth, "get_json", lambda url, token=None, timeout=5: {"models": [
        {"slug": "gpt-6.1-sol", "display_name": "GPT-6.1 Sol", "visibility": "list"},
        {"slug": "gpt-hidden", "display_name": "Hidden", "visibility": "hidden"}, {"slug": "gpt-x"}]})
    assert auth.list_models("t", "https://example.invalid/v1") == [
        {"slug": "gpt-6.1-sol", "name": "GPT-6.1 Sol"}, {"slug": "gpt-x", "name": "gpt-x"}]
    monkeypatch.setattr(auth, "get_json",
                        lambda url, token=None, timeout=5: {"data": [{"id": "gpt-x"}, {"object": "model"}]})
    assert auth.list_models("sk-test", "https://example.invalid/v1") == [{"slug": "gpt-x", "name": "gpt-x"}]


def test_an_older_auth_json_with_a_saved_account_yields_only_its_api_keys(tmp_path):
    import json
    (tmp_path / "auth.json").write_text(json.dumps({
        "active": "user-1", "accounts": {"user-1": {"refresh_token": "fixture-old", "access_token": "fixture-old"}},
        "api_keys": {"OPENAI_API_KEY": "sk-fixture", "EMPTY": ""}}))
    store = auth.Store(tmp_path)
    assert store.api_keys() == {"OPENAI_API_KEY": "sk-fixture"}
    assert store.set_api_key("OPENAI_API_KEY", None) is True
    assert json.loads(store.path.read_text())["accounts"]["user-1"]["refresh_token"] == "fixture-old"


def test_the_home_is_private_to_its_owner_even_if_an_older_version_left_it_open(tmp_path, monkeypatch):
    fresh = tmp_path / "fresh"
    monkeypatch.setenv("FREEHAND_HOME", str(fresh))
    assert auth.home() == fresh
    assert stat.S_IMODE(fresh.stat().st_mode) == 0o700
    old = tmp_path / "old"
    old.mkdir(mode=0o755)
    old.chmod(0o755)
    monkeypatch.setenv("FREEHAND_HOME", str(old))
    auth.home()
    assert stat.S_IMODE(old.stat().st_mode) == 0o700
