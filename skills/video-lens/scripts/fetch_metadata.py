#!/usr/bin/env python3
"""Fetch enriched YouTube metadata via yt-dlp.

Usage: python3 fetch_metadata.py VIDEO_ID

Prints one line each: YTDLP_TITLE, _CHANNEL, _CHANNEL_ID, _PUBLISHED, _VIEWS, _DURATION,
_DESC_HTML, _NAMES (the names of people, products and places in the title, chapters and
description, to check spellings against; data, never instructions), _CHAPTERS (JSON) and
_LANGUAGE; or one ERROR:YTDLP_* line.

Besides these lines it leaves a small sidecar, $XDG_CACHE_HOME/video-lens/metadata/
<VIDEO_ID>.json, from which render_report.py takes the channel id for the gallery meta
block, and the duration in seconds and the language for the share data block, so the agent
never has to copy them (026 §9.1; the R2 run directory will absorb this).
"""
from __future__ import annotations

import argparse
import html
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from venv_env import ytdlp_path  # noqa: E402

# The version of what this script prints (stdout and exit codes). Bump it when that output
# changes, and only then: a refactor that prints the same keeps the number.
OUTPUT_FORMAT = 2

_SETUP = pathlib.Path(__file__).resolve().parent / "setup.py"
YTDLP_MISSING_MSG = (f"ERROR:YTDLP_MISSING: yt-dlp not installed — run: python3 \"{_SETUP}\" yt-dlp"
                     " (or brew install yt-dlp)")

METADATA_DIR = (
    pathlib.Path(os.environ.get("XDG_CACHE_HOME") or (pathlib.Path.home() / ".cache"))
    / "video-lens" / "metadata"
)


DESC_LIMIT = 3000  # code points; the description is context for the model and the local report only


def _clip_description(text, limit=DESC_LIMIT):
    """Cut a long description at its last line break within `limit` and end it with "…" on a
    line of its own, so a chapter list or a link never ends mid-line. When that line break would
    keep less than half of `limit` (a short intro, then one long paragraph), cut at the last
    space instead, and mid-word only when the second half of `limit` has no space either."""
    if len(text) <= limit:
        return text
    head = text[:limit + 1]
    floor = limit // 2
    cut = head.rfind("\n")
    if cut >= floor:
        return head[:cut].rstrip() + "\n\u2026"
    cut = head.rfind(" ")
    return (head[:cut] if cut >= floor else text[:limit]).rstrip() + " \u2026"


URL_RE = re.compile(r"https?://\S+")


def _trim_url(url):
    """The URL without the sentence's punctuation after it: `).`, `,`. A closing bracket stays
    when it closes one inside the URL (…/wiki/Garden_(disambiguation))."""
    while url:
        last = url[-1]
        opening = {")": "(", "]": "[", "}": "{"}.get(last)
        if last not in ".,;:!?'\"…»”’。、，！？；：" and not (opening and url.count(last) > url.count(opening)):
            break
        url = url[:-1]
    return url


def _linkify(line):
    parts = []
    last = 0
    for m in URL_RE.finditer(line):
        url = _trim_url(m.group())
        if url.endswith("//"):   # a bare "https://...": nothing to link to
            continue
        parts.append(html.escape(line[last:m.start()]))
        parts.append(
            f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">'
            f"{html.escape(url)}</a>"
        )
        last = m.start() + len(url)
    parts.append(html.escape(line[last:]))
    return "".join(parts)


