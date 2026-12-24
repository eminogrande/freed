import argparse
import hashlib

import pytest

from freehand.runtime import providers


def shard(value):
    try:
        index, count = (int(part) for part in value.split("/"))
        if 1 <= index <= count:
            return index, count
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("shard must be INDEX/COUNT with 1 <= INDEX <= COUNT")


def pytest_addoption(parser):
    parser.addoption("--shard", type=shard, help="Run one deterministic shard, e.g. 1/3")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    partition = config.getoption("--shard")
    if not partition:
        return
    index, count = partition
    selected, deselected = [], []
    for item in items:
        bucket = int.from_bytes(hashlib.sha256(item.nodeid.encode()).digest()[:8], "big") % count
        (selected if bucket == index - 1 else deselected).append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected


def pytest_sessionstart(session):
    # A shell without job control starts a background job (`pytest &`) with SIGINT ignored, and every process the
    # tests start would inherit that: the tests that interrupt one would then wait for an exit that never comes.
    import signal
    if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.default_int_handler)




@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Never read or write the real ~/.freehand (a real sign-in must not reach the fake servers)."""
    home = tmp_path / "freehand-home"
    monkeypatch.setenv("FREEHAND_HOME", str(home))
    monkeypatch.delenv("FREEHAND_AUTH_BASE", raising=False)
    monkeypatch.delenv(providers.Chat.api_key_env, raising=False)   # tests talk to fake servers only
    # naming a session takes a model call of its own, which scripted fake servers do not expect; tests of it turn it on
    monkeypatch.setattr("freehand.session.auto_titles", lambda: False)
    # nor a model list fetched ahead of a picker (the tests of it turn it on); each test starts with none kept
    monkeypatch.setattr("freehand.ui.WARM", False)
    monkeypatch.setattr("freehand.ui._models_seen", {})
    return home
