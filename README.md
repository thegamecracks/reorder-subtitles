# reorder-subtitles

> [!CAUTION]
>
> Disclaimer: this is a vibe-coded project! Also a toy project cause I only plan to use this once.

A Textual TUI for reordering and toggling subtitle tracks in a flat folder of videos.

It scans a directory for `.mkv`, `.mp4`, and `.webm` files, reads each file's subtitle tracks with
`ffprobe`, and lets you interactively change their order and decide which tracks to keep.

## Requirements

- Python 3.14+
- [`uv`](https://docs.astral.sh/uv/)
- `ffmpeg` / `ffprobe` on `PATH`
- A terminal supported by Textual

## Usage

Run directly from the repository:

```bash
uv run reorder-subtitles [DIRECTORY]
```

`DIRECTORY` defaults to the current directory. Only files directly inside it are scanned;
subdirectories are not traversed.

### Controls

Video list:

- `Up` / `Down` — move between videos
- `Enter` — open the highlighted video's subtitle tracks
- `Esc` — exit (prompts to save if there are changes)
- `Ctrl+C` — same as `Esc`

Subtitle list:

- `Space` — toggle whether the highlighted track is kept
- `Ctrl+Up` / `Ctrl+Down` — reorder the highlighted track
- `Enter` — commit changes for this video and return to the video list
- `Esc` — revert changes for this video and return to the video list

### Saving

When exiting with changes, the app shows a **Save / Discard / Cancel** dialog:

- **Save** — prints the planned output under `reorder_subtitles_output/`, including kept tracks in
  order and dropped tracks
- **Discard** — exits without saving
- **Cancel** — returns to the app

At present **no files are written**: the Save action only prints what would be saved. Videos whose
final state matches the original exit immediately without prompting.

## Development

```bash
uv run ruff check
uv run ty check
uv run pytest
```

The implementation is split into `_core.py` (video discovery, state, and formatting), `_ffprobe.py`
(ffprobe execution, wire validation, and subtitle probing), `_errors.py` (domain exceptions),
`tui.py` (Textual widgets and app), and `cli.py` (argument parsing and entrypoint).
