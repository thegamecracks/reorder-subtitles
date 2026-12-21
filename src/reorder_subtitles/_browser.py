"""Lazy directory browsing, video probing, auto-committing edits, state, and formatting logic."""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

import anyio

from ._errors import AppError, TrackMismatchError, TrackPositionError
from ._ffprobe import Track

VIDEO_EXTENSIONS = frozenset({".mkv", ".mp4", ".webm"})
DEFAULT_DESTINATION_ROOT = Path("reorder_subtitles_output")

ProbeSubtitles = Callable[[Path], Awaitable[Sequence[Track]]]


@dataclass(frozen=True)
class TrackEntry:
    """A track plus whether it should be kept in the output."""

    track: Track
    checked: bool


@dataclass(frozen=True)
class VideoState:
    """Original and committed subtitle state for one video."""

    path: Path
    original: tuple[TrackEntry, ...]
    committed: tuple[TrackEntry, ...]

    @property
    def label(self) -> str:
        """Return the video filename used in lists and summaries.

        :returns: The name of the video file.
        """
        return self.path.name

    @property
    def changed(self) -> bool:
        """Whether the committed state differs from the original state.

        :returns:
            ``True`` if the committed entries differ from the original entries,
            otherwise ``False``.
        """
        return self.committed != self.original

    def with_committed(self, entries: Sequence[TrackEntry]) -> VideoState:
        """Return a new state with *entries* committed after validating tracks.

        :param entries: The ordered track entries to commit.
        :returns: A new video state with the given committed entries.
        :raises TrackMismatchError:
            If *entries* does not contain exactly the same tracks as the original state.
        """
        if Counter(entry.track for entry in entries) != Counter(
            entry.track for entry in self.original
        ):
            raise TrackMismatchError
        return VideoState(self.path, self.original, tuple(entries))


@dataclass(frozen=True)
class ChangedVideo:
    """A video whose committed state differs from its original state."""

    path: Path
    destination: Path
    kept: tuple[Track, ...]
    dropped: tuple[Track, ...]


@dataclass(frozen=True)
class ProbeFailure:
    """A video whose subtitle probe failed."""

    message: str


ProbeOutcome = VideoState | ProbeFailure
ProbeListener = Callable[[Path, ProbeOutcome], Awaitable[None]]


@dataclass(frozen=True)
class DirectoryListing:
    """Filtered direct children of one directory, in tree order."""

    directories: tuple[Path, ...]
    videos: tuple[Path, ...]


