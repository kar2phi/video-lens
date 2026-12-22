"""Fast tests for fetch_transcript.py (024-T1): track selection and the error contract,
against fake transcript lists shaped like what youtube-transcript-api returned for the
real videos. No network."""
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "skills" / "video-lens" / "scripts"))
import fetch_transcript  # noqa: E402

from youtube_transcript_api import (  # noqa: E402
    IpBlocked, NoTranscriptFound, RequestBlocked, TranscriptsDisabled, YouTubeRequestFailed,
)


class Track:
    def __init__(self, code, variant=None, generated=True, fetch_error=None):
        self.language_code = code
        self.is_generated = generated
        self._url = "https://www.youtube.com/api/timedtext?v=x&kind=asr&lang=" + code
        if variant:
            self._url += "&variant=" + variant
        self._fetch_error = fetch_error

    def fetch(self):
        if self._fetch_error:
            raise self._fetch_error
        return [{"text": f"hallo {i}", "start": i * 5.0} for i in range(3)]


DUB = "timing-optimized"
# Ds-Q8hTuxdU: a German video whose auto-dubbed English track is listed first.
AUTO_DUB = [Track("en-US", DUB), Track("de")]
# qOvc9IUKEIc: English original plus auto-dubs, the German one only as de-DE.
REGION = [Track("en", "gemini"), Track("fr-FR", DUB), Track("de-DE", DUB), Track("pt-BR", DUB)]
# The lang-request fixture: manual en and de, then an auto-generated de.
MANUAL = [Track("en", generated=False), Track("de", generated=False), Track("de")]


def pick(tracks, lang=""):
    t, warn = fetch_transcript.pick_transcript(tracks, lang)
    return t.language_code, t.is_generated, warn


def test_default_pick_skips_an_auto_dub_listed_first():
    assert pick(AUTO_DUB) == ("de", True, None)


def test_default_pick_follows_the_audio_not_the_first_manual_track():
    """#54: the generated track is in the audio's language; its manual version is better text."""
    assert pick(MANUAL) == ("de", False, None)
    assert pick([Track("en", generated=False), Track("de")]) == ("de", True, None)


def test_default_pick_matches_the_manual_track_by_primary_subtag():
    assert pick([Track("en", generated=False), Track("de-AT", generated=False), Track("de")]) == ("de-AT", False, None)
    assert pick([Track("en-GB", generated=False), Track("en", generated=False), Track("en")])[0] == "en"


def test_an_auto_dub_does_not_reveal_the_audio_language():
    assert pick([Track("en", generated=False), Track("de", generated=False), Track("fr-FR", DUB)]) == ("en", False, None)


def test_default_pick_is_the_first_track_without_a_generated_one():
    assert pick([Track("en", generated=False), Track("de", generated=False)]) == ("en", False, None)


def test_an_unavailable_language_falls_back_to_the_audio_language():
    assert pick(MANUAL, "ja")[:2] == ("de", False)


def test_a_requested_language_matches_its_region_subtag_without_a_warning():
    assert pick(REGION, "de") == ("de-DE", True, None)


def test_a_regional_request_matches_the_bare_code():
    assert pick(AUTO_DUB, "de-AT") == ("de", True, None)


def test_an_exact_match_beats_a_subtag_match():
    assert pick([Track("pt-BR"), Track("pt")], "pt")[0] == "pt"


def test_the_first_exact_match_wins_so_manual_tracks_come_first():
    assert pick(MANUAL, "de")[:2] == ("de", False)


def test_a_dub_is_still_used_when_it_is_the_only_match():
    assert pick(AUTO_DUB, "en")[0] == "en-US"


def test_an_unavailable_language_warns_and_falls_back_to_the_original():
    code, _, warn = pick(AUTO_DUB, "ja")
    assert code == "de"
    assert warn == 'LANG_WARN: Requested language "ja" not available; using de'


def test_a_script_subtag_match_prefers_a_track_without_another_script():
    """027-B3: zh-Hans and zh-Hant are one language in two scripts."""
    assert pick([Track("zh-Hant"), Track("zh")], "zh-Hans") == ("zh", True, None)


def test_another_script_is_still_used_but_warns():
    code, _, warn = pick([Track("en"), Track("zh-Hant")], "zh-Hans")
    assert code == "zh-Hant"
    assert warn == 'LANG_WARN: Requested language "zh-Hans" not available; using zh-Hant'


def test_a_request_without_a_script_matches_any_script_silently():
    assert pick([Track("en"), Track("zh-Hant")], "zh") == ("zh-Hant", True, None)


