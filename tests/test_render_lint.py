"""Fast tests for 025-R5: the renderer lints the payload once. The first render of a
payload that fails a check writes nothing and names each fix; the next render of the
same run only warns, so a run can never get stuck."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "skills" / "video-lens" / "scripts" / "render_report.py"
VIDEO_ID = "bjdBVZa66oU"


def payload(**overrides):
    base = {
        "VIDEO_ID": VIDEO_ID, "VIDEO_TITLE": "What are skills?",
        "VIDEO_URL": f"https://www.youtube.com/watch?v={VIDEO_ID}",
        "SUMMARY": "Skills package the instructions and scripts an agent needs for a task, "
                   "and load only when relevant.",
        "TAKEAWAY": "Write a repeated procedure down once instead of re-explaining it in every chat.",
        "KEY_POINTS": [{"point": f"Point {i}", "why": "Why it matters.", "detail": "Depth.", "t": 0} for i in range(3)],
        "OUTLINE": [{"t": 0, "title": "Intro"}, {"t": 65, "title": "How"}, {"t": 150, "title": "Uses"}],
        "DESCRIPTION_SECTION": "", "TAGS": ["ai", "agents", "tools"], "DURATION": "2 min",
    }
    base.update(overrides)
    return base


def points(n, **fields):
    return [{"point": f"P{i}", "why": "w", "detail": "d", "t": 0, **fields} for i in range(n)]


def render(tmp_path, data, *mode, options=()):
    run_dir = tmp_path / "payload-x"
    run_dir.mkdir(exist_ok=True)
    (run_dir / "payload.json").write_text(json.dumps(data), encoding="utf-8")
    mode = mode or ("--output-dir", str(tmp_path / "reports"))
    return subprocess.run([sys.executable, str(SCRIPT), "--payload-file", str(run_dir / "payload.json"), *mode, *options],
                          capture_output=True, text=True, timeout=10,
                          env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"})


def reports(tmp_path):
    return sorted((tmp_path / "reports").glob("*.html")) if (tmp_path / "reports").exists() else []


def test_a_good_payload_renders_without_lint_output(tmp_path):
    r = render(tmp_path, payload())
    assert r.returncode == 0, r.stderr
    assert "RENDER_LINT" not in r.stderr and "RENDER_WARN" not in r.stderr
    assert len(reports(tmp_path)) == 1


BAD = dict(
    KEY_POINTS=[{"point": "Only", "why": "one"}, {"point": "Two", "why": "two"}],
    OUTLINE=[{"t": 0, "title": "a"}, {"t": 90, "title": "b"}, {"t": 60, "title": "c"}, {"t": 200, "title": "d"}],
    TAGS=["a", "b", "c", "d", "e", "f"],
    TAKEAWAY="Skills package the instructions and scripts an agent needs for a task, and load only when relevant.",
)


def test_the_first_render_stops_with_every_fix_and_writes_nothing(tmp_path):
    r = render(tmp_path, payload(**BAD))
    assert r.returncode == 1
    err = r.stderr
    assert err.startswith("ERROR:RENDER_LINT")
    for needle in ("KEY_POINTS has 2 items", "detail on 0 of 2", "OUTLINE[2].t is 60, after 90",
                   "OUTLINE[3].t is 200", "TAGS has 6", "TAKEAWAY repeats the SUMMARY"):
        assert needle in err, needle
    assert "the next render saves the report" in err
    assert reports(tmp_path) == []


def test_the_second_render_only_warns(tmp_path):
    assert render(tmp_path, payload(**BAD)).returncode == 1
    r = render(tmp_path, payload(**BAD))
    assert r.returncode == 0, r.stderr
    assert "RENDER_WARN: KEY_POINTS has 2 items" in r.stderr
    assert "OUTPUT_PATH:" in r.stdout and len(reports(tmp_path)) == 1


def test_a_fixed_retry_renders_cleanly(tmp_path):
    assert render(tmp_path, payload(TAGS=["a"])).returncode == 1
    r = render(tmp_path, payload())
    assert r.returncode == 0 and "RENDER_WARN" not in r.stderr


def test_each_check_on_its_own(tmp_path):
    cases = {
        "KEY_POINTS has 11 items": dict(KEY_POINTS=points(11)),
        "detail on 1 of 3": dict(KEY_POINTS=[{"point": "a", "why": "w", "detail": "d"},
                                             {"point": "b", "why": "w"}, {"point": "c", "why": "w"}]),
        "TAGS has 2": dict(TAGS=["a", "b"]),
        "OUTLINE[1].t is 0, after 0": dict(OUTLINE=[{"t": 0, "title": "a"}, {"t": 0, "title": "b"}]),
    }
    for needle, overrides in cases.items():
        sub = tmp_path / needle.split()[0].lower().replace("[", "").replace("]", "")
        sub.mkdir(exist_ok=True)
        r = render(sub, payload(**overrides))
        assert r.returncode == 1 and needle in r.stderr, (needle, r.stderr)


def test_the_duration_check_allows_the_rest_of_the_last_minute(tmp_path):
    # "2 min" is floored by the fetchers: the video may run to 2:59.
    assert render(tmp_path, payload(OUTLINE=[{"t": 0, "title": "a"}, {"t": 179, "title": "b"}])).returncode == 0
    (tmp_path / "long").mkdir()
    r = render(tmp_path / "long", payload(DURATION="1h 2m", OUTLINE=[{"t": 0, "title": "a"}, {"t": 3800, "title": "b"}]))
    assert r.returncode == 1 and "beyond the video's 1h 2m" in r.stderr
    (tmp_path / "unknown").mkdir()
    r = render(tmp_path / "unknown", payload(DURATION="", OUTLINE=[{"t": 0, "title": "a"}, {"t": 99999, "title": "b"}]))
    assert r.returncode == 0, r.stderr


def test_html_string_payloads_are_linted_too(tmp_path):
    kps = "".join(f"<li><strong>P{i}</strong> — w<p>d</p></li>" for i in range(3))
    assert render(tmp_path, payload(KEY_POINTS=kps)).returncode == 0
    (tmp_path / "one").mkdir()
    r = render(tmp_path / "one", payload(KEY_POINTS="<li><strong>P</strong> — w</li>"))
    assert r.returncode == 1 and "KEY_POINTS has 1 item" in r.stderr


def test_a_revision_is_linted_like_a_first_render(tmp_path):
    assert render(tmp_path, payload()).returncode == 0
    target = reports(tmp_path)[0]
    r = render(tmp_path, payload(TAGS=["x"]), "--replace", str(target))
    assert r.returncode == 1 and "TAGS has 1" in r.stderr
    r = render(tmp_path, payload(TAGS=["x"]), "--replace", str(target))
    assert r.returncode == 0 and "RENDER_WARN: TAGS has 1" in r.stderr


def test_stdin_and_the_legacy_path_are_never_blocked(tmp_path):
    bad = json.dumps(payload(**BAD))
    env = {**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"}
    r = subprocess.run([sys.executable, str(SCRIPT), "--output-dir", str(tmp_path / "reports")],
                       input=bad, capture_output=True, text=True, timeout=10, env=env)
    assert r.returncode == 0 and "RENDER_WARN:" in r.stderr
    r = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "legacy.html")],
                       input=bad, capture_output=True, text=True, timeout=10, env=env)
    assert r.returncode == 0 and "RENDER_LINT" not in r.stderr and "RENDER_WARN" not in r.stderr


def test_any_earlier_rejection_uses_up_the_one_stop(tmp_path):
    """SKILL.md allows one retry: a run rejected for another reason must not then be
    stopped by the lint as well."""
    r = render(tmp_path, payload(KEY_POINTS=[{"point": "P", "paragraph": "misnamed"}]))
    assert r.returncode == 1 and "RENDER_INVALID_ITEM" in r.stderr
    r = render(tmp_path, payload(TAGS=["x"]))
    assert r.returncode == 0 and "RENDER_WARN: TAGS has 1" in r.stderr
    (tmp_path / "json").mkdir()
    bad_json = tmp_path / "json" / "payload-x"
    bad_json.mkdir()
    (bad_json / "payload.json").write_text("{not json", encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT), "--payload-file", str(bad_json / "payload.json"),
                        "--output-dir", str(tmp_path / "json" / "reports")], capture_output=True, text=True)
    assert r.returncode == 1 and (bad_json / ".render-lint").exists()


def test_a_payload_that_is_not_an_object_is_rejected_like_any_other(tmp_path):
    """#54: valid JSON that is no object used to end in a traceback."""
    for i, data in enumerate(([], "x", None, 3)):
        sub = tmp_path / str(i)
        sub.mkdir()
        r = render(sub, data)
        assert r.returncode == 1
        assert r.stderr.startswith("ERROR:RENDER_PAYLOAD_INVALID ") and "Traceback" not in r.stderr
        assert (sub / "payload-x" / ".render-lint").exists()


