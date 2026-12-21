"""Argument parsing and entrypoint for the interactive subtitle reordering TUI.

Usage is documented in the README, and controls and saving are documented in
``docs/controls-and-saving.md``. Subtitle tracks are discovered with ``ffprobe``
(installed alongside ``ffmpeg``). Supported video files are ``.mkv``, ``.mp4``,
or ``.webm`` (case-insensitive).

Additional interface details:
- Videos are probed lazily as their directory loads; a failed probe is marked
  "(probe failed)", and videos without subtitle tracks are marked
  "(no subtitle tracks)".
- Tracks are labelled ``[stream_index] codec language — title`` and all start
  checked (checked means "keep in output").
- Reordering is clamped at the ends and the highlight follows the track.
- Ctrl+C discards all changes, including any confirmation modal.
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
    """Run the Textual app for *directory* and return its result.

    :param directory: The root directory to browse.
    :returns: The app's result, or ``None`` after saving, discarding, or cancelling.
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
