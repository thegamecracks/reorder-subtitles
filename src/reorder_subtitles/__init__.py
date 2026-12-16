"""Interactively reorder and toggle subtitle tracks in a flat folder of videos.

Usage:
    uv run reorder-subtitles [DIRECTORY]

DIRECTORY defaults to the current directory. Only regular files directly inside
it with a ``.mkv``, ``.mp4``, or ``.webm`` extension (case-insensitive) are
scanned; subdirectories are not traversed. Subtitle tracks are discovered with
``ffprobe`` (installed alongside ``ffmpeg``).

Behaviour:
- The first SelectionList shows every video, sorted by filename. Videos without
  subtitle tracks are listed with "(no subtitle tracks)" and cannot be opened.
- Enter on a video mounts and focuses a second SelectionList beneath it.
  Tracks are labelled ``[stream_index] codec language — title`` and all start
  checked (checked means "keep in output").
- In the subtitle list: Space toggles a track, Ctrl+Up/Ctrl+Down reorders the
  highlighted track (clamped at the ends, highlight follows the track), Enter
  commits the video's new state, and Escape reverts to the snapshot taken when
  the list was opened.
- Escape on the video list or Ctrl+C opens a Save / Discard / Cancel modal.
  Save prints the planned output (no files are written yet); Discard exits
  without saving; Cancel returns to the app. If the committed state matches the
  original state, the app exits immediately without prompting. Any open,
  uncommitted subtitle list is discarded first.
- Changed videos are marked with ``*`` in the video list.

Textual notes for future agents:
- SelectionList inherits OptionList's Enter -> "select" binding, which toggles
  the highlighted option. Subclasses here override Enter (and Space on the
  video list) via BINDINGS so those keys do not toggle unexpectedly.
- ``App.ESCAPE_TO_MINIMIZE = False`` is needed so Escape reaches app bindings.
- Swapping options uses clear_options()/add_options() and then restores
  ``highlighted``; checked state is preserved via Selection(..., initial_state).
- Tests were driven through herdr-core: start the app with ``hc run --bg ...``,
  inspect with ``hc read <t>``, and send keys with ``hc keys <t> ...``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Literal

from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Container, Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widgets import Button, Footer, Label, SelectionList
from textual.widgets.selection_list import Selection

VIDEO_EXTENSIONS = frozenset({".mkv", ".mp4", ".webm"})
OUTPUT_DIR = Path("reorder_subtitles_output")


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


def probe_subtitles(path: Path) -> list[Track]:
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
        result = subprocess.run(  # noqa: S603 - fixed ffprobe argv, path is data
            command,
            capture_output=True,
            text=True,
            check=False,
        )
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


def load_videos(directory: Path) -> list[VideoState]:
    """Probe every supported video in *directory* and build initial state."""
    videos: list[VideoState] = []
    for path in find_videos(directory):
        tracks = probe_subtitles(path)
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


def build_save_summary(videos: list[VideoState]) -> str:
    """Return the text that would be saved, without performing any I/O."""
    lines: list[str] = []
    for video in videos:
        if not video.changed:
            continue
        destination = OUTPUT_DIR / video.path.name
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


class VideoList(SelectionList[str]):
    """Video picker without checkboxes; Enter opens the highlighted video."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "choose", "Edit subtitles"),
        Binding("space", "noop", show=False),
    ]

    class Chosen(Message):
        """Posted when the user presses Enter on a video."""

        def __init__(self, path: str) -> None:
            """Store the chosen video's path."""
            super().__init__()
            self.path = path

    def action_choose(self) -> None:
        """Post Chosen for the highlighted option."""
        index = self.highlighted
        if index is None:
            return
        option = self.get_option_at_index(index)
        self.post_message(self.Chosen(option.value))

    def action_noop(self) -> None:
        """Ignore Space on the video list."""

    def _get_left_gutter_width(self) -> int:
        """Hide the selection checkbox gutter."""
        return 0

    def render_line(self, y: int) -> Strip:
        """Render like OptionList, omitting SelectionList's checkbox."""
        return super(SelectionList, self).render_line(y)


