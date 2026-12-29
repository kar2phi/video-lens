"""#262: a render that fails leaves the report that was there untouched, and says why in an
ERROR:RENDER_* line. No network."""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "skills" / "video-lens" / "scripts" / "render_report.py"
VIDEO_ID = "bjdBVZa66oU"


def payload(**overrides):
    return {
        "VIDEO_ID": VIDEO_ID, "VIDEO_TITLE": "What are skills?",
        "VIDEO_URL": f"https://www.youtube.com/watch?v={VIDEO_ID}",
        "SUMMARY": "Skills package the instructions an agent needs for a task.",
        "TAKEAWAY": "Write a repeated procedure down once.",
        "KEY_POINTS": [{"point": f"Point {i}", "why": "Why it matters.", "detail": "Depth.", "t": 0} for i in range(3)],
        "OUTLINE": [{"t": 0, "title": "Intro"}, {"t": 65, "title": "How"}, {"t": 150, "title": "Uses"}],
        "DESCRIPTION_SECTION": "", "TAGS": ["ai", "agents", "tools"], "DURATION": "2 min", **overrides,
    }


def render(folder, data, *mode):
    source = folder / "payload.json"
    source.write_text(json.dumps(data), encoding="utf-8")   # a lone surrogate stays a \ud83d escape
    return subprocess.run([sys.executable, str(SCRIPT), "--payload-file", str(source), *mode],
                          capture_output=True, text=True, timeout=30,
                          env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"})


@pytest.fixture
def report(tmp_path):
    reports = tmp_path / "reports"
    r = render(tmp_path, payload(), "--output-dir", str(reports))
    assert r.returncode == 0, r.stderr
    (path,) = reports.iterdir()
    return path


@pytest.mark.parametrize("field,value", [
    ("SUMMARY", "Half an emoji \ud83d here."),
    ("VIDEO_TITLE", "Half an emoji \ud83d"),
    ("KEY_POINTS", [{"point": f"P{i} \ud83d", "why": "w", "detail": "d", "t": 0} for i in range(3)]),
])
def test_a_lone_surrogate_leaves_the_old_report_and_is_a_render_error(tmp_path, report, field, value):
    before = report.read_bytes()
    r = render(tmp_path, payload(**{field: value}), "--replace", str(report))
    assert r.returncode == 1 and r.stdout == ""
    error = r.stderr.splitlines()[-1]
    assert error.startswith("ERROR:RENDER_INVALID_TEXT ") and f"key={field} " in error
    assert "Traceback" not in r.stderr
    assert report.read_bytes() == before
    assert list(report.parent.iterdir()) == [report]


def test_a_whole_emoji_written_as_two_escapes_renders(tmp_path, report):
    r = render(tmp_path, payload(SUMMARY="A whole emoji \U0001f600 here."), "--replace", str(report))
    assert r.returncode == 0, r.stderr
    assert "\U0001f600" in report.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs folder permissions that hold")
def test_a_folder_that_cannot_be_written_is_a_render_error(tmp_path, report):
    before = report.read_bytes()
    report.parent.chmod(0o500)
    try:
        r = render(tmp_path, payload(), "--replace", str(report))
    finally:
        report.parent.chmod(0o700)
    assert r.returncode == 1 and "Traceback" not in r.stderr
    assert r.stderr.splitlines()[-1].startswith("ERROR:RENDER_WRITE_FAILED ")
    assert report.read_bytes() == before


def test_a_revision_keeps_the_reports_permissions_and_leaves_nothing_beside_it(tmp_path, report):
    fresh = tmp_path / "plain.html"
    fresh.write_text("x")
    assert stat.S_IMODE(report.stat().st_mode) == stat.S_IMODE(fresh.stat().st_mode)   # a new report: the umask's
    report.chmod(0o640)
    r = render(tmp_path, payload(SUMMARY="Another summary."), "--replace", str(report))
    assert r.returncode == 0, r.stderr
    assert "Another summary." in report.read_text(encoding="utf-8")
    assert stat.S_IMODE(report.stat().st_mode) == 0o640
    assert list(report.parent.iterdir()) == [report]
