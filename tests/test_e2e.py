"""Single end-to-end test — replaces all existing tests.
Runs the full pipeline: transcript → metadata → render → serve.
Run with: pytest tests/test_e2e.py -v
"""
import html as html_lib
import json, os, pathlib, re, shutil, socket, subprocess, sys, time, urllib.request
from datetime import date
from pathlib import Path

import pytest

REPO_ROOT         = Path(__file__).resolve().parent.parent
SCRIPT_DIR        = REPO_ROOT / "skills" / "video-lens" / "scripts"
GALLERY_SCRIPT_DIR = REPO_ROOT / "skills" / "video-lens-gallery" / "scripts"
TEMPLATE          = REPO_ROOT / "skills" / "video-lens" / "template.html"

sys.path.insert(0, str(SCRIPT_DIR))
from render_report import (
    RenderValidationError,
    _render_clean,
    render_from_payload,
    sanitise_payload,
)
import render_report  # for monkeypatching time.time

# "What are skills?" (2 min, 496K views) — short, stable, good for quick pipeline validation
VIDEO_ID = "bjdBVZa66oU"


SAMPLE_META = json.dumps({
    "videoId": "TEST_VIDEO_ID",
    "title": "Test Title",
    "channel": "Test Channel",
    "duration": "10 min",
    "publishDate": "Jan 01 2025",
    "generationDate": "2025-01-01",
    "summary": "Test summary.",
    "tags": ["test"],
    "keywords": ["Point"],
    "filename": "2025-01-01-000000-video-lens_test.html",
})


def sample_render_payload(**overrides):
    payload = {
        "VIDEO_ID": VIDEO_ID,
        "VIDEO_TITLE": "Test Video Title",
        "VIDEO_URL": f"https://www.youtube.com/watch?v={VIDEO_ID}",
        "META_LINE": "Test Channel · 10 min · Jan 01 2025 · 1.0M views",
        "SUMMARY": "E2E test summary.",
        "TAKEAWAY": "E2E test takeaway.",
        "KEY_POINTS": "<li><strong>Point</strong> — detail<p>More &ldquo;text&rdquo;.</p></li>",
        "OUTLINE": (
            f'<li><a class="ts" data-t="123" href="https://www.youtube.com/watch?v={VIDEO_ID}&t=123" '
            'target="_blank" rel="noopener noreferrer">▶ 2:03</a> — '
            '<span class="outline-title">Intro</span>'
            '<span class="outline-detail">Opening.</span></li>'
        ),
        "DESCRIPTION_SECTION": (
            '<details class="description-details"><summary>YouTube Description</summary>'
            '<div class="video-description">More links: '
            '<a href="https://example.com/path?q=1" target="_blank" rel="noopener">example</a>'
            '<br>Done.</div></details>'
        ),
        "VIDEO_LENS_META": SAMPLE_META,
    }
    payload.update(overrides)
    return payload


def new_shape_payload(**overrides):
    """Payload using the renderer-owns-meta shape (no VIDEO_LENS_META JSON blob)."""
    payload = {
        "VIDEO_ID": VIDEO_ID,
        "VIDEO_TITLE": "Test Video Title",
        "VIDEO_URL": f"https://www.youtube.com/watch?v={VIDEO_ID}",
        "META_LINE": "Test Channel · 10 min · Jan 01 2025 · 1.0M views",
        "SUMMARY": "E2E test summary.",
        "TAKEAWAY": "E2E test takeaway.",
        "KEY_POINTS": "<li><strong>Point</strong> — detail<p>More &ldquo;text&rdquo;.</p></li>",
        "OUTLINE": (
            f'<li><a class="ts" data-t="123" href="https://www.youtube.com/watch?v={VIDEO_ID}&t=123" '
            'target="_blank" rel="noopener noreferrer">▶ 2:03</a> — '
            '<span class="outline-title">Intro</span>'
            '<span class="outline-detail">Opening.</span></li>'
        ),
        "DESCRIPTION_SECTION": "",
        "TAGS": ["test", "demo"],
        "CHANNEL": "Test Channel",
        "DURATION": "10 min",
        "PUBLISH_DATE": "Jan 01 2025",
        "VIEWS": "1.0M views",
        "GENERATION_DATE": "2025-01-01",
        "GENERATION_DURATION_SECONDS": 42,
        "AGENT_MODEL": "claude-opus-4-7",
    }
    payload.update(overrides)
    return payload


def assert_render_validation(code, payload):
    with pytest.raises(RenderValidationError) as exc:
        sanitise_payload(payload)
    assert exc.value.code == code
    return exc.value.detail


def test_template_placeholders(tmp_path):
    """Fast, no-network check: all 10 keys replaced, no {{...}} remain."""
    out = tmp_path / "report.html"
    _render_clean({
        "VIDEO_ID":            "TEST_VIDEO_ID",
        "VIDEO_TITLE":         "TEST_VIDEO_TITLE",
        "VIDEO_URL":           "TEST_VIDEO_URL",
        "META_LINE":           "TEST_META_LINE",
        "SUMMARY":             "TEST_SUMMARY",
        "TAKEAWAY":            "TEST_TAKEAWAY",
        "KEY_POINTS":          "TEST_KEY_POINTS",
        "OUTLINE":             "TEST_OUTLINE",
        "DESCRIPTION_SECTION": "TEST_DESCRIPTION_SECTION",
        "VIDEO_LENS_META":     SAMPLE_META,
    }, str(out), template_path=TEMPLATE)
    html = out.read_text(encoding="utf-8")
    assert "{{" not in html, "Unreplaced placeholders found in rendered HTML"
    assert 'id="video-lens-meta"' in html


def test_render_empty_content_fails(tmp_path):
    """Empty SUMMARY must produce a typed ERROR exit, not a silent rendered file."""
    out = tmp_path / "report.html"
    payload = json.dumps({
        "VIDEO_ID": "x", "VIDEO_TITLE": "x", "VIDEO_URL": "x",
        "META_LINE": "", "SUMMARY": "",
        "KEY_POINTS": "<li>x</li>", "TAKEAWAY": "x",
        "OUTLINE": "<li>x</li>", "DESCRIPTION_SECTION": "",
        "VIDEO_LENS_META": SAMPLE_META,
    })
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"), str(out)],
        input=payload, capture_output=True, text=True, timeout=10,
    )
    assert r.returncode == 1
    assert "ERROR:RENDER_PAYLOAD_INVALID" in r.stderr
    assert "empty_keys=" in r.stderr
    assert not out.exists(), "Report file must NOT be written when content is empty"


def test_sanitise_payload_escapes_script_in_summary(tmp_path):
    out = tmp_path / "report.html"
    payload = sample_render_payload(SUMMARY="<script>alert(1)</script> & keep")
    render_from_payload(payload, str(out), template_path=TEMPLATE)
    html = out.read_text(encoding="utf-8")
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; keep" in html
    assert "<script>alert(1)</script>" not in html


def test_sanitise_payload_rejects_javascript_url_in_outline():
    detail = assert_render_validation(
        "RENDER_DISALLOWED_HTML",
        sample_render_payload(OUTLINE='<li><a href="javascript:alert(1)">x</a></li>'),
    )
    assert "key=OUTLINE" in detail


def test_sanitise_payload_rejects_disallowed_tag_in_key_points():
    detail = assert_render_validation(
        "RENDER_DISALLOWED_HTML",
        sample_render_payload(KEY_POINTS="<li><iframe src='evil'></iframe>x</li>"),
    )
    assert "key=KEY_POINTS" in detail


def test_sanitise_payload_rejects_list_valued_plain_text_keys():
    # 025-R1: KEY_POINTS and OUTLINE take arrays now (tests/test_render_arrays.py).
    detail = assert_render_validation(
        "RENDER_INVALID_TYPE",
        sample_render_payload(DESCRIPTION_SECTION=["<p>a</p>"]),
    )
    assert "key=DESCRIPTION_SECTION" in detail
    assert "got list" in detail


def test_sanitise_payload_rejects_event_handler():
    detail = assert_render_validation(
        "RENDER_DISALLOWED_HTML",
        sample_render_payload(KEY_POINTS='<li onclick="x">y</li>'),
    )
    assert "event handler onclick" in detail


def test_sanitise_payload_rejects_invalid_video_id():
    assert_render_validation(
        "RENDER_INVALID_VIDEO_ID",
        sample_render_payload(VIDEO_ID="abc<x>"),
    )


def test_sanitise_payload_rejects_invalid_video_url():
    assert_render_validation(
        "RENDER_INVALID_VIDEO_URL",
        sample_render_payload(VIDEO_URL="https://evil.example/"),
    )


def test_render_accepts_payload_without_meta_line(tmp_path):
    """META_LINE is optional — renderer composes it from CHANNEL/DURATION/PUBLISH_DATE/VIEWS."""
    out = tmp_path / "report.html"
    payload = new_shape_payload()
    del payload["META_LINE"]
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"), str(out)],
        input=json.dumps(payload), capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )
    assert r.returncode == 0, f"render failed: {r.stderr}"
    html = out.read_text(encoding="utf-8")
    assert "Test Channel · 10 min · Jan 01 2025 · 1.0M views" in html


def test_render_payload_file_argument(tmp_path):
    """--payload-file reads JSON from a file (used when quotes would mangle a heredoc)."""
    out = tmp_path / "report.html"
    payload_file = tmp_path / "payload.json"
    payload = sample_render_payload(
        KEY_POINTS='<li><strong>Quote</strong> — said <em>"failures are rare"</em></li>'
    )
    payload_file.write_text(json.dumps(payload), encoding="utf-8")
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"),
         str(out), "--payload-file", str(payload_file)],
        capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )
    assert r.returncode == 0, f"render failed: {r.stderr}"
    html = out.read_text(encoding="utf-8")
    assert "&#x27;failures are rare&#x27;" in html or "failures are rare" in html


def test_render_payload_file_missing(tmp_path):
    """Missing --payload-file path emits a typed ERROR."""
    out = tmp_path / "report.html"
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"),
         str(out), "--payload-file", str(tmp_path / "does-not-exist.json")],
        capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )
    assert r.returncode == 1
    assert "ERROR:RENDER_PAYLOAD_FILE_UNREADABLE" in r.stderr


def test_render_rejects_path_traversal_without_test_bypass():
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env.pop("VIDEO_LENS_ALLOW_ANY_PATH", None)
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"), "/tmp/video-lens_escape.html"],
        input=json.dumps(sample_render_payload()),
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
    )
    assert r.returncode == 1
    assert "ERROR:RENDER_INVALID_OUTPUT_PATH" in r.stderr


def test_sanitise_payload_preserves_legitimate_outline_and_description():
    clean = sanitise_payload(sample_render_payload())
    assert f"https://www.youtube.com/watch?v={VIDEO_ID}&amp;t=123" in clean["OUTLINE"]
    assert 'class="ts"' in clean["OUTLINE"]
    assert 'data-t="123"' in clean["OUTLINE"]
    assert 'rel="noopener noreferrer"' in clean["OUTLINE"]
    assert 'class="outline-title"' in clean["OUTLINE"]
    assert 'class="outline-detail"' in clean["OUTLINE"]
    assert 'href="https://example.com/path?q=1"' in clean["DESCRIPTION_SECTION"]
    assert 'rel="noopener noreferrer"' in clean["DESCRIPTION_SECTION"]


