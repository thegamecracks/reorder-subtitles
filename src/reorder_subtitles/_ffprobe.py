"""ffprobe command execution and validation of its wire format."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from anyio import run_process
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ._errors import ExecutableNotFoundError, FFprobeError, FFprobeInvalidDataError


@dataclass(frozen=True)
class CommandResult:
    """Captured result of running an external command."""

    returncode: int
    stdout: str
    stderr: str


async def run_command(command: Sequence[str]) -> CommandResult:
    """Run *command* and capture its output.

    :param command: The command and arguments to execute.
    :returns: The captured return code, standard output, and standard error.
    """
    result = await run_process(command, check=False)
    return CommandResult(
        returncode=result.returncode,
        stdout=(result.stdout or b"").decode("utf-8", errors="replace"),
        stderr=(result.stderr or b"").decode("utf-8", errors="replace"),
    )


@dataclass(frozen=True)
class Track:
    """A subtitle stream discovered by ffprobe."""

    index: int
    codec_name: str | None
    language_code: str | None
    title_text: str | None


class FFprobeStream(BaseModel):
    """One subtitle stream object from ffprobe's JSON output."""

    model_config = ConfigDict(strict=True)

    index: int
    codec_name: str | None = None
    tags: dict[str, str] | None = None


class FFprobePayload(BaseModel):
    """The top-level JSON object returned by ffprobe."""

    model_config = ConfigDict(strict=True)

    streams: list[FFprobeStream] = Field(default_factory=list)


async def probe_subtitles(
    path: Path,
    runner: Callable[[Sequence[str]], Awaitable[CommandResult]] = run_command,
) -> list[Track]:
    """Ask ffprobe for the subtitle tracks of *path* in stream order.

    :param path: The video file to probe.
    :param runner: The callable used to execute the ffprobe command.
    :returns: The discovered subtitle tracks in stream order.
    :raises ExecutableNotFoundError: If ffprobe is not found on PATH.
    :raises FFprobeError: If ffprobe exits with an error.
    :raises FFprobeInvalidDataError: If ffprobe returns invalid data.
    """
    command = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "s",
        "-show_entries",
        "stream=index,codec_name:stream_tags=language,title",
        "-of",
        "json",
        str(path),
    ]
    try:
        result = await runner(command)
    except FileNotFoundError as exc:
        raise ExecutableNotFoundError("ffprobe") from exc
    if result.returncode != 0:
        raise FFprobeError(path, returncode=result.returncode, stderr=result.stderr)

    try:
        payload = FFprobePayload.model_validate_json(result.stdout or "{}")
    except ValidationError as exc:
        raise FFprobeInvalidDataError(path, str(exc)) from exc

    tracks: list[Track] = []
    for stream in payload.streams:
        tags = stream.tags or {}
        tracks.append(
            Track(
                index=stream.index,
                codec_name=stream.codec_name,
                language_code=tags.get("language"),
                title_text=tags.get("title"),
            ),
        )
    return tracks
