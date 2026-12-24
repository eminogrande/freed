"""Keep the shipped README artwork in sync: no logo lockups, and the benchmark chart stays."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_has_no_logo_lockups():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "readme-header-light.svg" not in readme and "readme-header-dark.svg" not in readme
    assert not (ROOT / "docs/assets/readme-header-light.svg").exists()
    assert not (ROOT / "docs/assets/readme-header-dark.svg").exists()


def test_readme_shows_the_benchmark_chart_after_the_title():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    chart = "docs/assets/readme-header-benchmarks.png"
    assert readme.index("\n# Freehand\n") < readme.index(chart) < readme.index("\n## The idea\n")
    assert (ROOT / chart).is_file()