def test_renderer_builds_meta_from_new_shape(tmp_path):
    """New shape: renderer constructs VIDEO_LENS_META from structured fields."""
    out = tmp_path / "report.html"
    payload = new_shape_payload()
    clean = sanitise_payload(payload, str(out))
    meta = json.loads(clean["VIDEO_LENS_META"].replace("<\\/", "</"))
    assert meta["videoId"] == VIDEO_ID
    assert meta["title"] == "Test Video Title"
    assert meta["channel"] == "Test Channel"
    assert meta["duration"] == "10 min"
    assert meta["publishDate"] == "Jan 01 2025"
    assert meta["generationDate"] == "2025-01-01"
    assert meta["summary"] == "E2E test summary."
    assert meta["tags"] == ["test", "demo"]
    assert meta["keywords"] == ["Point"]
    assert meta["filename"] == "report.html"
    assert meta["agentModel"] == "claude-opus-4-7"
    assert meta["durationSeconds"] == 42
    assert re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", meta["generatedAt"])
    _render_clean(clean, str(out), template_path=TEMPLATE)
    html = out.read_text(encoding="utf-8")
    assert 'id="video-lens-meta"' in html
    assert "{{" not in html


def test_renderer_keywords_are_li_aware(tmp_path):
    """CH1: only the FIRST <strong> of each <li> is a keyword, not inline ones."""
    kp = (
        "<li><strong>Headline A</strong> — short<p>The "
        "<strong>inline term</strong> should not appear in keywords.</p></li>"
        "<li><strong>Headline B</strong> — second<p>More text "
        "with <em>emphasis</em> and another <strong>inline</strong> term.</p></li>"
    )
    payload = new_shape_payload(KEY_POINTS=kp)
    clean = sanitise_payload(payload, "/tmp/x.html")
    meta = json.loads(clean["VIDEO_LENS_META"].replace("<\\/", "</"))
    assert meta["keywords"] == ["Headline A", "Headline B"]


def test_renderer_summary_truncates_on_word_boundary(tmp_path):
    """CH2: truncation breaks on whitespace and appends an ellipsis."""
    long_summary = ("alpha beta gamma " * 30).strip()  # > 300 chars
    payload = new_shape_payload(SUMMARY=long_summary)
    clean = sanitise_payload(payload, "/tmp/x.html")
    meta = json.loads(clean["VIDEO_LENS_META"].replace("<\\/", "</"))
    assert meta["summary"].endswith("…")
    assert len(meta["summary"]) <= 301
    # truncation point must be at a word boundary — no torn final word
    body = meta["summary"][:-1]  # strip ellipsis
    assert not body.endswith(" ")
    assert body.split()[-1] in {"alpha", "beta", "gamma"}


def test_renderer_unescapes_entities_in_summary(tmp_path):
    """CH2: SUMMARY HTML entities are decoded in meta.summary."""
    payload = new_shape_payload(SUMMARY="A &mdash; B &amp; C")
    clean = sanitise_payload(payload, "/tmp/x.html")
    meta = json.loads(clean["VIDEO_LENS_META"].replace("<\\/", "</"))
    assert meta["summary"] == "A — B & C"


def test_renderer_new_shape_optional_fields_default_empty(tmp_path):
    """Missing optional fields render as empty strings / empty array; info metadata is optional."""
    payload = new_shape_payload()
    for k in (
        "TAGS",
        "CHANNEL",
        "DURATION",
        "PUBLISH_DATE",
        "GENERATION_DATE",
        "GENERATION_DURATION_SECONDS",
        "AGENT_MODEL",
    ):
        payload.pop(k, None)
    clean = sanitise_payload(payload, "/tmp/x.html")
    meta = json.loads(clean["VIDEO_LENS_META"].replace("<\\/", "</"))
    assert meta["tags"] == []
    assert meta["channel"] == ""
    assert meta["agentModel"] == ""
    assert "durationSeconds" not in meta


def test_renderer_accepts_string_generation_duration():
    """GENERATION_DURATION_SECONDS may arrive from a shell calculation as a string."""
    payload = new_shape_payload(GENERATION_DURATION_SECONDS="7")
    clean = sanitise_payload(payload, "/tmp/x.html")
    meta = json.loads(clean["VIDEO_LENS_META"].replace("<\\/", "</"))
    assert meta["durationSeconds"] == 7


@pytest.mark.parametrize("value", ["abc", "-1", True, 1.5])
def test_renderer_rejects_invalid_generation_duration(value):
    """GENERATION_DURATION_SECONDS must be a non-negative integer if supplied."""
    payload = new_shape_payload(GENERATION_DURATION_SECONDS=value)
    detail = assert_render_validation("RENDER_INVALID_META_JSON", payload)
    assert "GENERATION_DURATION_SECONDS" in detail


def test_renderer_rejects_non_list_tags():
    """TAGS must be a JSON array — string is rejected with RENDER_INVALID_META_JSON."""
    payload = new_shape_payload(TAGS="not-a-list")
    with pytest.raises(RenderValidationError) as exc:
        sanitise_payload(payload, "/tmp/x.html")
    assert exc.value.code == "RENDER_INVALID_META_JSON"


def test_renderer_normalizes_and_dedupes_tags():
    """New reports embed normalized tags (lowercase, hyphen→space, deduped) so the
    feedback loop and gallery see a consistent vocabulary at the write point (F4)."""
    payload = new_shape_payload(TAGS=["AI-Coding", "ai coding", "  LLM  ", "llm", 5])
    clean = sanitise_payload(payload, "/tmp/x.html")
    meta = json.loads(clean["VIDEO_LENS_META"].replace("<\\/", "</"))
    assert meta["tags"] == ["ai coding", "llm"]  # folded, deduped, non-str dropped


def test_sanitiser_passes_bare_br_in_description():
    """N4: bare <br> in DESCRIPTION_SECTION sanitises through (allowlisted)."""
    payload = sample_render_payload(DESCRIPTION_SECTION=(
        '<details class="description-details"><summary>YouTube Description</summary>'
        '<div class="video-description">line1<br>line2<br/>line3</div></details>'
    ))
    clean = sanitise_payload(payload)
    # Both forms emit a self-closed start tag with no separate end tag.
    assert clean["DESCRIPTION_SECTION"].count("<br>") == 2
    assert "</br>" not in clean["DESCRIPTION_SECTION"]


def test_sanitiser_passes_unknown_entity():
    """N4: unknown named entity refs pass through verbatim (browser handles)."""
    payload = sample_render_payload(KEY_POINTS=(
        "<li><strong>X</strong> &nonsense; y<p>Then &mdash; ok.</p></li>"
    ))
    clean = sanitise_payload(payload)
    assert "&nonsense;" in clean["KEY_POINTS"]
    assert "&mdash;" in clean["KEY_POINTS"]


def test_sanitiser_rejects_nested_anchor_without_href_in_description():
    """N4: a nested <a> in DESCRIPTION_SECTION must still carry href; bare <a> is rejected."""
    payload = sample_render_payload(DESCRIPTION_SECTION=(
        '<details class="description-details"><summary>YouTube Description</summary>'
        '<div class="video-description">'
        '<a href="https://example.com" target="_blank" rel="noopener noreferrer">'
        'outer <a>inner</a> tail</a></div></details>'
    ))
    with pytest.raises(RenderValidationError) as exc:
        sanitise_payload(payload)
    assert exc.value.code == "RENDER_DISALLOWED_HTML"
    assert "a href missing" in exc.value.detail


def _free_port():
    """A port nothing listens on, so serve tests never touch a real server on 8765."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(report, port, tmp_path, path_prefix=None):
    env = {**os.environ, "NO_BROWSER": "1", "XDG_CACHE_HOME": str(tmp_path / "cache"),
           "VIDEO_LENS_PORT": str(port)}
    if path_prefix:
        env["PATH"] = f"{path_prefix}{os.pathsep}{env['PATH']}"
    return subprocess.run(["bash", str(SCRIPT_DIR / "serve_report.sh"), str(report)],
                          capture_output=True, text=True, timeout=15, env=env)


def _stop_served(tmp_path):
    """Kill the server serve_report.sh started for this test, and only that one."""
    pid_file = tmp_path / "cache" / "video-lens" / "server.pid"
    if pid_file.exists():
        try:
            os.kill(int(pid_file.read_text().strip()), 15)
        except (ValueError, ProcessLookupError):
            pass


def _stray_server(directory, port, protected=False):
    """A server on `port` that serve_report.sh did not start (no PID file): a plain python
    http.server, or library_server.py when `protected`."""
    program = [str(SCRIPT_DIR / "library_server.py")] if protected else ["-m"]
    proc = subprocess.Popen(
        [sys.executable, *program, "http.server", str(port), "--bind", "127.0.0.1",
         "--directory", str(directory)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    end = time.monotonic() + 5
    while time.monotonic() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return proc
        except OSError:
            time.sleep(0.05)
    proc.kill()
    raise AssertionError(f"stray server on {port} never came up")


def _hide_lsof(tmp_path):
    """PATH prefix whose lsof finds nothing, as on Windows or a minimal Linux image."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "lsof"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    return bin_dir


def _render_sample(out):
    _render_clean({
        "VIDEO_ID":            VIDEO_ID,
        "VIDEO_TITLE":         "Test Video Title",
        "VIDEO_URL":           f"https://www.youtube.com/watch?v={VIDEO_ID}",
        "META_LINE":           "Test Channel",
        "SUMMARY":             "E2E test summary.",
        "TAKEAWAY":            "E2E test takeaway.",
        "KEY_POINTS":          "<li><strong>Point</strong> — detail</li>",
        "OUTLINE":             f'<li><a class="ts" data-t="0" href="https://www.youtube.com/watch?v={VIDEO_ID}&t=0" target="_blank">▶ 0:00</a> — <span class="outline-title">Intro</span><span class="outline-detail"> Opening.</span></li>',
        "DESCRIPTION_SECTION": "",
        "VIDEO_LENS_META":     SAMPLE_META,
    }, str(out), template_path=TEMPLATE)


def test_render_and_serve(tmp_path):
    """Fast, no-network check: render with canned data and verify HTTP serve."""
    out = tmp_path / "report.html"
    _render_clean({
        "VIDEO_ID":            VIDEO_ID,
        "VIDEO_TITLE":         "Test Video Title",
        "VIDEO_URL":           f"https://www.youtube.com/watch?v={VIDEO_ID}",
        "META_LINE":           "Test Channel · 10 min · Jan 01 2025 · 1.0M views",
        "SUMMARY":             "E2E test summary.",
        "TAKEAWAY":            "E2E test takeaway.",
        "KEY_POINTS":          "<li><strong>Point</strong> — detail</li>",
        "OUTLINE":             f'<li><a class="ts" data-t="0" href="https://www.youtube.com/watch?v={VIDEO_ID}&t=0" target="_blank">▶ 0:00</a> — <span class="outline-title">Intro</span><span class="outline-detail"> Opening.</span></li>',
        "DESCRIPTION_SECTION": "",
        "VIDEO_LENS_META":     SAMPLE_META,
    }, str(out), template_path=TEMPLATE)
    assert out.exists()
    html = out.read_text(encoding="utf-8")
    assert VIDEO_ID in html
    assert "{{" not in html
    assert 'id="video-lens-meta"' in html
    assert 'id="summary"' in html
    assert 'id="takeaway"' in html
    assert 'id="key-points"' in html
    assert 'class="ts"' in html
    assert 'data-t=' in html
    assert 'class="outline-title"' in html
    assert 'class="outline-detail"' in html

    # Serve and verify HTTP
    port = _free_port()
    try:
        r = _serve(out, port, tmp_path)
        assert r.returncode == 0, f"serve_report failed:\n{r.stderr}"
        assert f"HTML_REPORT: {out}" in r.stdout
        # HTML_REPORT: is printed only once the URL answers, so no wait is needed.
        resp = urllib.request.urlopen(f"http://127.0.0.1:{port}/{out.name}", timeout=5)
        assert resp.status == 200
    finally:
        _stop_served(tmp_path)


