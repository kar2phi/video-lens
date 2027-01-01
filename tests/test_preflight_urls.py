"""#16, #266: the URL forms preflight takes, its playlist message, and more than one video in the input.
No network."""
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent / "skills" / "video-lens"
sys.path.insert(0, str(SKILL / "scripts"))

import preflight  # noqa: E402
import render_report  # noqa: E402

VID = "dQw4w9WgXcQ"
OTHER = "bjdBVZa66oU"

FORMS = [
    f"https://music.youtube.com/watch?v={VID}&si=abc",
    f"music.youtube.com/watch?v={VID}",
    f"https://www.youtube-nocookie.com/embed/{VID}?rel=0",
    f"https://youtube-nocookie.com/embed/{VID}",
    f"https://www.youtube.com/watch?v={VID}&list=PLmadeup123&index=4",
    f"https://youtu.be/{VID}?list=PLmadeup123",
    f"https://www.youtube.com/embed/{VID}?list=PLmadeup123",
]


@pytest.mark.parametrize("url", FORMS)
def test_url_form_is_accepted(url):
    assert preflight.extract_video_id(url) == (VID, None)


@pytest.mark.parametrize("url", [u for u in FORMS if u.startswith("https://")])
def test_the_renderer_takes_the_same_url_as_video_url(url):
    """The payload's VIDEO_URL is the URL the user gave."""
    assert render_report._extract_youtube_id(url) == VID


@pytest.fixture
def run(tmp_path):
    def run(*args):
        return subprocess.run([sys.executable, str(SKILL / "scripts" / "preflight.py"), "--", *args],
                              capture_output=True, text=True, timeout=30,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "VIDEO_LENS_NO_UPDATE_CHECK": "1"})
    return run


def lines(result, key):
    return [line.split(": ", 1)[1] for line in result.stdout.splitlines() if line.startswith(key + ": ")]


# As pasted from an autolink, a shouting phone keyboard, and the end of a sentence (#266).
WRAPPED = [
    f"<https://youtu.be/{VID}>",
    f"HTTPS://youtu.be/{VID}",
    f"https://youtu.be/{VID}.",
    f"<HTTPS://WWW.YouTube.com/watch?v={VID}>.",
    f"https://www.youtube.com/watch?v={VID}.",
]


@pytest.mark.parametrize("url", WRAPPED)
@pytest.mark.parametrize("request_text", ["", " in Spanish"])
def test_a_link_in_brackets_in_capitals_or_with_a_final_dot_runs(run, url, request_text):
    r = run(url + request_text)
    assert r.returncode == 0, r.stderr
    assert lines(r, "VIDEO_ID") == [VID]
    assert lines(r, "LANG_CODE") == ["es" if request_text else ""]


@pytest.mark.parametrize("url", WRAPPED)
def test_the_renderer_takes_a_wrapped_link_as_video_url(url):
    clean = render_report.sanitise_payload({
        "VIDEO_ID": VID, "VIDEO_URL": url, "VIDEO_TITLE": "Made up", "SUMMARY": "S.", "TAKEAWAY": "T.",
        "KEY_POINTS": "<li><strong>P</strong> — why</li>", "OUTLINE": "", "DESCRIPTION_SECTION": "", "TAGS": [],
    })
    assert clean["VIDEO_URL"] == f"https://www.youtube.com/watch?v={VID}"


@pytest.mark.parametrize("text", [
    "https://[bad", "[", "http://[::1", "https://youtu.be]/x", "//[", "https://\u2100.com/x",
    "", " ", "<>", ".", "%", "https://", "://", "😀", b"https://youtu.be/\xff",
])
def test_input_that_is_no_link_is_an_error_line_not_a_traceback(run, text):
    r = run(text)
    assert r.returncode == 1 and r.stdout == ""
    assert r.stderr.startswith("ERROR:INVALID_INPUT ") and "Traceback" not in r.stderr


