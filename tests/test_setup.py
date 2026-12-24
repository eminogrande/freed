"""Getting set up and scripting: settings that cannot be read, credentials (none, saved keys), headless sessions."""
from __future__ import annotations

import io
import json
import stat
import sys

import pytest

from fakes import FakeRouter, call, meta, say, user_texts
from freehand import cli, session
from freehand.runtime import auth, providers


# ---- settings ------------------------------------------------------------------------------------------------------ #
def test_settings_that_are_not_valid_json_stop_the_command_line_and_are_never_written_over(isolated_home, capsys):
    isolated_home.mkdir(parents=True)
    broken = '{"model": "gpt-6-astra", "gateway": {"api_base": "http://127.0.0.1:4000/v1"},\n "theme": "dark",}\n'
    (isolated_home / "config.json").write_text(broken)

    assert cli.main(["sessions"]) == 2
    err = capsys.readouterr().err
    assert "config.json is not valid JSON (line 2, column " in err and "Fix it" in err
    with pytest.raises(session.SettingsError):
        session.save_setting("theme", "light")          # e.g. /theme in a session that was already open
    assert (isolated_home / "config.json").read_text() == broken
    assert session.load_settings() == {}


def test_settings_must_be_a_json_object(isolated_home, capsys):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.json").write_text('["model"]\n')
    assert cli.main(["status"]) == 2
    assert "must hold a JSON object" in capsys.readouterr().err


def test_a_setting_is_saved_next_to_the_others(isolated_home):
    session.save_setting("model", "gpt-6-astra")
    session.save_setting("theme", "light")
    assert json.loads((isolated_home / "config.json").read_text()) == {"model": "gpt-6-astra", "theme": "light"}
    names = sorted(p.name for p in isolated_home.iterdir())
    assert "config.json" in names and not any(n.endswith(".tmp") for n in names)   # no temporary file is left


