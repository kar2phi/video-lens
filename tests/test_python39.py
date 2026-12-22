"""Every skill script imports and runs on Python 3.9, macOS's stock /usr/bin/python3 (issue 56).

The static check runs everywhere; the rest needs a 3.9 (or VIDEO_LENS_PY39) and skips without one.
"""
import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS = REPO_ROOT / "skills"
SCRIPTS = sorted(SKILLS.glob("*/scripts/*.py"))
VL = SKILLS / "video-lens" / "scripts"
sys.path.insert(0, str(VL))
import setup as vl_setup  # noqa: E402

VIDEO_ID = "dQw4w9WgXcQ"


def _is_39(python: str) -> bool:
    try:
        r = subprocess.run([python, "-c", "import sys; print(sys.version_info[:2] == (3, 9))"],
                           capture_output=True, text=True, timeout=30)
    except OSError:
        return False
    return r.stdout.strip() == "True"


PY39 = os.environ.get("VIDEO_LENS_PY39", "/usr/bin/python3")
needs_py39 = pytest.mark.skipif(not _is_39(PY39), reason=f"{PY39} is not Python 3.9")


@pytest.fixture
def run39(tmp_path):
    def run(script, *args):
        env = {**os.environ, "HOME": str(tmp_path), "VIDEO_LENS_DIR": str(tmp_path / "lib"),
               "XDG_CONFIG_HOME": str(tmp_path / "config"), "XDG_DATA_HOME": str(tmp_path / "data"),
               "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run([PY39, str(script), *map(str, args)], capture_output=True,
                              text=True, env=env, timeout=60)
    return run


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: f"{p.parts[-3]}/{p.name}")
def test_script_parses_as_39_and_defers_its_annotations(script):
    source = script.read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 9))
    # `str | None` in an annotation is evaluated at import on 3.9 unless annotations are deferred.
    assert "\nfrom __future__ import annotations\n" in source


@needs_py39
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: f"{p.parts[-3]}/{p.name}")
def test_script_imports_on_39(script):
    code = f"import sys; sys.path.insert(0, {str(script.parent)!r}); import {script.stem}"
    r = subprocess.run([PY39, "-c", code], capture_output=True, text=True, timeout=30,
                       env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert r.returncode == 0, r.stderr


@needs_py39
def test_a_report_run_works_on_39(run39, tmp_path):
    r = run39(VL / "preflight.py", "--", f"https://youtu.be/{VIDEO_ID} in Spanish")
    assert r.returncode == 0, r.stderr
    assert f"VIDEO_ID: {VIDEO_ID}" in r.stdout and "LANG_CODE: es" in r.stdout

    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps({
        "VIDEO_ID": VIDEO_ID, "VIDEO_TITLE": "A made-up talk",
        "VIDEO_URL": f"https://www.youtube.com/watch?v={VIDEO_ID}",
        "SUMMARY": "A made-up speaker explains how to plan a small garden.",
        "TAKEAWAY": "Measure the light before buying a single plant.",
        "KEY_POINTS": [{"point": f"Point {i}", "why": "It matters.", "detail": "Some depth here.",
                        "t": 0} for i in range(1, 4)],
        "OUTLINE": [{"t": 0, "title": "Start", "detail": "The opening."},
                    {"t": 60, "title": "Middle", "detail": "The plan."}],
        "DESCRIPTION_SECTION": "", "TAGS": ["garden", "planning", "home"],
        "CHANNEL": "Made-up Channel", "DURATION": "10 min", "PUBLISH_DATE": "Jan 1 2026",
        "VIEWS": "1K views", "GENERATION_START_EPOCH": "0", "AGENT_MODEL": "test",
    }), encoding="utf-8")
    reports = tmp_path / "lib" / "reports"
    reports.mkdir(parents=True)
    r = run39(VL / "render_report.py", "--payload-file", payload, "--output-dir", reports)
    assert r.returncode == 0, r.stdout + r.stderr
    assert Path(r.stdout.split("OUTPUT_PATH: ")[1].splitlines()[0]).is_file()

    gallery = SKILLS / "video-lens-gallery" / "scripts"
    r = run39(gallery / "build_index.py", "--dir", tmp_path / "lib")
    assert r.returncode == 0, r.stdout + r.stderr
    assert VIDEO_ID in (tmp_path / "lib" / "manifest.json").read_text(encoding="utf-8")
    r = run39(gallery / "backfill_meta.py", "--dir", tmp_path / "lib")
    assert r.returncode == 0, r.stdout + r.stderr

    r = run39(VL / "share_report.py", "list")
    assert r.returncode == 0, r.stdout + r.stderr
    r = run39(SKILLS / "video-lens-recs" / "scripts" / "recs.py", "recommend", "--", "gardening")
    assert "NEEDS_SETUP" in r.stdout, r.stdout + r.stderr


# ---------- setup.py on a Python that yt-dlp no longer supports ----------

@pytest.fixture
def old_python(monkeypatch, tmp_path, capsys):
    """setup.main() with a venv whose Python is 3.9; returns (exit code, stdout, pip commands)."""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setenv("VIDEO_LENS_VENV", str(tmp_path / "venv"))
    monkeypatch.setattr(vl_setup, "ensure_venv", lambda venv: None)
    monkeypatch.setattr(vl_setup, "python_version", lambda venv: (3, 9))
    monkeypatch.setattr(vl_setup, "installed_versions", lambda py, dists: [f"{d}==1" for d in dists])
    monkeypatch.setattr(vl_setup.subprocess, "run", fake_run)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["setup.py", *args])
        code = vl_setup.main()
        return code, capsys.readouterr().out, calls
    return run


def test_setup_installs_the_rest_and_says_in_one_line_that_yt_dlp_needs_a_newer_python(old_python):
    code, out, calls = old_python("transcript-api", "yt-dlp")
    assert code == 0
    assert "SETUP_OK: youtube-transcript-api==1\n" in out
    skipped = [line for line in out.splitlines() if line.startswith("SETUP_SKIPPED: ")]
    assert len(skipped) == 1
    assert "yt-dlp needs Python 3.10 or newer" in skipped[0] and "3.9" in skipped[0]
    assert not any("yt-dlp" in part for cmd in calls for part in cmd)


def test_setup_of_yt_dlp_alone_fails_with_the_same_line(old_python):
    code, out, calls = old_python("yt-dlp")
    assert code == 1
    assert out.startswith("ERROR:SETUP_PYTHON yt-dlp needs Python 3.10 or newer")
    assert len(out.splitlines()) == 1
    assert not calls
