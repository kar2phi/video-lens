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


def test_default_pick_is_the_first_track_when_nothing_is_dubbed():
    assert pick(MANUAL)[:2] == ("en", False)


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


def run_main(monkeypatch, capsys, tracks, *args):
    monkeypatch.setattr(fetch_transcript, "_fetch_html_metadata", lambda v: ("T", "C", "", "", ""))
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
    assert "LANG: de-DE" in lines
    assert not any(l.startswith("LANG_WARN:") for l in lines)
    assert lines[-3:] == ["[0:00] hallo 0", "[0:05] hallo 1", "[0:10] hallo 2"]


def test_a_list_failure_keeps_its_mapped_code(monkeypatch, capsys):
    def blocked(v):
        raise TranscriptsDisabled(v)
    monkeypatch.setattr(fetch_transcript, "_fetch_html_metadata", lambda v: ("", "", "", "", ""))
    monkeypatch.setattr(fetch_transcript, "list_transcripts", blocked)
    monkeypatch.setattr(sys, "argv", ["fetch_transcript.py", "vid"])
    with pytest.raises(SystemExit):
        fetch_transcript.main()
    assert capsys.readouterr().out.startswith("ERROR:CAPTIONS_DISABLED")


def _run_id(monkeypatch, capsys, tmp_path, tracks, *args):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(fetch_transcript, "_fetch_html_metadata", lambda v: ("T", "C", "", "", ""))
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
    assert json.loads(record.read_text()) == {"videoId": "bjdBVZa66oU", "lang": "de", "fallback": False}
    status, record = _run_id(monkeypatch, capsys, tmp_path, MANUAL, "ja")
    assert json.loads(record.read_text())["fallback"] is True


def test_a_failed_fetch_leaves_no_language_record(monkeypatch, capsys, tmp_path):
    _run_id(monkeypatch, capsys, tmp_path, MANUAL, "de")
    status, record = _run_id(monkeypatch, capsys, tmp_path, [Track("en", fetch_error=IpBlocked("vid"))])
    assert status == 1 and not record.exists()


# The transcript cache: a fetched track is kept for CACHE_DAYS, so fetching a video again,
# in any language that picks the same track, makes no YouTube call.

VIDEO = "bjdBVZa66oU"


def _fetch(monkeypatch, capsys, tmp_path, tracks, *args, header=("T", "C", "Jan 1 2026", "5K views", "12 min")):
    """main() for VIDEO with fake YouTube calls; (status, stdout, YouTube calls made)."""
    calls = []
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))

    def html(v):
        calls.append("watch")
        return header

    def listing(v):
        calls.append("list")
        return tracks

    monkeypatch.setattr(fetch_transcript, "_fetch_html_metadata", html)
    monkeypatch.setattr(fetch_transcript, "list_transcripts", listing)
    monkeypatch.setattr(sys, "argv", ["fetch_transcript.py", VIDEO, *args])
    try:
        fetch_transcript.main()
        status = 0
    except SystemExit as e:
        status = e.code
    return status, capsys.readouterr().out, calls


def _cache_file(tmp_path):
    return tmp_path / "video-lens" / "transcripts" / f"{VIDEO}.json"


def test_a_second_fetch_of_a_video_prints_the_same_without_calling_youtube(monkeypatch, capsys, tmp_path):
    first = _fetch(monkeypatch, capsys, tmp_path, MANUAL, "de")
    second = _fetch(monkeypatch, capsys, tmp_path, [Track("de", fetch_error=IpBlocked(VIDEO))], "de")
    assert first[0] == second[0] == 0
    assert second[1] == first[1]
    assert first[2] == ["watch", "list"] and second[2] == []


def test_a_cached_fetch_prints_todays_date(monkeypatch, capsys, tmp_path):
    _fetch(monkeypatch, capsys, tmp_path, MANUAL)
    data = json.loads(_cache_file(tmp_path).read_text())
    assert "DATE" not in json.dumps(data)
    _, out, _ = _fetch(monkeypatch, capsys, tmp_path, MANUAL)
    assert f"DATE: {fetch_transcript.datetime.date.today().isoformat()}" in out.splitlines()


