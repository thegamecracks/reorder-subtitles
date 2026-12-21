"""Textual widgets, modal, and app for subtitle reordering."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import ClassVar, Literal

from rich.segment import Segment
from rich.spinner import Spinner
from rich.style import Style
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import Reactive
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import (
    Button,
    DirectoryTree,
    Footer,
    Input,
    Label,
    OptionList,
    ProgressBar,
    SelectionList,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
    Tree,
)
from textual.widgets._directory_tree import DirEntry
from textual.widgets._tabbed_content import ContentTabs
from textual.widgets._toggle_button import ToggleButton
from textual.widgets._tree import TreeNode
from textual.widgets.option_list import OptionDoesNotExist
from textual.widgets.selection_list import Selection
from textual.worker import Worker, WorkerCancelled

from ._browser import (
    DEFAULT_DESTINATION_ROOT,
    ProbeFailure,
    ProbeOutcome,
    VideoBrowser,
    VideoState,
    format_changes,
    track_label,
    video_row_prompt,
)
from ._errors import FFmpegError
from ._ffmpeg import extract_subtitle_text
from ._ffprobe import Track
from ._preview import (
    SubtitleExtractor,
    SubtitlePreviewLoader,
    SubtitleTextLoaded,
    SubtitleTextOutcome,
)
from ._save import SaveFailure, SaveOutcome, SaveSession, SaveState


class VideoTreeLoaded(Message):
    """Posted when a directory's video nodes have been added to the tree."""

    def __init__(self, videos: tuple[Path, ...]) -> None:
        """Store the video paths in tree order.

        :param videos: The videos loaded for the expanded directory.
        """
        super().__init__()
        self.videos = videos


class VideoTree(DirectoryTree):
    """Directory tree showing only browsable directories and video files."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("space", "noop", show=False),
    ]

    def __init__(self, browser: VideoBrowser, *, widget_id: str | None = None) -> None:
        """Build the tree rooted at the browser's root directory.

        :param browser: The video browser that owns filtering and probing.
        :param widget_id: The widget ID.
        """
        self.browser = browser
        self._video_nodes: dict[Path, TreeNode[DirEntry]] = {}
        super().__init__(browser.root, id=widget_id)

    async def watch_path(self) -> None:
        """Reload the tree and label the root with the directory name."""
        await super().watch_path()
        resolved = self.browser.root.resolve()
        self.root.set_label(resolved.name or str(resolved))

    def action_noop(self) -> None:
        """Ignore Space on the video tree."""

    def action_select_cursor(self) -> None:
        """Expand directories on Enter, but never collapse the root header."""
        if self.cursor_node is self.root:
            return
        super().action_select_cursor()

    @work(thread=True, exit_on_error=False)
    def _load_directory(self, node: TreeNode[DirEntry]) -> list[Path]:
        """Load one directory through the browser's filtered listing.

        :param node: The directory node to populate.
        :returns: Its directories followed by its video files.
        """
        assert node.data is not None
        listing = self.browser.list_directory(node.data.path)
        return [*listing.directories, *listing.videos]

    def _populate_node(self, node: TreeNode[DirEntry], content: Iterable[Path]) -> None:
        """Add filtered children, label videos, and announce them for probing.

        :param node: The directory node being populated.
        :param content: The filtered child paths in tree order.
        """
        for child in node.children:
            if child.data is not None:
                self._video_nodes.pop(child.data.path, None)
        super()._populate_node(node, content)
        videos: list[Path] = []
        for child in node.children:
            if child.data is None or child.allow_expand:
                continue
            path = child.data.path
            self._video_nodes[path] = child
            child.set_label(video_row_prompt(path, self.browser.outcome(path)))
            videos.append(path)
        if node is self.root:
            self.call_after_refresh(self._select_first_video)
        self.post_message(VideoTreeLoaded(tuple(videos)))

    def _select_first_video(self) -> None:
        """Move the cursor to the first visible video node, if any."""
        for line in range(self.last_line + 1):
            node = self.get_node_at_line(line)
            if node is not None and not node.allow_expand:
                self.move_cursor(node)
                return

    def update_video(self, path: Path, outcome: ProbeOutcome) -> None:
        """Update a video node's label after a probe completes.

        :param path: The video path to update.
        :param outcome: Its probe outcome.
        """
        node = self._video_nodes.get(path)
        if node is not None:
            node.set_label(video_row_prompt(path, outcome))


class TrackSelectorLeft(Message):
    """Posted when Escape leaves the subtitle track selector."""


class TrackToggled(Message):
    """Posted when Space toggles the highlighted track."""

    def __init__(self, position: int) -> None:
        """Store the position of the track to toggle.

        :param position: The index of the track to toggle.
        """
        super().__init__()
        self.position = position


class TrackMoved(Message):
    """Posted when Ctrl+Up or Ctrl+Down moves the highlighted track."""

    def __init__(self, position: int, delta: int) -> None:
        """Store the position and direction of the move.

        :param position: The index of the track to move.
        :param delta: The number of positions to move the track.
        """
        super().__init__()
        self.position = position
        self.delta = delta


class TrackHighlighted(Message):
    """Posted when the highlighted subtitle track changes."""

    def __init__(self, track: Track) -> None:
        """Store the highlighted subtitle track.

        :param track: The highlighted subtitle track.
        """
        super().__init__()
        self.track = track


class SubtitlePreview(TextArea):
    """Read-only, non-focusable preview of a subtitle track's text."""

    can_focus = False

    def __init__(self) -> None:
        """Create an empty preview pane."""
        super().__init__(
            "",
            read_only=True,
            show_cursor=False,
            soft_wrap=True,
            id="subtitle-preview",
        )
        self.border_title = "Subtitle preview"

    def show_track(self, label: str) -> None:
        """Show *label* in the preview's border title.

        :param label: The display label of the highlighted subtitle track.
        """
        self.border_title = label

    def clear_preview(self) -> None:
        """Clear the preview pane and reset its border title."""
        self.border_title = "Subtitle preview"
        self.load_text("")

    def show_placeholder(self, label: str | None = None) -> None:
        """Show that pressing Enter will load the preview.

        :param label: The display label of the highlighted track, if any.
        """
        if label is None:
            self.border_title = "Subtitle preview"
        else:
            self.border_title = label
        self.load_text("Press Enter to load preview")

    def show_loading(self, label: str) -> None:
        """Show that *label*'s subtitle text is being loaded.

        :param label: The display label of the highlighted subtitle track.
        """
        self.show_track(label)
        self.load_text("Loading subtitles…")

    def show_text(self, label: str, text: str) -> None:
        """Show *label*'s extracted subtitle text.

        :param label: The display label of the highlighted subtitle track.
        :param text: The raw SRT subtitle text, possibly empty.
        """
        self.show_track(label)
        self.load_text(text or "(no subtitle text)")

    def show_unavailable(self, label: str, reason: str) -> None:
        """Show why *label*'s subtitle text cannot be previewed.

        :param label: The display label of the highlighted subtitle track.
        :param reason: The concise failure reason.
        """
        self.show_track(label)
        self.load_text(f"Preview unavailable: {reason}")


