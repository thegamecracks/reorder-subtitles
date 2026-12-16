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
- In the subtitle list: Space toggles a track, Ctrl+Up/Ctrl+Down reorders the
  highlighted track (clamped at the ends, highlight follows the track), Enter
  commits the video's new state, and Escape reverts to the snapshot taken when
  the list was opened.
- Escape on the video list or Ctrl+C opens a Save / Discard / Cancel modal.
  Save prints the planned output (no files are written yet); Discard exits
  without saving; Cancel returns to the app. If the committed state matches the
  original state, the app exits immediately without prompting. Any open,
  uncommitted subtitle list is discarded first.
- Changed videos are marked with ``*`` in the video list.

Textual notes for future agents:
- SelectionList inherits OptionList's Enter -> "select" binding, which toggles
  the highlighted option. Subclasses here override Enter (and Space on the
  video list) via BINDINGS so those keys do not toggle unexpectedly.
- ``App.ESCAPE_TO_MINIMIZE = False`` is needed so Escape reaches app bindings.
- Swapping options uses clear_options()/add_options() and then restores
  ``highlighted``; checked state is preserved via Selection(..., initial_state).
- Tests were driven through herdr-core: start the app with ``hc run --bg ...``,
  inspect with ``hc read <t>``, and send keys with ``hc keys <t> ...``.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from .core import CommandResult, VideoState, load_videos, run_command
from .tui import ReorderSubtitlesApp


def run_tui(videos: list[VideoState]) -> str | None:
    """Run the Textual app and return its planned output."""
    return ReorderSubtitlesApp(videos).run()


def main(
    argv: Sequence[str] | None = None,
    *,
    ffprobe_runner: Callable[[Sequence[str]], CommandResult] = run_command,
    run_app: Callable[[list[VideoState]], str | None] = run_tui,
) -> int:
    """Parse arguments, probe videos, and run the TUI."""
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
        videos = load_videos(args.directory, runner=ffprobe_runner)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if not videos:
        print(f"No video files found in {args.directory}", file=sys.stderr)
        return 0

    result = run_app(videos)
    if result:
        print(result)
    return 0
