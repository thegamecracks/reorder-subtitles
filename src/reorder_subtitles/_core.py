"""Subtitle discovery, probing, state, and formatting logic."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from ._errors import InvalidDirectoryError, TrackMismatchError, TrackPositionError
from ._ffprobe import CommandResult, probe_streams, run_command

VIDEO_EXTENSIONS = frozenset({".mkv", ".mp4", ".webm"})
OUTPUT_DIR = Path("reorder_subtitles_output")


@dataclass(frozen=True)
class Track:
    """A subtitle stream discovered by ffprobe."""

    index: int
    codec_name: str | None
    language_code: str | None
    title_text: str | None

    @property
    def codec(self) -> str:
        """Return the display codec, falling back to a placeholder.

        :returns: The codec name or ``?`` when unknown.
        """
        return self.codec_name or "?"

    @property
    def language(self) -> str:
        """Return the display language, falling back to undetermined.

        :returns: The language code or ``und`` when unknown.
        """
        return self.language_code or "und"

    @property
    def title(self) -> str:
        """Return the display title, falling back to an empty string.

        :returns: The title or an empty string when unknown.
        """
        return self.title_text or ""

    def label(self) -> str:
        """Return the display label used in lists and the save summary.

        :returns: The formatted track label.
        """
        label = f"[{self.index}] {self.codec} {self.language}"
        if self.title:
            label += f" — {self.title}"
        return label


@dataclass(frozen=True)
class TrackEntry:
    """A track plus whether it should be kept in the output."""

    track: Track
    checked: bool


@dataclass(frozen=True)
class SubtitleDraft:
    """An immutable editable view of one video's subtitle entries."""

    entries: tuple[TrackEntry, ...]

    def toggle(self, position: int) -> SubtitleDraft:
        """Return a draft with the track at *position* toggled.

        :param position: The index of the track to toggle.
        :returns: A new draft with the track's checked state inverted.
        """
        entry = self.entries[position]
        entries = list(self.entries)
        entries[position] = TrackEntry(entry.track, not entry.checked)
        return SubtitleDraft(tuple(entries))

    def move(self, position: int, delta: int) -> SubtitleDraft:
        """Return a draft with the track at *position* moved by *delta*.

        :param position: The index of the track to move.
        :param delta:
            The number of positions to move the track; movement is clamped
            at the ends of the list.
        :returns:
            A new draft with the track moved, or this draft if the move
            would leave the list.
        :raises TrackPositionError: If *position* is out of range.
        """
        if not 0 <= position < len(self.entries):
            raise TrackPositionError
        target = position + delta
        if not 0 <= target < len(self.entries):
            return self
        entries = list(self.entries)
        entries[position], entries[target] = entries[target], entries[position]
        return SubtitleDraft(tuple(entries))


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


def find_videos(directory: Path) -> list[Path]:
    """Return supported video files directly inside *directory*, sorted by name.

    :param directory: The directory to scan for video files.
    :returns: The matching video file paths sorted by filename.
    :raises InvalidDirectoryError: If *directory* is not a directory.
    """
    if not directory.is_dir():
        raise InvalidDirectoryError(directory)
    return sorted(
        (
            path
            for path in directory.iterdir()
            if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
        ),
        key=lambda path: path.name,
    )


def probe_subtitles(
    path: Path,
    runner: Callable[[Sequence[str]], CommandResult] = run_command,
) -> list[Track]:
    """Ask ffprobe for the subtitle tracks of *path* in stream order.

    :param path: The video file to probe.
    :param runner: The callable used to execute the ffprobe command.
    :returns: The discovered subtitle tracks in stream order.
    :raises ExecutableNotFoundError: If ffprobe is not found on PATH.
    :raises FFprobeError: If ffprobe exits with an error.
    :raises FFprobeInvalidDataError: If ffprobe returns invalid data.
    """
    payload = probe_streams(path, runner=runner)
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


class VideoCollection:
    """Ordered video states keyed by path, with committed edit state."""

    def __init__(self, videos: Iterable[VideoState]) -> None:
        """Store *videos* in order and index them by path.

        :param videos: The video states to store in display order.
        """
        self._videos = list(videos)
        self._index_by_path = {video.path: index for index, video in enumerate(self._videos)}

    def __iter__(self) -> Iterator[VideoState]:
        """Iterate over the video states in order.

        :returns: An iterator over the stored video states.
        """
        return iter(self._videos)

    def __len__(self) -> int:
        """Return the number of videos in the collection.

        :returns: The count of stored video states.
        """
        return len(self._videos)

    def get(self, path: Path) -> VideoState:
        """Return the video state for *path*.

        :param path: The path of the video to look up.
        :returns: The video state stored for *path*.
        :raises KeyError: If *path* is not in the collection.
        """
        return self._videos[self._index_by_path[path]]

    def commit(
        self,
        path: Path,
        entries: Sequence[TrackEntry],
    ) -> tuple[int, VideoState]:
        """Commit *entries* for the video at *path* and return its row.

        :param path: The path of the video being committed.
        :param entries: The ordered track entries to commit.
        :returns: The video's index in the collection and its updated state.
        :raises KeyError: If *path* is not in the collection.
        :raises TrackMismatchError:
            If *entries* does not contain exactly the same tracks as the original state.
        """
        index = self._index_by_path[path]
        updated = self._videos[index].with_committed(entries)
        self._videos[index] = updated
        return index, updated

    @property
    def has_changes(self) -> bool:
        """Whether any video's committed state differs from the original.

        :returns: ``True`` if at least one video has changed, otherwise ``False``.
        """
        return any(video.changed for video in self._videos)

    def save_summary(self, output_dir: Path = OUTPUT_DIR) -> str:
        """Return the text that would be saved, without performing any I/O.

        :param output_dir: The directory where saved videos would be written.
        :returns: The human-readable save summary for changed videos.
        """
        lines: list[str] = []
        for video in self._videos:
            if not video.changed:
                continue
            destination = output_dir / video.path.name
            lines.append(f"{video.path} -> {destination}")
            kept = [entry.track for entry in video.committed if entry.checked]
            dropped = [entry.track for entry in video.committed if not entry.checked]
            lines.append("  subtitles (in order):")
            if kept:
                lines.extend(f"    {track.label()}" for track in kept)
            else:
                lines.append("    (none)")
            if dropped:
                lines.append("  dropped:")
                lines.extend(f"    {track.label()}" for track in dropped)
        return "\n".join(lines)


def load_videos(
    directory: Path,
    runner: Callable[[Sequence[str]], CommandResult] = run_command,
) -> VideoCollection:
    """Probe every supported video in *directory* and build initial state.

    :param directory: The directory containing the video files.
    :param runner: The callable used to execute ffprobe commands.
    :returns: The initial video collection for the discovered videos.
    :raises InvalidDirectoryError: If *directory* is not a directory.
    :raises AppError: If probing any video fails.
    """
    videos: list[VideoState] = []
    for path in find_videos(directory):
        tracks = probe_subtitles(path, runner=runner)
        original = tuple(TrackEntry(track=track, checked=True) for track in tracks)
        videos.append(
            VideoState(
                path=path,
                original=original,
                committed=original,
            ),
        )
    return VideoCollection(videos)


def video_prompt(video: VideoState) -> str:
    """Return the label for a video row, including track count and changed mark.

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
