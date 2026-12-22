"""video-lens-recs installed into a project folder: SKILL.md's snippet and the scripts find the
skills there, with nothing under HOME (#57). Offline, on a free port."""
import os
import pathlib
import re
import shutil
import signal
import socket
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
SKILLS = ("video-lens", "video-lens-gallery", "video-lens-recs")
SKILL_MD = (REPO / "skills" / "video-lens-recs" / "SKILL.md").read_text(encoding="utf-8")


def install(base, skills=SKILLS):
    for name in skills:
        shutil.copytree(REPO / "skills" / name, base / "skills" / name, ignore=shutil.ignore_patterns("__pycache__"))
    return base / "skills"


def snippet(request="ai this week"):
    """The fallback snippet of Step 1, as an agent runs it: only the request is filled in."""
    found = [b for b in re.findall(r"```bash\n(.*?)```", SKILL_MD, re.S) if "_sd=" in b]
    assert len(found) == 1
    return found[0].replace("$USER_REQUEST", request)


@pytest.fixture(params=["bash", "zsh"])
def shell(request):
    if not shutil.which(request.param):
        pytest.skip(f"{request.param} is not installed")
    return request.param


@pytest.fixture
def machine(tmp_path):
    """An empty HOME and a project, both with a space in the path."""
    home, project, bin_dir = tmp_path / "my home", tmp_path / "my project", tmp_path / "bin"
    for d in (home, project, bin_dir):
        d.mkdir()
    (bin_dir / "python3").symlink_to(sys.executable)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(home), "NO_BROWSER": "1",
           "XDG_CONFIG_HOME": str(home / "config"), "XDG_DATA_HOME": str(home / "data"),
           "XDG_CACHE_HOME": str(home / "cache"), "VIDEO_LENS_NO_UPDATE_CHECK": "1",
           "VIDEO_LENS_VENV": str(home / "no-venv"), "VIDEO_LENS_DIR": str(home / "library")}
    return home.resolve(), project.resolve(), env


def run(shell, code, cwd, env):
    args = [shell, "-f", "-c"] if shell == "zsh" else [shell, "-c"]
    return subprocess.run([*args, code], cwd=cwd, env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("folder", [".claude", ".agents"])
def test_the_snippet_finds_a_project_install(machine, shell, folder):
    home, project, env = machine
    skills = install(project / folder)
    r = run(shell, snippet(), project, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stderr == ""
    assert f"SCRIPTS_DIR: {skills / 'video-lens-recs' / 'scripts'}\n" in r.stdout
    assert "NEEDS_SETUP:" in r.stdout
    if "SETUP_NEEDED: yt-dlp" in r.stdout:
        assert f'python3 "{skills / "video-lens" / "scripts" / "setup.py"}" yt-dlp' in r.stdout


def test_the_snippet_still_finds_a_home_install(machine, shell):
    home, project, env = machine
    skills = install(home / ".claude")
    r = run(shell, snippet(), project, env)
    assert f"SCRIPTS_DIR: {skills / 'video-lens-recs' / 'scripts'}\n" in r.stdout, r.stdout + r.stderr


def test_a_home_install_wins_over_the_project(machine, shell):
    """As in the other two skills: a checked-out repo must not replace an installed skill."""
    home, project, env = machine
    skills = install(home / ".agents", ["video-lens-recs"])
    install(project / ".claude", ["video-lens-recs"])
    r = run(shell, snippet(), project, env)
    assert f"SCRIPTS_DIR: {skills / 'video-lens-recs' / 'scripts'}\n" in r.stdout, r.stdout + r.stderr


def test_the_snippet_says_so_when_nothing_is_installed(machine, shell):
    _, project, env = machine
    r = run(shell, snippet(), project, env)
    assert r.returncode == 1 and "Scripts not found" in r.stdout


def python(scripts, code, env):
    code = f"import sys; sys.path.insert(0, {str(scripts)!r}); import page, pathlib, store, yt_sources\n{code}"
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_scripts_prefer_the_skills_next_to_them_then_home(machine):
    home, project, env = machine
    recs = install(project / ".claude", ["video-lens-recs"]) / "video-lens-recs" / "scripts"
    show = "print(yt_sources.setup_hint()); print(store.find_script('video-lens-gallery', 'build_index.py'))"
    assert "brew install" in python(recs, show, env) and "setup.py" not in python(recs, show, env)
    at_home = install(home / ".agents", ["video-lens", "video-lens-gallery"])
    hint, index = python(recs, show, env).splitlines()
    assert str(at_home / "video-lens" / "scripts" / "setup.py") in hint
    assert index == str(at_home / "video-lens-gallery" / "scripts" / "build_index.py")
    beside = install(project / ".claude", ["video-lens", "video-lens-gallery"])
    hint, index = python(recs, show, env).splitlines()
    assert str(beside / "video-lens" / "scripts" / "setup.py") in hint
    assert index == str(beside / "video-lens-gallery" / "scripts" / "build_index.py")


def test_a_project_install_serves_the_page(machine):
    home, project, env = machine
    recs = install(project / ".claude") / "video-lens-recs" / "scripts"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        env["VIDEO_LENS_PORT"] = str(s.getsockname()[1])
    page = home / "library" / "recs" / "made-up.html"
    page.parent.mkdir(parents=True)
    page.write_text("<!DOCTYPE html><title>Made up</title>" + "<p>filler</p>" * 2000 + "</html>", encoding="utf-8")
    try:
        out = python(recs, f"print(page.serve(pathlib.Path({str(page)!r})))", env)
        assert "HTML_REPORT:" in out and f":{env['VIDEO_LENS_PORT']}/recs/made-up.html" in out
    finally:
        pid_file = home / "cache" / "video-lens" / "server.pid"
        if pid_file.exists():       # the server this test started, and only that one
            os.kill(int(pid_file.read_text()), signal.SIGTERM)
