"""Keep the shipped README artwork in sync: no logo lockups."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_has_no_logo_lockups():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "readme-header-light.svg" not in readme and "readme-header-dark.svg" not in readme
    assert not (ROOT / "docs/assets/readme-header-light.svg").exists()
    assert not (ROOT / "docs/assets/readme-header-dark.svg").exists()