@pytest.mark.skipif(not shutil.which("lsof"), reason="takeover needs lsof to name the holder")
def test_serve_takes_over_untracked_server(tmp_path):
    """A stale http.server for this directory with no PID file is replaced, not bind-failed."""
    out = tmp_path / "report.html"
    _render_sample(out)
    port = _free_port()
    stray = _stray_server(tmp_path, port)
    try:
        r = _serve(out, port, tmp_path)
        assert r.returncode == 0, f"serve_report failed:\n{r.stderr}"
        assert f"HTML_REPORT: {out}" in r.stdout
        assert stray.wait(timeout=5) is not None           # taken over, not reused
        assert (tmp_path / "cache" / "video-lens" / "server.pid").exists()
        resp = urllib.request.urlopen(f"http://127.0.0.1:{port}/{out.name}", timeout=5)
        assert resp.status == 200
    finally:
        stray.kill()
        _stop_served(tmp_path)


def test_serve_reuses_a_server_it_cannot_identify(tmp_path):
    """#6: without lsof the port's holder has no name. If it already returns this
    report, reuse it rather than start a second listener: Windows lets both bind
    and then routes requests to either one."""
    out = tmp_path / "report.html"
    _render_sample(out)
    port = _free_port()
    stray = _stray_server(tmp_path, port, protected=True)
    try:
        r = _serve(out, port, tmp_path, path_prefix=_hide_lsof(tmp_path))
        assert r.returncode == 0, f"serve_report failed:\n{r.stderr}"
        assert f"HTML_REPORT: {out}" in r.stdout
        assert "Reusing the server" in r.stderr
        assert stray.poll() is None                        # still the one serving
        assert not (tmp_path / "cache" / "video-lens" / "server.pid").exists()
    finally:
        stray.kill()
        _stop_served(tmp_path)


@pytest.mark.parametrize("hide_lsof", [False, True], ids=["lsof", "no-lsof"])
def test_serve_refuses_a_server_for_another_directory(tmp_path, hide_lsof):
    """#6: a server on the port that does not return this report is neither killed
    nor trusted. Its directory sits inside ours, so a substring match on the
    command line would wrongly take it over."""
    out = tmp_path / "report.html"
    _render_sample(out)
    other = tmp_path / "other"
    other.mkdir()
    port = _free_port()
    stray = _stray_server(other, port)
    try:
        r = _serve(out, port, tmp_path, path_prefix=_hide_lsof(tmp_path) if hide_lsof else None)
        assert r.returncode == 1, r.stdout + r.stderr
        assert "ERROR:SERVE_PORT_BUSY" in r.stderr
        assert "HTML_REPORT:" not in r.stdout
        assert stray.poll() is None
    finally:
        stray.kill()
        _stop_served(tmp_path)


@pytest.mark.parametrize("port", ["abc", "80", "70000", "8765 9"])
def test_serve_rejects_an_invalid_port(tmp_path, port):
    out = tmp_path / "report.html"
    _render_sample(out)
    r = _serve(out, port, tmp_path)
    assert r.returncode == 1
    assert "ERROR:SERVE_PORT_INVALID" in r.stderr


def test_to_posix_lowercases_the_drive_letter_under_old_bash():
    """macOS ships bash 3.2, which rejects ${var,,} as a bad substitution."""
    script = (SCRIPT_DIR / "serve_report.sh").read_text(encoding="utf-8")
    func = re.search(r"^to_posix\(\) \{\n.*?^\}\n", script, re.M | re.S).group(0)
    r = subprocess.run(["bash", "-c", func + 'to_posix "$1"', "bash", r"C:\Users\me\report.html"],
                       capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, r.stderr
    assert r.stdout == "/c/Users/me/report.html\n"


def _open_url(bin_dir, url, tools=()):
    """Run serve_report.sh's open_url with a PATH that holds only fake `tools`, each of
    which writes its argv, one per line, to <bin_dir>/<tool>.args."""
    script = (SCRIPT_DIR / "serve_report.sh").read_text(encoding="utf-8")
    func = re.search(r"^open_url\(\) \{\n.*?^\}\n", script, re.M | re.S).group(0)
    bin_dir.mkdir()
    for tool in tools:
        fake = bin_dir / tool
        fake.write_text(f'#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done > "{fake}.args"\n')
        fake.chmod(0o755)
    return subprocess.run([shutil.which("bash"), "-c", func + 'open_url "$1"', "bash", url],
                          capture_output=True, text=True, timeout=10, env={"PATH": str(bin_dir)})


def test_open_url_on_windows_passes_the_url_as_one_plain_argument(tmp_path):
    """Without open or xdg-open (Git Bash, Cygwin), rundll32 opens the report. The URL
    reaches it unchanged, so & | ^ ' in a path cannot start another command."""
    url = "http://localhost:8765/reports/a&calc|b^c'd.html"
    r = _open_url(tmp_path / "bin", url, tools=["rundll32.exe"])
    assert r.returncode == 0, r.stderr
    args = (tmp_path / "bin" / "rundll32.exe.args").read_text().splitlines()
    assert args == ["url.dll,FileProtocolHandler", url]
    assert r.stdout == ""


def test_open_url_prefers_open_and_falls_back_to_a_hint(tmp_path):
    url = "http://localhost:8765/x.html"
    _open_url(tmp_path / "both", url, tools=["open", "rundll32.exe"])
    assert (tmp_path / "both" / "open.args").read_text() == url + "\n"
    assert not (tmp_path / "both" / "rundll32.exe.args").exists()
    r = _open_url(tmp_path / "none", url)
    assert r.stdout == f"Open {url} in your browser\n"


# Plays Windows for one import: the script's own `import os` gets an os whose name is
# "nt", so its console block runs, while pathlib and the rest keep the real os.
WINDOWS_CONSOLE_PROBE = (
    "import os, sys, types\n"
    "import argparse, concurrent.futures, datetime, html.parser, json, pathlib, re, shutil\n"
    "import subprocess, time, unicodedata, urllib.parse\n"
    "class FakeOs(types.ModuleType):\n"
    "    name = 'nt'\n"
    "    def __getattr__(self, attr): return getattr(os, attr)\n"
    "sys.path.insert(0, {scripts!r})\n"
    "sys.modules['os'] = FakeOs('os')\n"
    "import {module}\n"
    "sys.modules['os'] = os\n"
    "print('manifest.json \\u2192 \\U0001f517 Caf\\u00e9 \\u6771\\u4eac')\n"
    "print('\\u2192', file=sys.stderr)\n"
)


@pytest.mark.parametrize("scripts, module", [
    (SCRIPT_DIR, "render_report"),
    (GALLERY_SCRIPT_DIR, "build_index"),
    (GALLERY_SCRIPT_DIR, "backfill_meta"),
], ids=["render_report", "build_index", "backfill_meta"])
def test_scripts_without_venv_env_print_utf8_on_windows(tmp_path, scripts, module):
    """These scripts do not import venv_env, so they switch a cp1252 Windows console to
    UTF-8 themselves; build_index's "manifest.json →" line crashed there before."""
    probe = tmp_path / "probe.py"
    probe.write_text(WINDOWS_CONSOLE_PROBE.format(scripts=str(scripts), module=module),
                     encoding="utf-8")
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}  # what a Windows console gives Python
    r = subprocess.run([sys.executable, str(probe)], capture_output=True, env=env, timeout=30)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert r.stdout.decode("utf-8") == "manifest.json → \U0001f517 Café 東京\n"
    assert r.stderr.decode("utf-8") == "→\n"


