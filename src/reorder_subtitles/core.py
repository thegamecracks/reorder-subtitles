"""Subtitle discovery, probing, state, and formatting logic."""

from __future__ import annotations

import json
import subprocess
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
    """Run *command* and capture its output."""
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
        """Return the display label used in lists and the save summary."""
        label = f"[{self.index}] {self.codec} {self.language}"
        if self.title:
            label += f" — {self.title}"
        return label


@dataclass(frozen=True)
class TrackEntry:
    """A track plus whether it should be kept in the output."""

    track: Track
    checked: bool


@dataclass
class VideoState:
    """Original and committed subtitle state for one video."""

    path: Path
    label: str
    original: list[TrackEntry]
    committed: list[TrackEntry]

    @property
    def changed(self) -> bool:
        """Whether the committed state differs from the original state."""
        return self.committed != self.original


def find_videos(directory: Path) -> list[Path]:
    """Return supported video files directly inside *directory*, sorted by name."""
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
    """Ask ffprobe for the subtitle tracks of *path* in stream order."""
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

    payload = json.loads(result.stdout or "{}")
    tracks: list[Track] = []
    for stream in payload.get("streams", []):
        tags = stream.get("tags") or {}
        tracks.append(
            Track(
                index=int(stream["index"]),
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
    """Probe every supported video in *directory* and build initial state."""
    videos: list[VideoState] = []
    for path in find_videos(directory):
        tracks = probe_subtitles(path, runner=runner)
        original = [TrackEntry(track=track, checked=True) for track in tracks]
        videos.append(
            VideoState(
                path=path,
                label=path.name,
                original=original,
                committed=list(original),
            ),
        )
    return videos


def video_prompt(video: VideoState) -> str:
    """Return the label for a video row, including track count and changed mark."""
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
    """Return the text that would be saved, without performing any I/O."""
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
