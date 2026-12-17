"""Subtitle preview loading, extraction outcomes, bitmap detection, and caching."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import anyio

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


@dataclass(frozen=True)
class _PreviewRequest:
    """One pending subtitle preview extraction."""

    path: Path
    track: Track
    on_outcome: Callable[[SubtitleTextOutcome], None]
    generation: int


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


class SubtitlePreviewLoader:
    """Resolve highlighted subtitle tracks into preview outcomes.

    The loader owns the subtitle text cache, debounce, cancellation, and
    serialized extraction for the app-lifetime subtitle preview.
    """

    def __init__(
        self,
        extractor: SubtitleExtractor = extract_subtitle_text,
        *,
        debounce: float = 0.15,
    ) -> None:
        """Store the extractor and preview debounce delay.

        :param extractor: The async callable that extracts subtitle text.
        :param debounce: Seconds to wait before extracting uncached text.
        """
        self._cache = SubtitleTextCache(extractor)
        self._debounce = debounce
        self._generation = 0
        self._request: _PreviewRequest | None = None
        self._scope: anyio.CancelScope | None = None
        self._wakeup = anyio.Event()

    async def run(self) -> None:
        """Process preview requests one at a time until cancelled."""
        try:
            while True:
                await self._wakeup.wait()
                self._wakeup = anyio.Event()
                request = self._request
                self._request = None
                if request is None:
                    continue
                with anyio.CancelScope() as scope:
                    self._scope = scope
                    try:
                        await self._load(request)
                    finally:
                        if self._scope is scope:
                            self._scope = None
        finally:
            self.cancel()

    def cached(self, path: Path, track: Track) -> SubtitleTextOutcome | None:
        """Return a cached preview outcome without scheduling extraction.

        :param path: The video file containing the track.
        :param track: The subtitle track to look up.
        :returns: The cached outcome, or ``None`` if extraction would be needed.
        """
        return self._cache.get(path, track)

    def request(
        self,
        path: Path,
        track: Track,
        on_outcome: Callable[[SubtitleTextOutcome], None],
    ) -> SubtitleTextOutcome | None:
        """Request a preview outcome for *track* in *path*.

        :param path: The video file containing the track.
        :param track: The subtitle track to preview.
        :param on_outcome: Called with the outcome when extraction completes later.
        :returns:
            The immediate outcome for cached or bitmap tracks, or ``None`` if
            extraction was queued.
        """
        generation = self._cancel_request()
        if (outcome := self._cache.get(path, track)) is not None:
            return outcome
        self._request = _PreviewRequest(path, track, on_outcome, generation)
        self._wakeup.set()
        return None

    def cancel(self) -> None:
        """Drop the active request and suppress any later callback."""
        self._cancel_request()

    def _cancel_request(self) -> int:
        """Cancel the active request and return the new generation token."""
        self._generation += 1
        self._request = None
        if self._scope is not None:
            self._scope.cancel()
        return self._generation

    async def _load(self, request: _PreviewRequest) -> None:
        """Extract *request*'s track and deliver its outcome if still current."""
        if request.generation != self._generation:
            return
        if self._debounce > 0:
            await anyio.sleep(self._debounce)
        if request.generation != self._generation:
            return
        try:
            outcome = await self._cache.load(request.path, request.track)
        except Exception as error:  # noqa: BLE001 - keep previews available
            if request.generation != self._generation:
                return
            detail = str(error) or type(error).__name__
            outcome = SubtitleTextUnavailable(f"unexpected error: {detail}")
        if request.generation != self._generation:
            return
        request.on_outcome(outcome)
