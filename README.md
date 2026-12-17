# reorder-subtitles

> [!CAUTION]
>
> Disclaimer: this is a vibe-coded project! Also a toy project cause I only plan to use this once.

A Textual TUI for reordering and toggling subtitle tracks in a flat folder of videos.

It scans a directory for `.mkv`, `.mp4`, and `.webm` files, reads each file's subtitle tracks with
`ffprobe`, and lets you interactively change their order and decide which tracks to keep. While
editing a video, hovering or highlighting a subtitle track previews its raw SRT text, extracted with
`ffmpeg`.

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

- `Up` / `Down` or hover — highlight a track and preview its subtitle text
- `Space` — toggle whether the highlighted track is kept
- `Ctrl+Up` / `Ctrl+Down` — reorder the highlighted track
- `Enter` — commit changes for this video and return to the video list
- `Esc` — revert changes for this video and return to the video list

The preview pane shows the highlighted track's raw SRT text. Uncached tracks load after a short
debounce, and the subtitle text cache keeps both successful extractions and failures for the rest of
the app run. Bitmap subtitle tracks (such as PGS or VobSub) are reported as unavailable rather than
extracted.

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

`uv run pytest` runs only the hermetic unit suite. Integration tests exercise real `ffmpeg` and
`ffprobe` against the committed sample videos in `tests/integration/videos`, and are skipped when
those tools are unavailable:

```bash
uv run pytest -m integration --no-cov
```

Regenerate the sample videos manually with `uv run python tests/integration/generate_samples.py`.

The implementation is split into `_core.py` (video discovery, state, and formatting), `_editor.py`
(subtitle draft editing), `_process.py` (external command execution and output capture),
`_ffprobe.py` (ffprobe wire validation and subtitle probing), `_ffmpeg.py` (subtitle text
extraction), `_preview.py` (subtitle preview loading, outcomes, and cache), `_errors.py` (domain
exceptions), `tui.py` (Textual widgets and app), and `cli.py` (argument parsing and entrypoint).
