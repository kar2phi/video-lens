"""Shared test setup.

Every test runs with the skill update check off (058 §2.6), so no test calls GitHub and
preflight's output stays the same between runs, and without the user's VIDEO_LENS_DIR,
so a test that points HOME at a temp folder never writes into their library. Subprocesses inherit the env;
test_update_check.py clears it where it tests the check itself.

VIDEO_LENS_VENV points at a path that does not exist, so `reexec_if_needed` never finds the
user's real venv (~/.local/share/video-lens/venv) and execs into its Python: that would replace
the pytest process, and the run would exit with code 2 and no report. Tests of the venv itself
(test_setup.py) set VIDEO_LENS_VENV to their own fake venv, which overrides this.

XDG_CACHE_HOME points at a fresh folder per test, so no test reads or writes the user's caches
(fetch_transcript.py's transcript cache would otherwise turn a real fetch into a cached one).
Tests that need their own cache folder set it again, which overrides this.
"""
import pytest


@pytest.fixture(autouse=True)
def _no_update_check(monkeypatch, tmp_path_factory):
    monkeypatch.setenv("VIDEO_LENS_NO_UPDATE_CHECK", "1")
    monkeypatch.delenv("VIDEO_LENS_DIR", raising=False)
    monkeypatch.setenv("VIDEO_LENS_VENV", str(tmp_path_factory.getbasetemp() / "no-venv"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path_factory.mktemp("xdg-cache")))
