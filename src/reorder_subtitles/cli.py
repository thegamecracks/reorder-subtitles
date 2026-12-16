"""Interactively reorder and toggle subtitle tracks in a flat folder of videos.

Usage:
    uv run reorder-subtitles [DIRECTORY]

DIRECTORY defaults to the current directory. Only regular files directly inside
it with a ``.mkv``, ``.mp4``, or ``.webm`` extension (case-insensitive) are
scanned; subdirectories are not traversed. Subtitle tracks are discovered with
``ffprobe`` (installed alongside ``ffmpeg``).

Behaviour:
- The first SelectionList shows every video, sorted by filename. Videos without
  subtitle tracks are listed with "(no subtitle tracks)" and cannot be opened.
- Enter on a video mounts and focuses a second SelectionList beneath it.
  Tracks are labelled ``[stream_index] codec language — title`` and all start
  checked (checked means "keep in output").
- In the subtitle list: Up/Down or hovering highlights a track and previews its
  raw SRT text in a read-only pane, extracted with ffmpeg after a short
  debounce and cached for the app run (including failures). Space toggles a
  track, Ctrl+Up/Ctrl+Down reorders the highlighted track (clamped at the ends,
  highlight follows the track), Enter commits the video's new state, and
  Escape reverts to the snapshot taken when the list was opened.
- Escape on the video list opens a Save / Discard / Cancel modal.
  Save prints the planned output (no files are written yet); Discard exits
  without saving; Cancel returns to the app. If the committed state matches the
  original state, the app exits immediately without prompting. Any open,
  uncommitted subtitle list is discarded first.
- Ctrl+C exits immediately and discards all changes, including any open,
  uncommitted subtitle list or confirmation modal.
- Changed videos are marked with ``*`` in the video list.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

import anyio

from ._core import VideoCollection, load_videos
from ._errors import AppError
from ._ffprobe import CommandResult, run_command
from .tui import ReorderSubtitlesApp


async def run_tui(videos: VideoCollection) -> str | None:
    """Run the Textual app and return its planned output.

    :param videos: The video states to edit in the app.
    :returns:
        The planned save summary, or ``None`` if the user discarded or cancelled.
    """
    return await ReorderSubtitlesApp(videos).run_async()


async def main(
    argv: Sequence[str] | None = None,
    *,
    ffprobe_runner: Callable[[Sequence[str]], Awaitable[CommandResult]] = run_command,
    run_app: Callable[[VideoCollection], Awaitable[str | None]] = run_tui,
) -> int:
    """Parse arguments, probe videos, and run the TUI.

    :param argv:
        The command-line arguments to parse, or ``None`` to use ``sys.argv``.
    :param ffprobe_runner: The callable used to execute ffprobe commands.
    :param run_app: The callable that runs the TUI for the loaded videos.
    :returns: The process exit status code.
    """
    parser = argparse.ArgumentParser(
        description="Reorder and toggle subtitle tracks in a flat video folder.",
    )
    parser.add_argument(
        "directory",
        nargs="?",
        default=Path(),
        type=Path,
        help="folder containing video files (default: current directory)",
    )
    args = parser.parse_args(argv)

    try:
        videos = await load_videos(args.directory, runner=ffprobe_runner)
    except AppError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if not videos:
        print(f"No video files found in {args.directory}", file=sys.stderr)
        return 2

    result = await run_app(videos)
    if result:
        print(result)
    return 0


def main_sync() -> int:
    """Run the async CLI entrypoint on AnyIO's asyncio backend.

    :returns: The process exit status code.
    """
    return anyio.run(main, backend="asyncio")