def test_build_index(tmp_path):
    """Fast, no-network check: build_index.py scans reports and writes manifest.json."""
    BUILD_INDEX = GALLERY_SCRIPT_DIR / "build_index.py"

    # Create two sample reports with video-lens-meta blocks
    vid, title, gen_date = "bjdBVZa66oU", "Test Video One", "2025-01-01"
    meta = json.dumps({
        "videoId": vid,
        "title": title,
        "channel": "Test Channel",
        "duration": "5 min",
        "publishDate": "Jan 01 2025",
        "generationDate": gen_date,
        "summary": f"Summary for {title}.",
        "tags": ["test"],
        "keywords": ["Point"],
        "filename": f"{gen_date}-000000-video-lens_test_0.html",
    })
    report = tmp_path / f"{gen_date}-000000-video-lens_test_0.html"
    report.write_text(
        f'<html><body><script type="application/json" id="video-lens-meta">{meta}</script></body></html>',
        encoding="utf-8",
    )

    r = subprocess.run(
        [sys.executable, str(BUILD_INDEX), "--dir", str(tmp_path)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, f"build_index failed:\n{r.stderr}"

    manifest_path = tmp_path / "manifest.json"
    assert manifest_path.exists(), "manifest.json not created"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["count"] == 1
    assert len(manifest["reports"]) == 1
    assert manifest["reports"][0]["title"] == "Test Video One"


def test_build_index_normalize_tags_folds_variants():
    """_normalize_tags: lowercase, hyphen→space, dedupe in first-seen order (F4)."""
    sys.path.insert(0, str(GALLERY_SCRIPT_DIR))
    from build_index import _normalize_tags  # type: ignore
    assert _normalize_tags(["AI-Coding", "ai coding", "LLM", "llm"]) == ["ai coding", "llm"]
    assert _normalize_tags(["  Developer   Tools  "]) == ["developer tools"]
    assert _normalize_tags(["ok", 123, None, ""]) == ["ok"]


def test_build_index_folds_tags_in_manifest(tmp_path):
    """End-to-end: build_index writes a manifest with tags folded to normalized form."""
    BUILD_INDEX = GALLERY_SCRIPT_DIR / "build_index.py"
    meta = json.dumps({
        "videoId": "bjdBVZa66oU",
        "title": "T",
        "tags": ["AI-Coding", "ai coding", "Productivity"],
        "keywords": ["P"],
    })
    report = tmp_path / "2025-01-01-000000-video-lens_test_0.html"
    report.write_text(
        f'<html><body><script type="application/json" id="video-lens-meta">{meta}</script></body></html>',
        encoding="utf-8",
    )

    r = subprocess.run(
        [sys.executable, str(BUILD_INDEX), "--dir", str(tmp_path)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, f"build_index failed:\n{r.stderr}"
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["reports"][0]["tags"] == ["ai coding", "productivity"]


def test_build_index_skips_dev_sample(tmp_path):
    """`task dev` writes video-lens_sample_output.html into reports/; neither scan lists it."""
    BUILD_INDEX = GALLERY_SCRIPT_DIR / "build_index.py"

    def report(title):
        meta = json.dumps({"videoId": "bjdBVZa66oU", "title": title, "tags": [], "keywords": []})
        return f'<html><body><script type="application/json" id="video-lens-meta">{meta}</script></body></html>'

    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()
    (reports_dir / "video-lens_sample_output.html").write_text(report("Sample"), encoding="utf-8")
    (tmp_path / "video-lens_sample_output.html").write_text(report("Sample"), encoding="utf-8")
    (reports_dir / "2025-01-01-000000-video-lens_real.html").write_text(report("Real"), encoding="utf-8")

    r = subprocess.run(
        [sys.executable, str(BUILD_INDEX), "--dir", str(tmp_path)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, f"build_index failed:\n{r.stderr}"
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert [m["title"] for m in manifest["reports"]] == ["Real"]


def test_backfill_meta_escapes_script_closers(tmp_path):
    """backfill_meta must match render_report._serialize_meta and escape </ in JSON."""
    BACKFILL = GALLERY_SCRIPT_DIR / "backfill_meta.py"
    BUILD_INDEX = GALLERY_SCRIPT_DIR / "build_index.py"

    # Report without a meta block; title contains a literal </script> closer.
    html = (
        "<html><head><title>Break </script> me — video-lens</title></head>"
        '<body><p class="meta-line">Chan · 1 min · Jan 01 2025</p>'
        '<section id="summary"><p>Summary with </script> too.</p></section>'
        "</body></html>"
    )
    report = tmp_path / "2025-01-01-000000-video-lens_escape.html"
    report.write_text(html, encoding="utf-8")

    r = subprocess.run(
        [sys.executable, str(BACKFILL), "--dir", str(tmp_path)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, f"backfill failed:\n{r.stderr}\n{r.stdout}"
    assert "updated:" in r.stdout

    patched = report.read_text(encoding="utf-8")
    assert 'id="video-lens-meta">' in patched
    # Raw closer must not appear inside the JSON script body.
    meta_start = patched.index('id="video-lens-meta">') + len('id="video-lens-meta">')
    meta_end = patched.index("</script>", meta_start)
    meta_body = patched[meta_start:meta_end]
    assert "</script>" not in meta_body
    assert "<\\/" in meta_body

    # build_index must still extract the escaped payload.
    r2 = subprocess.run(
        [sys.executable, str(BUILD_INDEX), "--dir", str(tmp_path)],
        capture_output=True, text=True,
    )
    assert r2.returncode == 0, f"build_index failed:\n{r2.stderr}"
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["count"] == 1
    assert "</script>" in manifest["reports"][0]["title"]


def test_backfill_meta_reads_the_037_report_shape(tmp_path):
    """037 A2: a report in the new shell (ol.kp-list, <h2 id=…>, facts line on its own,
    no embed iframe) still backfills. A rendered report with its meta block removed."""
    report = tmp_path / "2025-01-01-000000-video-lens_bjdBVZa66oU_x.html"
    render_from_payload(sample_render_payload(
        KEY_POINTS=[{"point": "First **point**", "why": "w", "detail": "d"},
                    {"point": "Second", "why": "w2"}],
        OUTLINE=[{"t": 0, "title": "Intro"}, {"t": 60, "title": "Next"}]),
        str(report), template_path=TEMPLATE)
    html = report.read_text(encoding="utf-8")
    assert '<ol class="kp-list">' in html and '<h2 id="summary-h">Summary</h2>' in html
    html = re.sub(r'<script type="application/json" id="video-lens-(meta|data)">.*?</script>', "",
                  html, flags=re.S)
    report.write_text(html, encoding="utf-8")

    r = subprocess.run([sys.executable, str(GALLERY_SCRIPT_DIR / "backfill_meta.py"), "--dir", str(tmp_path)],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "updated:" in r.stdout, r.stderr
    raw = re.search(r'id="video-lens-meta">(.*?)</script>', report.read_text(encoding="utf-8"), re.S).group(1)
    meta = json.loads(raw.replace("<\\/", "</"))
    assert meta["videoId"] == VIDEO_ID
    assert (meta["channel"], meta["duration"], meta["publishDate"]) == ("Test Channel", "10 min", "Jan 01 2025")
    assert meta["summary"] == "E2E test summary."
    assert meta["keywords"] == ["First point", "Second"]
    assert meta["title"] == "Test Video Title"   # 038 B12: no " · video-lens"


@pytest.mark.parametrize("title,expected", [
    ("<title>Talk &amp; more · video-lens</title>", "Talk & more"),
    ("<title>Talk &amp; more &middot; video-lens</title>", "Talk & more"),
    ("<title>Old talk — video-lens</title>", "Old talk"),
    ("<title>Old talk - video-lens</title>", "Old talk"),
    ("<title>A · B</title>", "A · B"),
])
def test_backfill_title_drops_the_site_suffix_in_both_shapes(title, expected):
    sys.path.insert(0, str(GALLERY_SCRIPT_DIR))
    import backfill_meta
    assert backfill_meta.extract_title(title) == expected


# --- preflight ---

from preflight import (  # noqa: E402
    extract_video_id,
    find_duplicate,
    parse_request,
    probe_capabilities,
    read_existing_tags,
    sweep_stale_payloads,
)


@pytest.mark.parametrize("inp,expected", [
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("https://youtu.be/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("https://youtu.be/dQw4w9WgXcQ?t=30", "dQw4w9WgXcQ"),
    ("https://www.youtube.com/embed/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("https://www.youtube.com/live/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("youtu.be/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
])
def test_preflight_extracts_id_from_each_url_form(inp, expected):
    vid, err = extract_video_id(inp)
    assert err is None
    assert vid == expected


def test_preflight_rejects_shorts():
    _, err = extract_video_id("https://www.youtube.com/shorts/dQw4w9WgXcQ")
    assert err == "SHORTS_NOT_SUPPORTED"


def test_preflight_invalid_input():
    _, err = extract_video_id("https://example.com/x")
    assert err == "INVALID_INPUT"


@pytest.mark.parametrize("inp,expected", [
    ("Spanish", ("es", "")),
    ("english", ("en", "")),
    ("fr", ("fr", "")),
    ("", ("", "")),
    ("klingon", ("", "klingon")),
    # 025 S1: the phrases SKILL.md triggers on used to pass through as the code.
    ("in Spanish", ("es", "")),
    ("French subtitles", ("fr", "")),
    ("with English captions", ("en", "")),
    ("en español", ("es", "")),
    ("auf Deutsch", ("de", "")),
    ("dutch", ("nl", "")),
    ("pt-BR", ("pt-br", "")),
    ("in es", ("es", "")),
    ("de subtitles", ("de", "")),
    # 027-B1: "en" is filler ("resumen en español"), but among filler alone it is English.
    ("en", ("en", "")),
    ("en subtitles", ("en", "")),
    ("in en", ("en", "")),
    ("with en captions", ("en", "")),
    # Unknown codes pass through; fetch_transcript.py warns about them.
    ("nl", ("nl", "")),
])
def test_preflight_parses_language_requests(inp, expected):
    assert parse_request(inp) == expected


@pytest.mark.parametrize("inp,expected", [
    ("focus on the pricing part", ("", "focus on the pricing part")),
    # Two-letter words inside a sentence are not codes.
    ("focus on it", ("", "focus on it")),
    ("resumen de la charla", ("", "resumen de la charla")),
    # "polish" is too often the verb to count as the language.
    ("polish the takeaway", ("", "polish the takeaway")),
    # A language plus more: the code, and the request verbatim.
    ("in Spanish,  focus on pricing", ("es", "in Spanish, focus on pricing")),
    ("Spanish, focus on pricing", ("es", "Spanish, focus on pricing")),
    ("focus on pricing, German please", ("de", "focus on pricing, German please")),
    ("focus on pricing with French subtitles", ("fr", "focus on pricing with French subtitles")),
    # Code-shaped filler words other than "en" never count as a language.
    ("resumen en video", ("", "resumen en video")),
    # 027-B2: a language name inside the topic is not a transcript language.
    ("focus on the German economy", ("", "focus on the German economy")),
    ("explain the thai food part", ("", "explain the thai food part")),
    ("explain it in plain English", ("", "explain it in plain English")),
    ("the German economy part, in French", ("fr", "the German economy part, in French")),
])
def test_preflight_carries_other_requests_as_extra(inp, expected):
    assert parse_request(inp) == expected


def test_preflight_main_emits_extra_request(monkeypatch, capsys, tmp_path):
    rc, out = _run_preflight_main(
        monkeypatch, capsys, tmp_path,
        ["preflight.py", "--", "https://youtu.be/dQw4w9WgXcQ focus on the pricing part"],
    )
    assert rc == 0
    assert "LANG_CODE: \n" in out
    assert "EXTRA_REQUEST: focus on the pricing part\n" in out


def test_preflight_main_omits_extra_request_for_a_language(monkeypatch, capsys, tmp_path):
    rc, out = _run_preflight_main(
        monkeypatch, capsys, tmp_path, ["preflight.py", "--", "dQw4w9WgXcQ in Spanish"],
    )
    assert rc == 0
    assert "LANG_CODE: es\n" in out
    assert "EXTRA_REQUEST:" not in out


def _fake_machine(monkeypatch, tmp_path, *, apple_silicon, tools=(), mlx=False,
                  ytdlp="2026.08.19", share_offer=False):
    import preflight  # type: ignore
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    if not share_offer:
        _write_share_config(tmp_path, {"offer": False})
    monkeypatch.setattr(preflight, "whisper_platform_supported", lambda: apple_silicon)
    monkeypatch.setattr(preflight.shutil, "which",
                        lambda name: f"/bin/{name}" if name in tools else None)
    monkeypatch.setenv("VIDEO_LENS_VENV", str(tmp_path / "no-venv"))
    monkeypatch.setattr(preflight, "module_available",
                        lambda name: mlx and name == "mlx_whisper")
    calls = []

    def version():
        calls.append(1)
        return tuple(int(p) for p in ytdlp.split(".")), ytdlp
    monkeypatch.setattr(preflight, "ytdlp_version", version)
    return calls


def test_capabilities_on_a_ready_apple_silicon_mac(monkeypatch, tmp_path):
    _fake_machine(monkeypatch, tmp_path, apple_silicon=True,
                  tools=("ffmpeg", "yt-dlp"), mlx=True)
    assert probe_capabilities() == ["whisper", "mlx-whisper", "ffmpeg", "yt-dlp"]


def test_capabilities_flag_a_yt_dlp_too_old_for_audio(monkeypatch, tmp_path):
    _fake_machine(monkeypatch, tmp_path, apple_silicon=True,
                  tools=("yt-dlp",), ytdlp="2026.03.17")
    assert probe_capabilities() == ["whisper", "yt-dlp-outdated"]


def test_capabilities_without_apple_silicon_omit_whisper(monkeypatch, tmp_path):
    """025 S5: Linux, Windows and Intel Macs never get the fallback offered, and
    pay no yt-dlp subprocess for a version only the fallback needs."""
    calls = _fake_machine(monkeypatch, tmp_path, apple_silicon=False,
                          tools=("ffmpeg", "yt-dlp"), mlx=True, ytdlp="2026.03.17")
    assert probe_capabilities() == ["ffmpeg", "yt-dlp"]
    assert calls == []


def _write_share_config(tmp_path, cfg):
    path = tmp_path / "config" / "video-lens" / "share.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(cfg if isinstance(cfg, str) else json.dumps(cfg), encoding="utf-8")


def test_capabilities_list_share_without_a_share_config(monkeypatch, tmp_path):
    """033 §10.1: the offer is on by default, so a fresh install lists `share`."""
    _fake_machine(monkeypatch, tmp_path, apple_silicon=False, tools=("yt-dlp",), share_offer=True)
    assert probe_capabilities() == ["yt-dlp", "share"]


@pytest.mark.parametrize("cfg,listed", [
    ({"offer": False}, False),
    ({"offer": True, "terms_accepted": "2026-11-01"}, True),
    ({"service_url": "https://example.com"}, True),
    ("{not json", True),
    ("[]", True),
])
def test_capabilities_follow_the_share_offer_setting(monkeypatch, tmp_path, cfg, listed):
    """Only `"offer": false` turns the offer off; a broken config never fails the preflight."""
    _fake_machine(monkeypatch, tmp_path, apple_silicon=False, share_offer=True)
    _write_share_config(tmp_path, cfg)
    assert ("share" in probe_capabilities()) is listed


def test_capabilities_never_touch_the_network_for_share(monkeypatch, tmp_path):
    import socket
    _fake_machine(monkeypatch, tmp_path, apple_silicon=False, share_offer=True)
    monkeypatch.setenv("VIDEO_LENS_SHARE_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(socket, "create_connection",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("network call")))
    assert probe_capabilities() == ["share"]


def test_capabilities_survive_an_unreadable_share_client(monkeypatch, tmp_path):
    import preflight  # type: ignore
    _fake_machine(monkeypatch, tmp_path, apple_silicon=False, share_offer=True)
    monkeypatch.setitem(sys.modules, "share_report", None)   # import fails
    assert preflight.share_offer_on() is True


def test_preflight_main_emits_capabilities_even_when_empty(monkeypatch, capsys, tmp_path):
    _fake_machine(monkeypatch, tmp_path, apple_silicon=False)
    rc, out = _run_preflight_main(
        monkeypatch, capsys, tmp_path, ["preflight.py", "dQw4w9WgXcQ"],
    )
    assert rc == 0
    assert "CAPABILITIES: \n" in out


def test_preflight_main_splits_argv_on_space(monkeypatch, capsys, tmp_path):
    """When LANG_REQUEST is folded into url_or_id as 'id es', preflight must split.

    Routed through the helper so REPORTS_DIR, PAYLOAD_BASE_DIR, and MANIFEST_PATH
    are all pinned to tmp_path — the run must not touch the live ~/Downloads.
    """
    rc, out = _run_preflight_main(
        monkeypatch, capsys, tmp_path, ["preflight.py", "dQw4w9WgXcQ es"],
    )
    assert rc == 0
    assert "VIDEO_ID: dQw4w9WgXcQ" in out
    assert "LANG_CODE: es" in out


def test_preflight_emits_newest_duplicate_only(tmp_path, monkeypatch):
    import preflight  # type: ignore
    fake_reports = tmp_path / "Downloads" / "video-lens" / "reports"
    fake_reports.mkdir(parents=True)
    older = fake_reports / "2025-01-01-000000-video-lens_dQw4w9WgXcQ_old.html"
    newer = fake_reports / "2025-06-01-000000-video-lens_dQw4w9WgXcQ_new.html"
    older.write_text("x")
    newer.write_text("x")
    os.utime(older, (1_700_000_000, 1_700_000_000))
    os.utime(newer, (1_750_000_000, 1_750_000_000))
    monkeypatch.setattr(preflight, "REPORTS_DIR", fake_reports)
    assert preflight.find_duplicate("dQw4w9WgXcQ") == newer


def test_preflight_sweeps_stale_payload_dirs(tmp_path):
    """Payload dirs older than the TTL are removed; fresh ones survive (F1)."""
    import preflight  # type: ignore
    base = tmp_path / ".tmp"
    base.mkdir()
    stale = base / "payload-old"
    fresh = base / "payload-new"
    keep = base / "not-a-payload"
    for d in (stale, fresh, keep):
        d.mkdir()
        (d / "payload.json").write_text("{}")
    now = 2_000_000_000
    os.utime(stale, (now - preflight.PAYLOAD_TTL_SECONDS - 60,) * 2)
    os.utime(fresh, (now - 60,) * 2)
    os.utime(keep, (now - preflight.PAYLOAD_TTL_SECONDS - 60,) * 2)

    sweep_stale_payloads(base, now=now)

    assert not stale.exists()
    assert fresh.exists()
    assert keep.exists()  # only payload-* dirs are swept


def test_read_existing_tags_ranks_and_folds_variants(tmp_path):
    """Tags are counted most-frequent-first, with trivial variants folded (F4)."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"reports": [
        {"tags": ["ai", "AI-Coding"]},
        {"tags": ["ai coding", "ai"]},
        {"tags": ["ai", "productivity"]},
    ]}), encoding="utf-8")
    tags = read_existing_tags(manifest, limit=40)
    # "ai" (3) > "ai coding"/"AI-Coding" folded (2) > "productivity" (1)
    assert tags == ["ai", "ai coding", "productivity"]


def test_read_existing_tags_ignores_string_tags(tmp_path):
    """A report whose `tags` is a string (malformed) must not be char-split into
    single-letter tags — it is skipped entirely (F4 hardening)."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"reports": [
        {"tags": "ai"},               # malformed: string, not a list
        {"tags": ["ai", "llm"]},      # valid
    ]}), encoding="utf-8")
    tags = read_existing_tags(manifest)
    assert tags == ["ai", "llm"]      # no 'a', 'i' character tags


def test_read_existing_tags_dedupes_variants_within_a_report(tmp_path):
    """Two normalized-equal tags in one report count once, matching build_index."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"reports": [
        {"tags": ["ai", "AI", "A-I"]},   # all fold to "ai" → one count for this report
        {"tags": ["ai"]},                # second report → second count
    ]}), encoding="utf-8")
    # If per-report dedup were missing, "ai" would count 4×, not 2×; ranking is the
    # same here, so assert the count via a second tag that must rank below it.
    manifest.write_text(json.dumps({"reports": [
        {"tags": ["ai", "AI", "A-I", "llm"]},
        {"tags": ["llm"]},
    ]}), encoding="utf-8")
    # Without dedup: ai=3, llm=2 → ai first. With dedup: ai=1, llm=2 → llm first.
    assert read_existing_tags(manifest)[0] == "llm"


def test_read_existing_tags_respects_limit(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"reports": [
        {"tags": [f"tag{i}" for i in range(10)]},
    ]}), encoding="utf-8")
    assert len(read_existing_tags(manifest, limit=3)) == 3


def test_read_existing_tags_missing_manifest_returns_empty(tmp_path):
    """Fresh install has no manifest — must degrade gracefully, never raise (F4 caveat)."""
    assert read_existing_tags(tmp_path / "does-not-exist.json") == []


def test_read_existing_tags_malformed_manifest_returns_empty(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{not json", encoding="utf-8")
    assert read_existing_tags(manifest) == []


def test_preflight_main_emits_existing_tags(monkeypatch, capsys, tmp_path):
    """When a manifest exists, main() emits an EXISTING_TAGS line."""
    import preflight  # type: ignore
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"reports": [{"tags": ["ai", "llm"]}]}), encoding="utf-8")
    monkeypatch.setattr(preflight, "REPORTS_DIR", tmp_path)
    monkeypatch.setattr(preflight, "PAYLOAD_BASE_DIR", tmp_path / "payload-base")
    monkeypatch.setattr(preflight, "MANIFEST_PATH", manifest)
    monkeypatch.setattr(sys, "argv", ["preflight.py", "dQw4w9WgXcQ"])
    assert preflight.main() == 0
    out = capsys.readouterr().out
    assert re.search(r"^EXISTING_TAGS: .*\bai\b.*\bllm\b", out, re.M)


def test_preflight_main_omits_existing_tags_without_manifest(monkeypatch, capsys, tmp_path):
    """No manifest → no EXISTING_TAGS line (the line is optional)."""
    rc, out = _run_preflight_main(
        monkeypatch, capsys, tmp_path, ["preflight.py", "dQw4w9WgXcQ"],
    )
    assert rc == 0
    assert "EXISTING_TAGS:" not in out


def _run_preflight_main(monkeypatch, capsys, tmp_path, argv):
    """Helper: run preflight.main() with REPORTS_DIR and PAYLOAD_BASE_DIR pinned to tmp_path."""
    import preflight  # type: ignore
    monkeypatch.setattr(preflight, "REPORTS_DIR", tmp_path)
    monkeypatch.setattr(preflight, "PAYLOAD_BASE_DIR", tmp_path / "payload-base")
    monkeypatch.setattr(preflight, "MANIFEST_PATH", tmp_path / "manifest.json")
    monkeypatch.setattr(sys, "argv", argv)
    rc = preflight.main()
    out = capsys.readouterr().out
    return rc, out


def test_preflight_payload_path_is_unique_and_unpredictable(monkeypatch, capsys, tmp_path):
    """PAYLOAD_PATH lives inside a fresh 0700 tempdir; the file itself does NOT exist
    so the agent's Write tool can create it without a prior Read. Guards against the
    previous f-string `/tmp/video-lens-payload-{id}-{epoch}.json` shape (symlink-attackable)
    and against the mkstemp regression that pre-created the file."""
    import re as _re

    paths = []
    for _ in range(2):
        rc, out = _run_preflight_main(
            monkeypatch, capsys, tmp_path,
            ["preflight.py", "dQw4w9WgXcQ"],
        )
        assert rc == 0
        m = _re.search(r"^PAYLOAD_PATH: (.+)$", out, _re.M)
        assert m, f"No PAYLOAD_PATH line in: {out}"
        paths.append(m.group(1))

    assert paths[0] != paths[1], "Two runs produced identical PAYLOAD_PATHs"
    for p in paths:
        # Old predictable shape: `…video-lens-payload-{11chars}-{digits}.json`
        assert not _re.search(
            r"video-lens-payload-dQw4w9WgXcQ-\d+\.json$", p
        ), f"PAYLOAD_PATH matches the old predictable shape: {p}"
        path = pathlib.Path(p)
        assert not path.exists(), f"Payload file pre-created — Write tool would refuse: {p}"
        parent = path.parent
        assert parent.is_dir(), f"Payload parent dir missing: {parent}"
        assert parent.stat().st_mode & 0o777 == 0o700, (
            f"Parent dir mode not 0700: {oct(parent.stat().st_mode)}"
        )


def test_preflight_emits_scripts_dir(monkeypatch, capsys, tmp_path):
    """SCRIPTS_DIR: line must point to the directory containing preflight.py."""
    rc, out = _run_preflight_main(
        monkeypatch, capsys, tmp_path,
        ["preflight.py", "dQw4w9WgXcQ"],
    )
    assert rc == 0
    m = re.search(r"^SCRIPTS_DIR: (.+)$", out, re.M)
    assert m, f"No SCRIPTS_DIR line in: {out}"
    scripts_dir = pathlib.Path(m.group(1))
    assert (scripts_dir / "preflight.py").exists()
    assert scripts_dir.resolve() == SCRIPT_DIR.resolve()

    # Also clean up the payload file mkstemp created
    payload_m = re.search(r"^PAYLOAD_PATH: (.+)$", out, re.M)
    if payload_m:
        pathlib.Path(payload_m.group(1)).unlink(missing_ok=True)


# --- renderer extensions ---


def test_renderer_composes_meta_line_from_parts():
    payload = new_shape_payload(META_LINE="")
    clean = sanitise_payload(payload, "/tmp/x.html")
    assert clean["META_LINE"] == html_lib.escape(
        "Test Channel · 10 min · Jan 01 2025 · 1.0M views"
    )


def test_renderer_meta_line_omits_empty_parts():
    payload = new_shape_payload(META_LINE="", VIEWS="")
    clean = sanitise_payload(payload, "/tmp/x.html")
    assert clean["META_LINE"].count("·") == 2


def test_renderer_keeps_meta_line_when_supplied():
    payload = new_shape_payload(META_LINE="Custom Line", VIEWS="ignored")
    clean = sanitise_payload(payload, "/tmp/x.html")
    assert clean["META_LINE"] == "Custom Line"


def test_renderer_computes_duration_from_start_epoch(monkeypatch):
    """Pin time.time() so the assertion is exact, not '>= 7'."""
    fixed_now = 1_750_000_007
    monkeypatch.setattr(render_report.time, "time", lambda: fixed_now)
    payload = new_shape_payload(
        GENERATION_DURATION_SECONDS="",
        GENERATION_START_EPOCH=fixed_now - 7,
    )
    clean = sanitise_payload(payload, "/tmp/x.html")
    meta = json.loads(clean["VIDEO_LENS_META"].replace("<\\/", "</"))
    assert meta["durationSeconds"] == 7


def test_renderer_rejects_negative_start_epoch():
    payload = new_shape_payload(
        GENERATION_DURATION_SECONDS="",
        GENERATION_START_EPOCH=-1,
    )
    with pytest.raises(RenderValidationError) as exc:
        sanitise_payload(payload, "/tmp/x.html")
    assert exc.value.code == "RENDER_INVALID_META_JSON"


def test_renderer_derives_filename_with_output_dir(tmp_path):
    out_dir = tmp_path / "reports"
    out_dir.mkdir()
    payload = new_shape_payload(GENERATION_DATE="2026-05-17")
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"),
         "--output-dir", str(out_dir)],
        input=json.dumps(payload),
        capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("OUTPUT_PATH: ")
    written = pathlib.Path(r.stdout.split(": ", 1)[1].strip())
    assert written.exists()
    assert re.match(
        r"2026-05-17-\d{6}-video-lens_" + VIDEO_ID + r"_test_video_title\.html",
        written.name,
    )


def test_renderer_output_dir_defaults_empty_generation_date_to_today(tmp_path):
    """With --output-dir, an empty GENERATION_DATE defaults to today rather than
    rejecting — the filename's HHMMSS already comes from the same clock (F5)."""
    out_dir = tmp_path / "reports"
    out_dir.mkdir()
    payload = new_shape_payload(GENERATION_DATE="")
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"),
         "--output-dir", str(out_dir)],
        input=json.dumps(payload),
        capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )
    assert r.returncode == 0, r.stderr
    written = pathlib.Path(r.stdout.split(": ", 1)[1].strip())
    assert written.exists()
    today = date.today().isoformat()
    assert written.name.startswith(today + "-"), written.name


def test_renderer_slug_falls_back_for_non_ascii_title(tmp_path):
    out_dir = tmp_path / "reports"
    out_dir.mkdir()
    payload = new_shape_payload(VIDEO_TITLE="日本語タイトル", GENERATION_DATE="2026-05-17")
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"),
         "--output-dir", str(out_dir)],
        input=json.dumps(payload),
        capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )
    assert r.returncode == 0, r.stderr
    written = pathlib.Path(r.stdout.split(": ", 1)[1].strip())
    assert written.name.endswith("_video.html")


def test_renderer_rejects_malformed_generation_date_with_output_dir(tmp_path):
    """With --output-dir, GENERATION_DATE must match YYYY-MM-DD; otherwise the
    derived filename would embed garbage like 'December 5, 2025-HHMMSS-…'."""
    out_dir = tmp_path / "reports"
    out_dir.mkdir()
    payload = new_shape_payload(GENERATION_DATE="December 5, 2025")
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"),
         "--output-dir", str(out_dir)],
        input=json.dumps(payload),
        capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )
    assert r.returncode != 0
    assert "RENDER_PAYLOAD_INVALID" in r.stderr
    assert "bad_format_keys" in r.stderr
    assert "GENERATION_DATE" in r.stderr


def test_renderer_accepts_http_video_url(tmp_path):
    """VIDEO_URL with http:// must be accepted; renderer canonicalises to https.
    Preflight already accepts http URLs; the renderer must agree."""
    out = tmp_path / "report.html"
    payload = new_shape_payload(
        VIDEO_URL=f"http://www.youtube.com/watch?v={VIDEO_ID}",
    )
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"), str(out)],
        input=json.dumps(payload), capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )
    assert r.returncode == 0, f"render failed: {r.stderr}"
    html = out.read_text(encoding="utf-8")
    assert f"https://www.youtube.com/watch?v={VIDEO_ID}" in html


def test_renderer_keeps_payload_file_on_success(tmp_path):
    """Renderer must NOT delete the payload file — debugging the LLM's output
    requires retaining the input."""
    out = tmp_path / "report.html"
    payload_file = tmp_path / "payload.json"
    payload_file.write_text(json.dumps(sample_render_payload()), encoding="utf-8")
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"),
         str(out), "--payload-file", str(payload_file)],
        capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )
    assert r.returncode == 0, r.stderr
    assert payload_file.exists(), "Renderer deleted the payload file"