class SubtitleList(SelectionList[int]):
    """Subtitle editor for one video: toggle, reorder, commit, or revert."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("space", "select", "Toggle"),
        Binding("ctrl+up", "move_up", "Move Up"),
        Binding("ctrl+down", "move_down", "Move Down"),
        Binding("enter", "commit", "Confirm"),
        Binding("escape", "cancel", "Revert"),
    ]

    class Committed(Message):
        """Posted with the final ordered entries when Enter is pressed."""

        def __init__(self, entries: list[TrackEntry]) -> None:
            """Store the committed entries."""
            super().__init__()
            self.entries = entries

    class Cancelled(Message):
        """Posted when Escape reverts the edit."""

    def __init__(self, entries: list[TrackEntry], video_label: str) -> None:
        """Build the list from the committed entries of a video."""
        self.entries = list(entries)
        self.video_label = video_label
        super().__init__(
            *[
                Selection(entry.track.label(), entry.track.index, entry.checked)
                for entry in self.entries
            ],
            id="subtitle-list",
        )

    def _sync(self) -> None:
        """Copy checked state from the widget back into self.entries."""
        selected = set(self.selected)
        self.entries = [
            TrackEntry(entry.track, entry.track.index in selected)
            for entry in self.entries
        ]

    def _rebuild(self, highlight: int) -> None:
        """Rebuild options from self.entries and restore the highlight."""
        self.clear_options()
        self.add_options(
            [
                Selection(entry.track.label(), entry.track.index, entry.checked)
                for entry in self.entries
            ],
        )
        self.highlighted = highlight

    def _move(self, delta: int) -> None:
        """Swap the highlighted entry with its neighbour, clamped at ends."""
        index = self.highlighted
        if index is None:
            return
        target = index + delta
        if not 0 <= target < len(self.entries):
            return
        self._sync()
        self.entries[index], self.entries[target] = (
            self.entries[target],
            self.entries[index],
        )
        self._rebuild(target)

    def action_move_up(self) -> None:
        """Move the highlighted track up one position."""
        self._move(-1)

    def action_move_down(self) -> None:
        """Move the highlighted track down one position."""
        self._move(1)

    def action_commit(self) -> None:
        """Sync state and tell the app to remember it."""
        self._sync()
        self.post_message(self.Committed(list(self.entries)))

    def action_cancel(self) -> None:
        """Tell the app to discard this edit."""
        self.post_message(self.Cancelled())


class ConfirmScreen(ModalScreen[Literal["save", "discard", "cancel"]]):
    """Modal asking whether to save, discard, or cancel exiting."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("ctrl+c", "cancel", "Cancel", show=False),
    ]

    def compose(self) -> ComposeResult:
        """Lay out the prompt and the three choices."""
        with Vertical(id="confirm-dialog"):
            yield Label("Save the reordered subtitles?")
            with Horizontal(id="confirm-buttons"):
                yield Button("Save", variant="primary", id="save")
                yield Button("Discard", variant="error", id="discard")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        """Focus Save so Enter confirms the default choice."""
        self.query_one("#save", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Dismiss with the pressed button's id."""
        button_id = event.button.id
        if button_id in ("save", "discard", "cancel"):
            self.dismiss(button_id)

    def action_cancel(self) -> None:
        """Dismiss as Cancel."""
        self.dismiss("cancel")


class ReorderSubtitlesApp(App[str | None]):
    """TUI for reordering and toggling subtitle tracks."""

    CSS = """
    #video-list {
        height: auto;
        max-height: 50%;
    }

    #subtitle-title {
        height: auto;
        margin-top: 1;
    }

    #subtitle-panel {
        height: auto;
    }

    #subtitle-list {
        height: auto;
        max-height: 12;
        border: solid $accent;
    }

    ConfirmScreen {
        align: center middle;
    }

    #confirm-dialog {
        width: auto;
        height: auto;
        padding: 1 2;
        border: thick $accent;
        background: $surface;
    }

    #confirm-buttons {
        height: auto;
        margin-top: 1;
    }

    #confirm-buttons Button {
        margin: 0 1;
    }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "request_exit", "Exit"),
        Binding("ctrl+c", "request_exit", "Exit", show=False),
    ]
    ESCAPE_TO_MINIMIZE = False

    def __init__(self, videos: list[VideoState]) -> None:
        """Store the video states to edit."""
        super().__init__()
        self.videos = videos
        self._by_path = {str(video.path): video for video in videos}
        self._editing: VideoState | None = None

    def compose(self) -> ComposeResult:
        """Show the video list, subtitle panel placeholder, and footer."""
        yield Label(
            "Select a video and press Enter to edit its subtitle tracks.",
            id="video-title",
        )
        yield VideoList(
            *[
                Selection(video_prompt(video), str(video.path))
                for video in self.videos
            ],
            id="video-list",
        )
        yield Label("", id="subtitle-title")
        yield Container(id="subtitle-panel")
        yield Footer()

    def on_mount(self) -> None:
        """Focus the video list and highlight the first video."""
        video_list = self.query_one("#video-list", VideoList)
        if self.videos:
            video_list.highlighted = 0
        video_list.focus()

    def _video_list(self) -> VideoList:
        """Return the video SelectionList."""
        return self.query_one("#video-list", VideoList)

    def _refresh_video_prompt(self, video: VideoState) -> None:
        """Update one video row's prompt after its state changes."""
        video_list = self._video_list()
        for index in range(len(video_list.options)):
            selection = video_list.get_option_at_index(index)
            if selection.value == str(video.path):
                video_list.replace_option_prompt_at_index(
                    index, video_prompt(video),
                )
                break

    def _close_subtitle_list(self) -> None:
        """Remove the subtitle editor and clear the editing state."""
        panel = self.query_one("#subtitle-panel", Container)
        panel.remove_children()
        self.query_one("#subtitle-title", Label).update("")
        self._editing = None

    def on_video_list_chosen(self, event: VideoList.Chosen) -> None:
        """Open the subtitle editor for the chosen video."""
        video = self._by_path[event.path]
        if not video.committed:
            self.notify(f"{video.label} has no subtitle tracks", severity="warning")
            return
        self._close_subtitle_list()
        self._editing = video
        self.query_one("#subtitle-title", Label).update(
            f"Subtitles — {video.label}  "
            "(Space toggle · Ctrl+↑/↓ reorder · Enter confirm · Esc revert)",
        )
        panel = self.query_one("#subtitle-panel", Container)
        subtitle_list = SubtitleList(list(video.committed), video.label)
        panel.mount(subtitle_list)
        subtitle_list.highlighted = 0
        subtitle_list.focus()

    def on_subtitle_list_committed(self, event: SubtitleList.Committed) -> None:
        """Remember the edited state for the current video."""
        if self._editing is None:
            return
        video = self._editing
        video.committed = event.entries
        self._refresh_video_prompt(video)
        self._close_subtitle_list()
        self._video_list().focus()

    def on_subtitle_list_cancelled(self, _event: SubtitleList.Cancelled) -> None:
        """Discard the edit and return to the video list."""
        self._close_subtitle_list()
        self._video_list().focus()

    def _has_changes(self) -> bool:
        """Whether any video's committed state differs from the original."""
        return any(video.changed for video in self.videos)

    def action_request_exit(self) -> None:
        """Prompt to save when there are changes, else exit immediately."""
        if isinstance(self.screen, ConfirmScreen):
            self.screen.dismiss("cancel")
            return
        if self._editing is not None:
            self._close_subtitle_list()
            self._video_list().focus()
        if not self._has_changes():
            self.exit(None)
            return
        self.push_screen(ConfirmScreen(), self._handle_confirm)

    def _handle_confirm(
        self, result: Literal["save", "discard", "cancel"] | None,
    ) -> None:
        """Act on the modal choice."""
        if result == "save":
            self.exit(build_save_summary(self.videos))
        elif result == "discard":
            self.exit(None)
        else:
            self._video_list().focus()


def main() -> None:
    """Parse arguments, probe videos, and run the TUI."""
    parser = argparse.ArgumentParser(
        description="Reorder and toggle subtitle tracks in a flat video folder.",
    )
    parser.add_argument(
        "directory",
        nargs="?",
        default=Path(),
        type=Path,
        help="folder containing video files (default: current directory)",
    )
    args = parser.parse_args()

    try:
        videos = load_videos(args.directory)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)

    if not videos:
        print(f"No video files found in {args.directory}", file=sys.stderr)
        return

    result = ReorderSubtitlesApp(videos).run()
    if result:
        print(result)


if __name__ == "__main__":
    main()