# ---------- Key Point range, missing t, short transcripts (#69) ----------

def test_ten_key_points_pass(tmp_path):
    r = render(tmp_path, payload(KEY_POINTS=points(10)))
    assert r.returncode == 0 and r.stderr == ""


def test_max_key_points_moves_the_upper_limit(tmp_path):
    cases = [(14, "14", None), (15, "14", "KEY_POINTS has 15 items; write 3–14"), (6, "5", "write 3–5"),
             (2, "2", None), (3, "2", "KEY_POINTS has 3 items; write 2"), (2, "5", "write 3–5")]
    for i, (n, limit, problem) in enumerate(cases):
        sub = tmp_path / str(i)
        sub.mkdir()
        r = render(sub, payload(KEY_POINTS=points(n)), options=("--max-key-points", limit))
        assert r.returncode == (1 if problem else 0), r.stderr
        assert (problem in r.stderr) if problem else r.stderr == ""


def test_max_key_points_stays_inside_what_a_share_takes(tmp_path):
    sys.path.insert(0, str(SCRIPT.parent))
    from share_payload import KP_COUNT
    top = KP_COUNT[1]
    r = render(tmp_path, payload(KEY_POINTS=points(top)), options=("--max-key-points", str(top + 10)))
    assert r.returncode == 0
    assert f"RENDER_WARN: --max-key-points {top + 10} is outside 1–{top}; using {top}" in r.stderr
    (tmp_path / "more").mkdir()
    r = render(tmp_path / "more", payload(KEY_POINTS=points(top + 1)), options=("--max-key-points", str(top + 10)))
    assert r.returncode == 1 and f"write 3–{top}" in r.stderr


