"""#57: script discovery when the skills are installed into a project (`npx skills add` without
--global): .agents/skills/ holds the files, other agents' folders hold links to them. Runs the
shell snippets of the SKILL.md files as written, with an empty HOME. No network."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parent.parent / "skills"
NAMES = ("video-lens", "video-lens-gallery")
SHELLS = [pytest.param(s, marks=pytest.mark.skipif(not shutil.which(s), reason=f"no {s}")) for s in ("bash", "zsh")]


def snippet(skill, needle):
    """The one bash block of a SKILL.md that contains `needle`."""
    text = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
    blocks = [b for b in re.findall(r"```bash\n(.*?)```", text, re.S) if needle in b]
    assert len(blocks) == 1, needle
    return blocks[0]


def install(root, names=NAMES):
    for name in names:
        shutil.copytree(SKILLS / name, root / ".agents" / "skills" / name, ignore=shutil.ignore_patterns("__pycache__"))
        link = root / ".claude" / "skills" / name
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(Path("../../.agents/skills") / name)


@pytest.fixture
def world(tmp_path):
    """(project folder with a space in its name, empty HOME, run a snippet in the project)."""
    project, home = tmp_path / "my project", tmp_path / "home"
    project.mkdir()
    home.mkdir()

    def run(shell, code, cwd=project):
        env = {**os.environ, "HOME": str(home), "VIDEO_LENS_DIR": str(home / "library"),
               "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run([shell, "-c", code], cwd=cwd, env=env, capture_output=True, text=True, timeout=30)
    return project, home, run


def paths(stdout):
    return {k: os.path.realpath(v) for k, v in re.findall(r"^(\w+_DIR): (/.+)$", stdout, re.M)}


@pytest.mark.parametrize("shell", SHELLS)
def test_preflight_is_found_in_the_project_without_a_base_directory(world, shell):
    project, _, run = world
    install(project)
    r = run(shell, snippet("video-lens", "preflight.py").replace("$USER_INPUT", "dQw4w9WgXcQ"))
    assert r.returncode == 0, r.stderr
    assert paths(r.stdout)["SCRIPTS_DIR"] == os.path.realpath(project / ".agents/skills/video-lens/scripts")


@pytest.mark.parametrize("shell", SHELLS)
def test_preflight_says_so_when_there_is_no_install(world, shell):
    _, _, run = world
    r = run(shell, snippet("video-lens", "preflight.py"))
    assert r.returncode == 1 and "Scripts not found" in r.stdout


@pytest.mark.parametrize("shell", SHELLS)
def test_step_6_uses_the_gallery_beside_the_running_skill(world, shell, tmp_path):
    project, home, run = world
    install(project)
    install(home)   # an older global copy must not win
    (home / ".agents/skills/video-lens-gallery/scripts/build_index.py").write_text("raise SystemExit('global copy')")
    (home / "library" / "reports").mkdir(parents=True)
    code = snippet("video-lens", "build_index.py").replace(
        "SCRIPTS_DIR", str(project / ".agents/skills/video-lens/scripts")).replace("LIBRARY_DIR", str(home / "library"))
    r = run(shell, code, cwd=tmp_path)   # not in the project: the sibling alone finds it
    assert r.returncode == 0 and "WARNING" not in r.stdout + r.stderr, r.stdout + r.stderr
    assert (home / "library" / "manifest.json").is_file()


@pytest.mark.parametrize("shell", SHELLS)
def test_step_6_falls_back_to_the_home_folders_then_warns(world, shell):
    project, home, run = world
    install(project, ["video-lens"])
    (home / "library" / "reports").mkdir(parents=True)
    code = snippet("video-lens", "build_index.py").replace(
        "SCRIPTS_DIR", str(project / ".agents/skills/video-lens/scripts")).replace("LIBRARY_DIR", str(home / "library"))
    r = run(shell, code)
    assert r.returncode == 0 and "index not rebuilt" in r.stdout
    install(home, ["video-lens-gallery"])
    r = run(shell, code)
    assert r.returncode == 0 and "WARNING" not in r.stdout
    assert (home / "library" / "manifest.json").is_file()


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("base", [".claude", ".agents", None])
def test_the_gallery_finds_both_skills_in_the_project(world, shell, base, tmp_path):
    project, home, run = world
    install(project)
    code = snippet("video-lens-gallery", "GALLERY_DIR: ")
    cwd = project
    if base:
        install(home)
        code = code.replace("BASE_DIR", str(project / base / "skills" / "video-lens-gallery"))
        cwd = tmp_path
    r = run(shell, code, cwd=cwd)
    assert r.returncode == 0, r.stdout + r.stderr
    skills = os.path.realpath(project / ".agents/skills")
    assert paths(r.stdout) == {"SCRIPTS_DIR": f"{skills}/video-lens/scripts",
                               "GALLERY_DIR": f"{skills}/video-lens-gallery/scripts",
                               "LIBRARY_DIR": os.path.realpath(home / "library")}


@pytest.mark.parametrize("shell", SHELLS)
def test_the_gallery_works_beside_a_video_lens_without_library_py(world, shell):
    """The gallery may be updated alone. video-lens 5.6 has no library.py and knows one folder."""
    project, home, run = world
    install(project)
    (project / ".agents/skills/video-lens/scripts/library.py").unlink()
    r = run(shell, snippet("video-lens-gallery", "GALLERY_DIR: "))
    assert r.returncode == 0 and "Traceback" not in r.stderr
    assert paths(r.stdout)["LIBRARY_DIR"] == os.path.realpath(home / "Downloads" / "video-lens")


def test_no_skill_text_uses_what_claude_code_replaces():
    """Claude Code puts the words typed after a slash command in place of $0, $1, … and $ARGUMENTS,
    so a shell snippet with a positional parameter reaches the agent broken."""
    for path in sorted(SKILLS.glob("*/SKILL.md")):
        assert re.findall(r"\$\{?(?:\d|ARGUMENTS)", path.read_text(encoding="utf-8")) == [], path.parent.name


@pytest.mark.parametrize("shell", SHELLS)
def test_the_gallery_names_the_missing_skill(world, shell):
    project, _, run = world
    install(project, ["video-lens-gallery"])
    r = run(shell, snippet("video-lens-gallery", "GALLERY_DIR: "))
    assert r.returncode == 1 and "video-lens skill not found" in r.stdout


def test_the_compatibility_field_keeps_to_the_spec():
    """The Agent Skills spec allows 500 characters; an installer may refuse a longer field."""
    for path in sorted(SKILLS.glob("*/SKILL.md")):
        m = re.search(r'^compatibility: "(.*)"$', path.read_text(encoding="utf-8"), re.M)
        assert not m or len(m.group(1)) <= 500, f"{path.parent.name}: {len(m.group(1))}"