def test_renderer_uses_slug_hint_when_provided(tmp_path):
    """SLUG_HINT overrides the title-derived slug. The renderer normalizes
    `my-talk-name` → `my_talk_name`."""
    out_dir = tmp_path / "reports"
    out_dir.mkdir()
    payload = new_shape_payload(
        VIDEO_TITLE="日本語タイトル",
        GENERATION_DATE="2026-05-17",
        SLUG_HINT="my-talk-name",
    )
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"),
         "--output-dir", str(out_dir)],
        input=json.dumps(payload),
        capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )
    assert r.returncode == 0, r.stderr
    written = pathlib.Path(r.stdout.split(": ", 1)[1].strip())
    assert written.name.endswith("_my_talk_name.html"), f"Got {written.name!r}"


def test_renderer_output_dir_outside_clamp_rejected(tmp_path):
    """--output-dir outside ALLOWED_OUTPUT_ROOT must reject (bypass NOT set)."""
    out_dir = tmp_path / "elsewhere"
    out_dir.mkdir()
    payload = new_shape_payload(GENERATION_DATE="2026-05-17")
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTEST_CURRENT_TEST", "VIDEO_LENS_ALLOW_ANY_PATH")}
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"),
         "--output-dir", str(out_dir)],
        input=json.dumps(payload),
        capture_output=True, text=True, timeout=10,
        env=env,
    )
    assert r.returncode != 0
    assert "RENDER_INVALID_OUTPUT_PATH" in r.stderr


