"""ffprobe wire validation and subtitle probing."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ._errors import ExecutableNotFoundError, FFprobeError, FFprobeInvalidDataError
from ._process import CommandRunner, run_command


def ensure_ffprobe() -> None:
    """Raise if ffprobe is not available on PATH.

    :raises ExecutableNotFoundError: If ffprobe is not found on PATH.
    """
    if shutil.which("ffprobe") is None:
        raise ExecutableNotFoundError("ffprobe")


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
    runner: CommandRunner = run_command,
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
    result = await runner(command)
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