class SaveRequested(Message):
    """Posted when Enter or Ctrl+S requests saving the committed changes."""


class ChangesView(TextArea):
    """Read-only, scrollable view of the committed changes."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "request_save", "Save"),
        Binding("ctrl+s", "request_save", "Save", show=False),
    ]

    def __init__(self) -> None:
        """Create an empty changes view."""
        super().__init__(
            "",
            read_only=True,
            show_cursor=False,
            soft_wrap=True,
            id="changes-view",
        )
        self.border_title = "Committed changes"

    def show_text(self, text: str) -> None:
        """Show the formatted changes or the empty-state message.

        :param text: The formatted changes, or an empty string when unchanged.
        """
        self.load_text(text or "No changes yet")

    def action_request_save(self) -> None:
        """Tell the app to prompt for saving the committed changes."""
        self.post_message(SaveRequested())


class DestinationRootInput(Input):
    """Input for the destination root shown above the changes view."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+s", "request_save", "Save", show=False),
    ]

    def __init__(self, value: Path) -> None:
        """Create the input pre-filled with *value*.

        :param value: The initial destination root to display.
        """
        super().__init__(
            str(value),
            placeholder="Destination root",
            id="destination-root",
        )
        self.border_title = "Destination root"

    def action_request_save(self) -> None:
        """Tell the app to prompt for saving the committed changes."""
        self.post_message(SaveRequested())


def parse_destination_root(value: str) -> Path:
    """Return the destination root represented by *value*.

    :param value: The raw text from the destination root input.
    :returns: The trimmed, user-expanded path, or the default when blank.
    """
    text = value.strip()
    if not text:
        return DEFAULT_DESTINATION_ROOT
    return Path(text).expanduser()