def test_a_revision_may_keep_the_number_of_key_points_the_user_asked_for(tmp_path):
    assert render(tmp_path, payload(KEY_POINTS=points(13)), options=("--max-key-points", "13")).returncode == 0
    target = str(reports(tmp_path)[0])
    r = render(tmp_path, payload(KEY_POINTS=points(13)), "--replace", target)
    assert r.returncode == 0 and r.stderr == ""
    r = render(tmp_path, payload(KEY_POINTS=points(14)), "--replace", target)
    assert r.returncode == 1 and "write 3–13" in r.stderr
    (tmp_path / "payload-x" / ".render-lint").unlink()
    r = render(tmp_path, payload(KEY_POINTS=points(14)), "--replace", target, options=("--max-key-points", "14"))
    assert r.returncode == 0 and r.stderr == ""


def test_key_points_without_a_time_warn_once_and_never_stop(tmp_path):
    kps = points(4)
    del kps[1]["t"]
    kps[3]["t"] = None
    r = render(tmp_path, payload(KEY_POINTS=kps))
    assert r.returncode == 0
    assert [line for line in r.stderr.splitlines() if line.startswith("RENDER_WARN")] == [
        "RENDER_WARN: KEY_POINTS[1], KEY_POINTS[3] have no t; shown without a time link"]
    r = render(tmp_path, payload(KEY_POINTS=kps), "--replace", str(reports(tmp_path)[0]))
    assert r.returncode == 0 and "KEY_POINTS[1], KEY_POINTS[3] have no t" in r.stderr