class VideoBrowser:
    """Lazy directory and video state rooted at one directory."""

    def __init__(self, root: Path, probe: ProbeSubtitles) -> None:
        """Store the root directory and probe callable.

        :param root: The directory to browse.
        :param probe: The async callable that discovers a video's subtitle tracks.
        """
        self.root = root
        self._resolved_root = root.resolve()
        self._probe = probe
        self._listings: dict[Path, DirectoryListing] = {}
        self._outcomes: dict[Path, ProbeOutcome] = {}
        self._probe_locks: dict[Path, anyio.Lock] = {}
        self._queued_probes: deque[Path] = deque()
        self._queued_probe_set: set[Path] = set()
        self._urgent_probes: deque[Path] = deque()
        self._urgent_probe_set: set[Path] = set()
        self._in_flight: set[Path] = set()
        self._queue_wakeup = anyio.Event()
        self._urgent_wakeup = anyio.Event()

    def display_path(self, path: Path) -> Path:
        """Return *path* in the same relative or absolute form as the root.

        :param path: The path to convert.
        :returns: The path expressed relative to the user-facing root.
        """
        resolved = path.resolve()
        try:
            relative = resolved.relative_to(self._resolved_root)
        except ValueError:
            return resolved
        return self.root / relative

    def list_directory(self, directory: Path) -> DirectoryListing:
        """Return filtered direct children of *directory* in tree order.

        :param directory: The directory to list.
        :returns: Its non-hidden subdirectories and supported video files.
        """
        resolved = directory.resolve()
        if (cached := self._listings.get(resolved)) is not None:
            return cached
        directories: list[Path] = []
        videos: list[Path] = []
        try:
            entries = list(resolved.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                is_dir = entry.is_dir()
                is_file = entry.is_file()
            except OSError:
                continue
            if is_dir:
                directories.append(entry)
            elif is_file and entry.suffix.lower() in VIDEO_EXTENSIONS:
                videos.append(entry)
        directories.sort(key=_name_key)
        videos.sort(key=_name_key)
        listing = DirectoryListing(
            directories=tuple(self.display_path(path) for path in directories),
            videos=tuple(self.display_path(path) for path in videos),
        )
        self._listings[resolved] = listing
        return listing

    def outcome(self, path: Path) -> ProbeOutcome | None:
        """Return the cached probe outcome for *path*, if any.

        :param path: The video path to look up.
        :returns: Its outcome, or ``None`` if it has not been probed yet.
        """
        return self._outcomes.get(path.resolve())

    def queue_probes(self, paths: Sequence[Path]) -> None:
        """Queue videos for sequential background probing in order.

        :param paths: The video paths to probe lazily.
        """
        added = False
        for path in paths:
            if path in self._queued_probe_set:
                continue
            self._queued_probe_set.add(path)
            self._queued_probes.append(path)
            added = True
        if added:
            self._queue_wakeup.set()

    def probe_now(self, path: Path) -> None:
        """Request an immediate probe that can run alongside background probes.

        :param path: The video path to probe immediately.
        """
        if path in self._in_flight or path in self._urgent_probe_set:
            return
        self._urgent_probe_set.add(path)
        self._urgent_probes.append(path)
        self._urgent_wakeup.set()

    async def run(self, on_outcome: ProbeListener) -> None:
        """Process queued and immediate probes until cancelled.

        :param on_outcome: Called with each newly completed probe outcome.
        """
        async with anyio.create_task_group() as task_group:
            task_group.start_soon(self._run_queued_probes, on_outcome)
            task_group.start_soon(self._run_urgent_probes, on_outcome)

    async def _run_queued_probes(self, on_outcome: ProbeListener) -> None:
        """Probe queued videos sequentially in FIFO order.

        :param on_outcome: Called with each newly completed probe outcome.
        """
        while True:
            await self._queue_wakeup.wait()
            self._queue_wakeup = anyio.Event()
            while self._queued_probes:
                path = self._queued_probes.popleft()
                self._queued_probe_set.discard(path)
                started_here = path not in self._in_flight
                if started_here:
                    self._in_flight.add(path)
                try:
                    await self._probe_and_emit(path, on_outcome)
                finally:
                    if started_here:
                        self._in_flight.discard(path)

    async def _run_urgent_probes(self, on_outcome: ProbeListener) -> None:
        """Probe immediately requested videos without waiting for the queue.

        :param on_outcome: Called with each newly completed probe outcome.
        """
        async with anyio.create_task_group() as task_group:
            while True:
                await self._urgent_wakeup.wait()
                self._urgent_wakeup = anyio.Event()
                while self._urgent_probes:
                    path = self._urgent_probes.popleft()
                    self._urgent_probe_set.discard(path)
                    if path in self._in_flight:
                        continue
                    self._in_flight.add(path)
                    task_group.start_soon(
                        self._probe_urgent,
                        path,
                        on_outcome,
                    )

    async def _probe_urgent(
        self,
        path: Path,
        on_outcome: ProbeListener,
    ) -> None:
        """Probe one immediately requested video and clear its in-flight state.

        :param path: The video path to probe.
        :param on_outcome: Called with each newly completed probe outcome.
        """
        try:
            await self._probe_and_emit(path, on_outcome)
        finally:
            self._in_flight.discard(path)

    async def _probe_and_emit(
        self,
        path: Path,
        on_outcome: ProbeListener,
    ) -> None:
        """Probe *path* once if uncached and emit its outcome.

        :param path: The video path to probe.
        :param on_outcome: Called with the newly completed probe outcome.
        """
        resolved = await anyio.to_thread.run_sync(path.resolve)
        if resolved in self._outcomes:
            return
        if resolved not in self._probe_locks:
            self._probe_locks[resolved] = anyio.Lock()
        async with self._probe_locks[resolved]:
            if resolved in self._outcomes:
                return
            display = self.display_path(resolved)
            try:
                tracks = await self._probe(display)
            except AppError as exc:
                outcome: ProbeOutcome = ProbeFailure(str(exc))
            else:
                entries = tuple(TrackEntry(track=track, checked=True) for track in tracks)
                outcome = VideoState(display, entries, entries)
            self._outcomes[resolved] = outcome
            await on_outcome(display, outcome)

    def _video_state(self, path: Path) -> tuple[Path, VideoState]:
        """Return the resolved path and probed state for *path*.

        :param path: The video path to look up.
        :returns: The resolved path and its video state.
        :raises KeyError: If *path* has no probed video state.
        """
        resolved = path.resolve()
        outcome = self._outcomes.get(resolved)
        if not isinstance(outcome, VideoState):
            raise KeyError(resolved)
        return resolved, outcome

    def toggle_track(self, path: Path, position: int) -> VideoState:
        """Toggle the track at *position* and commit the new state.

        :param path: The video path to edit.
        :param position: The index of the track to toggle.
        :returns: The updated video state.
        :raises KeyError: If *path* has no probed video state.
        :raises TrackPositionError: If *position* is out of range.
        """
        resolved, state = self._video_state(path)
        entries = list(state.committed)
        if not 0 <= position < len(entries):
            raise TrackPositionError
        entry = entries[position]
        entries[position] = TrackEntry(entry.track, not entry.checked)
        updated = state.with_committed(entries)
        self._outcomes[resolved] = updated
        return updated

    def move_track(self, path: Path, position: int, delta: int) -> VideoState:
        """Move the track at *position* by *delta* and commit the new state.

        :param path: The video path to edit.
        :param position: The index of the track to move.
        :param delta: The number of positions to move the track.
        :returns:
            The updated video state, or the unchanged state when the move is
            clamped at an end of the list.
        :raises KeyError: If *path* has no probed video state.
        :raises TrackPositionError: If *position* is out of range.
        """
        resolved, state = self._video_state(path)
        entries = list(state.committed)
        if not 0 <= position < len(entries):
            raise TrackPositionError
        target = position + delta
        if not 0 <= target < len(entries):
            return state
        entries[position], entries[target] = entries[target], entries[position]
        updated = state.with_committed(entries)
        self._outcomes[resolved] = updated
        return updated

    @property
    def has_changes(self) -> bool:
        """Whether any probed video's committed state differs from its original.

        :returns: ``True`` if at least one video has changed, otherwise ``False``.
        """
        return any(
            isinstance(outcome, VideoState) and outcome.changed
            for outcome in self._outcomes.values()
        )

    def changes(
        self,
        destination_root: Path = DEFAULT_DESTINATION_ROOT,
    ) -> tuple[ChangedVideo, ...]:
        """Return changed videos in tree order with their kept and dropped tracks.

        :param destination_root: The directory that destinations mirror the root under.
        :returns: The changed videos in tree preorder.
        """
        changed: list[tuple[Path, VideoState]] = []
        for resolved, outcome in self._outcomes.items():
            if not isinstance(outcome, VideoState) or not outcome.changed:
                continue
            changed.append((resolved.relative_to(self._resolved_root), outcome))
        changed.sort(key=lambda item: _tree_order_key(item[0]))
        return tuple(
            ChangedVideo(
                path=video.path,
                destination=destination_root / relative,
                kept=tuple(entry.track for entry in video.committed if entry.checked),
                dropped=tuple(entry.track for entry in video.committed if not entry.checked),
            )
            for relative, video in changed
        )


def format_changes(
    changes: Sequence[ChangedVideo],
    *,
    existing_destinations: Collection[Path] = (),
) -> str:
    """Format changed videos for display.

    :param changes: The changed videos in display order.
    :param existing_destinations: Destinations that already exist on disk.
    :returns: The human-readable changes text, or an empty string if none.
    """
    lines: list[str] = []
    for change in changes:
        marker = " *" if change.destination in existing_destinations else ""
        lines.append(f"{change.path} -> {change.destination}{marker}")
        lines.append("  subtitles (in order):")
        if change.kept:
            lines.extend(f"    {track_label(track)}" for track in change.kept)
        else:
            lines.append("    (none)")
        if change.dropped:
            lines.append("  dropped:")
            lines.extend(f"    {track_label(track)}" for track in change.dropped)
    return "\n".join(lines)


def _name_key(path: Path) -> tuple[str, str]:
    """Return a case-insensitive name sort key.

    :param path: The path whose name should be sorted.
    :returns: A comparable key for the filename.
    """
    return (path.name.lower(), path.name)


def _tree_order_key(relative: Path) -> tuple[tuple[int, str, str], ...]:
    """Return a sort key for tree preorder with directories before files.

    :param relative: The path relative to the browser root.
    :returns: A comparable key matching depth-first tree display order.
    """
    parts = relative.parts
    directories = tuple((0, part.lower(), part) for part in parts[:-1])
    filename = parts[-1]
    return (*directories, (1, filename.lower(), filename))


def track_label(track: Track) -> str:
    """Return the display label used in lists and the save summary.

    :param track: The track to describe.
    :returns: The formatted track label.
    """
    codec = track.codec_name or "?"
    language = track.language_code or "und"
    title = track.title_text or ""
    label = f"[{track.index}] {codec} {language}"
    if title:
        label += f" — {title}"
    return label


def video_prompt(video: VideoState) -> str:
    """Return the label for a probed video row.

    :param video: The video state to describe.
    :returns: The display prompt for the video row.
    """
    count = len(video.original)
    if count == 0:
        text = f"{video.label}  (no subtitle tracks)"
    else:
        noun = "track" if count == 1 else "tracks"
        text = f"{video.label}  ({count} {noun})"
    if video.changed:
        text += " *"
    return text


def video_row_prompt(path: Path, outcome: ProbeOutcome | None) -> str:
    """Return the label for a video row in any probe state.

    :param path: The video path to display.
    :param outcome: Its cached probe outcome, if any.
    :returns: The display prompt for the video row.
    """
    if isinstance(outcome, VideoState):
        return video_prompt(outcome)
    if isinstance(outcome, ProbeFailure):
        return f"{path.name}  (probe failed)"
    return f"{path.name}  (probing…)"
