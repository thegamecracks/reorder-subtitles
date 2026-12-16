"""ffmpeg subtitle text extraction."""

from __future__ import annotations

import asyncio
from pathlib import Path

from ._errors import ExecutableNotFoundError, FFmpegError


async def extract_subtitle_text(path: Path, stream_index: int) -> str:
    """Extract one subtitle track's raw SRT text with ffmpeg.

    :param path: The video file containing the subtitle track.
    :param stream_index: The absolute stream index of the subtitle track.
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
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise ExecutableNotFoundError("ffmpeg") from exc

    try:
        stdout, stderr = await process.communicate()
    except asyncio.CancelledError:
        await _terminate(process)
        raise
    text = stdout.decode("utf-8", errors="replace")
    error = stderr.decode("utf-8", errors="replace")
    if process.returncode != 0:
        raise FFmpegError(path, returncode=process.returncode or 1, stderr=error)
    return text


async def _terminate(process: asyncio.subprocess.Process) -> None:
    """Stop *process*, escalating from terminate to kill after a grace period.

    :param process: The ffmpeg subprocess to stop.
    """
    if process.returncode is not None:
        return
    process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=1.0)
    except TimeoutError:
        process.kill()
        await process.wait()