@pytest.mark.parametrize("raw,expected", [
    ("claude-opus-5[1m]", "claude-opus-5"),
    ("claude-opus-5 [1m]", "claude-opus-5"),
    ("qwen3.6:27b", "qwen3.6:27b"),
    ("", ""),
])
def test_renderer_strips_harness_suffix_from_agent_model(raw, expected):
    """025 S9: the context-window suffix would split one model's runs in the gallery."""
    clean = sanitise_payload(new_shape_payload(AGENT_MODEL=raw))
    meta = json.loads(clean["VIDEO_LENS_META"].replace("<\\/", "</"))
    assert meta["agentModel"] == expected


def _render_cli(args, payload):
    return subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"), *args],
        input=json.dumps(payload),
        capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )


def _first_render(tmp_path, **overrides):
    out_dir = tmp_path / "reports"
    out_dir.mkdir(exist_ok=True)
    r = _render_cli(["--output-dir", str(out_dir)], new_shape_payload(**overrides))
    assert r.returncode == 0, r.stderr
    return pathlib.Path(r.stdout.split(": ", 1)[1].strip())


def test_renderer_replace_overwrites_the_report_in_place(tmp_path):
    """025 S8: a revision replaces its report instead of adding another file."""
    original = _first_render(tmp_path, GENERATION_DATE="2026-05-17",
                             GENERATION_DURATION_SECONDS=42)
    revised = new_shape_payload(TAKEAWAY="A tighter takeaway.",
                                GENERATION_DATE="", GENERATION_DURATION_SECONDS=None)
    r = _render_cli(["--replace", str(original)], revised)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"OUTPUT_PATH: {original}"
    assert sorted(original.parent.iterdir()) == [original]
    html = original.read_text(encoding="utf-8")
    assert "A tighter takeaway." in html
    block = re.search(r'id="video-lens-meta">(.*?)</script>', html, re.S).group(1)
    meta = json.loads(block.replace("<\\/", "</"))
    # The revision keeps the report's own date and generation time.
    assert meta["generationDate"] == "2026-05-17"
    assert meta["durationSeconds"] == 42
    assert meta["filename"] == original.name


def test_renderer_replace_rejects_a_missing_report(tmp_path):
    r = _render_cli(["--replace", str(tmp_path / "nope.html")], new_shape_payload())
    assert r.returncode == 1
    assert "ERROR:RENDER_INVALID_OUTPUT_PATH" in r.stderr
    assert not (tmp_path / "nope.html").exists()


def test_renderer_replace_rejects_another_videos_report(tmp_path):
    original = _first_render(tmp_path)
    before = original.read_text(encoding="utf-8")
    other = "dQw4w9WgXcQ"
    payload = new_shape_payload(
        VIDEO_ID=other, VIDEO_URL=f"https://youtu.be/{other}",
        OUTLINE=new_shape_payload()["OUTLINE"].replace(VIDEO_ID, other),
    )
    r = _render_cli(["--replace", str(original)], payload)
    assert r.returncode == 1
    assert "ERROR:RENDER_REPLACE_MISMATCH" in r.stderr
    assert original.read_text(encoding="utf-8") == before


def test_renderer_replace_rejects_a_malformed_generation_date(tmp_path):
    """027-B3: --replace checks a supplied GENERATION_DATE like --output-dir does."""
    original = _first_render(tmp_path)
    before = original.read_text(encoding="utf-8")
    r = _render_cli(["--replace", str(original)], new_shape_payload(GENERATION_DATE="17 May 2026"))
    assert r.returncode == 1
    assert "bad_format_keys=['GENERATION_DATE']" in r.stderr
    assert original.read_text(encoding="utf-8") == before


def test_renderer_replace_is_exclusive_with_output_dir(tmp_path):
    original = _first_render(tmp_path)
    r = _render_cli(["--replace", str(original), "--output-dir", str(tmp_path)],
                    new_shape_payload())
    assert r.returncode == 2
    assert "not allowed with" in r.stderr


def test_renderer_positional_path_still_works(tmp_path):
    """Legacy file-path arg keeps working (the test bypass governs it)."""
    target = tmp_path / "out.html"
    payload = new_shape_payload()
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "render_report.py"), str(target)],
        input=json.dumps(payload),
        capture_output=True, text=True, timeout=10,
        env={**os.environ, "VIDEO_LENS_ALLOW_ANY_PATH": "1"},
    )
    assert r.returncode == 0, r.stderr
    assert target.exists()
    assert r.stdout.startswith("OUTPUT_PATH: ")


@pytest.mark.slow
def test_full_pipeline(tmp_path):
    # --- Step 1: Fetch transcript ---
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "fetch_transcript.py"), VIDEO_ID],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, f"fetch_transcript failed:\n{r.stderr}"
    lines = r.stdout.splitlines()
    headers = {l.split(": ", 1)[0]: l.split(": ", 1)[1]
               for l in lines if ": " in l and not l.startswith("[")}
    assert headers.get("TITLE"), "Missing TITLE"
    assert headers.get("LANG"), "Missing LANG"
    assert "CHANNEL" in headers, "Missing CHANNEL key"  # value may be empty if scraping fails
    transcript_lines = [l for l in lines if re.match(r"^\[\d+:\d+", l)]
    assert len(transcript_lines) >= 10, f"Too few transcript lines: {len(transcript_lines)}"

    # --- Step 2: Fetch metadata ---
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "fetch_metadata.py"), VIDEO_ID],
        capture_output=True, text=True, timeout=90,
    )
    assert r.returncode == 0, f"fetch_metadata failed:\n{r.stderr}"
    metadata_ok = not any(l.startswith("ERROR:YTDLP_") for l in r.stdout.splitlines())
    if metadata_ok:
        assert "YTDLP_CHANNEL:" in r.stdout
        assert "YTDLP_DURATION:" in r.stdout
        assert "YTDLP_CHAPTERS:" in r.stdout
        chapters_line = next(
            (l for l in r.stdout.splitlines() if l.startswith("YTDLP_CHAPTERS:")), None
        )
        if chapters_line:
            chapters_json = chapters_line.split(": ", 1)[1]
            chapters = json.loads(chapters_json)
            assert isinstance(chapters, list)


