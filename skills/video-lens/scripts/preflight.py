#!/usr/bin/env python3
"""Pre-flight checks for video-lens: URL→ID, request parsing, duplicate detection,
start epoch, machine capabilities.

Usage: python3 preflight.py URL_OR_ID [REQUEST]

URL_OR_ID may be:
- A YouTube URL (watch / youtu.be / embed / live; also on music.youtube.com and
  youtube-nocookie.com, and one video opened from a playlist)
- A bare 11-character video ID
- Either of those followed by the user's request in a single argv
  ("dQw4w9WgXcQ es", "https://youtu.be/… in Spanish, focus on pricing")

The request is read for a transcript language: a language name in English or in
the language itself ("Spanish", "español") next to a cue ("in Spanish", "German
subtitles") or alone in its clause, or a code ("es", "pt-BR") given alone or with
filler words ("in es", "de subtitles"). A name inside the topic ("the German
economy") is not a language request. Words other than the language and filler
make the whole request an EXTRA_REQUEST. Links to other videos in it are listed as
MORE_VIDEOS; a run covers one video.

Stdout on success (lines that apply only):
    VIDEO_ID: <11 chars>
    LANG_CODE: <code or empty>
    EXTRA_REQUEST: <the request verbatim>   # when it asks for more than a language
    MORE_VIDEOS: <id>, <id>      # other videos linked in the input; this run leaves them out
    SETUP_NEEDED: transcript-api[, yt-dlp]   # youtube-transcript-api is in neither this Python
                                 # nor the venv; yt-dlp is listed when it is missing too
    LIBRARY_OUTDATED: youtube-transcript-api <found> (known good: <version>)
    SKILL_OUTDATED: <installed> (latest: <v>[, minimum: <v>]) via npx|manual
                                 # a newer video-lens is out (058); checked once a day
    CAPABILITIES: a, b, …        # whisper (Apple Silicon: the local fallback can run),
                                 # mlx-whisper, ffmpeg, yt-dlp | yt-dlp-outdated,
                                 # share (the closing share offer is on); may be empty
    START_EPOCH: <int>
    SCRIPTS_DIR: <absolute>      # directory holding the video-lens scripts
    LIBRARY_DIR: <absolute>      # the library: $VIDEO_LENS_DIR, else ~/Downloads/video-lens
    PAYLOAD_PATH: <absolute>     # $XDG_CACHE_HOME/video-lens/payloads/payload-XXXX/payload.json (0700 parent, file not pre-created)
    DUPLICATE_PATH: <absolute>   # newest match by mtime, if any
    EXISTING_TAGS: a, b, c, …    # top tags across saved reports (omitted when no manifest yet)

Stderr + non-zero exit on:
    ERROR:SHORTS_NOT_SUPPORTED <url>
    ERROR:INVALID_INPUT <reason>
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlparse

import update_check
from transcribe_local import MIN_YTDLP, whisper_platform_supported, ytdlp_version
from library import library_dir
from venv_env import module_available, module_version, parse_version, ytdlp_path

# Oldest youtube-transcript-api known to work against YouTube today. Raise it when
# YouTube breaks older releases; preflight then tells the user to update (057 D7).
KNOWN_GOOD_TRANSCRIPT_API = "1.2.4"

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
LIBRARY_DIR = library_dir()
REPORTS_DIR = LIBRARY_DIR / "reports"
MANIFEST_PATH = LIBRARY_DIR / "manifest.json"
# Deliberately outside the library: serve_report.sh serves that whole
# tree over loopback, and payload dirs hold the full generated content of every run.
PAYLOAD_BASE_DIR = (
    pathlib.Path(os.environ.get("XDG_CACHE_HOME") or (pathlib.Path.home() / ".cache"))
    / "video-lens" / "payloads"
)
# Where versions before the payload move wrote them; always under ~/Downloads.
LEGACY_PAYLOAD_BASE_DIR = pathlib.Path.home() / "Downloads" / "video-lens" / ".tmp"
PAYLOAD_TTL_SECONDS = 7 * 24 * 60 * 60  # sweep payload-* dirs older than ~7 days
EXISTING_TAGS_LIMIT = 40  # how many of the most-common tags to feed back to Step 3

# English names, then each language's own name (with and without accents).
# "polish" and "indonesia" are left out: in a request they are more often a verb
# or a country than a transcript language.
LANGUAGE_MAP = {
    "english": "en",
    "spanish": "es", "español": "es", "espanol": "es", "castellano": "es",
    "french": "fr", "français": "fr", "francais": "fr",
    "german": "de", "deutsch": "de",
    "italian": "it", "italiano": "it",
    "portuguese": "pt", "português": "pt", "portugues": "pt",
    "dutch": "nl", "nederlands": "nl",
    "swedish": "sv", "svenska": "sv",
    "norwegian": "no", "norsk": "no",
    "danish": "da", "dansk": "da",
    "finnish": "fi", "suomi": "fi",
    "polski": "pl",
    "czech": "cs", "čeština": "cs", "cestina": "cs",
    "turkish": "tr", "türkçe": "tr", "turkce": "tr",
    "greek": "el", "ελληνικά": "el",
    "russian": "ru", "русский": "ru",
    "ukrainian": "uk", "українська": "uk",
    "arabic": "ar", "العربية": "ar",
    "hindi": "hi", "हिन्दी": "hi", "हिंदी": "hi",
    "indonesian": "id",
    "vietnamese": "vi",
    "thai": "th", "ไทย": "th",
    "chinese": "zh", "mandarin": "zh", "中文": "zh",
    "japanese": "ja", "日本語": "ja",
    "korean": "ko", "한국어": "ko",
}
# Words that may surround a language without asking for anything else.
REQUEST_FILLER = {
    "a", "an", "and", "the", "in", "into", "with", "on", "use", "using", "please", "pls",
    "language", "lang", "subtitles", "subtitle", "subs", "captions", "caption", "cc",
    "transcript", "track", "version", "audio",
    "en", "auf", "im", "mit", "untertitel", "sous-titres", "con", "subtítulos",
}
# Words that only join two links ("<url> and <url>"): neither a language nor a request.
LINK_JOINERS = {"and", "or", "vs", "versus", "plus", "then", "und", "oder", "et", "ou", "y", "o", "e"}
# A language name next to one of these asks for that language ("in German",
# "German subtitles"); elsewhere it may be part of the topic ("the German economy").
LANGUAGE_CUES = {
    "in", "into", "auf", "en", "im", "language", "lang", "subtitles", "subtitle", "subs",
    "captions", "caption", "cc", "transcript", "track", "version", "audio",
    "untertitel", "sous-titres", "subtítulos",
}
CLAUSE_SPLIT_RE = re.compile(r"[,;:.!?()/]+")
REQUEST_WORD_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*")
LANG_CODE_RE = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$")
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
                 "youtube-nocookie.com", "www.youtube-nocookie.com"}
YOUTUBE_SHORT_HOSTS = {"youtu.be", "www.youtu.be"}
# Paths of /embed/ players for a playlist or a channel's stream: 11 characters, but no video ID.
EMBED_PLAYERS = {"videoseries", "live_stream"}
VIDEO_LINK_RE = re.compile(r"(?:https?://)?(?:[\w-]+\.)*(?:youtube(?:-nocookie)?\.com|youtu\.be)/[^\s<>\"']+", re.I)


def extract_video_id(raw: str) -> tuple[str, str | None]:
    """Return (video_id, error_code). error_code is None on success."""
    raw = raw.strip()
    if VIDEO_ID_RE.fullmatch(raw):
        return raw, None

    if not raw.lower().startswith(("http://", "https://")):
        raw = "https://" + raw.lstrip("/")

    try:
        parsed = urlparse(raw)
    except ValueError:   # "https://[bad": urlparse reads the bracket as an IPv6 address
        return "", "INVALID_INPUT"
    host = parsed.netloc.lower()
    if "/shorts/" in parsed.path:
        return "", "SHORTS_NOT_SUPPORTED"

    if host in YOUTUBE_SHORT_HOSTS:
        candidate = parsed.path.strip("/").split("/", 1)[0]
    elif host in YOUTUBE_HOSTS:
        if parsed.path == "/watch":
            candidate = (parse_qs(parsed.query).get("v") or [""])[0]
        elif parsed.path.startswith("/embed/") or parsed.path.startswith("/live/"):
            parts = parsed.path.strip("/").split("/", 2)
            candidate = parts[1] if len(parts) >= 2 else ""
            if candidate in EMBED_PLAYERS:
                candidate = ""
        else:
            candidate = ""
        if not candidate and parse_qs(parsed.query).get("list"):
            return "", "PLAYLIST"
    else:
        return "", "INVALID_INPUT"

    if VIDEO_ID_RE.fullmatch(candidate):
        return candidate, None
    return "", "INVALID_INPUT"


def split_other_videos(request: str, video_id: str) -> tuple[str, list[str]]:
    """The request without its links to videos, and the IDs of those other than `video_id`.
    Words that only joined the links go with them. Only links count: an 11-letter word
    ("programming") looks like a bare ID."""
    others: list[str] = []

    def take(match):
        link = match.group().rstrip(".,;:!?)]}")
        found, err = extract_video_id(link)
        if err:
            return match.group()
        if found != video_id and found not in others:
            others.append(found)
        return " " + match.group()[len(link):]

    rest = VIDEO_LINK_RE.sub(take, request)
    if others and set(REQUEST_WORD_RE.findall(rest.lower())) <= LINK_JOINERS:
        rest = ""
    return rest, others


def _requested_language_name(text: str) -> str | None:
    """The first language name that asks for a language: one next to a cue word
    ("in German", "German subtitles"), or alone with filler in its clause
    ("Spanish, focus on pricing"). Inside a topic ("the German economy") it does not."""
    for clause in CLAUSE_SPLIT_RE.split(text):
        words = REQUEST_WORD_RE.findall(clause)
        for i, word in enumerate(words):
            if word not in LANGUAGE_MAP:
                continue
            neighbours = words[max(i - 1, 0):i] + words[i + 1:i + 2]
            others = words[:i] + words[i + 1:]
            if any(n in LANGUAGE_CUES for n in neighbours) or all(o in REQUEST_FILLER for o in others):
                return word
    return None


def parse_request(raw: str) -> tuple[str, str]:
    """Split the user's request into (language code, extra request).

    A language name counts next to a language cue or alone in its clause (see
    _requested_language_name). A code counts only when it stands alone or among
    filler words: inside a sentence, two-letter words are too often ordinary words
    ("de" in "resumen de la charla", "it" in "focus on it"). "en" is filler, for
    "resumen en español", unless the request holds nothing but filler ("en subtitles").
    Unknown codes pass through; fetch_transcript.py emits LANG_WARN: for them.

    The extra request is the whole request, verbatim, whenever it holds words
    other than the language and filler; the agent reads it in full.
    """
    text = " ".join(raw.split())
    words = REQUEST_WORD_RE.findall(text.lower())
    if not words:
        return "", ""

    lang_word = _requested_language_name(text.lower())
    if lang_word is not None:
        lang_code = LANGUAGE_MAP[lang_word]
    elif len(words) == 1 and words[0] not in REQUEST_FILLER - {"en"} and LANG_CODE_RE.fullmatch(words[0]):
        lang_word = lang_code = words[0]
    else:
        content = [w for w in words if w not in REQUEST_FILLER]
        if len(content) == 1 and LANG_CODE_RE.fullmatch(content[0]):
            lang_word = lang_code = content[0]
        elif not content and "en" in words:
            lang_word = lang_code = "en"
        else:
            lang_code = ""

    rest = [w for w in words if w != lang_word and w not in REQUEST_FILLER]
    return lang_code, (text if rest else "")


def share_offer_on() -> bool:
    """The closing share offer is on unless the share config says `"offer": false`.

    Reads only the local config (share_report.load_config), never the network.
    Any failure counts as on: reading the config must never fail the preflight.
    """
    try:
        from share_report import load_config
        return load_config()["offer"]
    except Exception:
        return True


def probe_capabilities() -> list[str]:
    """What this machine can run, so the skill offers the local fallback only
    where it works (025 R6/S5), plus `share` when the share offer is on.

    `whisper` means mlx-whisper can run here, installed or not; `mlx-whisper`
    that it is installed. The yt-dlp version is checked only where the fallback
    can run, because only its audio download needs the newer release; elsewhere
    the check would add a subprocess to every run for nothing.
    """
    caps = []
    whisper = whisper_platform_supported()
    if whisper:
        caps.append("whisper")
        if module_available("mlx_whisper"):
            caps.append("mlx-whisper")
    if shutil.which("ffmpeg"):
        caps.append("ffmpeg")
    if ytdlp_path():
        found = ytdlp_version() if whisper else None
        caps.append("yt-dlp-outdated" if found and found[0] < MIN_YTDLP else "yt-dlp")
    if share_offer_on():
        caps.append("share")
    return caps


def setup_status() -> tuple[list[str], str | None]:
    """What first-run setup should install, and an outdated-library warning.

    Setup is needed only when youtube-transcript-api, which every report needs, is
    missing; yt-dlp rides along in the same question then. A missing yt-dlp alone
    never asks again on every run: fetch_metadata.py reports it as a non-fatal note.
    """
    needed, outdated = [], None
    if not module_available("youtube_transcript_api"):
        needed.append("transcript-api")
        if not ytdlp_path():
            needed.append("yt-dlp")
    else:
        found = module_version("youtube_transcript_api")
        if found and parse_version(found) < parse_version(KNOWN_GOOD_TRANSCRIPT_API):
            outdated = f"youtube-transcript-api {found} (known good: {KNOWN_GOOD_TRANSCRIPT_API})"
    return needed, outdated


def sweep_stale_sidecars(meta_dir: pathlib.Path, now: float | None = None) -> None:
    """Delete fetch_metadata.py sidecars older than PAYLOAD_TTL_SECONDS (best-effort)."""
    if not meta_dir.is_dir():
        return
    cutoff = (time.time() if now is None else now) - PAYLOAD_TTL_SECONDS
    for entry in meta_dir.glob("*.json"):
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
        except OSError:
            continue


def sweep_stale_payloads(base_dir: pathlib.Path, now: float | None = None) -> None:
    """Delete `payload-*` dirs older than PAYLOAD_TTL_SECONDS.

    Each run leaves a payload-XXXX/ dir holding the full report content; nothing
    else cleans them, so they accumulate (disk clutter + summaries persisting
    outside the reports dir). Best-effort: any error per-dir is ignored.
    """
    if not base_dir.is_dir():
        return
    cutoff = (time.time() if now is None else now) - PAYLOAD_TTL_SECONDS
    for entry in base_dir.glob("payload-*"):
        try:
            if entry.is_dir() and entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            continue


def _normalize_tags(tags: list) -> list[str]:
    """Fold trivial tag variants: lowercase, hyphen→space, collapse whitespace,
    dedupe (first-seen order). Non-str entries are dropped. Kept byte-identical to
    `build_index._normalize_tags` and `render_report._normalize_tags` so the
    feedback loop counts the same shape the gallery and new reports store.
    """
    seen = set()
    out = []
    for tag in tags:
        if not isinstance(tag, str):
            continue
        norm = " ".join(tag.replace("-", " ").lower().split())
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def read_existing_tags(
    manifest_path: pathlib.Path = MANIFEST_PATH, limit: int = EXISTING_TAGS_LIMIT
) -> list[str]:
    """Return the most-common tags across saved reports, most-frequent first.

    Feeds Step 3's tag rule so new reports prefer the established vocabulary
    instead of inventing near-duplicates (the gallery's filter chips fragment
    otherwise). Best-effort: a missing or unreadable manifest yields an empty
    list — fresh installs have no manifest.json yet, and that must never fail the
    run. Per report, tags are normalized and deduped before counting, so a single
    report using both `ai` and `AI-Coding`/`ai coding` contributes one count each.
    """
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    counts: dict[str, int] = {}
    for report in data.get("reports", []):
        if not isinstance(report, dict):
            continue
        tags = report.get("tags")
        if not isinstance(tags, list):
            continue
        for norm in _normalize_tags(tags):
            counts[norm] = counts.get(norm, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [tag for tag, _ in ranked[:limit]]


def find_duplicate(video_id: str) -> pathlib.Path | None:
    if not REPORTS_DIR.is_dir():
        return None
    matches = sorted(
        REPORTS_DIR.glob(f"*video-lens*{video_id}*.html"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return matches[0] if matches else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("url_or_id")
    parser.add_argument("request", nargs="?", default="")
    args = parser.parse_args()

    raw = args.url_or_id.strip()
    request = args.request
    if not request:
        raw, request = (raw.split(None, 1) + ["", ""])[:2]
    raw = raw.strip("<>.,;")   # "<url>, <url>", an autolink's <…>, the dot that ends a sentence

    video_id, err = extract_video_id(raw)
    if err == "SHORTS_NOT_SUPPORTED":
        print(f"ERROR:SHORTS_NOT_SUPPORTED {raw}", file=sys.stderr)
        return 1
    if err == "PLAYLIST":
        print(f"ERROR:INVALID_INPUT {raw} is a playlist; paste the link of one video from it", file=sys.stderr)
        return 1
    if err:
        print(f"ERROR:INVALID_INPUT could not extract video id from {raw!r}", file=sys.stderr)
        return 1

    own_words, more_videos = split_other_videos(request, video_id)
    lang_code, extra_request = parse_request(own_words)
    if extra_request:
        extra_request = " ".join(request.split())   # verbatim, links included
    start_epoch = int(time.time())
    dup = find_duplicate(video_id)

    PAYLOAD_BASE_DIR.mkdir(parents=True, exist_ok=True)
    sweep_stale_payloads(PAYLOAD_BASE_DIR)
    sweep_stale_sidecars(PAYLOAD_BASE_DIR.parent / "metadata")
    # Payloads written before the move still sit inside the served tree; keep
    # ageing them out and drop the directory once it is empty.
    sweep_stale_payloads(LEGACY_PAYLOAD_BASE_DIR)
    try:
        if LEGACY_PAYLOAD_BASE_DIR.is_dir() and not any(LEGACY_PAYLOAD_BASE_DIR.iterdir()):
            LEGACY_PAYLOAD_BASE_DIR.rmdir()
    except OSError:
        pass
    payload_dir = tempfile.mkdtemp(prefix="payload-", dir=str(PAYLOAD_BASE_DIR))
    payload_path = pathlib.Path(payload_dir) / "payload.json"

    scripts_dir = pathlib.Path(__file__).resolve().parent

    print(f"VIDEO_ID: {video_id}")
    print(f"LANG_CODE: {lang_code}")
    if extra_request:
        print(f"EXTRA_REQUEST: {extra_request}")
    if more_videos:
        print(f"MORE_VIDEOS: {', '.join(more_videos)}")
    setup_needed, outdated = setup_status()
    if setup_needed:
        print(f"SETUP_NEEDED: {', '.join(setup_needed)}")
    if outdated:
        print(f"LIBRARY_OUTDATED: {outdated}")
    try:
        skill_outdated = update_check.check(scripts_dir.parent)
    except Exception:  # second guard (058 §2.3): preflight never fails on the check
        skill_outdated = None
    if skill_outdated:
        print(f"SKILL_OUTDATED: {skill_outdated}")
    print(f"CAPABILITIES: {', '.join(probe_capabilities())}")
    print(f"START_EPOCH: {start_epoch}")
    print(f"SCRIPTS_DIR: {scripts_dir}")
    print(f"LIBRARY_DIR: {LIBRARY_DIR}")
    print(f"PAYLOAD_PATH: {payload_path}")
    if dup is not None:
        print(f"DUPLICATE_PATH: {dup}")
    existing_tags = read_existing_tags(MANIFEST_PATH)
    if existing_tags:
        print(f"EXISTING_TAGS: {', '.join(existing_tags)}")
    return 0


if __name__ == "__main__":
    # The request is printed back; a character stdout cannot encode must not stop the run.
    sys.stdout.reconfigure(errors="replace")
    sys.exit(main())