# ---- credentials --------------------------------------------------------------------------------------------------- #
def test_print_mode_without_credentials_says_how_to_get_them_and_sends_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("NURI_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["-p", "say hi"]) == 2
    err = capsys.readouterr().err
    assert "freehand login" in err and "NURI_API_KEY" in err
    assert not list(session.sessions_dir().iterdir())                         # no session is left behind


def test_a_gateway_or_a_local_server_needs_no_credentials():
    assert session.credentials_problem({"provider": "openai-chat", "api_base": "http://127.0.0.1:11434/v1"}) is None
    assert session.credentials_problem({"provider": "openai-chat", "auth": "none"}) is None
    assert "freehand login" in session.credentials_problem({"provider": "openai-chat"})


def test_a_saved_api_key_signs_requests_and_is_never_printed(tmp_path, monkeypatch, capsys, isolated_home):
    env = providers.Chat.api_key_env
    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-saved-key\n"))
    assert cli.main(["login"]) == 0
    assert stat.S_IMODE((isolated_home / "auth.json").stat().st_mode) == 0o600
    assert providers.api_key(env) == "sk-saved-key"
    assert session.credentials_problem({"provider": "openai-chat"}) is None
    assert cli.main(["status"]) == 0
    out = capsys.readouterr()
    assert f"API key {env}: saved" in out.out and "sk-saved-key" not in out.out + out.err

    srv = FakeRouter([[say("hi")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("api_key_env", env)                 # named: another address is not sent it otherwise
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "say hi"]) == 0
        assert srv.headers[0]["Authorization"] == "Bearer sk-saved-key"
        monkeypatch.setenv(env, "sk-from-env")                              # the environment comes first
        assert cli.main(["-p", "say hi"]) == 0
        assert srv.headers[1]["Authorization"] == "Bearer sk-from-env"
    finally:
        srv.close()

    assert cli.main(["logout"]) == 0 and "Removed" in capsys.readouterr().out
    assert auth.Store().api_keys() == {}


def test_the_router_key_makes_new_sessions_use_the_router(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("NURI_API_KEY", raising=False)
    session.save_setting("provider", "openai-chat")
    session.save_setting("api_base", "http://127.0.0.1:4000/v1")           # an address of the person's own
    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-router\n"))
    assert cli.main(["login", "--default"]) == 0
    assert "New sessions use Router" in capsys.readouterr().out
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["provider"] == "openai-chat" and cfg["api_base"] == providers.Chat.api_base
    assert cfg["api_key_env"] == providers.Chat.api_key_env and cfg["model"] == session.DEFAULT_MODEL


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


def test_a_key_for_another_service_is_saved_under_the_name_config_json_uses(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("gw-key\n"))
    assert cli.main(["login", "--key-env", "GATEWAY_API_KEY"]) == 0
    assert providers.api_key("GATEWAY_API_KEY") == "gw-key"
    assert '"api_key_env": "GATEWAY_API_KEY"' in capsys.readouterr().out
    assert cli.main(["logout", "--key-env", "GATEWAY_API_KEY"]) == 0 and providers.api_key("GATEWAY_API_KEY") is None


def test_without_a_task_nothing_starts_and_the_headless_form_is_named(tmp_path, monkeypatch, capsys):
    """There is no interactive terminal interface any more: a task is given with -p."""
    import importlib.util
    monkeypatch.chdir(tmp_path)
    for argv in ([], ["-c"], ["--resume", "abc"]):
        assert cli.main(argv) == 2
    err = capsys.readouterr().err
    assert "headless only" in err and 'freehand -p "<task>"' in err
    assert not session.sessions_dir().exists()           # nothing was started
    assert [importlib.util.find_spec(f"freehand.{m}") for m in ("tui", "style", "terminal_theme")] == [None] * 3


# ---- what the first message carries -------------------------------------------------------------------------------- #
def test_the_persons_own_instructions_come_before_the_projects(tmp_path, isolated_home):
    (tmp_path / "AGENTS.md").write_text("project rules")
    plain = session.context_block(tmp_path)
    assert "user_instructions" not in plain and "<skills>" not in plain       # nothing there, nothing added
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "AGENTS.md").write_text("always answer in French\n")
    block = session.context_block(tmp_path)
    mine = isolated_home / "AGENTS.md"
    assert f'<user_instructions path="{mine}">\nalways answer in French\n</user_instructions>' in block
    assert block.index("always answer in French") < block.index("project rules")
    assert "always answer in French" in session.context_block(tmp_path, project=False)   # theirs, whatever the folder


def test_skills_are_named_with_their_description_and_the_projects_only_in_a_trusted_folder(
        tmp_path, isolated_home, capsys, monkeypatch):
    mine = isolated_home / "skills" / "release"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("---\nname: release\ndescription: >\n  Cut a release:\n  tag, build, publish.\n"
                                   "---\n# Steps\n")
    theirs = tmp_path / ".agents" / "skills" / "db-migrations"
    theirs.mkdir(parents=True)
    (theirs / "SKILL.md").write_text('---\ndescription: "Write and test a schema migration"\n---\nbody\n')
    (tmp_path / ".agents" / "skills" / "not-a-skill").mkdir()

    found = session.skills(tmp_path)
    assert [(s["name"], s["description"]) for s in found] == [
        ("release", "Cut a release: tag, build, publish."), ("db-migrations", "Write and test a schema migration")]
    block = session.context_block(tmp_path)
    assert f"- release: Cut a release: tag, build, publish. ({mine / 'SKILL.md'})" in block
    assert f"- db-migrations: Write and test a schema migration ({theirs / 'SKILL.md'})" in block
    assert "# Steps" not in block                                             # the model reads a skill when it wants it
    untrusted = session.context_block(tmp_path, project=False)
    assert "release" in untrusted and "db-migrations" not in untrusted

    monkeypatch.chdir(tmp_path)
    assert cli.main(["skills"]) == 0
    out = capsys.readouterr().out
    assert "release" in out and "db-migrations" not in out                    # undecided folder: project skills omitted
    session.set_trust(tmp_path, True)
    assert cli.main(["skills"]) == 0
    out = capsys.readouterr().out
    assert "release" in out and "db-migrations" in out and str(theirs / "SKILL.md") in out


# ---- headless ------------------------------------------------------------------------------------------------------ #
def test_print_mode_expands_slash_commands_that_are_messages(tmp_path, monkeypatch):
    (auth.home() / "commands").mkdir(parents=True)
    (auth.home() / "commands" / "fix-issue.md").write_text("Fix issue $ARGUMENTS, with a test.")
    work = tmp_path / "work"
    (work / ".freehand" / "commands").mkdir(parents=True)
    (work / ".freehand" / "commands" / "theirs.md").write_text("The project's own way.")
    srv = FakeRouter([[say("one")], [say("two")], [say("three")], [say("four")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(work)
        assert cli.main(["-p", "/fix-issue 42"]) == 0                     # a new session's task
        assert cli.main(["-c", "-p", "/review"]) == 0                     # a message to an earlier session
        assert cli.main(["-c", "-p", "/theirs"]) == 0                     # undecided folder: its commands stay out
        assert cli.main(["-c", "-p", "/fix-issue"]) == 0                  # without arguments
    finally:
        srv.close()
    users = user_texts(srv.requests[3]["messages"])
    assert users[0].endswith("\n\nFix issue 42, with a test.\n") and "/fix-issue" not in users[0]
    assert "Do not change any file." in users[1] and not users[1].startswith("/review")
    assert users[2] == "/theirs"
    assert users[3].startswith("Fix issue ")


def test_print_mode_uses_a_trusted_projects_commands(tmp_path, monkeypatch):
    (tmp_path / ".freehand" / "commands").mkdir(parents=True)
    (tmp_path / ".freehand" / "commands" / "theirs.md").write_text("The project's own way.")
    session.set_trust(tmp_path, True)
    srv = FakeRouter([[say("done")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "/theirs now"]) == 0
    finally:
        srv.close()
    assert user_texts(srv.requests[0]["messages"])[-1].endswith("The project's own way.\n\nnow\n")


def test_print_mode_continues_the_last_session_of_the_directory(tmp_path, monkeypatch, capsys):
    srv = FakeRouter([[say("first done")], [say("The second answer.")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first task"]) == 0
        assert cli.main(["-c", "--model", "other-model", "-p", "and now this"]) == 0
    finally:
        srv.close()
    assert capsys.readouterr().out == "first done\nThe second answer.\n"
    users = user_texts(srv.requests[1]["messages"])
    assert users[0].endswith("first task\n") and users[1] == "and now this"
    assert srv.requests[1]["model"] == "other-model"
    found = session.for_cwd(tmp_path, interactive_only=False)
    assert len(found) == 1 and found[0]["meta"]["status"] == "idle"

    assert cli.main(["--resume", "no-such-session", "-p", "x"]) == 2


@pytest.mark.parametrize("previous_calls", [1, 2, 3])
def test_print_mode_resume_gets_a_full_max_turns_budget(tmp_path, monkeypatch, capsys, previous_calls):
    script = [[call("bash", k, command="true")] for k in range(1, previous_calls)]
    script += [[say("first done")], [call("bash", previous_calls, command="true")], [say("second done")]]
    srv = FakeRouter(script)
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first task", "--json"]) == 0
        first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        d = session.find(first[0]["id"])
        assert d is not None and meta(d)["turn"] == previous_calls
        config_path = d / "config.json"
        config = json.loads(config_path.read_text())
        config["max_turns"] = 2
        config_path.write_text(json.dumps(config))

        monkeypatch.setattr(sys, "stdin", io.StringIO("second task\n"))
        assert cli.main(["--resume", d.name, "-p", "-", "--json"]) == 0
        second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    assert first[-1]["status"] == "done"
    assert second[0]["id"] == first[0]["id"] and second[0]["resumed"] is True
    assert second[-1]["status"] == "replied" and second[-1]["summary"] == "second done"
    assert second[-1]["usage"]["model_calls"] == previous_calls + 2
    assert meta(d)["turn"] == len(srv.requests) == previous_calls + 2
    assert meta(d)["status"] == "idle"
    users = user_texts(srv.requests[previous_calls]["messages"])
    assert len(users) == 2 and users[0].endswith("first task\n") and users[1] == "second task"
    assert any(i.get("role") == "assistant" and i["content"] == "first done"
               for i in srv.requests[previous_calls]["messages"])


def test_print_mode_reads_the_task_from_standard_input(tmp_path, monkeypatch, capsys):
    srv = FakeRouter([[say("read it")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "stdin", io.StringIO("explain this failure:\nTraceback ...\n"))
        assert cli.main(["-p", "-"]) == 0
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        assert cli.main(["-p", "-"]) == 2
    finally:
        srv.close()
    assert user_texts(srv.requests[0]["messages"])[-1].endswith("explain this failure:\nTraceback ...\n")
    assert len(srv.requests) == 1


def test_the_json_stream_opens_with_the_session_and_closes_with_the_result(tmp_path, monkeypatch, capsys):
    srv = FakeRouter([[call("bash", 1, command="echo hi")], [say("said hi")], [say("Again.")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "say hi", "--json"]) == 0
        first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert cli.main(["-c", "-p", "again", "--json"]) == 0
        second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    assert first[0]["type"] == "session" and first[0]["schema"] == 1 and first[0]["resumed"] is False
    assert [e["type"] for e in first if e["type"] in ("tool_start", "tool_end")] == ["tool_start", "tool_end"]
    assert first[-1]["type"] == "result" and first[-1]["status"] == "done" and first[-1]["summary"] == "said hi"
    assert second[0]["id"] == first[0]["id"] and second[0]["resumed"] is True
    assert second[-1]["status"] == "replied" and second[-1]["summary"] == "Again."
