"""ffmpeg subtitle text extraction."""

from __future__ import annotations

from pathlib import Path

from ._errors import FFmpegError
from ._process import CommandRunner, run_command


async def extract_subtitle_text(
    path: Path,
    stream_index: int,
    *,
    runner: CommandRunner = run_command,
) -> str:
    """Extract one subtitle track's raw SRT text with ffmpeg.

    :param path: The video file containing the subtitle track.
    :param stream_index: The absolute stream index of the subtitle track.
    :param runner: The callable used to execute the ffmpeg command.
    :returns: The extracted SRT text decoded as UTF-8.
    :raises ExecutableNotFoundError: If ffmpeg is not found on PATH.
    :raises FFmpegError: If ffmpeg exits with an error.
    """
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-map",
        f"0:{stream_index}",
        "-f",
        "srt",
        "-",
    ]
    result = await runner(command)
    if result.returncode != 0:
        raise FFmpegError(
            path,
            returncode=result.returncode or 1,
            stderr=result.stderr,
        )
    return result.stdout
