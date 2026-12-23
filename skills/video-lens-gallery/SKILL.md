---
name: video-lens-gallery
description: >
  Open or rebuild the video-lens gallery index — your personal library of saved video summaries.
  Use this whenever the user wants to browse, open, or search saved video reports:
  "show my gallery", "open video library", "browse saved videos", "build gallery",
  "what videos have I saved", "show my video notes", "my video summaries",
  "find my saved summary for [topic]", "rebuild the index", "show video-lens index",
  "backfill metadata", "update index".
license: MIT
allowed-tools: Bash Read
metadata:
  author: kar2phi
  version: "2.4"
---

# video-lens-gallery

Manage and browse your saved video-lens reports.

## Step 1 — Locate skill scripts

Find `video-lens/scripts` and `video-lens-gallery/scripts`. If your harness told you this skill's base directory, substitute it for `BASE_DIR`; otherwise run the block as it is, and it searches the home folders, then the current project's:

```bash
_sd="BASE_DIR/../video-lens/scripts"; _gd="BASE_DIR/../video-lens-gallery/scripts"
for r in ~ "$PWD"; do for a in agents claude copilot gemini cursor windsurf opencode codex; do
  [ -d "$_sd" ] || _sd="$r/.$a/skills/video-lens/scripts"
  [ -d "$_gd" ] || _gd="$r/.$a/skills/video-lens-gallery/scripts"
done; done
[ -d "$_sd" ] || { echo "video-lens skill not found — install it first: npx skills add kar2phi/video-lens"; exit 1; }
[ -d "$_gd" ] || { echo "video-lens-gallery skill not found — install it first: npx skills add kar2phi/video-lens"; exit 1; }
_lib=~/Downloads/video-lens; [ ! -f "$_sd/library.py" ] || _lib=$(python3 "$_sd/library.py")
echo "SCRIPTS_DIR: $_sd"; echo "GALLERY_DIR: $_gd"; echo "LIBRARY_DIR: $_lib"
```

Each Bash call runs in a **fresh shell**, so `$_sd` and `$_gd` do not survive into the next steps. Keep the three printed paths and, where a command below shows `SCRIPTS_DIR`, `GALLERY_DIR` or `LIBRARY_DIR`, substitute the path as a literal, never as `$VAR`.

## Step 2 — Backfill metadata (only if requested)

If the user's request mentions "backfill", run:

```bash
python3 "GALLERY_DIR/backfill_meta.py" --dir "LIBRARY_DIR" --channel-ids
```

`--channel-ids` adds channel ids to older reports by name; add `--lookup` when the user asks to fill the rest from YouTube (one yt-dlp call per channel).

## Step 3 — Rebuild index

Check that the reports directory exists before running:

```bash
[ -d "LIBRARY_DIR" ] || { echo "No reports directory found — save some videos first with the video-lens skill."; exit 1; }
python3 "GALLERY_DIR/build_index.py" --dir "LIBRARY_DIR"
```

Tell the user the number of reports indexed, from the script's output.

## Step 4 — Serve gallery

```bash
bash "SCRIPTS_DIR/serve_report.sh" "LIBRARY_DIR/index.html" "LIBRARY_DIR"
```

If `serve_report.sh` prints an `ERROR:` line (e.g. `ERROR:SERVE_PORT_BUSY` when port 8765 is held by another program), report the message and stop. Otherwise — confirmed by its `HTML_REPORT:` line — tell the user the gallery is now available at `http://localhost:8765/index.html`.
