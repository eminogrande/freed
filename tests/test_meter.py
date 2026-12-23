"""The context bar, and the slam it plays when the model shrinks its context."""
from __future__ import annotations

from freehand import meter

# the roles and the ribbon the meter reads; a palette is handed in by whoever shows the bar
P = {"accent": "#A48BFF", "text": "#F5F5F2", "dim": "#9C9CA1", "rule": "#55555C",
     **{f"s{i}": c for i, c in enumerate("#FFC42E #FF8A2A #FF4A4A #FF4D8D #D43DD0 #7A4DFF #3A78FF #22C3F3".split(), 1)}}


def test_slam_pulls_back_then_slams_to_the_new_level_and_settles():
    s = meter.Slam(0.78, 0.16, start=0.0)
    at = lambda f: s.edge(f)                                           # noqa: E731
    assert at(0) == 78 and at(meter.GO) > 78                           # the pull-back
    assert abs(at(meter.HIT) - 16) < 0.01 and abs(at(meter.END) - 16) < 0.3
    total = 2 * meter.TRAVEL + meter.WAIT + meter.END + meter.HOLD
    assert not s.done(now=(total - 1) / meter.FPS) and s.done(now=total / meter.FPS)


def test_the_bar_at_rest_and_on_the_stage():
    rest = meter.footer(0.25, 20, P)
    assert [c.ch for c in rest].count("━") == 20 and "".join(c.ch for c in rest[-4:]) == " 25%"
    fills = [c.fg for c in meter.footer(0.27, 20, P)[:20]]
    assert fills[:5] == [meter.gradient(P, k, 20) for k in range(5)]                         # the logo's gradient
    assert set(fills[5:]) == {P["rule"]}
    assert [c.fg for c in meter.footer(0.01, 20, P)[:1]] == [meter.gradient(P, 0, 20)]       # any use shows a cell
    s = meter.Slam(0.78, 0.16, "48.2K → ≈9.6K tokens (-80%)", start=0.0)
    at = lambda f: meter.stage(s, 80, P, (50, 12), now=f / meter.FPS)                      # noqa: E731
    text = lambda rows: ["".join(c.ch for c in r) for r in rows]                           # noqa: E731
    rising = text(at(meter.TRAVEL / 2))
    assert 10 < rising[2].index("━") < 50 and rising[2].count("━") == 12 and "editing" in rising[1]   # sliding left
    slam = meter.TRAVEL + meter.WAIT                                                        # the slam's frame 0
    waiting = at(meter.TRAVEL + meter.WAIT // 2)
    assert text(waiting)[1].startswith(" ") and text(waiting)[1][1] in "◇◈◆" and "is editing" in text(waiting)[1]
    assert len({c.fg for c in waiting[1][3:]}) > 3                                          # the words shimmer
    assert abs(sum(1 for c in waiting[2] if c.fg and c.fg != P["rule"] and c.ch == "━") - round(0.78 * 12)) <= 1  # not yet
    hit = text(at(slam + meter.HIT + 4))
    assert "edited its own context · 48.2K → ≈9.6K tokens (-80%)" in hit[1] and "context" in hit[2]
    assert any(ch in "˙·." for row in hit for ch in row)                                  # sparks around the stage
    assert not any(c.bg for c in at(slam + meter.HIT + 2)[2])                               # no badge behind the number
    assert hit[2].index("━") == 10 and hit[2].count("━") == 12 and hit[2][2:9] == "context"   # left, same length
    held = at(slam + meter.END + meter.HOLD - 1)
    assert [c.ch for c in held[1][:len(s.line(P))]] == [c.ch for c in s.line(P)]           # the line the scrollback gets
    assert text(held)[2].index("━") == 10                                                   # still up there
    assert not s.done(now=(meter.TOTAL - 1) / meter.FPS) and s.done(now=meter.TOTAL / meter.FPS)
    assert meter.bar_width(70) == 0 and meter.bar_width(110) == 24
