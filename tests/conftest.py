import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.chdir(ROOT)  # the runner uses relative paths (temp_images/, *.json)

import yupoo_runner as _yr  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "real"

# Real implementations, captured before any fixture replaces them with fakes.
REAL_UPLOAD_DRIVE = _yr.upload_drive
REAL_UPLOAD_DRIVE_FRESH = _yr.upload_drive_fresh
REAL_GROUP_AI = _yr._group_ai


@pytest.fixture(scope="session")
def yr():
    return _yr


@pytest.fixture
def env(yr, monkeypatch, tmp_path):
    """
    Isolated sandbox: temp dir, temp image-cache file, no real Drive/AI/sleep.
    Returns a namespace with recorders that tests can inspect or override.
    """
    import types

    ns = types.SimpleNamespace()
    ns.tmp = tmp_path
    ns.uploads = []          # (filename, bytes) for upload_drive_fresh / upload_drive
    ns.ai_scores = {}        # content bytes -> p_full ; missing => 1.0
    ns.ai_calls = []
    ns.ai_enabled = True

    temp = tmp_path / "temp_images"
    temp.mkdir()
    monkeypatch.setattr(yr, "TEMP_DIR", temp)
    monkeypatch.setattr(yr, "IMAGE_CACHE_FILE", tmp_path / "image_cache_map.json")

    def fake_upload(path, filename):
        ns.uploads.append((filename, Path(path).read_bytes()))
        return True

    monkeypatch.setattr(yr, "upload_drive", fake_upload)
    monkeypatch.setattr(yr, "upload_drive_fresh", fake_upload)
    # Never touch the real Drive from tests (tests that need a Drive override this).
    import sim
    ns.default_drive = sim.FakeDrive()
    monkeypatch.setattr(yr, "get_drive", lambda: ns.default_drive)

    def fake_ai(content):
        ns.ai_calls.append(content)
        if not ns.ai_enabled:
            return None
        p = ns.ai_scores.get(content, 1.0)
        return {"p_full": p, "top_prompt": "fake-close-up" if p < 0.5 else "fake-full", "top_prob": p}

    monkeypatch.setattr(yr, "_group_ai", fake_ai)
    monkeypatch.setattr(yr.time, "sleep", lambda s: None)
    return ns


def real(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()