@pytest.mark.slow
def test_claude_session(tmp_path):
    if not shutil.which("claude"):
        pytest.skip("claude CLI not available")

    if not (Path.home() / ".claude/skills/video-lens/SKILL.md").exists():
        pytest.skip("video-lens skill not installed — run: task install-skill-local AGENT=claude")

    before = time.time()
    try:
        result = subprocess.run(
            ["claude", "--print", "--dangerously-skip-permissions",
             "--allowedTools", "Bash,Read,Write",
             "--",
             f"Summarize this video: https://www.youtube.com/watch?v={VIDEO_ID}"],
            capture_output=True, text=True, timeout=300,
            env={**os.environ, "NO_BROWSER": "1", "XDG_CACHE_HOME": str(tmp_path / "cache")},
        )
        assert result.returncode == 0, f"claude exited {result.returncode}:\n{result.stderr[:500]}"

        # Locate the report via filesystem — bash tool output does not appear in
        # claude --print stdout (only the final assistant text response does).
        downloads = Path.home() / "Downloads" / "video-lens"
        matches = sorted(
            [p for p in downloads.glob("reports/????-??-??-??????-video-lens_*.html")
             if p.stat().st_mtime >= before],
            key=lambda p: p.stat().st_mtime,
        )
        assert matches, "No video-lens HTML report found in ~/Downloads/video-lens/reports/ after claude session"

        report_path = matches[-1]
        # Filename: YYYY-MM-DD-HHMMSS-video-lens_<VIDEO_ID>_<slug>.html
        assert re.match(r"\d{4}-\d{2}-\d{2}-\d{6}-video-lens_[A-Za-z0-9_-]+_[a-z0-9_]+\.html$", report_path.name)
        html = report_path.read_text(encoding="utf-8")
        assert "{{" not in html                        # no unreplaced placeholders
        assert VIDEO_ID in html                        # iframe + JS embed
        assert 'id="summary"' in html
        assert 'id="takeaway"' in html
        assert 'id="key-points"' in html
        assert 'class="ts"' in html                   # outline timestamp links
        assert len(re.findall(r'data-t="\d+"', html)) >= 3  # at least 3 outline entries
        # Non-trivial content
        summary_m = re.search(r'id="summary".*?<p>(.*?)</p>', html, re.DOTALL)
        assert summary_m, "Could not find summary <p> in rendered HTML"
        assert len(re.sub(r"<[^>]+>", "", summary_m.group(1)).strip()) >= 50
        takeaway_m = re.search(r'id="takeaway".*?<p>(.*?)</p>', html, re.DOTALL)
        assert takeaway_m, "Could not find takeaway <p> in rendered HTML"
        assert len(re.sub(r"<[^>]+>", "", takeaway_m.group(1)).strip()) >= 30
        # Key points: count <li> only within the key-points section
        kp_match = re.search(r'id="key-points".*?</section>', html, re.DOTALL)
        assert kp_match and kp_match.group().count("<li>") >= 3
    finally:
        subprocess.run(["bash", "-c", "for p in $(lsof -ti:8765 -sTCP:LISTEN 2>/dev/null); do ps -p \"$p\" -o args= 2>/dev/null | grep -q http.server && kill \"$p\"; done 2>/dev/null || true"],
                       capture_output=True)


# ---------- tag-normalization drift guard ----------

def test_normalize_tags_identical_across_call_sites():
    """`_normalize_tags` is copy-pasted into preflight.py, render_report.py, and
    build_index.py (they live in different skill dirs and can't share a module).
    The EXISTING_TAGS feedback loop's correctness depends on all three folding
    tags identically — this asserts they have not drifted."""
    sys.path.insert(0, str(GALLERY_SCRIPT_DIR))
    import preflight
    import build_index
    import render_report as rr

    vectors = [
        ["AI", "ai", "AI-Coding", "ai coding", "  Developer   Tools  "],
        ["Agents", "agentic", "AI Agents"],
        ["", "  ", 123, None, "valid-tag"],     # non-str + empty entries dropped
        [],
        ["LLM", "llm", "L L M"],
    ]
    for tags in vectors:
        base = preflight._normalize_tags(tags)
        assert build_index._normalize_tags(tags) == base, tags
        assert rr._normalize_tags(tags) == base, tags


# ---------- 024 assessment regressions ----------

def test_render_allows_template_tokens_in_agent_content(tmp_path):
    """024-B1: agent content may legitimately quote a `{{TOKEN}}` — a video about
    Jinja or GitHub Actions puts one in front of the model, which quotes it back.
    Substituted text must never be rescanned as if it were a template slot."""
    out = tmp_path / "report.html"
    render_from_payload(
        sample_render_payload(
            SUMMARY="The speaker mentions the {{FOO_BAR}} template variable.",
            TAKEAWAY="Ship {{VIDEO_TITLE}} carefully.",
        ),
        str(out), template_path=TEMPLATE,
    )
    html = out.read_text(encoding="utf-8")
    assert "{{FOO_BAR}}" in html
    assert "{{VIDEO_TITLE}}" in html


def test_render_allows_meta_token_in_summary(tmp_path):
    """024-B1, second path: VIDEO_LENS_META is substituted last and embeds a copy
    of SUMMARY, so a summary quoting `{{VIDEO_LENS_META}}` used to re-inject the
    token after its only substitution pass had run."""
    out = tmp_path / "report.html"
    render_from_payload(
        sample_render_payload(SUMMARY="It reads the {{VIDEO_LENS_META}} block."),
        str(out), template_path=TEMPLATE,
    )
    assert "{{VIDEO_LENS_META}}" in out.read_text(encoding="utf-8")


def test_render_still_reports_a_genuinely_missing_placeholder(tmp_path):
    """The B1 fix must not weaken the guard: a key the template needs and the
    payload lacks still has to fail loudly."""
    clean = {
        "VIDEO_ID": "x", "VIDEO_TITLE": "x", "VIDEO_URL": "x", "META_LINE": "x",
        "SUMMARY": "x", "TAKEAWAY": "x", "KEY_POINTS": "x", "OUTLINE": "x",
        "DESCRIPTION_SECTION": "x",
    }  # VIDEO_LENS_META deliberately absent
    with pytest.raises(ValueError) as exc:
        _render_clean(clean, str(tmp_path / "report.html"), template_path=TEMPLATE)
    assert "RENDER_UNREPLACED_PLACEHOLDERS" in str(exc.value)
    assert "{{VIDEO_LENS_META}}" in str(exc.value)


@pytest.mark.parametrize("value", [None, 0, ""])
def test_format_duration_blank_when_missing(value):
    """024-B2: live streams and premieres have no duration; "0 min" is a lie that
    flows into META_LINE and the gallery card. Matches _format_views(None) == ""."""
    import fetch_metadata
    assert fetch_metadata._format_duration(value) == ""


def test_format_duration_still_formats_real_values():
    import fetch_metadata
    assert fetch_metadata._format_duration(600) == "10 min"
    assert fetch_metadata._format_duration(3900) == "1h 5m"


def test_html_metadata_decodes_entities_and_escapes(monkeypatch):
    """024-B3: <title> carries HTML entities and channelName carries JSON \\u
    escapes; the renderer escapes again, so an entity passed through would surface
    in the <h1> as the literal text "Rock &amp; Roll"."""
    import fetch_transcript

    page = (
        '<title>Rock &amp; Roll: &quot;Best&quot; Hits - YouTube</title>'
        '"channelName":"Caf\\u00e9 M\\u00fcsik"'
        '"lengthSeconds":"600"'
    ).encode("utf-8")

    class _Resp:
        def read(self):
            return page

    monkeypatch.setattr(fetch_transcript.urllib.request, "urlopen",
                        lambda *a, **k: _Resp())
    title, channel, _published, _views, duration = \
        fetch_transcript._fetch_html_metadata("dQw4w9WgXcQ")
    assert title == 'Rock & Roll: "Best" Hits'
    assert channel == "Café Müsik"
    assert duration == "10 min"


def test_fetch_metadata_emits_ytdlp_title():
    """024-B3: yt-dlp is the one clean, unescaped source for the title, and every
    other metadata field already prefers it."""
    src = (SCRIPT_DIR / "fetch_metadata.py").read_text(encoding="utf-8")
    assert 'YTDLP_TITLE: {data.get("title")' in src
    skill = (REPO_ROOT / "skills" / "video-lens" / "SKILL.md").read_text(encoding="utf-8")
    assert "`YTDLP_TITLE`" in skill


def test_empty_meta_line_leaves_no_dangling_separator(tmp_path):
    """024-B4: with no yt-dlp and a failed HTML scrape, META_LINE composes to ""
    and the header used to render as " · Open on YouTube ↗"."""
    out = tmp_path / "report.html"
    render_from_payload(
        sample_render_payload(META_LINE="", CHANNEL="", DURATION="",
                              PUBLISH_DATE="", VIEWS=""),
        str(out), template_path=TEMPLATE,
    )
    html = out.read_text(encoding="utf-8")
    meta = re.search(r'<p class="meta-line">(.*?)</p>', html, re.DOTALL).group(1)
    assert '<span class="meta-facts"></span>' in meta
    assert "·" not in meta, "separator must not render when there are no facts"


def test_meta_line_separator_present_and_spaced_when_facts_are(tmp_path):
    out = tmp_path / "report.html"
    render_from_payload(sample_render_payload(META_LINE="Test Channel · 10 min"),
                        str(out), template_path=TEMPLATE)
    meta = re.search(r'<p class="meta-line">(.*?)</p>',
                     out.read_text(encoding="utf-8"), re.DOTALL).group(1)
    assert '<span class="meta-facts">Test Channel · 10 min</span>' in meta
    # 037 A2: "Open on YouTube" has its own line (.links), so no separator joins it to the facts.
    assert 'class="yt-link"' not in meta


