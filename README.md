# reorder-subtitles

> [!CAUTION]
>
> Disclaimer: this is a vibe-coded project! Also a toy project cause I only plan
> to use this once.

A Textual TUI for reordering and toggling subtitle tracks across folders of
videos.

It browses directories for `.mkv`, `.mp4`, and `.webm` files, reads each file's
subtitle tracks with `ffprobe`, and lets you interactively change their order
and decide which tracks to keep. Highlighting a video reveals its subtitle track
selector; toggling or reordering a track commits immediately.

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

`DIRECTORY` defaults to the current directory. The app browses that directory
and its subdirectories; directories are listed and videos are probed only as you
expand them. Dot-entries and non-video files are hidden.

### Controls

Tabs:

- `[` / `]` — switch between the Browse and Changes tabs, or click a tab header
- Switching tabs preserves the highlighted video, selector state, and previous
  Browse focus

Video tree (Browse tab):

- `Up` / `Down` — move between visible entries and reveal the highlighted
  video's subtitle track selector (probing it immediately if needed)
- `Enter` on a directory — expand or collapse it
- `Enter` on a video with tracks — focus its subtitle track selector
- `Space` — does nothing
- `Esc` — exit (prompts to discard committed changes if there are any)
- `Ctrl+C` — exit immediately, discarding all changes

Subtitle track selector (Browse tab):

- `Up` / `Down` or hover — highlight a track and preview its subtitle text
- `Space` — toggle whether the highlighted track is kept
- `Ctrl+Up` / `Ctrl+Down` — reorder the highlighted track
- `Esc` — return focus to the video tree without reverting changes
- Clicking a track — focus the selector and toggle that track

Toggling or reordering a track commits immediately to the video collection.
Leaving the selector retains its per-video highlighted track; returning to a
previously focused track shows its cached preview or a placeholder until the
selector is focused again. The preview is only extracted while the selector has
focus, so browsing videos does not run `ffmpeg`.

Changes tab:

- `Tab` or clicking — focus the destination root input above the changes view
- `Up` / `Down` / `PageUp` / `PageDown` — scroll the committed changes
- `Enter` / `Ctrl+S` — prompt to save the committed changes
- `Esc` — return to the Browse tab

Destination root input (Changes tab):

- Typing — updates the destination root live; relative paths are relative to the
  current working directory and `~` expands to the home directory
- Empty input — falls back to `reorder_subtitles_output`
- `Enter` — apply the value and return focus to the changes view
- `Ctrl+S` — prompt to save the committed changes
- `Esc` — return focus to the changes view

The Changes tab updates as videos are committed and as the destination root
changes. It lists only videos whose committed state differs from their original
state, in tree order, with the files affected, kept subtitle tracks in order,
and dropped tracks.

The preview pane shows the highlighted track's raw SRT text. Uncached tracks
load after a short debounce once the selector is focused, and the subtitle text
cache keeps both successful extractions and failures for the rest of the app
run. Bitmap subtitle tracks (such as PGS or VobSub) are reported as unavailable
rather than extracted.

### Saving

Saving happens from the Changes tab. Pressing `Enter` or `Ctrl+S` there shows a
**Save / Cancel** dialog when there are committed changes; with no changes, the
app notifies instead.

- **Save** — prints the planned output under the destination root (default
  `reorder_subtitles_output/`), mirroring each changed video's path relative to
  the browsed root, including kept tracks in order and dropped tracks; then
  shows `Successfully saved to <destination root>!` before exiting
- **Cancel** — returns to the Changes tab

At present **no files are written**: the Save action only prints what would be
saved.

Exiting from the Browse tab with `Esc` never offers Save. If there are committed
changes, it shows a **Discard / Cancel** dialog with **Cancel** focused;
otherwise it exits immediately. Videos whose final state matches the original do
not count as changes.

## Development

```bash
uv run ruff check
uv run ty check
uv run pytest
```

`uv run pytest` runs only the hermetic unit suite. Integration tests exercise
real `ffmpeg` and `ffprobe` against the committed sample videos in
`tests/integration/videos`, and are skipped when those tools are unavailable:

```bash
uv run pytest -m integration --no-cov
```

Regenerate the sample videos manually with
`uv run python tests/integration/generate_samples.py`.

The implementation is split into `_browser.py` (lazy directory browsing,
probing, auto-committing edits, state, and formatting), `_process.py` (external
command execution and output capture), `_ffprobe.py` (ffprobe wire validation
and subtitle probing), `_ffmpeg.py` (subtitle text extraction), `_preview.py`
(subtitle preview loading, outcomes, and cache), `_errors.py` (domain
exceptions), `tui.py` (Textual widgets and app), and `cli.py` (argument parsing
and entrypoint).
