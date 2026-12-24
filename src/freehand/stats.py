"""Token use over a period: Freehand's own sessions.

Costs are estimates at API prices from the runtime's price table; models without a price are counted but not priced.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from freehand import session
from freehand.runtime import osutil
from freehand.runtime.agent import PRICING, base_model, cached_pricing


@dataclass
class Totals:
    sessions: set[str] = field(default_factory=set)
    calls: int = 0
    input: int = 0          # all input tokens, cached included
    cached: int = 0
    written: int = 0
    output: int = 0
    cost: float = 0.0
    unpriced: int = 0       # input tokens of models without a price

    def add(self, sid: str, model: str | None, calls: int, inp: int, cached: int, written: int, out: int,
            cost: float | None = None) -> None:
        self.sessions.add(sid)
        self.calls += calls
        self.input += inp
        self.cached += cached
        self.written += written
        self.output += out
        if cost is None:
            cost = estimate(model, inp, cached, written, out)
        if cost is None:
            self.unpriced += inp
        else:
            self.cost += cost


def estimate(model: str | None, inp: int, cached: int, written: int, out: int) -> float | None:
    name = str(model or "")
    pr = PRICING.get(name) or PRICING.get(base_model(name)) or cached_pricing(name)
    if not pr:
        return None
    plain = max(inp - cached - written, 0)
    return (plain * pr["input"] + cached * pr["cached_input"] + written * pr.get("cache_write", pr["input"])
            + out * pr["output"])


def freehand(since: float, by: dict[str, Totals]) -> None:
    for s in session.all_sessions():
        if s["updated"] < since:
            continue
        m = s.get("meta") or {}
        try:
            model = json.loads(osutil.read_text((s["path"] / "config.json"))).get("model")
        except (OSError, ValueError):
            model = None
        cost = float(m.get("cost_usd") or 0) if m.get("cost_known", True) else None
        by.setdefault(f"Freehand|{model}", Totals()).add(
            s["id"], model, int(m.get("model_calls") or 0), int(m.get("input_tokens") or 0),
            int(m.get("cached_tokens") or 0), int(m.get("cache_write_tokens") or 0), int(m.get("output_tokens") or 0), cost)


def collect(days: float) -> dict[str, Totals]:
    """Freehand's own sessions since *days* ago; nothing else is read."""
    since = time.time() - days * 86400
    by: dict[str, Totals] = {}
    freehand(since, by)
    return by


def report(by: dict[str, Totals], by_model: bool) -> list[str]:
    groups: dict[str, Totals] = {}
    for key, t in by.items():
        tool, model = key.split("|", 1)
        name = f"{tool} · {model}" if by_model else tool
        g = groups.setdefault(name, Totals())
        g.sessions |= t.sessions
        for f in ("calls", "input", "cached", "written", "output", "cost", "unpriced"):
            setattr(g, f, getattr(g, f) + getattr(t, f))
    width = max([len(n) for n in groups] + [8])
    rows = [f"{'':{width}}  sessions   calls     input  cached    output  est. cost at API prices"]
    for name, g in sorted(groups.items(), key=lambda kv: -kv[1].input):
        cached = f"{100 * g.cached / g.input:.0f}%" if g.input else "-"
        cost = f"${g.cost:,.2f}" + (" + unpriced" if g.unpriced else "")
        rows.append(f"{name:{width}}  {len(g.sessions):>8}  {g.calls:>6}  {g.input / 1e6:>7.2f}M  {cached:>6}  "
                    f"{g.output / 1e6:>7.3f}M  {cost}")
    return rows
