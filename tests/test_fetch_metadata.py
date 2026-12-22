"""fetch_metadata: a long description is cut at a line break, never mid-line, and its links end
where the URL does. No network."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "video-lens" / "scripts"))

from fetch_metadata import DESC_LIMIT, _clip_description, _linkify, names_line  # noqa: E402

CHAPTERS = "\n".join(f"{m // 60}:{m % 60:02d} Chapter number {m} of a long made-up talk" for m in range(200))


def test_short_description_is_unchanged():
    text = "Line one\nhttps://example.com/x\n\n0:00 Intro"
    assert _clip_description(text) == text


def test_description_at_the_limit_is_unchanged():
    text = "a" * DESC_LIMIT
    assert _clip_description(text) == text


def test_long_description_ends_on_a_whole_line():
    assert len(CHAPTERS) > DESC_LIMIT
    out = _clip_description(CHAPTERS)
    body, ellipsis = out.rsplit("\n", 1)
    assert ellipsis == "…"
    assert len(body) <= DESC_LIMIT
    assert CHAPTERS.startswith(body + "\n")          # cut lands exactly on a line break
    assert body.split("\n")[-1] in CHAPTERS.split("\n")


def test_line_break_right_after_the_limit_keeps_the_full_line():
    text = "x" * DESC_LIMIT + "\nnext line"
    assert _clip_description(text) == "x" * DESC_LIMIT + "\n…"


def test_trailing_blank_lines_before_the_cut_are_dropped():
    text = "x" * 2500 + "\n\n\n" + "y" * DESC_LIMIT
    assert _clip_description(text) == "x" * 2500 + "\n…"


def test_short_intro_then_one_long_paragraph_keeps_the_paragraph():
    text = "Intro line\n" + "word " * 1000
    out = _clip_description(text)
    assert out.startswith("Intro line\nword word")
    assert out.endswith(" …")
    assert DESC_LIMIT // 2 <= len(out) <= DESC_LIMIT + 2
    assert out[:-2].split(" ")[-1] == "word"


def test_early_line_break_and_no_late_space_cuts_at_the_limit():
    text = "Intro line\n" + "z" * DESC_LIMIT
    assert _clip_description(text) == text[:DESC_LIMIT] + " …"


def test_one_long_line_is_cut_at_a_space():
    text = "word " * 1000
    out = _clip_description(text)
    assert out.endswith(" …")
    assert len(out) <= DESC_LIMIT + 2
    assert out[:-2].split(" ")[-1] == "word"


def test_one_long_line_without_spaces_is_cut_at_the_limit():
    out = _clip_description("z" * (DESC_LIMIT + 50))
    assert out == "z" * DESC_LIMIT + " …"


@pytest.mark.parametrize("line, url, after", [
    ("Slides (https://example.com/slides).", "https://example.com/slides", ")."),
    ("https://example.com/a, then more", "https://example.com/a", ", then more"),
    ("Really https://example.com/a?b=1!?", "https://example.com/a?b=1", "!?"),
    ("https://en.wikipedia.org/wiki/Garden_(disambiguation)", "https://en.wikipedia.org/wiki/Garden_(disambiguation)", ""),
    ("(https://en.wikipedia.org/wiki/Garden_(disambiguation)).",
     "https://en.wikipedia.org/wiki/Garden_(disambiguation)", ")."),
    ("[https://example.com/x]", "https://example.com/x", "]"),
    ("https://example.com/x/", "https://example.com/x/", ""),
])
def test_a_link_leaves_out_the_punctuation_after_the_url(line, url, after):
    out = _linkify(line)
    assert f'<a href="{url}" ' in out
    assert out.split("</a>", 1)[1] == after


def test_a_scheme_with_nothing_but_punctuation_is_not_a_link():
    assert _linkify("https://... and more") == "https://... and more"


# ---------- YTDLP_NAMES (#69) ----------

def names(title="", desc="", chapters=()):
    line = names_line(title, "<br>".join(_linkify(x) for x in desc.split("\n")), [{"start_time": 0, "title": c} for c in chapters])
    assert line.startswith("YTDLP_NAMES: ") and len(line.splitlines()) == 1
    return [n for n in line[len("YTDLP_NAMES: "):].split(", ") if n]


def test_names_come_from_title_chapters_and_description_in_that_order():
    assert names("Growing beans with Mira Holloway", "Our guest today is Tomás Ibáñez of Fernhill Gardens.",
                 ["Meet Priya Raman", "Questions"]) == ["Mira Holloway", "Priya Raman", "Tomás Ibáñez", "Fernhill Gardens"]


def test_names_are_listed_once():
    assert names("Mira Holloway on beans", "Mira Holloway's book. MIRA HOLLOWAY!\nmore about Mira Holloway") == ["Mira Holloway"]


@pytest.mark.parametrize("text, expected", [
    ("mit Ludwig van der Berg und Anna von Hohenfels über Gärten", ["Ludwig van der Berg", "Anna von Hohenfels"]),
    ("with Jean-Luc Moreau, Siobhán O’Dell and J. R. Whitcombe", ["Jean-Luc Moreau", "Siobhán O’Dell", "J. R. Whitcombe"]),
    ("an interview with NVIDIA engineer Leena Al-Masri", ["Leena Al-Masri"]),
    ("we visit the MIT Garden Lab", ["MIT Garden Lab"]),
    ("Zoe\u0301 Marchetti is here", ["Zoé Marchetti"]),       # a decomposed accent
    # German capitalises every noun; single ones are no names.
    ("Der Garten braucht viel Wasser und die Erde im Beet viel Zeit. Heute spricht Jörg Weißenfeld.", ["Jörg Weißenfeld"]),
    ("The best of 2026. How I water. SUBSCRIBE NOW", []),
    ("Follow https://example.com/Mira_Holloway/Big_Beans and mail Info@Example.com or #BigBeans @MiraHolloway", []),
    ("Read https://example.com/x Then Mira Holloway, (Priya Raman)", ["Mira Holloway", "Priya Raman"]),
    ("庭の話 今日は", []),
])
def test_names_in_a_sentence(text, expected):
    assert names(desc=text) == expected


def test_common_words_in_a_title_case_heading_are_not_names():
    """In "Growing Beans With Mira Holloway" capitals say nothing; a word that is also written
    in lower case elsewhere is a common one."""
    assert names("Growing Beans With Mira Holloway", "Mira shows growing beans on a balcony.") == ["Mira Holloway"]


def test_names_are_capped_and_stay_one_line():
    many = "\n".join(f"with {a}{b}la Mor{b}n" for a in "BCDFGHJK" for b in "aeiou")
    assert len(names(desc=many)) == 30
    odd = names_line("with Mira\u2028Holloway and Priya\x00Raman", "Ann\x1b Bly", [{"title": "a\nTomas Ibanez"}, {}, {"title": None}])
    assert odd == "YTDLP_NAMES: Tomas Ibanez"
    assert names_line("", "", []) == "YTDLP_NAMES: "


def test_main_prints_the_names_line(monkeypatch, capsys):
    import json
    import subprocess
    import fetch_metadata
    data = {"title": "Beans with Mira Holloway", "description": "See https://example.com/a.", "chapters": None}
    monkeypatch.setattr(fetch_metadata, "ytdlp_path", lambda: "yt-dlp")
    monkeypatch.setattr(fetch_metadata, "write_sidecar", lambda *a: None)
    monkeypatch.setattr(fetch_metadata.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps(data), ""))
    monkeypatch.setattr(sys, "argv", ["fetch_metadata.py", "vid"])
    fetch_metadata.main()
    assert "YTDLP_NAMES: Mira Holloway" in capsys.readouterr().out.splitlines()