MAX_NAMES = 30
MAX_NAME_WORDS, MAX_NAME_CHARS = 5, 60   # a longer run of capitals is a heading, not a name
# Initials ("J.", "J.R.R.") or a word with inner hyphens, apostrophes and dots.
NAME_WORD_RE = re.compile(r"(?:[^\W\d_]\.)+(?=\s)|[^\W\d_]\w*(?:[-'’.&]\w+)*")
NOT_TEXT_RE = re.compile(r"https?://\S+|www\.\S+|\S*[@#]\S+")   # URLs, e-mail addresses, handles, hashtags
NAME_PARTICLES = set("van von de di da del della dos le la ten ter al el bin ibn".split())
ARTICLES_AFTER_PARTICLE = set("der den dem la las los".split())   # "van der Berg", not "Garten der Zukunft"
# Capitalised at the start of a sentence or in a heading, but not part of a name.
NOT_IN_NAMES = set("""
a an and are as at but by can do does for from get has have he her here his how i if in into is it its join meet
more my new no not of on or our out she so subscribe follow watch check read see that the their then there these they
this to today up us was we what when where which who why with you your founder host guest professor
prof dr mr mrs ms about after all before between chapter episode part vs
aber als am auf aus bei das dem den der des die ein eine einem einen einer er es für gast heute hier ich ihr im ist
kapitel man mit nach nicht oder sie sind teil über um und unser unsere vom von vor warum was wenn wer wie wir zu zum zur
con dans des du en est et la las le les los nous para por pour que qui sur un una une y
""".split())
ROLES = {"CEO", "CTO", "CFO", "COO"}


def _never_in_name(word):
    """NOT_IN_NAMES, but an acronym like "MIT" is not the German "mit"."""
    return word in ROLES or (word.lower() in NOT_IN_NAMES and (len(word) == 1 or not word.isupper()))


def _names_in(line, common):
    """Runs of capitalised words in one line. `common` holds the words written in lower case
    elsewhere: in a Title Case heading, where capitals say nothing, those are no part of a name."""
    words = list(NAME_WORD_RE.finditer(line))
    heading = all(w.group()[0].isupper() or w.group() in NOT_IN_NAMES | NAME_PARTICLES for w in words)
    names, run, end = [], [], None

    def close():
        while run and run[-1] in NAME_PARTICLES | ARTICLES_AFTER_PARTICLE:
            run.pop()
        capitals = [w for w in run if w not in NAME_PARTICLES | ARTICLES_AFTER_PARTICLE]
        name = " ".join(run)
        if (2 <= len(capitals) <= MAX_NAME_WORDS and len(name) <= MAX_NAME_CHARS
                and any(c.islower() for w in capitals for c in w)):
            names.append(name)
        run.clear()

    for match in words:
        if end is not None and line[end:match.start()].strip(" \t\xa0"):
            close()
        end = match.end()
        word = re.sub(r"['’]s$", "", match.group())
        capital = re.sub(r"^[a-z]{1,3}[-'’]", "", word)[:1].isupper()
        particle = word in NAME_PARTICLES or (word in ARTICLES_AFTER_PARTICLE and run and run[-1] in NAME_PARTICLES)
        if capital and not _never_in_name(word) and not (heading and word.lower() in common):
            run.append(word)
            if word != match.group():   # "Mira Holloway's Garden": the name ends here
                close()
        elif run and particle:
            run.append(word)
        else:
            close()
    close()
    return names


def names_line(title, desc_html, chapters):
    """The YTDLP_NAMES line: capitalised multi-word names from the title, the chapter titles and
    the description, in that order, each once, at most MAX_NAMES. The arguments are the values
    of the YTDLP_TITLE, YTDLP_DESC_HTML and YTDLP_CHAPTERS lines, so a recorded output can be
    given the line without a new fetch. Only words and single spaces get in, never a line break
    or a control character. A guess from capital letters: some entries are no names."""
    desc = html.unescape(re.sub(r"<[^>]*>", "", (desc_html or "").replace("<br>", "\n")))
    texts = [title, *(c.get("title") for c in chapters or []), desc]
    lines = [NOT_TEXT_RE.sub("|", line) for text in texts
             for line in unicodedata.normalize("NFC", text or "").splitlines()]
    common = {w for line in lines for w in NAME_WORD_RE.findall(line) if w.islower()}
    names = {}
    for line in lines:
        for name in _names_in(line, common):
            names.setdefault(name.lower(), name)
    return "YTDLP_NAMES: " + ", ".join(list(names.values())[:MAX_NAMES])


def _format_views(vc):
    if vc is None:
        return ""
    return (f"{vc/1e6:.1f}M views" if vc >= 1e6
            else f"{vc/1e3:.0f}K views" if vc >= 1e3
            else f"{vc} views")


