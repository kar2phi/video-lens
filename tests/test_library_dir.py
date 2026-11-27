"""VIDEO_LENS_DIR moves the library; unset, it stays at ~/Downloads/video-lens.

Each test points HOME at tmp_path, so the default never resolves to the real library.
"""
import json
import os
import pathlib
import subprocess
import sys

from test_e2e import SCRIPT_DIR, new_shape_payload

sys.path.insert(0, str(SCRIPT_DIR))
RECS_SCRIPTS = SCRIPT_DIR.parent.parent / "video-lens-recs" / "scripts"


def _env(tmp_path, **extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ("VIDEO_LENS_DIR", "PYTEST_CURRENT_TEST", "VIDEO_LENS_ALLOW_ANY_PATH")}
    env.update(HOME=str(tmp_path / "home"), XDG_CACHE_HOME=str(tmp_path / "cache"),
               VIDEO_LENS_VENV=str(tmp_path / "no-venv"), **extra)
    return env


def _library(env):
    r = subprocess.run([sys.executable, str(SCRIPT_DIR / "library.py")],
                       capture_output=True, text=True, env=env, timeout=10)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_unset_or_blank_keeps_the_downloads_folder(tmp_path):
    expected = str(tmp_path / "home" / "Downloads" / "video-lens")
    assert _library(_env(tmp_path)) == expected
    assert _library(_env(tmp_path, VIDEO_LENS_DIR="  ")) == expected


def test_the_variable_moves_the_library_and_expands_tilde(tmp_path):
    assert _library(_env(tmp_path, VIDEO_LENS_DIR=str(tmp_path / "vault"))) == str(tmp_path / "vault")
    assert _library(_env(tmp_path, VIDEO_LENS_DIR="~/notes/videos")) == str(tmp_path / "home" / "notes" / "videos")


def test_preflight_prints_the_library_and_finds_a_duplicate_there(tmp_path):
    reports = tmp_path / "vault" / "reports"
    reports.mkdir(parents=True)
    old = reports / "2026-01-01-000000-video-lens_dQw4w9WgXcQ_old.html"
    old.write_text("<html></html>", encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT_DIR / "preflight.py"), "--", "dQw4w9WgXcQ"],
                       capture_output=True, text=True, timeout=30,
                       env=_env(tmp_path, VIDEO_LENS_DIR=str(tmp_path / "vault")))
    assert r.returncode == 0, r.stderr
    assert f"LIBRARY_DIR: {tmp_path / 'vault'}\n" in r.stdout
    assert f"DUPLICATE_PATH: {old}\n" in r.stdout


def _render(tmp_path, out_dir, **extra):
    return subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"), "--output-dir", str(out_dir)],
        input=json.dumps(new_shape_payload(GENERATION_DATE="2026-05-17")),
        capture_output=True, text=True, timeout=10, env=_env(tmp_path, **extra),
    )


def test_renderer_writes_under_the_configured_library_only(tmp_path):
    vault = tmp_path / "vault"
    (vault / "reports").mkdir(parents=True)
    r = _render(tmp_path, vault / "reports", VIDEO_LENS_DIR=str(vault))
    assert r.returncode == 0, r.stderr
    assert pathlib.Path(r.stdout.split("OUTPUT_PATH: ", 1)[1].strip()).parent == vault / "reports"

    # The default folder is outside the configured library, so the check refuses it.
    downloads = tmp_path / "home" / "Downloads" / "video-lens" / "reports"
    downloads.mkdir(parents=True)
    r = _render(tmp_path, downloads, VIDEO_LENS_DIR=str(vault))
    assert r.returncode != 0
    assert "RENDER_INVALID_OUTPUT_PATH" in r.stderr


def test_share_takes_reports_from_the_configured_library(tmp_path, monkeypatch):
    import share_report  # type: ignore
    monkeypatch.setenv("VIDEO_LENS_DIR", str(tmp_path / "vault"))
    assert share_report.reports_dir() == (tmp_path / "vault" / "reports").resolve()


def test_recs_follow_the_variable_unless_its_own_override_is_set(tmp_path, monkeypatch):
    sys.path.insert(0, str(RECS_SCRIPTS))
    import store  # type: ignore
    monkeypatch.delenv("VIDEO_LENS_LIBRARY", raising=False)
    monkeypatch.setenv("VIDEO_LENS_DIR", str(tmp_path / "vault"))
    assert store.library_dir() == tmp_path / "vault"
    monkeypatch.setenv("VIDEO_LENS_LIBRARY", str(tmp_path / "lib"))
    assert store.library_dir() == tmp_path / "lib"
