"""ffmpeg subtitle text extraction."""

from __future__ import annotations

from pathlib import Path
from subprocess import DEVNULL, PIPE

import anyio
from anyio import open_process
from anyio.abc import ByteReceiveStream, Process

from ._errors import ExecutableNotFoundError, FFmpegError

_TERMINATE_GRACE_PERIOD = 1.0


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
        process = await open_process(
            command,
            stdin=DEVNULL,
            stdout=PIPE,
            stderr=PIPE,
        )
    except FileNotFoundError as exc:
        raise ExecutableNotFoundError("ffmpeg") from exc

    try:
        stdout, stderr, returncode = await _communicate(process)
    except anyio.get_cancelled_exc_class():
        with anyio.CancelScope(shield=True):
            await _terminate(process)
        raise
    finally:
        with anyio.CancelScope(shield=True):
            await process.aclose()
    text = stdout.decode("utf-8", errors="replace")
    error = stderr.decode("utf-8", errors="replace")
    if returncode != 0:
        raise FFmpegError(path, returncode=returncode or 1, stderr=error)
    return text


async def _communicate(process: Process) -> tuple[bytes, bytes, int]:
    """Drain both output streams and wait for *process* to exit.

    :param process: The subprocess whose output to capture.
    :returns: The standard output, standard error, and exit status.
    """
    stdout = bytearray()
    stderr = bytearray()

    async def drain(stream: ByteReceiveStream | None, target: bytearray) -> None:
        if stream is None:
            return
        async for chunk in stream:
            target.extend(chunk)

    async with anyio.create_task_group() as tg:
        tg.start_soon(drain, process.stdout, stdout)
        tg.start_soon(drain, process.stderr, stderr)
        returncode = await process.wait()
    return bytes(stdout), bytes(stderr), returncode


async def _terminate(process: Process) -> None:
    """Stop *process*, escalating from terminate to kill after a grace period.

    :param process: The ffmpeg subprocess to stop.
    """
    if process.returncode is not None:
        return
    process.terminate()
    with anyio.move_on_after(_TERMINATE_GRACE_PERIOD):
        await process.wait()
    if process.returncode is None:
        process.kill()
        await process.wait()