class SubtitleTrackSelector(SelectionList[int]):
    """Select, toggle, and reorder the subtitle tracks of one video."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("space", "toggle_track", "Toggle"),
        Binding("ctrl+up", "move_up", "Move Up"),
        Binding("ctrl+down", "move_down", "Move Down"),
        Binding("escape", "leave", "Back"),
        Binding("enter", "noop", show=False),
    ]

    def __init__(self, state: VideoState) -> None:
        """Build the selector from a video's committed state.

        :param state: The video state to display.
        """
        self._state = state
        super().__init__(
            *[
                Selection(track_label(entry.track), entry.track.index, entry.checked)
                for entry in self._state.committed
            ],
            id="subtitle-track-selector",
        )
        # OptionList highlights the first option in its constructor; the
        # selector starts without a highlight until a video or focus selects one.
        self.highlighted = None

    @property
    def path(self) -> Path:
        """Return the video path whose tracks this selector displays."""
        return self._state.path

    def track_at(self, position: int) -> Track:
        """Return the subtitle track at *position*.

        :param position: The list position of the track.
        :returns: The subtitle track at that position.
        """
        return self._state.committed[position].track

    def render_line(self, y: int) -> Strip:
        """Render a track row with an X only when the track is kept.

        :param y: The line offset within the visible selector.
        :returns: The rendered line with a background-matched checkbox gutter.
        """
        line = OptionList.render_line(self, y)
        _, scroll_y = self.scroll_offset
        selection_index = scroll_y + y

        try:
            selection = self.get_option_at_index(selection_index)
        except OptionDoesNotExist:
            return line

        underlying_style = next(iter(line)).style or self.rich_style
        assert underlying_style is not None

        meta = Style(meta={"option": selection_index})
        side_style = underlying_style + meta

        checked = selection.value in self.selected
        if checked:
            component_style = "selection-list--button-selected"
            if self.highlighted == selection_index:
                component_style += "-highlighted"
                foreground = underlying_style.color
            else:
                foreground = self.get_component_rich_style(component_style).color

            inner_style = Style.from_color(foreground, underlying_style.bgcolor) + meta
            inner = ToggleButton.BUTTON_INNER
        else:
            inner_style = side_style
            inner = " "

        return Strip(
            [
                Segment(" ", style=side_style),
                Segment(inner, style=inner_style),
                Segment(" ", style=side_style),
                Segment(" ", style=side_style),
                *line,
            ],
        )

    def watch_highlighted(self, highlighted: int | None) -> None:
        """Post TrackHighlighted when the highlighted option changes.

        :param highlighted: The newly highlighted option index, if any.
        """
        super().watch_highlighted(highlighted)
        if highlighted is None or not 0 <= highlighted < len(self._state.committed):
            return
        self.post_message(
            TrackHighlighted(self._state.committed[highlighted].track),
        )

    def on_mouse_move(self, event: events.MouseMove) -> None:
        """Highlight the subtitle track under the pointer when focused.

        :param event: The mouse move event.
        """
        if not self.has_focus:
            return
        hovered = event.style.meta.get("option")
        if isinstance(hovered, int) and 0 <= hovered < len(self.options):
            self.highlighted = hovered

    async def _on_click(self, event: events.Click) -> None:
        """Focus the selector and toggle the clicked track.

        :param event: The mouse click event.
        """
        event.stop()
        clicked = event.style.meta.get("option")
        if not isinstance(clicked, int) or not 0 <= clicked < len(self.options):
            self.focus()
            return
        self.highlighted = clicked
        self.focus()
        self.post_message(TrackToggled(clicked))

    def show_state(self, state: VideoState, highlighted: int | None) -> None:
        """Render *state* and highlight *highlighted*.

        :param state: The committed video state to display.
        :param highlighted: The option index to highlight after rebuilding, if any.
        """
        # clear_options()/add_options() loses widget state; Selection's
        # initial_state restores checked state, so restore only the highlight.
        self._state = state
        self.clear_options()
        self.add_options(
            [
                Selection(track_label(entry.track), entry.track.index, entry.checked)
                for entry in self._state.committed
            ],
        )
        self.highlighted = highlighted

    def _move(self, delta: int) -> None:
        """Request moving the highlighted entry by *delta*.

        :param delta: The number of positions to move the highlighted entry.
        """
        index = self.highlighted
        if index is None:
            return
        self.post_message(TrackMoved(index, delta))

    def action_toggle_track(self) -> None:
        """Request toggling the highlighted track."""
        index = self.highlighted
        if index is None:
            return
        self.post_message(TrackToggled(index))

    def action_move_up(self) -> None:
        """Move the highlighted track up one position."""
        self._move(-1)

    def action_move_down(self) -> None:
        """Move the highlighted track down one position."""
        self._move(1)

    def action_leave(self) -> None:
        """Tell the app to leave the selector."""
        self.post_message(TrackSelectorLeft())

    def action_noop(self) -> None:
        """Ignore Enter inside the selector."""


class ConfirmScreen(ModalScreen[Literal["discard", "cancel"]]):
    """Modal asking whether to discard unsaved changes when exiting."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def compose(self) -> ComposeResult:
        """Lay out the prompt and the Discard/Cancel choices."""
        with Vertical(id="confirm-dialog"):
            yield Label("Discard unsaved changes?")
            with Horizontal(id="confirm-buttons"):
                yield Button("Discard", variant="error", id="discard")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        """Focus Cancel so Enter safely keeps the app open."""
        self.query_one("#cancel", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Dismiss with the pressed button's id.

        :param event: The button pressed event.
        """
        button_id = event.button.id
        if button_id in ("discard", "cancel"):
            self.dismiss(button_id)

    def action_cancel(self) -> None:
        """Dismiss as Cancel."""
        self.dismiss("cancel")


SaveChoice = Literal["save", "overwrite", "skip", "cancel"]


class SaveChangesScreen(ModalScreen[SaveChoice]):
    """Modal asking whether to save the committed changes."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(self, conflict_count: int = 0) -> None:
        """Store how many destinations already exist.

        :param conflict_count: The number of destinations that would be overwritten.
        """
        super().__init__()
        self._conflict_count = conflict_count

    def compose(self) -> ComposeResult:
        """Lay out the prompt and the Save/Cancel or conflict choices."""
        with Vertical(id="save-dialog"):
            if self._conflict_count:
                noun = "file" if self._conflict_count == 1 else "files"
                verb = "exists" if self._conflict_count == 1 else "exist"
                yield Label(
                    f"{self._conflict_count} destination {noun} already {verb}.",
                )
                with Horizontal(id="save-buttons"):
                    yield Button("Overwrite all", variant="primary", id="overwrite")
                    yield Button("Skip existing", id="skip")
                    yield Button("Cancel", id="cancel")
            else:
                yield Label("Save the reordered subtitles?")
                with Horizontal(id="save-buttons"):
                    yield Button("Save", variant="primary", id="save")
                    yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        """Focus the default confirmation choice."""
        default_id = "overwrite" if self._conflict_count else "save"
        self.query_one(f"#{default_id}", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Dismiss with the pressed button's id.

        :param event: The button pressed event.
        """
        button_id = event.button.id
        if button_id in ("save", "overwrite", "skip", "cancel"):
            self.dismiss(button_id)

    def action_cancel(self) -> None:
        """Dismiss as Cancel after the Escape key event finishes."""
        self.dismiss("cancel")


class SpinnerWidget(Static):
    """Small widget animating a Rich spinner."""

    def __init__(self) -> None:
        """Create an animated dots spinner."""
        super().__init__("", id="save-spinner")
        self._spinner = Spinner("dots")

    def on_mount(self) -> None:
        """Start refreshing the spinner at a smooth frame rate."""
        self.set_interval(1 / 30, self._refresh_spinner)
        self._refresh_spinner()

    def _refresh_spinner(self) -> None:
        """Render the spinner's current animation frame."""
        self.update(self._spinner)


class SaveProgressReady(Message):
    """Posted once the save progress modal is mounted and ready to update."""


class SaveProgressScreen(ModalScreen[None]):
    """Modal showing save progress with a spinner, bar, and Cancel button."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel_save", "Cancel", show=False),
    ]

    def __init__(self, total: int, on_cancel: Callable[[], None]) -> None:
        """Store the total work count and cancellation callback.

        :param total: The number of videos to process.
        :param on_cancel: The callback that requests cooperative cancellation.
        """
        super().__init__()
        self._total = total
        self._on_cancel = on_cancel

    def compose(self) -> ComposeResult:
        """Lay out the spinner, label, progress bar, and Cancel button."""
        with Vertical(id="save-progress-dialog"):
            with Horizontal(id="save-progress-header"):
                yield SpinnerWidget()
                yield Label("Saving…", id="save-progress-label")
            yield ProgressBar(
                total=self._total,
                show_eta=False,
                id="save-progress-bar",
            )
            with Horizontal(id="save-progress-buttons"):
                yield Button("Cancel", id="cancel-save")

    def on_mount(self) -> None:
        """Focus Cancel and announce that the progress widgets are ready."""
        self.query_one("#cancel-save", Button).focus()
        self.post_message(SaveProgressReady())

    def show_state(self, state: SaveState) -> None:
        """Render *state* in the progress widgets.

        :param state: The latest save state snapshot.
        """
        if state.cancelling:
            text = "Cancelling after current video…"
        elif state.current is not None:
            text = f"Saving {state.position} of {state.total}: {state.current.path.name}"
        else:
            text = "Saving…"
        self.query_one("#save-progress-label", Label).update(text)
        self.query_one("#save-progress-bar", ProgressBar).update(
            progress=state.processed,
            total=state.total,
        )
        self.query_one("#cancel-save", Button).disabled = state.cancelling

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Request cancellation when Cancel is pressed.

        :param event: The button pressed event.
        """
        if event.button.id == "cancel-save":
            self.action_cancel_save()

    def action_cancel_save(self) -> None:
        """Request cooperative cancellation if it has not already started."""
        if self.query_one("#cancel-save", Button).disabled:
            return
        self._on_cancel()


type SaveErrorChoice = Literal["retry", "skip", "abort"]


class SaveErrorScreen(ModalScreen[SaveErrorChoice]):
    """Modal pausing a failed save run with Retry, Skip, and Cancel choices."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "abort", "Cancel", show=False),
    ]

    def __init__(self, failure: SaveFailure) -> None:
        """Store the failure to display.

        :param failure: The video and error that failed.
        """
        super().__init__()
        self._failure = failure

    def compose(self) -> ComposeResult:
        """Show the failure detail and response buttons."""
        error = self._failure.error
        detail = error.detail if isinstance(error, FFmpegError) else str(error)
        if not detail:
            detail = type(error).__name__
        with Vertical(id="save-error-dialog"):
            yield Label(
                f"Save failed for {self._failure.change.path}: {detail}",
                markup=False,
            )
            with Horizontal(id="save-error-buttons"):
                yield Button("Retry", variant="primary", id="retry")
                yield Button("Skip", id="skip")
                yield Button("Cancel", variant="error", id="cancel")

    def on_mount(self) -> None:
        """Focus Retry so Enter retries the failed video."""
        self.query_one("#retry", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Dismiss with the chosen failure action.

        :param event: The button pressed event.
        """
        choice = event.button.id
        if choice in ("retry", "skip", "cancel"):
            self.dismiss("abort" if choice == "cancel" else choice)

    def action_abort(self) -> None:
        """Dismiss as Cancel and stop the save run."""
        self.dismiss("abort")


class CanceledScreen(ModalScreen[None]):
    """Modal confirming that saving was cancelled."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "ok", "OK", show=False),
    ]

    def compose(self) -> ComposeResult:
        """Show the cancelled message and an OK button."""
        with Vertical(id="canceled-dialog"):
            yield Label("Save cancelled")
            with Horizontal(id="canceled-buttons"):
                yield Button("OK", variant="primary", id="ok")

    def on_mount(self) -> None:
        """Focus OK so Enter dismisses the prompt."""
        self.query_one("#ok", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Dismiss when OK is pressed.

        :param event: The button pressed event.
        """
        if event.button.id == "ok":
            self.dismiss(None)

    def action_ok(self) -> None:
        """Dismiss the prompt."""
        self.dismiss(None)


class SavedScreen(ModalScreen[None]):
    """Modal confirming that the planned output was saved."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "ok", "OK", show=False),
    ]

    def __init__(self, destination_root: Path, skipped: int = 0) -> None:
        """Store the destination root and skipped count shown in the message.

        :param destination_root: The destination root the output was saved to.
        :param skipped: The number of videos skipped by the save run.
        """
        super().__init__()
        self._destination_root = destination_root
        self._skipped = skipped

    def compose(self) -> ComposeResult:
        """Show the saved message and an OK button."""
        message = f"Successfully saved to {self._destination_root}!"
        if self._skipped:
            noun = "video" if self._skipped == 1 else "videos"
            message += f" ({self._skipped} {noun} skipped)"
        with Vertical(id="saved-dialog"):
            yield Label(message)
            with Horizontal(id="saved-buttons"):
                yield Button("OK", variant="primary", id="ok")

    def on_mount(self) -> None:
        """Focus OK so Enter dismisses the prompt."""
        self.query_one("#ok", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Dismiss when OK is pressed.

        :param event: The button pressed event.
        """
        if event.button.id == "ok":
            self.dismiss(None)

    def action_ok(self) -> None:
        """Dismiss the prompt."""
        self.dismiss(None)


class ReorderSubtitlesApp(App[str | None]):
    """TUI for reordering and toggling subtitle tracks."""

    theme: Reactive[str] = Reactive("ansi-dark")

    CSS = """
    #tabs {
        height: 1fr;
    }

    #browse-tab, #changes-tab {
        height: 1fr;
    }

    #main-content {
        height: 1fr;
    }

    #left-panel {
        width: 1fr;
        height: 1fr;
    }

    #video-title {
        height: auto;
    }

    #video-tree {
        height: 1fr;
        border: round $accent;
    }

    #subtitle-title {
        height: auto;
        margin-top: 1;
    }

    #subtitle-content {
        height: 1fr;
    }

    #subtitle-list {
        width: 1fr;
        height: 1fr;
        border: round $accent;
    }

    #subtitle-preview {
        width: 2fr;
        height: 1fr;
        margin-left: 1;
        border: round $accent;
    }

    #selector-status {
        height: auto;
        padding: 1 1;
        color: $text-muted;
    }

    #destination-root {
        height: auto;
        margin-bottom: 1;
    }

    #changes-view {
        height: 1fr;
        border: round $accent;
    }

    ConfirmScreen, SaveChangesScreen, SavedScreen, CanceledScreen,
    SaveProgressScreen, SaveErrorScreen {
        align: center middle;
    }

    #confirm-dialog {
        width: auto;
        height: auto;
        padding: 1 2;
        border: round $accent;
        background: $surface;
    }

    #confirm-buttons {
        height: auto;
        margin-top: 1;
    }

    #confirm-buttons Button {
        margin: 0 1;
    }

    #save-dialog, #saved-dialog, #canceled-dialog, #save-error-dialog {
        width: auto;
        height: auto;
        padding: 1 2;
        border: round $accent;
        background: $surface;
    }

    #save-progress-dialog {
        width: 60;
        height: auto;
        padding: 1 2;
        border: round $accent;
        background: $surface;
    }

    #save-progress-header {
        height: auto;
        margin-bottom: 1;
    }

    #save-spinner {
        width: 2;
        height: 1;
    }

    #save-progress-label {
        width: 1fr;
        height: auto;
        margin-left: 1;
    }

    #save-progress-bar {
        width: 1fr;
    }

    #save-buttons, #saved-buttons, #canceled-buttons,
    #save-error-buttons, #save-progress-buttons {
        height: auto;
        margin-top: 1;
    }

    #save-buttons Button, #saved-buttons Button, #canceled-buttons Button,
    #save-error-buttons Button, #save-progress-buttons Button {
        margin: 0 1;
    }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "request_exit", "Exit"),
        Binding("ctrl+c", "force_exit", "Exit", show=False, priority=True),
        Binding("]", "next_tab", "Next tab"),
        Binding("[", "previous_tab", "Previous tab"),
        Binding("enter", "request_save", "Save", show=False),
        Binding("ctrl+s", "request_save", "Save", show=False),
    ]
    ESCAPE_TO_MINIMIZE = False  # let Escape reach app bindings

    def __init__(
        self,
        browser: VideoBrowser,
        *,
        extractor: SubtitleExtractor = extract_subtitle_text,
        preview_debounce: float = 0.15,
        save_session_factory: Callable[..., SaveSession] = SaveSession,
    ) -> None:
        """Store the video browser, extractor, preview delay, and save factory.

        :param browser: The video browser to display and edit.
        :param extractor: The async callable that extracts subtitle text.
        :param preview_debounce: Seconds to wait before extracting uncached text.
        :param save_session_factory: The callable that builds a save session.
        """
        super().__init__()
        self.browser = browser
        self._save_session_factory = save_session_factory
        self._preview_loader = SubtitlePreviewLoader(
            extractor,
            debounce=preview_debounce,
        )
        self._highlighted_path: Path | None = None
        self._track_memory: dict[Path, int] = {}
        self._current_preview_key: tuple[Path, int] | None = None
        self._browse_focus: Widget | None = None
        self._preview_worker: Worker[None] | None = None
        self._probe_worker: Worker[None] | None = None
        self._probe_queue: asyncio.Queue[Path] = asyncio.Queue()
        self._destination_root = DEFAULT_DESTINATION_ROOT
        self._save_worker: Worker[None] | None = None
        self._save_session: SaveSession | None = None
        self._save_focus: Widget | None = None

    def compose(self) -> ComposeResult:
        """Show the browse and changes tabs and the footer."""
        with TabbedContent(id="tabs"):
            with TabPane("Browse", id="browse-tab"), Horizontal(id="main-content"):
                with Vertical(id="left-panel"):
                    yield Label(
                        "Highlight a video to inspect its subtitle tracks.",
                        id="video-title",
                    )
                    yield VideoTree(self.browser, widget_id="video-tree")
                    yield Label("", id="subtitle-title")
                    yield Vertical(id="subtitle-content")
                yield SubtitlePreview()
            with TabPane("Changes", id="changes-tab"):
                yield DestinationRootInput(self._destination_root)
                yield ChangesView()
        yield Footer()

    def on_mount(self) -> None:
        """Focus the video tree and start the preview and probing workers."""
        self.query_one("#subtitle-content", Vertical).display = False
        self.query_one(ContentTabs).can_focus = False
        self._refresh_changes()
        self._video_tree().focus()
        self._preview_worker = self.run_worker(
            self._preview_loader.run(),
            name="preview",
            group="preview",
        )
        self._probe_worker = self.run_worker(
            self._probe_loop(),
            name="probe",
            group="probe",
        )

    def _video_tree(self) -> VideoTree:
        """Return the video DirectoryTree."""
        return self.query_one("#video-tree", VideoTree)

    def _tabs(self) -> TabbedContent:
        """Return the top-level tab container."""
        return self.query_one("#tabs", TabbedContent)

    def _changes_view(self) -> ChangesView:
        """Return the changes tab's read-only view."""
        return self.query_one("#changes-view", ChangesView)

    def _destination_root_input(self) -> DestinationRootInput:
        """Return the destination root input above the changes view."""
        return self.query_one("#destination-root", DestinationRootInput)

    def _refresh_changes(self) -> None:
        """Render the current committed changes in the changes tab."""
        changes = self.browser.changes(self._destination_root)
        existing = {change.destination for change in changes if change.destination.exists()}
        self._changes_view().show_text(
            format_changes(changes, existing_destinations=existing),
        )

    def on_input_changed(self, event: Input.Changed) -> None:
        """Apply destination root edits live to the changes view.

        :param event: The input changed event.
        """
        if event.input.id != "destination-root":
            return
        self._destination_root = parse_destination_root(event.value)
        self._refresh_changes()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Normalize the destination root input and focus the next widget.

        :param event: The input submitted event.
        """
        if event.input.id != "destination-root":
            return
        normalized = str(self._destination_root)
        if event.value != normalized:
            event.input.value = normalized
        self.screen.focus_next()

    def _switch_tab(self, pane_id: str) -> None:
        """Activate the tab pane named *pane_id*.

        :param pane_id: The ID of the pane to activate.
        """
        tabs = self._tabs()
        if tabs.active == pane_id:
            return
        if pane_id == "changes-tab":
            self._browse_focus = self.focused
        tabs.active = pane_id

    def action_next_tab(self) -> None:
        """Switch to the other top-level tab."""
        self._switch_tab(
            "changes-tab" if self._tabs().active == "browse-tab" else "browse-tab",
        )

    def action_previous_tab(self) -> None:
        """Switch to the other top-level tab."""
        self._switch_tab(
            "changes-tab" if self._tabs().active == "browse-tab" else "browse-tab",
        )

    def on_tabbed_content_tab_activated(
        self,
        event: TabbedContent.TabActivated,
    ) -> None:
        """Refresh and focus the newly activated tab's content.

        :param event: The tab activated event.
        """
        if event.pane.id == "changes-tab":
            self._refresh_changes()
            self.screen.set_focus(None)
        elif event.pane.id == "browse-tab":
            focus = self._browse_focus
            if focus is not None and focus.is_mounted:
                focus.focus()
            else:
                self._video_tree().focus()

    def on_video_tree_loaded(self, event: VideoTreeLoaded) -> None:
        """Queue sequential probes for newly loaded videos.

        :param event: The directory-loaded message.
        """
        for path in event.videos:
            self._probe_queue.put_nowait(path)

    async def _probe_loop(self) -> None:
        """Probe queued videos sequentially and update their tree rows."""
        while True:
            path = await self._probe_queue.get()
            try:
                outcome = await self.browser.probe_video(path)
                self._video_tree().update_video(path, outcome)
            finally:
                self._probe_queue.task_done()

    def _selector(self) -> SubtitleTrackSelector | None:
        """Return the mounted subtitle track selector, if any."""
        return next(iter(self.query(SubtitleTrackSelector)), None)

    async def _clear_selector_content(self) -> None:
        """Remove the selector or status widget from the subtitle area."""
        await self.query_one("#subtitle-content", Vertical).remove_children()

    async def _hide_selector(self) -> None:
        """Hide the subtitle area and clear the highlighted video."""
        self._highlighted_path = None
        self._current_preview_key = None
        self._preview_loader.cancel()
        await self._clear_selector_content()
        self.query_one("#subtitle-content", Vertical).display = False
        self.query_one(SubtitlePreview).clear_preview()
        self.query_one("#subtitle-title", Label).update("")

    async def _show_status(self, path: Path, text: str) -> None:
        """Show an inline status for a highlighted video without tracks.

        :param path: The highlighted video path.
        :param text: The status message to display.
        """
        self._highlighted_path = path
        self._current_preview_key = None
        self._preview_loader.cancel()
        await self._clear_selector_content()
        if self._highlighted_path != path:
            return
        content = self.query_one("#subtitle-content", Vertical)
        content.display = True
        self.query_one("#subtitle-title", Label).update(f"Subtitles — {path.name}")
        self.query_one(SubtitlePreview).clear_preview()
        await content.mount(Label(text, id="selector-status", markup=False))

    async def _show_video_outcome(
        self,
        path: Path,
        outcome: ProbeOutcome,
    ) -> None:
        """Reveal the selector or inline status for *outcome*.

        :param path: The highlighted video path.
        :param outcome: Its probe outcome.
        """
        if self._highlighted_path != path:
            return
        if isinstance(outcome, ProbeFailure):
            await self._show_status(path, f"Probe failed: {outcome.message}")
        elif not outcome.original:
            await self._show_status(path, "No subtitle tracks")
        elif (selector := self._selector()) is not None and selector.path == path:
            return
        else:
            self._highlighted_path = path
            self._current_preview_key = None
            self._preview_loader.cancel()
            await self._clear_selector_content()
            if self._highlighted_path != path:
                return
            content = self.query_one("#subtitle-content", Vertical)
            content.display = True
            self.query_one("#subtitle-title", Label).update(
                f"Subtitles — {outcome.label}  (Space toggle · Ctrl+↑/↓ reorder · Esc back)",
            )
            selector = SubtitleTrackSelector(outcome)
            await content.mount(selector)
            if self._highlighted_path != path:
                return
            highlighted = self._remembered_position(path, outcome)
            if highlighted is None:
                self.query_one(SubtitlePreview).show_placeholder()
            else:
                selector.highlighted = highlighted
                self._show_preview_for_selector(selector, extract=False)

    def _remembered_position(self, path: Path, state: VideoState) -> int | None:
        """Resolve *path*'s remembered track identity to its current position.

        :param path: The highlighted video path.
        :param state: Its committed video state.
        :returns: The track's list position, or ``None`` if there is no memory.
        """
        index = self._track_memory.get(path)
        if index is None:
            return None
        for position, entry in enumerate(state.committed):
            if entry.track.index == index:
                return position
        return None

    def _remember_highlight(self, selector: SubtitleTrackSelector) -> None:
        """Remember *selector*'s highlighted track for the current video.

        :param selector: The focused subtitle track selector.
        """
        if self._highlighted_path is None:
            return
        position = selector.highlighted
        if position is None or not 0 <= position < len(selector.options):
            return
        self._track_memory[self._highlighted_path] = selector.track_at(position).index

    async def _reveal_video(self, path: Path) -> None:
        """Reveal the selector or probing status for a highlighted video.

        :param path: The highlighted video path.
        """
        self._highlighted_path = path
        self._current_preview_key = None
        self._preview_loader.cancel()
        outcome = self.browser.outcome(path)
        if outcome is None:
            await self._show_status(path, "Probing subtitle tracks…")
            self.run_worker(
                self._probe_highlighted(path),
                group="highlight-probe",
                exit_on_error=False,
            )
            return
        await self._show_video_outcome(path, outcome)

    async def _probe_highlighted(self, path: Path) -> None:
        """Probe a highlighted video immediately and update its display.

        :param path: The highlighted video path.
        """
        outcome = await self.browser.probe_video(path)
        self._video_tree().update_video(path, outcome)
        if self._highlighted_path == path:
            await self._show_video_outcome(path, outcome)

    async def on_tree_node_highlighted(
        self,
        event: Tree.NodeHighlighted[DirEntry],
    ) -> None:
        """Reveal the selector for a highlighted video or hide it otherwise.

        :param event: The tree node highlighted event.
        """
        node = event.node
        if node.data is None or node.allow_expand:
            if (
                self._highlighted_path is not None
                or self._selector() is not None
                or self.query("#selector-status")
            ):
                await self._hide_selector()
            return
        path = node.data.path
        if path == self._highlighted_path and (
            self._selector() is not None or self.query("#selector-status")
        ):
            return
        await self._reveal_video(path)

    async def on_directory_tree_file_selected(
        self,
        event: DirectoryTree.FileSelected,
    ) -> None:
        """Focus the selector when a ready video is chosen.

        :param event: The file-selected message containing the video path.
        """
        if self._highlighted_path != event.path:
            await self._reveal_video(event.path)
        outcome = self.browser.outcome(event.path)
        if not isinstance(outcome, VideoState) or not outcome.committed:
            return
        selector = self._selector()
        if selector is not None:
            selector.focus()

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        """Load the highlighted track's preview when the selector gains focus.

        :param event: The descendant focus event.
        """
        widget = event.widget
        if not isinstance(widget, SubtitleTrackSelector) or widget is not self._selector():
            return
        if self._highlighted_path is None:
            return
        if widget.highlighted is None:
            widget.highlighted = 0
        self._remember_highlight(widget)
        self._show_preview_for_selector(widget, extract=True)

    def on_descendant_blur(self, event: events.DescendantBlur) -> None:
        """Cancel extraction and show only the cached preview on blur.

        :param event: The descendant blur event.
        """
        widget = event.widget
        if not isinstance(widget, SubtitleTrackSelector) or widget is not self._selector():
            return
        self._preview_loader.cancel()
        self._current_preview_key = None
        if self._highlighted_path is None:
            return
        if widget.highlighted is None:
            self.query_one(SubtitlePreview).show_placeholder()
        else:
            self._show_preview_for_selector(widget, extract=False)

    def _show_preview_for_selector(
        self,
        selector: SubtitleTrackSelector,
        *,
        extract: bool,
    ) -> None:
        """Show or load the preview for *selector*'s highlighted track.

        :param selector: The subtitle track selector to preview.
        :param extract: Whether uncached text may be extracted.
        """
        path = self._highlighted_path
        if path is None:
            return
        preview = self.query_one(SubtitlePreview)
        position = selector.highlighted
        if position is None:
            self._current_preview_key = None
            preview.show_placeholder()
            return
        track = selector.track_at(position)
        key = (path, track.index)
        self._current_preview_key = key
        label = track_label(track)

        def show_outcome(outcome: SubtitleTextOutcome) -> None:
            self._show_outcome(preview, label, outcome)

        if not extract:
            outcome = self._preview_loader.cached(path, track)
            if outcome is not None:
                self._show_outcome(preview, label, outcome)
            else:
                preview.show_placeholder(label)
            return
        outcome = self._preview_loader.request(path, track, show_outcome)
        if outcome is not None:
            self._show_outcome(preview, label, outcome)
        else:
            preview.show_loading(label)

    def on_track_highlighted(self, event: TrackHighlighted) -> None:
        """Remember the track and update its preview or cached placeholder.

        :param event: The track highlighted event.
        """
        path = self._highlighted_path
        selector = self._selector()
        if path is None or selector is None:
            return
        key = (path, event.track.index)
        if selector.has_focus:
            self._track_memory[path] = event.track.index
            if self._current_preview_key == key:
                return
            self._show_preview_for_selector(selector, extract=True)
            return
        if self._current_preview_key == key:
            return
        self._show_preview_for_selector(selector, extract=False)

    def on_track_toggled(self, event: TrackToggled) -> None:
        """Toggle and immediately commit the requested track.

        :param event: The track toggled event.
        """
        path = self._highlighted_path
        selector = self._selector()
        if path is None or selector is None:
            return
        outcome = self.browser.outcome(path)
        if not isinstance(outcome, VideoState):
            return
        updated = self.browser.toggle_track(path, event.position)
        self._track_memory[path] = updated.committed[event.position].track.index
        selector.show_state(updated, event.position)
        self._after_edit(updated)

    def on_track_moved(self, event: TrackMoved) -> None:
        """Move and immediately commit the requested track.

        :param event: The track moved event.
        """
        path = self._highlighted_path
        selector = self._selector()
        if path is None or selector is None:
            return
        outcome = self.browser.outcome(path)
        if not isinstance(outcome, VideoState):
            return
        track = outcome.committed[event.position].track
        updated = self.browser.move_track(path, event.position, event.delta)
        if updated is outcome:
            return
        highlighted = next(
            position
            for position, entry in enumerate(updated.committed)
            if entry.track.index == track.index
        )
        self._track_memory[path] = track.index
        selector.show_state(updated, highlighted)
        self._after_edit(updated)

    def _after_edit(self, updated: VideoState) -> None:
        """Refresh the tree marker and Changes tab after an auto-commit.

        :param updated: The updated video state.
        """
        self._video_tree().update_video(updated.path, updated)
        self._refresh_changes()

    def on_track_selector_left(self, _event: TrackSelectorLeft) -> None:
        """Return focus to the video tree when leaving the selector.

        :param _event: The selector-left message.
        """
        self._video_tree().focus()

    @staticmethod
    def _show_outcome(
        preview: SubtitlePreview,
        label: str,
        outcome: SubtitleTextOutcome,
    ) -> None:
        """Render *outcome* in *preview*.

        :param preview: The preview pane to update.
        :param label: The display label of the subtitle track.
        :param outcome: The loaded or unavailable outcome.
        """
        if isinstance(outcome, SubtitleTextLoaded):
            preview.show_text(label, outcome.text)
        else:
            preview.show_unavailable(label, outcome.reason)

    def action_request_save(self) -> None:
        """Request saving when the Changes tab has no focused widget."""
        if self._tabs().active != "changes-tab":
            return
        if isinstance(self.screen, ModalScreen):
            return
        self.post_message(SaveRequested())

    def on_save_requested(self, _event: SaveRequested) -> None:
        """Prompt to save the committed changes, or notify when none exist.

        :param _event: The save requested message.
        """
        self._destination_root = parse_destination_root(
            self._destination_root_input().value,
        )
        self._refresh_changes()
        if not self.browser.has_changes:
            self.notify("No changes to save")
            return
        conflicts = sum(
            change.destination.exists() for change in self.browser.changes(self._destination_root)
        )
        if self.focused is None:
            self._changes_view().focus()
        self._save_focus = self.focused
        self.push_screen(
            SaveChangesScreen(conflicts),
            self._handle_save_confirm,
        )

    def _handle_save_confirm(self, result: SaveChoice | None) -> None:
        """Start saving on confirmation or return to Changes on Cancel.

        :param result: The selected modal action, or ``None`` if dismissed.
        """
        if result not in ("save", "overwrite", "skip"):
            return
        session = self._save_session_factory(
            self.browser.changes(self._destination_root),
            overwrite_existing=result != "skip",
        )
        if session.work_total == 0:
            self.notify("No files to save")
            return
        self._save_session = session
        self.push_screen(
            SaveProgressScreen(session.work_total, session.request_cancel),
        )

    def on_save_progress_ready(self, _event: SaveProgressReady) -> None:
        """Start the save worker once the progress modal is mounted.

        :param _event: The progress-ready message.
        """
        session = self._save_session
        if session is None:
            return
        self._save_worker = self.run_worker(
            self._run_save(session),
            name="save",
            group="save",
        )

    async def _run_save(self, session: SaveSession) -> None:
        """Run the save session and present its final screen.

        :param session: The save session to run.
        """
        outcome = await session.run(self._on_save_state)
        await self._finish_save(session, outcome)

    def _on_save_state(self, state: SaveState) -> None:
        """Render a save state snapshot and open the error modal on failure.

        :param state: The latest save state snapshot.
        """
        if isinstance(self.screen, SaveProgressScreen):
            self.screen.show_state(state)
        if state.failure is not None and not isinstance(self.screen, SaveErrorScreen):
            self.push_screen(
                SaveErrorScreen(state.failure),
                self._handle_save_error,
            )

    def _handle_save_error(self, decision: SaveErrorChoice | None) -> None:
        """Forward the failure modal choice to the save session.

        :param decision: The selected failure action, or ``None`` if dismissed.
        """
        session = self._save_session
        if session is None:
            return
        if decision == "retry":
            session.retry()
        elif decision == "skip":
            session.skip()
        else:
            session.abort()

    async def _finish_save(
        self,
        session: SaveSession,
        outcome: SaveOutcome,
    ) -> None:
        """Replace the progress modal with the outcome screen.

        :param session: The finished save session.
        :param outcome: The session's final outcome.
        """
        if isinstance(self.screen, SaveErrorScreen):
            await self.pop_screen()
        if isinstance(self.screen, SaveProgressScreen):
            await self.pop_screen()
        if outcome is SaveOutcome.COMPLETED:
            self.push_screen(
                SavedScreen(self._destination_root, session.state.skipped),
                self._handle_saved,
            )
        elif outcome is SaveOutcome.CANCELLED:
            self.push_screen(CanceledScreen(), self._handle_canceled)
        else:
            self._restore_changes_after_save()

    def _restore_changes_after_save(self) -> None:
        """Return to the Changes tab and restore the pre-save focus."""
        self._tabs().active = "changes-tab"
        focus = self._save_focus
        if focus is not None and focus.is_mounted:
            focus.focus()
        else:
            self._changes_view().focus()

    def _handle_saved(self, _result: None) -> None:
        """Exit after acknowledging the success prompt.

        :param _result: The dismissed modal result.
        """
        self.exit(None)

    def _handle_canceled(self, _result: None) -> None:
        """Return to the Changes tab after acknowledging cancellation.

        :param _result: The dismissed modal result.
        """
        self._restore_changes_after_save()

    async def on_unmount(self) -> None:
        """Cancel in-flight preview, probe, and save work and wait for cleanup."""
        if self._save_worker is not None:
            if not self._save_worker.is_cancelled:
                self._save_worker.cancel()
            with contextlib.suppress(WorkerCancelled):
                await self._save_worker.wait()
        if self._probe_worker is not None:
            if not self._probe_worker.is_cancelled:
                self._probe_worker.cancel()
            with contextlib.suppress(WorkerCancelled):
                await self._probe_worker.wait()
        if self._preview_worker is not None:
            if not self._preview_worker.is_cancelled:
                self._preview_worker.cancel()
            with contextlib.suppress(WorkerCancelled):
                await self._preview_worker.wait()
        else:
            self._preview_loader.cancel()

    def action_force_exit(self) -> None:
        """Exit immediately, or cancel saving when progress is active."""
        if isinstance(self.screen, SaveProgressScreen):
            self.screen.action_cancel_save()
            return
        if isinstance(self.screen, SaveErrorScreen):
            self.screen.dismiss("abort")
            return
        self.exit(None)

    async def action_request_exit(self) -> None:
        """Prompt to save when there are changes, else exit immediately."""
        if isinstance(self.screen, SaveProgressScreen):
            self.screen.action_cancel_save()
            return
        if isinstance(self.screen, SaveErrorScreen):
            self.screen.dismiss("abort")
            return
        if isinstance(self.screen, ConfirmScreen):
            self.screen.dismiss("cancel")
            return
        if self._tabs().active == "changes-tab":
            if isinstance(self.focused, DestinationRootInput):
                self.screen.set_focus(None)
                return
            self._switch_tab("browse-tab")
            return
        if not self.browser.has_changes:
            self.exit(None)
            return
        self.push_screen(ConfirmScreen(), self._handle_confirm)

    def _handle_confirm(
        self,
        result: Literal["discard", "cancel"] | None,
    ) -> None:
        """Act on the discard prompt choice.

        :param result: The selected modal action, or ``None`` if dismissed.
        """
        if result == "discard":
            self.exit(None)
        else:
            self._video_tree().focus()