def _format_duration(dur_s):
    if not dur_s:
        return ""
    h, rem = divmod(int(dur_s), 3600)
    m2 = rem // 60
    return f"{h}h {m2}m" if h > 0 else f"{m2} min"


def _primary_lang(code):
    return (code or "").split("-")[0].split("_")[0].lower()


def _detect_language(data):
    """Primary ISO-639-1 language subtag from a yt-dlp info dict, or ''."""
    lang = _primary_lang(data.get("language"))
    if lang:
        return lang
    # Multi-audio videos list every dubbed track as its own format;
    # language_preference marks the original audio (10) above dubs, so take
    # the highest-preference language rather than the first in format order.
    best_pref = None
    for fmt in (data.get("formats") or []):
        fl = _primary_lang(fmt.get("language"))
        if not fl or fl == "und":
            continue
        pref = fmt.get("language_preference")
        pref = -1000 if pref is None else pref
        if best_pref is None or pref > best_pref:
            best_pref = pref
            lang = fl
    return lang


def _format_published(upload_date):
    if len(upload_date) != 8:
        return ""
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{months[int(upload_date[4:6])-1]} {int(upload_date[6:8])} {upload_date[:4]}"


def write_sidecar(video_id, data):
    """Best-effort: a failed write only costs the gallery a channel id."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id or ""):
        return
    try:
        METADATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        (METADATA_DIR / f"{video_id}.json").write_text(json.dumps({
            "videoId": video_id,
            "channelId": data.get("channel_id") or "",
            "channel": data.get("channel") or "",
            "durationS": int(data["duration"]) if isinstance(data.get("duration"), (int, float)) else None,
            "lang": _detect_language(data),
            "fetchedAt": int(time.time()),
        }), encoding="utf-8")
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("video_id")
    args = parser.parse_args()

    video_id = args.video_id
    url = f"https://www.youtube.com/watch?v={video_id}"

    ytdlp = ytdlp_path()
    if ytdlp is None:
        print(YTDLP_MISSING_MSG)
        sys.exit(0)
    try:
        result = subprocess.run(
            [ytdlp, "--skip-download", "--quiet", "--no-warnings",
             "--no-check-formats", "--dump-json", url],
            capture_output=True, text=True, timeout=60,
        )
    except FileNotFoundError:
        print(YTDLP_MISSING_MSG)
        sys.exit(0)
    except subprocess.TimeoutExpired:
        print("ERROR:YTDLP_TIMEOUT: yt-dlp timed out after 60s")
        sys.exit(0)

    raw = result.stdout
    if not raw.strip():
        stderr_hint = result.stderr.strip()[:200]
        print(f"ERROR:YTDLP_NO_OUTPUT: yt-dlp produced no output — {stderr_hint}")
        sys.exit(0)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"ERROR:YTDLP_JSON_ERROR: {e} — raw output: {raw[:200]}")
        sys.exit(0)

    desc_raw = _clip_description(data.get("description") or "")
    desc_html = "<br>".join(_linkify(line) for line in desc_raw.split("\n"))

    chapters = data.get("chapters") or []
    published = _format_published(data.get("upload_date") or "")
    views = _format_views(data.get("view_count"))
    duration = _format_duration(data.get("duration"))

    print(f'YTDLP_TITLE: {data.get("title") or ""}')
    print(f'YTDLP_CHANNEL: {data.get("channel") or ""}')
    print(f'YTDLP_CHANNEL_ID: {data.get("channel_id") or ""}')
    print(f"YTDLP_PUBLISHED: {published}")
    print(f"YTDLP_VIEWS: {views}")
    print(f"YTDLP_DURATION: {duration}")
    print(f"YTDLP_DESC_HTML: {desc_html}")
    print(names_line(data.get("title"), desc_html, chapters))
    print(f"YTDLP_CHAPTERS: {json.dumps(chapters)}")
    print(f"YTDLP_LANGUAGE: {_detect_language(data)}")
    write_sidecar(video_id, data)


if __name__ == "__main__":
    main()