def test_build_index_sorts_by_date_not_storage_location(tmp_path):
    """024-B5: phase-1 entries are stored as "reports/<name>" and legacy ones as a
    bare name; "r" > "2", so a raw path sort put every reports/ entry ahead of
    every legacy one regardless of date."""
    scan = tmp_path / "video-lens"
    (scan / "reports").mkdir(parents=True)

    def write(path, name, video_id):
        meta = {"videoId": video_id, "title": name, "channel": "c",
                "generationDate": name[:10], "summary": "s", "tags": ["t"],
                "keywords": ["k"], "filename": name}
        path.write_text(
            '<script type="application/json" id="video-lens-meta">'
            + json.dumps(meta) + "</script>", encoding="utf-8")

    # Legacy file is NEWER than the one in reports/.
    old_new = "2026-08-20-120000-video-lens_aaaaaaaaaaa_x.html"
    legacy_newer = "2026-08-21-120000-video-lens_bbbbbbbbbbb_y.html"
    write(scan / "reports" / old_new, old_new, "aaaaaaaaaaa")
    write(scan / legacy_newer, legacy_newer, "bbbbbbbbbbb")

    r = subprocess.run(
        [sys.executable, str(GALLERY_SCRIPT_DIR / "build_index.py"),
         "--dir", str(scan), "--output", str(scan)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    reports = json.loads((scan / "manifest.json").read_text())["reports"]
    assert [r["filename"] for r in reports] == [legacy_newer, "reports/" + old_new]


def test_template_honours_os_colour_scheme_on_first_visit():
    """024-B6: the gallery falls back to prefers-color-scheme, the report did not,
    so a dark-mode user's first visit showed a white report beside a dark gallery."""
    tpl = TEMPLATE.read_text(encoding="utf-8")
    assert "@media screen and (prefers-color-scheme: dark)" in tpl
    assert ':root:not([data-theme="light"])' in tpl
    assert 'theme: "theme", // shared with the gallery' in tpl


def test_markdown_export_defers_blob_revoke_and_keeps_emphasis():
    """024-B7: revoking the object URL synchronously cancels the download outside
    Chrome, and a textContent-only export threw away the <strong>/<em> structure
    SKILL.md spends three rules specifying."""
    tpl = TEMPLATE.read_text(encoding="utf-8")
    assert "document.body.appendChild(a)" in tpl
    assert "setTimeout(function () { a.remove(); URL.revokeObjectURL(url); }, 0);" in tpl
    assert "function mdInline(node)" in tpl
    assert '"**" + inner.trim() + "**"' in tpl


def test_outline_entries_are_keyboard_reachable():
    """024-U4: expansion was bound to a click on a <li> with no tabindex, role or
    aria-expanded, so outline-detail was unreachable by keyboard entirely.
    037 A2: every row's time link is a real link, and the "Details" button (key o)
    shows every description; both are reachable by keyboard."""
    tpl = TEMPLATE.read_text(encoding="utf-8")
    assert '<button type="button" class="tool quiet" id="outline-btn" aria-pressed="false"' in tpl
    assert 'case "o": if (outlineBtn && !outlineBtn.hidden) toggleOutline(); break;' in tpl
    assert ":focus-visible { outline: 2px solid var(--accent)" in tpl


def test_raycast_accepts_mobile_youtube_and_defaults_to_haiku_5_5():
    """024-B8: m.youtube.com is what the iOS share sheet emits and preflight
    already accepts it. A blank model is Haiku 5.5; the stale pins stay gone."""
    src = (REPO_ROOT / "tools" / "raycast-video-lens.sh").read_text(encoding="utf-8")
    assert "claude-opus-4-6" not in src and "claude-sonnet-4-6" not in src
    assert 'model="${2:-claude-haiku-5-5}"' in src
    # Still passed through verbatim, and omitted when blank (non-Claude agents).
    assert 'set modelArg to ""' in src
    assert 'quoted form of modelInput' in src
    # install-raycast inserts copilot's/cursor's `-p` by matching the space before
    # the quoted prompt — folding that space into modelArg silently drops the flag.
    assert ' ' + chr(92) + '"/video-lens ' in src
    taskfile = (REPO_ROOT / "Taskfile.yml").read_text(encoding="utf-8")
    assert "claude-opus-4.6" not in taskfile and "claude-haiku-4-5-20251001" not in taskfile
    # install-raycast blanks the Claude-only default for every other agent, and the
    # strings it rewrites must exist in the script.
    assert '"${2:-claude-haiku-5-5}"' in taskfile and "${2:-claude-haiku-5-5}" in src
    assert '"blank = claude-haiku-5-5"' in taskfile and "blank = claude-haiku-5-5" in src


def test_raycast_takes_the_hosts_preflight_takes():
    """The script's URL check is a copy of preflight.py's host lists; run it on every host."""
    src = (REPO_ROOT / "tools" / "raycast-video-lens.sh").read_text(encoding="utf-8")
    check = re.search(r'^if (\[\[ ! "\$ytURL" =~ .*\]\]); then$', src, re.M).group(1)
    import preflight
    hosts = sorted(preflight.YOUTUBE_HOSTS | preflight.YOUTUBE_SHORT_HOSTS)

    def refused(url):
        return subprocess.run(["bash", "-c", f'ytURL="$1"; {check}', "_", url]).returncode == 0

    assert len(hosts) >= 8 and [h for h in hosts if refused(f"https://{h}/watch?v=dQw4w9WgXcQ")] == []
    assert refused("https://youtube.com.example/watch?v=dQw4w9WgXcQ") and refused("https://notyoutube.com/x")


@pytest.mark.parametrize("url", [
    "<https://youtu.be/dQw4w9WgXcQ>", "HTTPS://YouTu.be/dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ.",
    "<https://youtu.be/dQw4w9WgXcQ>.", "https://[bad", "<https://notyoutube.com/x>",
])
def test_raycast_takes_the_link_forms_preflight_takes(tmp_path, url):
    """#266: from the clipboard to the link it hands on, the script agrees with preflight.py."""
    src = (REPO_ROOT / "tools" / "raycast-video-lens.sh").read_text(encoding="utf-8")
    # The script up to its launchers, with the dialog left out.
    head = re.sub(r"^  osascript .*?(?=^  exit 1$)", "", src[:src.index("# Prefer cmux")], flags=re.S | re.M)
    r = subprocess.run(["bash", "-c", head + 'printf "%s" "$ytURL"', "_", url], capture_output=True, text=True)
    run = lambda text: subprocess.run(  # noqa: E731
        [sys.executable, str(SCRIPT_DIR / "preflight.py"), "--", text], capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "VIDEO_LENS_NO_UPDATE_CHECK": "1"})
    assert r.returncode == run(url).returncode, r.stderr
    if r.returncode == 0:
        assert "VIDEO_ID: dQw4w9WgXcQ\n" in run(r.stdout).stdout


@pytest.mark.skipif(not shutil.which("osascript"), reason="needs osascript")
@pytest.mark.parametrize("text", ['x" & (do shell script "touch PWNED") & "', "-e beep", "plain text"])
def test_raycast_shows_clipboard_text_and_never_runs_it(tmp_path, text):
    """The refused text reaches AppleScript as data. `display dialog` is swapped for `return`."""
    src = (REPO_ROOT / "tools" / "raycast-video-lens.sh").read_text(encoding="utf-8")
    call = re.search(r"^  osascript .*?(?=^  exit 1$)", src, re.S | re.M).group(0)
    assert "display dialog" in call
    call = call.replace("display dialog", "return").replace(' buttons {"OK"} default button 1', "").replace(" >/dev/null", "")
    r = subprocess.run(["bash", "-c", f'ytURL="$1"; {call}', "_", text], cwd=tmp_path, capture_output=True, text=True)
    assert r.stdout.strip() == f"Invalid YouTube URL: {text}", r.stderr
    assert list(tmp_path.iterdir()) == []


def test_raycast_prefers_cmux_then_iterm_then_terminal():
    """The launcher drives cmux through its AppleScript dictionary: the socket CLI
    refuses processes started outside cmux (socketControlMode defaults to cmuxOnly).
    Without cmux it falls back to iTerm2, then Terminal.app."""
    src = (REPO_ROOT / "tools" / "raycast-video-lens.sh").read_text(encoding="utf-8")
    assert src.index("open -Ra cmux") < src.index("open -Ra iTerm")
    # One AppleScript snippet per terminal: `tell application "cmux"` does not compile
    # without cmux, so no terminal's tell block may sit in the shared run handler.
    for launcher, app in (("cmux", "cmux"), ("iterm", "iTerm"), ("terminal_app", "Terminal")):
        body = src.split(launcher + "_launcher() {", 1)[1].split("\n}\n", 1)[0]
        assert 'tell application "{}"'.format(app) in body
        assert "on openSession(cmd)" in body
    assert src.count("\n  tell application") == 3
    # "iTerm2" does not resolve as an AppleScript application name on every install.
    assert 'application "iTerm2"' not in src
    assert '"${terminal}_launcher"' in src
    # A pasted newline does not run the line, so Enter is sent as a ghostty action.
    assert 'input text cmd to term' in src
    assert 'perform action "text:' + chr(92) * 2 + 'r" on term' in src
    # Raycast toasts a silent script's last output line; osascript would print "true".
    assert '"$model" >/dev/null' in src
    # Never types into a terminal that is already in use.
    assert "set ws to new tab" in src and "focused terminal of ws" in src
    assert "create tab with default profile" in src and "do script cmd" in src
    # install-raycast rewrites the description by exact match.
    assert "opens Claude in a terminal" in src
    assert '"opens Claude in a terminal"' in (REPO_ROOT / "Taskfile.yml").read_text(encoding="utf-8")


def test_payload_dir_is_outside_the_served_tree():
    """024-H1: serve_report.sh serves ~/Downloads/video-lens, which used to contain
    .tmp/payload-*/payload.json — the full generated content of every recent run."""
    import preflight
    served_root = pathlib.Path.home() / "Downloads" / "video-lens"
    assert served_root not in preflight.PAYLOAD_BASE_DIR.parents
    assert preflight.PAYLOAD_BASE_DIR.name == "payloads"


def test_preflight_sweeps_the_legacy_payload_dir(tmp_path, monkeypatch, capsys):
    """024-H1: payloads written before the move still sit inside the served tree."""
    import preflight
    legacy = tmp_path / "legacy-tmp"
    stale = legacy / "payload-old"
    stale.mkdir(parents=True)
    (stale / "payload.json").write_text("{}", encoding="utf-8")
    os.utime(stale, (0, 0))

    monkeypatch.setattr(preflight, "LEGACY_PAYLOAD_BASE_DIR", legacy)
    monkeypatch.setattr(preflight, "PAYLOAD_BASE_DIR", tmp_path / "payload-base")
    monkeypatch.setattr(preflight, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(preflight, "MANIFEST_PATH", tmp_path / "manifest.json")
    monkeypatch.setattr(sys, "argv", ["preflight.py", f"https://youtu.be/{VIDEO_ID}"])
    assert preflight.main() == 0
    capsys.readouterr()

    assert not stale.exists()
    assert not legacy.exists(), "empty legacy dir should be removed"


def test_download_audio_times_out_with_a_structured_error(monkeypatch, capsys):
    """024-H4: --socket-timeout bounds reads, not total runtime, so a throttled
    transfer ran until the agent's 600 s Bash cap killed the whole step."""
    sys.path.insert(0, str(SCRIPT_DIR))
    import transcribe_local

    def _timeout(*a, **k):
        assert k.get("timeout") == transcribe_local.DOWNLOAD_TIMEOUT_SECONDS
        raise subprocess.TimeoutExpired(cmd="yt-dlp", timeout=k["timeout"])

    monkeypatch.setattr(transcribe_local.subprocess, "run", _timeout)
    with pytest.raises(SystemExit) as exc:
        transcribe_local._download_audio("dQw4w9WgXcQ", "/tmp")
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "ERROR:AUDIO_DOWNLOAD_FAILED" in out
    assert "timed out" in out


@pytest.mark.parametrize("name", sorted(p.name for p in (REPO_ROOT / "skills").iterdir()
                                         if (p / "SKILL.md").is_file()))
def test_skill_frontmatter_is_strict_yaml(name):
    """Strict YAML parsers (pi) drop a skill whose frontmatter fails to parse, without
    an error; Claude Code tolerates it. A ': ' inside a plain description did that once."""
    yaml = pytest.importorskip("yaml")
    skill = (REPO_ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
    meta = yaml.safe_load(skill.split("---", 2)[1])
    assert meta["name"] == name
    assert isinstance(meta["description"], str) and len(meta["description"]) <= 1024


def test_skill_md_contract_matches_the_repo():
    """025: SKILL.md promises must hold against the files it names — Step 4
    requires the Write tool, every script it invokes ships, and the fallback
    reference it sends the agent to exists and is deployed by install."""
    skill_dir = REPO_ROOT / "skills" / "video-lens"
    skill = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    frontmatter = skill.split("---", 2)[1]
    allowed = re.search(r"^allowed-tools:\s*(.+)$", frontmatter, re.M).group(1).split()
    assert {"Bash", "Read", "Write"} <= set(allowed)
    # The name lookup (#69) is a network call of the agent's, so it is documented as one.
    assert "WebSearch" in allowed and "at most two web searches" in skill.split("## Bundled scripts")[1]

    invoked = set(re.findall(r"SCRIPTS_DIR/(\w+\.\w+)", skill))
    assert len(invoked) >= 4, invoked
    for name in invoked:
        assert (skill_dir / "scripts" / name).is_file(), name

    assert "references/whisper-fallback.md" in skill
    assert (skill_dir / "references" / "whisper-fallback.md").is_file()
    taskfile = (REPO_ROOT / "Taskfile.yml").read_text(encoding="utf-8")
    assert "skills/video-lens/references/" in taskfile

    raycast = (REPO_ROOT / "tools" / "raycast-video-lens.sh").read_text(encoding="utf-8")
    assert "Bash,Read,Write" in raycast
    # install-raycast swaps the claude tool list by exact match; keep them in sync.
    assert '"Bash,Read,Write" + Q' in taskfile
