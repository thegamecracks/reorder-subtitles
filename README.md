# reorder-subtitles

> [!CAUTION]
>
> Disclaimer: this is a vibe-coded project! Also a throwaway project cause I
> only plan to use this once.

A Textual TUI for reordering and toggling subtitle tracks across folders of
videos.

![Demonstration](docs/images/demo.gif)

You can browse directories for `.mkv`, `.mp4`, and `.webm` files, read their
subtitle tracks, change their order, and drop tracks.

## Requirements

- Python 3.14+
- `ffmpeg` / `ffprobe` on `PATH`
- A terminal supported by Textual

## Installation

Use [pipx](https://pipx.pypa.io/stable/how-to/install-pipx.html) or
[uv](https://docs.astral.sh/uv/) to install the CLI:

```bash
pipx install git+https://github.com/thegamecracks/reorder-subtitles
uv tool install git+https://github.com/thegamecracks/reorder-subtitles
```

## Usage

Browse videos at a given directory (or CWD if not specified):

```bash
reorder-subtitles [DIRECTORY]
```

### Controls

Tabs:

- `[` / `]` — switch between the Browse and Changes tabs when not typing in the
  destination root input, or click a tab header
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
- `Space` / `Enter` — toggle whether the highlighted track is kept
- `Ctrl+Up` / `Ctrl+Down` — reorder the highlighted track
- `Esc` — return focus to the video tree without reverting changes
- Clicking a track — focus the selector and toggle that track

Toggling or reordering a track commits immediately to the video collection. When
you leave the selector, it remembers the highlighted track for that video. If
you come back to a track you've already focused, you'll see its cached preview
or a placeholder until the selector is focused again. The preview is only
extracted while the selector has focus, so browsing videos doesn't run `ffmpeg`.

Changes tab:

- Entering the tab leaves no widget focused, so `[` / `]` keep working
- `Tab` — focus the destination root input, then the committed changes view
- Clicking — focus the destination root input or the committed changes view
- `Up` / `Down` / `PageUp` / `PageDown` — scroll the committed changes
- `Enter` / `Ctrl+S` — prompt to save the committed changes from the input, the
  changes view, or with no widget focused
- `Esc` — return to the Browse tab when nothing or the changes view is focused

Destination root input (Changes tab):

- Typing — updates the destination root live; relative paths are relative to the
  current working directory and `~` expands to the home directory; `[` and `]`
  are typed literally
- Empty input — falls back to `reorder_subtitles_output`
- `Enter` — apply the value and focus the next widget (the changes view)
- `Ctrl+S` — prompt to save the committed changes
- `Esc` — clear focus while keeping the live value; a second `Esc` returns to
  Browse

The Changes tab updates as videos are committed and as the destination root
changes. It only lists videos whose committed state differs from their original
state, in tree order, along with the files affected, kept subtitle tracks in
order, and dropped tracks. A destination whose file already exists is marked
with `*`.

The preview pane shows the highlighted track's raw SRT text. Uncached tracks
load after a short debounce once the selector is focused. The subtitle cache
keeps both successful extractions and failures for the rest of the app run.
Bitmap subtitle tracks (such as PGS or VobSub) are reported as unavailable
instead of being extracted.

### Saving

In the Changes tab, pressing `Enter` or `Ctrl+S` opens a save dialog when there
are committed changes.

- With no existing destinations, the dialog offers **Save** and **Cancel**.
- If one or more destinations already exist, the dialog reports how many and
  offers **Overwrite all**, **Skip existing**, and **Cancel**.
- **Cancel** returns to the Changes tab and restores the previous focus.

Saving writes each changed video one at a time with `ffmpeg` under the
destination root (default `reorder_subtitles_output/`), mirroring its path
relative to the browsed root. Non-subtitle streams are copied, dropped subtitle
tracks are omitted, and kept subtitle tracks are written in their committed
order. Each output is written to a temporary sibling file and atomically
replaces its destination on success.

A progress modal shows a spinner, a progress bar, the current video, and a
**Cancel** button. **Skip existing** leaves already-existing destinations
untouched (re-checking before each video) and reports how many videos were
skipped. If no videos remain to write, the app notifies `No files to save` and
stays on the Changes tab. After all videos finish, the app shows
`Successfully saved to <destination root>!` (with a skipped count when any
videos were skipped); dismissing it exits.

While saving:

- **Cancel**, `Esc`, or `Ctrl+C` requests cancellation and waits for the current
  `ffmpeg` call to finish. Completed outputs, including that current video,
  remain on disk; remaining videos are not started. A `Save cancelled` prompt
  then returns to the Changes tab with the edits intact.
- If a video fails, a modal shows the failure with **Retry**, **Skip**, and
  **Cancel**. **Retry** runs the same video again, **Skip** continues with the
  remaining videos and counts it as skipped, and **Cancel** stops the run and
  returns to the Changes tab.

Exiting from the Browse tab with `Esc` never offers Save. If there are committed
changes, it shows a **Discard / Cancel** dialog with **Cancel** focused;
otherwise it exits immediately. Videos whose final state matches the original
don't count as changes.

## Development

```bash
uv run ruff check
uv run ty check
uv run pytest
```

`uv run pytest` only runs unit tests by default. You can opt into integration
tests with:

```bash
uv run pytest -m integration --no-cov
```

Integration tests use `ffmpeg` and `ffprobe` with sample videos in
`tests/integration/videos`, generated by
`uv run python -m tests.integration.generate_samples`.

The implementation is split into `_browser.py` (lazy directory browsing,
probing, auto-committing edits, state, and formatting), `_process.py` (external
command execution and output capture), `_ffprobe.py` (ffprobe wire validation
and subtitle probing), `_ffmpeg.py` (subtitle text extraction), `_preview.py`
(subtitle preview loading, outcomes, and cache), `_save.py` (sequential ffmpeg
saving, progress state, and cancellation), `_errors.py` (domain exceptions),
`tui.py` (Textual widgets and app), and `cli.py` (argument parsing and
entrypoint).