def test_another_language_that_picks_the_same_track_is_served_from_the_cache(monkeypatch, capsys, tmp_path):
    # "en" first, then no language: both pick the original English track.
    _fetch(monkeypatch, capsys, tmp_path, REGION, "en")
    status, out, calls = _fetch(monkeypatch, capsys, tmp_path, REGION)
    assert status == 0 and calls == []
    assert "LANG: en" in out.splitlines()


def test_a_track_not_yet_fetched_is_fetched_and_kept_beside_the_first(monkeypatch, capsys, tmp_path):
    _fetch(monkeypatch, capsys, tmp_path, MANUAL, "en")
    status, out, calls = _fetch(monkeypatch, capsys, tmp_path, MANUAL, "de")
    assert status == 0 and calls == ["watch", "list"]
    assert "LANG: de" in out.splitlines()
    for lang in ("en", "de"):
        assert _fetch(monkeypatch, capsys, tmp_path, MANUAL, lang)[2] == []


def test_a_cached_fallback_warns_and_records_the_fallback(monkeypatch, capsys, tmp_path):
    _fetch(monkeypatch, capsys, tmp_path, AUTO_DUB)
    status, out, calls = _fetch(monkeypatch, capsys, tmp_path, AUTO_DUB, "ja")
    assert status == 0 and calls == []
    assert 'LANG_WARN: Requested language "ja" not available; using de' in out.splitlines()
    record = tmp_path / "video-lens" / "metadata" / f"{VIDEO}.transcript.json"
    assert json.loads(record.read_text()) == {"videoId": VIDEO, "lang": "de", "fallback": True}


def test_a_failed_fetch_is_not_cached(monkeypatch, capsys, tmp_path):
    status, out, _ = _fetch(monkeypatch, capsys, tmp_path, [Track("en", fetch_error=IpBlocked(VIDEO))])
    assert status == 1 and out.startswith("ERROR:IP_BLOCKED")
    assert not _cache_file(tmp_path).exists()
    status, _, calls = _fetch(monkeypatch, capsys, tmp_path, MANUAL)
    assert status == 0 and calls == ["watch", "list"]


def test_an_expired_entry_is_fetched_again(monkeypatch, capsys, tmp_path):
    import os
    import time
    _fetch(monkeypatch, capsys, tmp_path, MANUAL)
    old = time.time() - (fetch_transcript.CACHE_DAYS + 1) * 86400
    os.utime(_cache_file(tmp_path), (old, old))
    assert _fetch(monkeypatch, capsys, tmp_path, MANUAL)[2] == ["watch", "list"]


def test_a_write_prunes_expired_entries_of_other_videos(monkeypatch, capsys, tmp_path):
    import os
    import time
    folder = tmp_path / "video-lens" / "transcripts"
    folder.mkdir(parents=True)
    stale, fresh = folder / "aaaaaaaaaaa.json", folder / "bbbbbbbbbbb.json"
    stale.write_text("{}")
    fresh.write_text("{}")
    old = time.time() - (fetch_transcript.CACHE_DAYS + 1) * 86400
    os.utime(stale, (old, old))
    _fetch(monkeypatch, capsys, tmp_path, MANUAL)
    assert not stale.exists() and fresh.exists()


def test_an_unreadable_entry_is_fetched_again(monkeypatch, capsys, tmp_path):
    _cache_file(tmp_path).parent.mkdir(parents=True)
    _cache_file(tmp_path).write_text("{not json")
    status, _, calls = _fetch(monkeypatch, capsys, tmp_path, MANUAL)
    assert status == 0 and calls == ["watch", "list"]
    assert _fetch(monkeypatch, capsys, tmp_path, MANUAL)[2] == []


def test_a_cached_entry_without_a_title_fetches_the_watch_page_again(monkeypatch, capsys, tmp_path):
    _fetch(monkeypatch, capsys, tmp_path, MANUAL, header=("", "", "", "", ""))
    status, out, calls = _fetch(monkeypatch, capsys, tmp_path, MANUAL)
    assert status == 0 and calls == ["watch"]
    assert out.splitlines()[0] == "TITLE: T"


def test_an_invalid_video_id_is_never_cached(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    run_main(monkeypatch, capsys, MANUAL)
    assert not (tmp_path / "video-lens" / "transcripts").exists()
