"""Keep the shipped README artwork in sync."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_references_both_updated_headers_with_a_shared_cache_version():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    urls = re.findall(r'(?:srcset|src)="(docs/assets/readme-header-(?:light|dark)\.svg\?v=[^"]+)"', readme)
    assert len(urls) == 2
    assert {url.split("?")[0] for url in urls} == {
        "docs/assets/readme-header-light.svg", "docs/assets/readme-header-dark.svg",
    }
    assert len({url.split("?v=")[1] for url in urls}) == 1
    assert all((ROOT / url.split("?")[0]).is_file() for url in urls)


def test_readme_shows_the_benchmark_chart_after_the_title():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    chart = "docs/assets/readme-header-benchmarks.png"
    assert readme.index("\n# Freehand\n") < readme.index(chart) < readme.index("\n## The idea\n")
    assert (ROOT / chart).is_file()