def test_tracks_without_a_url_are_treated_as_originals():
    t = Track("en")
    del t._url
    assert pick([t]) == ("en", True, None)


@pytest.mark.parametrize("exc, code", [
    (IpBlocked("v"), "ERROR:IP_BLOCKED"),            # subclass of RequestBlocked: order matters
    (RequestBlocked("v"), "ERROR:REQUEST_BLOCKED"),
    (TranscriptsDisabled("v"), "ERROR:CAPTIONS_DISABLED"),
    (NoTranscriptFound("v", ["de"], None), "ERROR:NO_TRANSCRIPT"),
    (YouTubeRequestFailed("v", Exception("boom")), "ERROR:NETWORK_ERROR"),
    (ValueError("odd"), "ERROR:TRANSCRIPT_FETCH_FAILED"),
])
def test_error_codes(exc, code):
    assert fetch_transcript.error_code(exc) == code


PAGE = '<title>T - YouTube</title><script>var x = {"channelName":"C"};</script>'


def run_main(monkeypatch, capsys, tracks, *args):
    monkeypatch.setattr(fetch_transcript, "_fetch_watch_page", lambda v: PAGE)
    monkeypatch.setattr(fetch_transcript, "list_transcripts", lambda v: tracks)
    monkeypatch.setattr(sys, "argv", ["fetch_transcript.py", "vid", *args])
    try:
        fetch_transcript.main()
        status = 0
    except SystemExit as e:
        status = e.code
    out = capsys.readouterr()
    return status, out.out, out.err


def test_an_ip_block_during_the_download_is_reported_as_ip_blocked(monkeypatch, capsys):
    # The list call can succeed and the timedtext download still be blocked; the skill
    # offers the local fallback only on IP_BLOCKED, and reads it from stdout.
    status, out, _ = run_main(monkeypatch, capsys, [Track("en", fetch_error=IpBlocked("vid"))])
    assert status == 1
    assert out.startswith("ERROR:IP_BLOCKED")


def test_a_successful_fetch_prints_headers_then_timestamped_lines(monkeypatch, capsys):
    status, out, _ = run_main(monkeypatch, capsys, REGION, "de")
    assert status == 0
    lines = out.splitlines()
    assert lines[0] == "TITLE: T"
    assert lines[6:8] == ["LANG: de-DE", "WORDS: 6"]
    assert not any(l.startswith("LANG_WARN:") for l in lines)
    assert lines[-3:] == ["[0:00] hallo 0", "[0:05] hallo 1", "[0:10] hallo 2"]


def test_a_list_failure_keeps_its_mapped_code(monkeypatch, capsys):
    def blocked(v):
        raise TranscriptsDisabled(v)
    monkeypatch.setattr(fetch_transcript, "_fetch_watch_page", lambda v: "")
    monkeypatch.setattr(fetch_transcript, "list_transcripts", blocked)
    monkeypatch.setattr(sys, "argv", ["fetch_transcript.py", "vid"])
    with pytest.raises(SystemExit):
        fetch_transcript.main()
    assert capsys.readouterr().out.startswith("ERROR:CAPTIONS_DISABLED")


def _run_id(monkeypatch, capsys, tmp_path, tracks, *args):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(fetch_transcript, "_fetch_watch_page", lambda v: PAGE)
    monkeypatch.setattr(fetch_transcript, "list_transcripts", lambda v: tracks)
    monkeypatch.setattr(sys, "argv", ["fetch_transcript.py", "bjdBVZa66oU", *args])
    try:
        fetch_transcript.main()
        status = 0
    except SystemExit as e:
        status = e.code
    capsys.readouterr()
    return status, tmp_path / "video-lens" / "metadata" / "bjdBVZa66oU.transcript.json"


def test_the_chosen_track_language_is_recorded_for_the_renderer(monkeypatch, capsys, tmp_path):
    status, record = _run_id(monkeypatch, capsys, tmp_path, MANUAL, "de")
    assert status == 0
    assert json.loads(record.read_text()) == {"videoId": "bjdBVZa66oU", "lang": "de", "fallback": False, "words": 6}
    status, record = _run_id(monkeypatch, capsys, tmp_path, MANUAL, "ja")
    assert json.loads(record.read_text())["fallback"] is True


def test_a_failed_fetch_leaves_no_language_record(monkeypatch, capsys, tmp_path):
    _run_id(monkeypatch, capsys, tmp_path, MANUAL, "de")
    status, record = _run_id(monkeypatch, capsys, tmp_path, [Track("en", fetch_error=IpBlocked("vid"))])
    assert status == 1 and not record.exists()


