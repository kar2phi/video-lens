#!/usr/bin/env python3
"""Where video-lens keeps the library: reports/, the gallery index and manifest, recs/.

VIDEO_LENS_DIR moves it; unset or empty, it is ~/Downloads/video-lens. Preflight
prints the result as LIBRARY_DIR for the skill's later steps. The renderer's output
check and the share client read it here too, so they follow the same folder.

Run as a script, it prints the path; the gallery skill, which runs no preflight,
reads it that way. Stdlib only.
"""
from __future__ import annotations

import os
import pathlib


def library_dir() -> pathlib.Path:
    raw = os.environ.get("VIDEO_LENS_DIR", "").strip()
    if raw:
        return pathlib.Path(raw).expanduser().absolute()
    return pathlib.Path.home() / "Downloads" / "video-lens"


if __name__ == "__main__":
    print(library_dir())