def transcript_file(monkeypatch, tmp_path, content):
    cache = tmp_path / "cache"
    path = cache / "video-lens" / "metadata" / f"{VIDEO_ID}.transcript.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))


def test_a_short_transcript_needs_no_details(monkeypatch, tmp_path):
    bare = payload(KEY_POINTS=points(3, detail=""))
    transcript_file(monkeypatch, tmp_path, {"videoId": VIDEO_ID, "lang": "en", "fallback": False, "words": 420})
    r = render(tmp_path, bare)
    assert r.returncode == 0 and r.stderr == ""
    r = render(tmp_path, bare, "--replace", str(reports(tmp_path)[0]))
    assert r.returncode == 0 and r.stderr == ""


def test_the_detail_rule_holds_for_long_or_unknown_transcripts(monkeypatch, tmp_path):
    for i, content in enumerate(({"words": 800}, {"lang": "en"}, {"words": "12"}, {"words": True}, {"words": 0}, [], "{broken")):
        transcript_file(monkeypatch, tmp_path, content)
        sub = tmp_path / str(i)
        sub.mkdir()
        r = render(sub, payload(KEY_POINTS=points(3, detail="")))
        assert r.returncode == 1 and "detail on 0 of 3" in r.stderr, content


# ---------- --schema prints the limits the lint uses (#87) ----------

def schema(*options):
    r = subprocess.run([sys.executable, str(SCRIPT), "--schema", *options], capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_schema_key_point_range_is_what_the_lint_takes(tmp_path):
    low, high, top = map(int, re.search(r"KEY_POINTS count: (\d+)–(\d+) \(--max-key-points N: up to (\d+)\)", schema()).groups())
    for n, ok in ((low - 1, False), (low, True), (high, True), (high + 1, False)):
        sub = tmp_path / str(n)
        sub.mkdir()
        assert (render(sub, payload(KEY_POINTS=points(n))).returncode == 0) is ok, n
    (tmp_path / "top").mkdir()
    r = render(tmp_path / "top", payload(KEY_POINTS=points(top)), options=("--max-key-points", str(top)))
    assert r.returncode == 0 and r.stderr == ""


def test_schema_markup_is_what_key_points_render(tmp_path):
    sys.path.insert(0, str(SCRIPT.parent))
    import render_report
    markup = re.search(r"KEY_POINTS markup: (.+)", schema()).group(1).split(", ")
    html = [render_report.inline(m) for m in markup]
    assert [re.fullmatch(r"<(\w+)>\w+</\1>", h).group(1) for h in html] == ["strong", "em", "code"]
    # Everything inline() can produce is listed.
    assert {t for t in render_report.ALLOWED_TAGS_BY_KEY["KEY_POINTS"]} - {"li", "a", "p"} == {"strong", "em", "code"}


def test_schema_t_rule_matches_the_warning(tmp_path):
    rule = re.search(r"KEY_POINTS t: (.+)", schema()).group(1)
    assert "the t of one OUTLINE entry" in rule
    kps = points(3)
    del kps[0]["t"]
    kps[1]["t"] = 7
    r = render(tmp_path, payload(KEY_POINTS=kps))
    assert r.returncode == 0
    consequence = rule.split("without one it is ")[1]
    assert r.stderr.count(consequence) == 2, r.stderr


def test_skill_md_gives_the_limits_and_markup_of_the_renderer():
    """#87: SKILL.md and the renderer disagreed, and the model believed SKILL.md."""
    import render_report as rr
    skill = (REPO_ROOT / "skills" / "video-lens" / "SKILL.md").read_text(encoding="utf-8")
    assert f"Write {rr.KP_MIN}–{rr.KP_MAX} of them" in skill
    assert f"- `KEY_POINTS` has {rr.KP_MIN}–{rr.KP_MAX} entries" in skill
    rule = next(line for line in skill.splitlines() if line.startswith("- In `why` and `detail`, use"))
    assert all(mark in rule for mark in ("`**bold**`", "`*italic*`", "`` `code` ``"))
    assert "--max-key-points N" in skill and "--schema" in skill
