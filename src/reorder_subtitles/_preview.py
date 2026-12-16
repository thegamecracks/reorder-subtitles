"""Subtitle text extraction outcomes, bitmap detection, and caching."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from ._errors import AppError, FFmpegError
from ._ffmpeg import extract_subtitle_text
from ._ffprobe import Track

BITMAP_SUBTITLE_CODECS = frozenset(
    {
        "hdmv_pgs_subtitle",
        "dvd_subtitle",
        "dvb_subtitle",
        "xsub",
    },
)

type SubtitleExtractor = Callable[[Path, int], Awaitable[str]]


@dataclass(frozen=True)
class SubtitleTextLoaded:
    """A subtitle track whose text was extracted successfully."""

    text: str


@dataclass(frozen=True)
class SubtitleTextUnavailable:
    """A subtitle track whose text cannot be previewed."""

    reason: str


type SubtitleTextOutcome = SubtitleTextLoaded | SubtitleTextUnavailable


def _failure_reason(error: AppError) -> str:
    """Return a concise preview message for an extraction error.

    :param error: The expected extraction error.
    :returns: A one-line reason suitable for the preview pane.
    """
    if isinstance(error, FFmpegError):
        detail = next(
            (line.strip() for line in error.stderr.splitlines() if line.strip()),
            "",
        )
        detail = detail or f"exit status {error.returncode}"
        return f"ffmpeg exited with status {error.returncode}: {detail}"
    return str(error)


class SubtitleTextCache:
    """App-lifetime cache of subtitle text and extraction failures."""

    def __init__(self, extractor: SubtitleExtractor = extract_subtitle_text) -> None:
        """Store the extractor used for uncached tracks.

        :param extractor: The async callable that extracts a track's subtitle text.
        """
        self._extractor = extractor
        self._outcomes: dict[tuple[Path, int], SubtitleTextOutcome] = {}

    def get(self, path: Path, track: Track) -> SubtitleTextOutcome | None:
        """Return the cached outcome for *track*, resolving bitmap tracks.

        :param path: The video file containing the track.
        :param track: The subtitle track to look up.
        :returns: The cached outcome, or ``None`` if the track needs extraction.
        """
        key = (path, track.index)
        if key in self._outcomes:
            return self._outcomes[key]
        if track.codec_name in BITMAP_SUBTITLE_CODECS:
            outcome: SubtitleTextOutcome = SubtitleTextUnavailable(
                "bitmap subtitles cannot be previewed",
            )
            self._outcomes[key] = outcome
            return outcome
        return None

    async def load(self, path: Path, track: Track) -> SubtitleTextOutcome:
        """Extract *track*'s subtitle text and cache the outcome.

        :param path: The video file containing the track.
        :param track: The subtitle track to extract.
        :returns: The loaded text or unavailable reason.
        """
        if (cached := self.get(path, track)) is not None:
            return cached
        try:
            text = await self._extractor(path, track.index)
        except AppError as error:
            outcome: SubtitleTextOutcome = SubtitleTextUnavailable(
                _failure_reason(error),
            )
        else:
            outcome = SubtitleTextLoaded(text)
        self._outcomes[(path, track.index)] = outcome
        return outcome