@pytest.mark.parametrize("request_text", [
    b"compare it with https://[bad", b"and https://youtu.be/[", b"a broken byte \xff here",
])
def test_an_odd_request_beside_a_good_link_is_no_traceback(run, request_text):
    r = run(f"https://youtu.be/{VID} ".encode() + request_text)
    assert r.returncode == 0 and "Traceback" not in r.stderr, r.stderr
    assert lines(r, "VIDEO_ID") == [VID]


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/playlist?list=PLmadeup123",
    "https://music.youtube.com/playlist?list=OLAKmadeup123",
    "https://www.youtube.com/watch?list=PLmadeup123",
    # "videoseries" has the 11 characters of a video ID.
    "https://www.youtube.com/embed/videoseries?list=PLmadeup123",
])
def test_a_playlist_link_asks_for_one_video(run, url):
    r = run(url)
    assert r.returncode == 1 and r.stdout == ""
    assert r.stderr.startswith("ERROR:INVALID_INPUT ")
    assert "playlist" in r.stderr and "one video" in r.stderr


def test_the_embed_of_a_channels_live_stream_is_not_a_video_id():
    assert preflight.extract_video_id("https://www.youtube.com/embed/live_stream?channel=UCx") == ("", "INVALID_INPUT")


@pytest.mark.parametrize("text", [
    f"https://youtu.be/{VID} https://youtu.be/{OTHER}",
    f"https://youtu.be/{VID}, https://www.youtube.com/watch?v={OTHER}&t=3.",
    f"https://youtu.be/{VID} and (https://youtu.be/{OTHER})",
    f"https://youtu.be/{VID}\nyoutu.be/{OTHER}",
])
def test_a_second_video_is_named_and_is_not_a_request(run, text):
    r = run(text)
    assert r.returncode == 0, r.stderr
    assert lines(r, "VIDEO_ID") == [VID]
    assert lines(r, "MORE_VIDEOS") == [OTHER]
    assert "EXTRA_REQUEST" not in r.stdout


@pytest.mark.parametrize("word", ["and", "or", "vs", "vs.", "und", "&"])
def test_a_word_that_joins_two_links_is_no_language_and_no_request(run, word):
    r = run(f"https://youtu.be/{VID} {word} https://youtu.be/{OTHER}")
    assert lines(r, "MORE_VIDEOS") == [OTHER]
    assert lines(r, "LANG_CODE") == [""] and "EXTRA_REQUEST" not in r.stdout


@pytest.mark.parametrize("text,lang", [("pls", ""), ("the", ""), ("en", "en"), ("de", "de"), ("or", "or"), ("pt-br", "pt-br")])
def test_a_lone_filler_word_is_no_language(text, lang):
    assert preflight.parse_request(text) == (lang, "")


def test_a_language_after_two_joined_links_counts(run):
    assert lines(run(f"https://youtu.be/{VID} and https://youtu.be/{OTHER} de"), "LANG_CODE") == ["de"]


def test_a_request_beside_a_second_video_is_kept_verbatim(run):
    r = run(f"https://youtu.be/{VID} in Spanish, compare it with https://youtu.be/{OTHER}")
    assert lines(r, "LANG_CODE") == ["es"]
    assert lines(r, "MORE_VIDEOS") == [OTHER]
    assert lines(r, "EXTRA_REQUEST") == [f"in Spanish, compare it with https://youtu.be/{OTHER}"]


def test_the_same_video_twice_is_one_video(run):
    r = run(f"https://youtu.be/{VID} https://www.youtube.com/watch?v={VID}")
    assert "MORE_VIDEOS" not in r.stdout and "EXTRA_REQUEST" not in r.stdout


def test_an_ordinary_word_of_eleven_letters_is_not_a_video(run):
    r = run(VID, "focus on programming")
    assert "MORE_VIDEOS" not in r.stdout
    assert lines(r, "EXTRA_REQUEST") == ["focus on programming"]


def test_skill_md_says_what_to_do_with_more_videos():
    skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "- `MORE_VIDEOS:`" in skill
