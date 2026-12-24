"""`freehand stats`: token use of Freehand's own sessions, with their cost; the logs other tools keep on the machine
are not read."""
from __future__ import annotations

import json

from freehand import cli, session, stats


def a_session(tmp_path, model="gpt-6.1-sol", **meta):
    d = session.create(tmp_path, interactive=True)
    config = json.loads((d / "config.json").read_text())
    config["model"] = model
    (d / "config.json").write_text(json.dumps(config))
    (d / ".state").mkdir()
    (d / ".state" / "meta.json").write_text(json.dumps({"turn": 1, **meta}))
    return d


def test_stats_counts_freehand_sessions_with_their_cost_and_no_other_tool(tmp_path, capsys):
    a_session(tmp_path, model_calls=2, input_tokens=1000, cached_tokens=400, cache_write_tokens=100, output_tokens=200,
              cost_usd=0.0123, cost_known=True)
    a_session(tmp_path, model="mystery-7b", model_calls=1, input_tokens=3000, output_tokens=50,
              cost_usd=None, cost_known=False)
    by = stats.collect(7)
    assert {k.split("|")[0] for k in by} == {"Freehand"}                     # the only tool counted
    assert not hasattr(stats, "codex") and not hasattr(stats, "claude_code")  # no other tool's logs are read
    total = stats.Totals()
    for t in by.values():
        total.sessions |= t.sessions
        for f in ("calls", "input", "cached", "written", "output", "cost", "unpriced"):
            setattr(total, f, getattr(total, f) + getattr(t, f))
    assert (len(total.sessions), total.calls, total.input, total.cached, total.output) == (2, 3, 4000, 400, 250)
    assert total.cost == 0.0123 and total.unpriced == 3000                     # what has no price is counted, not priced
    rows = stats.report(by, by_model=False)
    assert len(rows) == 2 and rows[1].startswith("Freehand") and "$0.01" in rows[1] and "+ unpriced" in rows[1]
    assert cli.main(["stats", "--days", "7"]) == 0
    out = capsys.readouterr().out
    assert "Freehand sessions" in out and "Codex" not in out and "Claude Code" not in out