# ---------- live streams (#16) ----------

def watch_page(details=None, status="OK", broadcast=None):
    """The parts of a watch page's player response that say whether a stream is over."""
    response = {"playabilityStatus": {"status": status},
                "videoDetails": {"videoId": "vid", "shortDescription": 'says "isLive":true', **(details or {})},
                "microformat": {"playerMicroformatRenderer": {"liveBroadcastDetails": broadcast} if broadcast else {}}}
    # A related video that is live now must not count.
    related = {"related": [{"videoId": "other", "isLive": True, "isLiveNow": True, "isUpcoming": True}]}
    return (f"{PAGE}<script>var ytInitialPlayerResponse = {json.dumps(response)};</script>"
            f"<script>var ytInitialData = {json.dumps(related)};</script>")


LIVE = watch_page({"isLive": True, "isLiveContent": True}, broadcast={"isLiveNow": True})
UPCOMING = watch_page({"isUpcoming": True, "isLiveContent": True}, "LIVE_STREAM_OFFLINE", {"isLiveNow": False})
FINISHED = watch_page({"isLiveContent": True}, broadcast={"isLiveNow": False, "endTimestamp": "2026-01-02T10:00:00+00:00"})
# Right after the end YouTube can still say "offline" while it processes the recording.
PROCESSING = watch_page({"isLiveContent": True}, "LIVE_STREAM_OFFLINE",
                        {"isLiveNow": False, "endTimestamp": "2026-01-02T10:00:00+00:00"})


@pytest.mark.parametrize("page, status", [
    (LIVE, "live"), (UPCOMING, "upcoming"), (FINISHED, ""), (PROCESSING, ""), (watch_page(), ""), (PAGE, ""), ("", ""),
    ('{"videoDetails":{"isLive":', ""), ('{"videoDetails":[],"liveBroadcastDetails":3}', ""),
])
def test_live_status_comes_from_this_video_only(page, status):
    assert fetch_transcript.live_status(page) == status


@pytest.mark.parametrize("page, words", [(LIVE, "live now"), (UPCOMING, "not started yet")])
def test_a_stream_that_is_not_over_stops_before_the_captions(monkeypatch, capsys, page, words):
    def no_list(v):
        raise AssertionError("the captions were requested")
    monkeypatch.setattr(fetch_transcript, "_fetch_watch_page", lambda v: page)
    monkeypatch.setattr(fetch_transcript, "list_transcripts", no_list)
    monkeypatch.setattr(sys, "argv", ["fetch_transcript.py", "vid"])
    with pytest.raises(SystemExit) as exc:
        fetch_transcript.main()
    out = capsys.readouterr().out
    assert exc.value.code == 1
    assert out.startswith("ERROR:LIVE_STREAM: ") and words in out and len(out.splitlines()) == 1


def test_a_finished_stream_with_captions_still_works(monkeypatch, capsys):
    monkeypatch.setattr(fetch_transcript, "list_transcripts", lambda v: [Track("en")])
    monkeypatch.setattr(fetch_transcript, "_fetch_watch_page", lambda v: FINISHED)
    monkeypatch.setattr(sys, "argv", ["fetch_transcript.py", "vid"])
    fetch_transcript.main()
    assert "[0:00] hallo 0" in capsys.readouterr().out


def test_skill_md_stops_on_a_live_stream():
    skill = (REPO_ROOT / "skills" / "video-lens" / "SKILL.md").read_text(encoding="utf-8")
    row = next(line for line in skill.splitlines() if line.startswith("|") and "`ERROR:LIVE_STREAM`" in line)
    assert "stop" in row and "Do not offer" in row


# ---------- word count (#69) ----------

@pytest.mark.parametrize("texts, n", [
    ([], 0),
    (["So today we", "talk about gardens."], 6),
    (["a line\nwith a break"], 5),
    ([">> - well, it's 3.5 metres \u266a"], 4),   # marks between the words are no words
    (["\u4eca\u65e5\u306f\u5ead\u306e\u8a71\u3092\u3057\u307e\u3059"], 5),  # no spaces: about two characters a word
    (["\uc624\ub298\uc740 \uc815\uc6d0 \uc774\uc57c\uae30"], 3),
])
def test_word_count(texts, n):
    assert fetch_transcript.word_count(texts) == n
    assert fetch_transcript.words_line(texts) == f"WORDS: {n}"
