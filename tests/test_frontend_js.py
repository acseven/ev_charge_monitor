"""JS of the card and the panel (plan v0.3, S3): syntax, node:test suite, no outside URL."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
FRONTEND = ROOT / "custom_components" / "ev_charge_monitor" / "frontend"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed: JS tests not run")


def _node(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([NODE, *args], cwd=ROOT, capture_output=True, text=True, check=False)


@needs_node
@pytest.mark.parametrize("path", sorted(FRONTEND.glob("*.js")), ids=lambda p: p.name)
def test_syntax(path: Path) -> None:
    result = _node("--check", str(path))
    assert result.returncode == 0, result.stderr


@needs_node
def test_node_suite() -> None:
    files = sorted(str(p) for p in (ROOT / "tests" / "js").glob("*.test.mjs"))
    assert files
    result = _node("--test", *files)  # files, not the folder: Node 24 takes a folder as one module
    assert result.returncode == 0, result.stdout + result.stderr


def test_no_outside_url() -> None:
    """No CDN and no outside request: everything is served from frontend/."""
    files = [p for p in FRONTEND.iterdir() if p.is_file()]
    hits = [p.name for p in files if re.search(r"https?://", p.read_text())]
    assert not hits
