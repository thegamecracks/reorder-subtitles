"""Interactively reorder and toggle subtitle tracks across folders of videos.

Usage:
    uv run reorder-subtitles [DIRECTORY]

DIRECTORY defaults to the current directory. The app browses it and its
subdirectories. Supported video files (``.mkv``, ``.mp4``, or ``.webm``,
case-insensitive) are listed as directories are expanded, and dot-entries and
non-video files are hidden. Subtitle tracks are discovered with ``ffprobe``
(installed alongside ``ffmpeg``).

Behaviour:
- The first DirectoryTree shows visible directories and videos. Videos are
  probed lazily as their directory loads; a failed probe is marked
  "(probe failed)" and reports the error on Enter. Videos without subtitle
  tracks are listed with "(no subtitle tracks)" and cannot be opened.
- Enter on a directory expands or collapses it. Enter on a video mounts and
  focuses a SelectionList beneath the tree. Tracks are labelled
  ``[stream_index] codec language — title`` and all start checked (checked means
  "keep in output").
- In the subtitle list: Up/Down or hovering highlights a track and previews its
  raw SRT text in a read-only pane, extracted with ffmpeg after a short
  debounce and cached for the app run (including failures). Space toggles a
  track, Ctrl+Up/Ctrl+Down reorders the highlighted track (clamped at the ends,
  highlight follows the track), Enter commits the video's new state, and
  Escape reverts to the snapshot taken when the list was opened.
- The app has Browse and Changes tabs (Ctrl+Tab / Ctrl+Shift+Tab). The
  Changes tab is a read-only live view of committed changes: affected files,
  kept tracks in order, and dropped tracks. Enter or Ctrl+S on the Changes tab
  prompts Save / Cancel; Save prints the planned output (no files are written
  yet), mirroring changed videos' paths relative to the root under
  ``reorder_subtitles_output/``, shows a success prompt, and exits. Cancel
  returns to the Changes tab. With no changes, Enter or Ctrl+S notifies
  instead.
- Escape on the Changes tab returns to Browse. Escape on Browse discards any
  open, uncommitted subtitle list and, if committed changes exist, prompts
  Discard / Cancel with Cancel focused; otherwise it exits immediately.
- Ctrl+C exits immediately and discards all changes, including any open,
  uncommitted subtitle list or confirmation modal.
- Changed videos are marked with ``*`` in the video tree.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

import anyio

from ._browser import VideoBrowser
from ._errors import AppError, InvalidDirectoryError
from ._ffprobe import ensure_ffprobe, probe_subtitles
from .tui import ReorderSubtitlesApp


async def run_tui(directory: Path) -> str | None:
    """Run the Textual app for *directory* and return its planned output.

    :param directory: The root directory to browse.
    :returns:
        The planned save summary, or ``None`` if the user discarded or cancelled.
    """
    browser = VideoBrowser(directory, probe_subtitles)
    return await ReorderSubtitlesApp(browser).run_async()


async def main(
    argv: Sequence[str] | None = None,
    *,
    run_app: Callable[[Path], Awaitable[str | None]] = run_tui,
) -> int:
    """Parse arguments, validate the directory, and run the TUI.

    :param argv:
        The command-line arguments to parse, or ``None`` to use ``sys.argv``.
    :param run_app: The callable that runs the TUI for the root directory.
    :returns: The process exit status code.
    """
    parser = argparse.ArgumentParser(
        description="Reorder and toggle subtitle tracks in a folder of videos.",
    )
    parser.add_argument(
        "directory",
        nargs="?",
        default=Path(),
        type=Path,
        help="folder to browse for video files (default: current directory)",
    )
    args = parser.parse_args(argv)

    try:
        if not args.directory.is_dir():
            raise InvalidDirectoryError(args.directory)
        ensure_ffprobe()
    except AppError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    try:
        result = await run_app(args.directory)
    except AppError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if result:
        print(result)
    return 0


def main_sync() -> int:
    """Run the async CLI entrypoint on AnyIO's asyncio backend.

    :returns: The process exit status code.
    """
    return anyio.run(main, backend="asyncio")
