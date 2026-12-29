"""#264: Step 1 of video-lens and video-lens-recs passes the user's own text through the shell.
Runs both documented forms of the command, filled in as SKILL.md says, and checks that the
script gets the text unchanged and that nothing in it runs. No network."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parent.parent / "skills"
STEPS = {"video-lens": ("preflight.py", "USER_INPUT", []),
         "video-lens-recs": ("recs.py", "USER_REQUEST", ["recommend"])}
TEXTS = [
    "https://youtu.be/dQw4w9WgXcQ what about the $100 offer",
    "dQw4w9WgXcQ $HOME ${HOME} $$",
    "dQw4w9WgXcQ `touch pwned`",
    "dQw4w9WgXcQ $(touch pwned)",
    "dQw4w9WgXcQ what's the speaker's point",
    "dQw4w9WgXcQ '; touch pwned; '",
    'dQw4w9WgXcQ the "best" part"; touch pwned; "',
    "dQw4w9WgXcQ back\\slash \\' wow! !! *",
    "dQw4w9WgXcQ first line\nsecond line",
]


def commands(skill):
    """The two forms of Step 1's command: with the base directory, and the discovery snippet."""
    script, placeholder, _ = STEPS[skill]
    text = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
    inline = re.findall(rf'`(python3 "<base directory>/scripts/{re.escape(script)}"[^`]*)`', text)
    blocks = [b for b in re.findall(r"```bash\n(.*?)```", text, re.S) if "_sd=" in b and placeholder in b]
    assert len(inline) == len(blocks) == 1
    return inline[0], blocks[0]


@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.parametrize("form", ["base directory", "discovery"])
@pytest.mark.parametrize("skill", STEPS)
def test_the_users_text_reaches_the_script_unchanged(tmp_path, skill, form, shell):
    if not shutil.which(shell):
        pytest.skip(f"{shell} is not installed")
    script, placeholder, before = STEPS[skill]
    base = tmp_path / ".claude" / "skills" / skill
    (base / "scripts").mkdir(parents=True)
    (base / "scripts" / script).write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    inline, block = commands(skill)
    command = inline.replace("<base directory>", str(base)) if form == "base directory" else block
    for text in TEXTS:
        # What SKILL.md asks of the agent: the text in place of the placeholder, each ' as '\''.
        code = command.replace(placeholder, text.replace("'", "'\\''"))
        r = subprocess.run([shell, "-c", code], cwd=tmp_path, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, (text, r.stderr)
        assert json.loads(r.stdout) == [*before, "--", text]
        assert not (tmp_path / "pwned").exists(), text


@pytest.mark.parametrize("skill", STEPS)
def test_the_skill_text_gives_the_quoting_rule(skill):
    text = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
    assert r"`'\''`" in text
