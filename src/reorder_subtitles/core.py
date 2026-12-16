"""Subtitle discovery, probing, state, and formatting logic."""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

VIDEO_EXTENSIONS = frozenset({".mkv", ".mp4", ".webm"})
OUTPUT_DIR = Path("reorder_subtitles_output")


@dataclass(frozen=True)
class CommandResult:
    """Captured result of running an external command."""

    returncode: int
    stdout: str
    stderr: str


def run_command(command: Sequence[str]) -> CommandResult:
    """Run *command* and capture its output.

    :param command: The command and arguments to execute.
    :returns: The captured return code, standard output, and standard error.
    """
    result = subprocess.run(  # noqa: S603 - arguments are data supplied by callers
        command,
        capture_output=True,
        text=True,
        check=False,
    )
    return CommandResult(
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
    )


@dataclass(frozen=True)
class Track:
    """A subtitle stream discovered by ffprobe."""

    index: int
    codec: str
    language: str
    title: str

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
        :raises IndexError: If *position* is out of range.
        """
        if not 0 <= position < len(self.entries):
            raise IndexError("track position out of range")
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
        :raises ValueError:
            If *entries* does not contain exactly the same tracks as the original state.
        """
        if Counter(entry.track for entry in entries) != Counter(
            entry.track for entry in self.original
        ):
            raise ValueError("committed entries must contain the same tracks as original")
        return VideoState(self.path, self.original, tuple(entries))


def find_videos(directory: Path) -> list[Path]:
    """Return supported video files directly inside *directory*, sorted by name.

    :param directory: The directory to scan for video files.
    :returns: The matching video file paths sorted by filename.
    :raises NotADirectoryError: If *directory* is not a directory.
    """
    if not directory.is_dir():
        raise NotADirectoryError(f"Not a directory: {directory}")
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
    :raises RuntimeError:
        If ffprobe is not found, exits with an error, or
        returns invalid data.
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
        result = runner(command)
    except FileNotFoundError as exc:
        raise RuntimeError("ffprobe is required but was not found on PATH") from exc
    if result.returncode != 0:
        message = result.stderr.strip() or f"exit status {result.returncode}"
        raise RuntimeError(f"ffprobe failed for {path}: {message}")

    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ffprobe returned invalid data for {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(  # noqa: TRY004 - external data, not caller misuse
            f"ffprobe returned invalid data for {path}: expected a JSON object",
        )
    streams = payload.get("streams", [])
    if not isinstance(streams, list):
        raise RuntimeError(  # noqa: TRY004 - external data, not caller misuse
            f"ffprobe returned invalid data for {path}: streams must be a list",
        )

    tracks: list[Track] = []
    for stream in streams:
        if not isinstance(stream, dict):
            raise RuntimeError(  # noqa: TRY004 - external data, not caller misuse
                f"ffprobe returned invalid data for {path}: stream must be an object",
            )
        if "index" not in stream:
            raise RuntimeError(f"ffprobe returned invalid data for {path}: stream missing index")
        try:
            index = int(stream["index"])
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                f"ffprobe returned invalid data for {path}: invalid stream index",
            ) from exc
        tags = stream.get("tags") or {}
        tracks.append(
            Track(
                index=index,
                codec=str(stream.get("codec_name") or "?"),
                language=str(tags.get("language") or "und"),
                title=str(tags.get("title") or ""),
            ),
        )
    return tracks


def load_videos(
    directory: Path,
    runner: Callable[[Sequence[str]], CommandResult] = run_command,
) -> list[VideoState]:
    """Probe every supported video in *directory* and build initial state.

    :param directory: The directory containing the video files.
    :param runner: The callable used to execute ffprobe commands.
    :returns: The initial state for each discovered video.
    :raises NotADirectoryError: If *directory* is not a directory.
    :raises RuntimeError: If probing any video fails.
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
    return videos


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


def build_save_summary(
    videos: list[VideoState],
    output_dir: Path = OUTPUT_DIR,
) -> str:
    """Return the text that would be saved, without performing any I/O.

    :param videos: The video states to summarize.
    :param output_dir: The directory where saved videos would be written.
    :returns: The human-readable save summary for changed videos.
    """
    lines: list[str] = []
    for video in videos:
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
