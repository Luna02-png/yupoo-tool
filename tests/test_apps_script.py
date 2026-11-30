"""Runs the Apps Script (Code.gs + AutoRetry.gs) tests in the Node simulation."""

import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_auto_retry_apps_script_simulation():
    r = subprocess.run(
        ["node", "--test", "--test-reporter=spec", str(HERE / "apps_script" / "auto_retry.test.js")],
        capture_output=True, text=True, encoding="utf-8", timeout=300,
    )
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-4000:]
    assert "ℹ fail 0" in out
