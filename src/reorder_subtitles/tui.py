"""Textual widgets, modal, and app for subtitle reordering."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import ClassVar, Literal

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import Reactive
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widgets import Button, Footer, Label, SelectionList, TextArea
from textual.widgets.selection_list import Selection
from textual.worker import Worker, WorkerCancelled

from ._browser import (
    ProbeFailure,
    VideoBrowser,
    VideoState,
    track_label,
    video_row_prompt,
)
from ._editor import SubtitleDraft
from ._ffmpeg import extract_subtitle_text
from ._ffprobe import Track
from ._preview import (
    SubtitleExtractor,
    SubtitlePreviewLoader,
    SubtitleTextLoaded,
    SubtitleTextOutcome,
)


class VideoListChosen(Message):
    """Posted when the user presses Enter on a video."""

    def __init__(self, path: Path) -> None:
        """Store the chosen video's path.

        :param path: The path of the chosen video.
        """
        super().__init__()
        self.path = path


class VideoList(SelectionList[Path]):
    """Video picker without checkboxes; Enter opens the highlighted video."""

    # SelectionList inherits OptionList's Enter -> "select" toggle, so override
    # Enter (and Space here) via BINDINGS to keep them from toggling.
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "choose", "Edit subtitles"),
        Binding("space", "noop", show=False),
    ]

    def action_choose(self) -> None:
        """Post VideoListChosen for the highlighted option."""
        index = self.highlighted
        if index is None:
            return
        option = self.get_option_at_index(index)
        self.post_message(VideoListChosen(option.value))

    def action_noop(self) -> None:
        """Ignore Space on the video list."""

    def _get_left_gutter_width(self) -> int:
        """Hide the selection checkbox gutter.

        :returns: Always zero.
        """
        return 0

    def render_line(self, y: int) -> Strip:
        """Render like OptionList, omitting SelectionList's checkbox.

        :param y: The row index to render.
        :returns: The rendered line strip.
        """
        return super(SelectionList, self).render_line(y)


class SubtitleListCommitted(Message):
    """Posted when Enter confirms the current draft."""


class SubtitleListCancelled(Message):
    """Posted when Escape reverts the edit."""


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


class SubtitleList(SelectionList[int]):
    """Subtitle editor for one video: toggle, reorder, commit, or revert."""

    # Override Enter so it commits instead of SelectionList's inherited toggle.
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("space", "toggle_track", "Toggle"),
        Binding("ctrl+up", "move_up", "Move Up"),
        Binding("ctrl+down", "move_down", "Move Down"),
        Binding("enter", "commit", "Confirm"),
        Binding("escape", "cancel", "Revert"),
    ]

    def __init__(self, draft: SubtitleDraft) -> None:
        """Build the list from the draft of a video.

        :param draft: The subtitle draft to display.
        """
        self._draft = draft
        super().__init__(
            *[
                Selection(track_label(entry.track), entry.track.index, entry.checked)
                for entry in self._draft.entries
            ],
            id="subtitle-list",
        )

    def watch_highlighted(self, highlighted: int | None) -> None:
        """Post TrackHighlighted when the highlighted option changes.

        :param highlighted: The newly highlighted option index, if any.
        """
        super().watch_highlighted(highlighted)
        if highlighted is None or not 0 <= highlighted < len(self._draft.entries):
            return
        self.post_message(
            TrackHighlighted(self._draft.entries[highlighted].track),
        )

    def on_mouse_move(self, event: events.MouseMove) -> None:
        """Highlight the subtitle track under the pointer.

        :param event: The mouse move event.
        """
        hovered = event.style.meta.get("option")
        if isinstance(hovered, int) and 0 <= hovered < len(self.options):
            self.highlighted = hovered

    def show_draft(self, draft: SubtitleDraft, highlighted: int) -> None:
        """Render *draft* and highlight *highlighted*.

        :param draft: The subtitle draft to display.
        :param highlighted: The option index to highlight after rebuilding.
        """
        # clear_options()/add_options() loses widget state; Selection's
        # initial_state restores checked state, so restore only the highlight.
        self._draft = draft
        self.clear_options()
        self.add_options(
            [
                Selection(track_label(entry.track), entry.track.index, entry.checked)
                for entry in self._draft.entries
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

    def action_commit(self) -> None:
        """Tell the app to commit the current draft."""
        self.post_message(SubtitleListCommitted())

    def action_cancel(self) -> None:
        """Tell the app to discard this edit."""
        self.post_message(SubtitleListCancelled())


class ConfirmScreen(ModalScreen[Literal["save", "discard", "cancel"]]):
    """Modal asking whether to save, discard, or cancel exiting."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False),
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
        """Dismiss with the pressed button's id.

        :param event: The button pressed event.
        """
        button_id = event.button.id
        if button_id in ("save", "discard", "cancel"):
            self.dismiss(button_id)

    def action_cancel(self) -> None:
        """Dismiss as Cancel."""
        self.dismiss("cancel")


class ReorderSubtitlesApp(App[str | None]):
    """TUI for reordering and toggling subtitle tracks."""

    theme: Reactive[str] = Reactive("ansi-dark")

    CSS = """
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

    #video-list {
        height: 1fr;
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
        border: solid $accent;
    }

    #subtitle-preview {
        width: 2fr;
        height: 1fr;
        margin-left: 1;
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
        Binding("ctrl+c", "force_exit", "Exit", show=False, priority=True),
    ]
    ESCAPE_TO_MINIMIZE = False  # let Escape reach app bindings

    def __init__(
        self,
        browser: VideoBrowser,
        *,
        extractor: SubtitleExtractor = extract_subtitle_text,
        preview_debounce: float = 0.15,
    ) -> None:
        """Store the video browser, extractor, and preview debounce delay.

        :param browser: The video browser to display and edit.
        :param extractor: The async callable that extracts subtitle text.
        :param preview_debounce: Seconds to wait before extracting uncached text.
        """
        super().__init__()
        self.browser = browser
        self._preview_loader = SubtitlePreviewLoader(
            extractor,
            debounce=preview_debounce,
        )
        self._draft: SubtitleDraft | None = None
        self._preview_worker: Worker[None] | None = None

    def compose(self) -> ComposeResult:
        """Show the video and subtitle lists on the left, preview on the right, and footer."""
        with Horizontal(id="main-content"):
            with Vertical(id="left-panel"):
                yield Label(
                    "Select a video and press Enter to edit its subtitle tracks.",
                    id="video-title",
                )
                listing = self.browser.list_directory(self.browser.root)
                yield VideoList(
                    *[
                        Selection(
                            video_row_prompt(path, self.browser.outcome(path)),
                            path,
                        )
                        for path in listing.videos
                    ],
                    id="video-list",
                )
                yield Label("", id="subtitle-title")
                yield Vertical(id="subtitle-content")
            yield SubtitlePreview()
        yield Footer()

    def on_mount(self) -> None:
        """Focus the video list, highlight the first video, and start the preview worker."""
        self.query_one("#subtitle-content", Vertical).display = False
        video_list = self.query_one("#video-list", VideoList)
        if video_list.options:
            video_list.highlighted = 0
        video_list.focus()
        self._preview_worker = self.run_worker(
            self._preview_loader.run(),
            name="preview",
            group="preview",
        )

    def _video_list(self) -> VideoList:
        """Return the video SelectionList."""
        return self.query_one("#video-list", VideoList)

    def _subtitle_list(self) -> SubtitleList:
        """Return the subtitle list."""
        return self.query_one(SubtitleList)

    async def _close_editor(self) -> None:
        """Remove the subtitle editor and clear the editing state."""
        self._preview_loader.cancel()
        if subtitle_list := list(self.query(SubtitleList)):
            await subtitle_list[0].remove()
        self.query_one("#subtitle-content", Vertical).display = False
        self.query_one(SubtitlePreview).clear_preview()
        self.query_one("#subtitle-title", Label).update("")
        self._draft = None

    async def on_video_list_chosen(self, event: VideoListChosen) -> None:
        """Open the subtitle editor for the chosen video.

        :param event: The message containing the chosen video's path.
        """
        outcome = self.browser.outcome(event.path)
        if isinstance(outcome, ProbeFailure):
            self.notify(
                f"{event.path.name} could not be probed: {outcome.message}",
                severity="error",
            )
            return
        if not isinstance(outcome, VideoState):
            return
        if not outcome.committed:
            self.notify(f"{outcome.label} has no subtitle tracks", severity="warning")
            return
        await self._close_editor()
        draft = SubtitleDraft(outcome.path, outcome.committed)
        self._draft = draft
        self.query_one("#subtitle-title", Label).update(
            f"Subtitles — {outcome.label}  "
            "(Space toggle · Ctrl+↑/↓ reorder · Enter confirm · Esc revert)",
        )
        content = self.query_one("#subtitle-content", Vertical)
        content.display = True
        subtitle_list = SubtitleList(draft)
        content.mount(subtitle_list)
        subtitle_list.highlighted = 0
        subtitle_list.focus()

    def on_track_highlighted(self, event: TrackHighlighted) -> None:
        """Load and display the highlighted track's subtitle text.

        :param event: The track highlighted event.
        """
        if self._draft is None:
            return
        preview = self.query_one(SubtitlePreview)
        label = track_label(event.track)

        def show_outcome(outcome: SubtitleTextOutcome) -> None:
            self._show_outcome(preview, label, outcome)

        outcome = self._preview_loader.request(self._draft.path, event.track, show_outcome)
        if outcome is not None:
            self._show_outcome(preview, label, outcome)
            return
        preview.show_loading(label)

    def on_track_toggled(self, event: TrackToggled) -> None:
        """Toggle the requested track in the current draft.

        :param event: The track toggled event.
        """
        if self._draft is None:
            return
        self._draft = self._draft.toggle(event.position)
        self._subtitle_list().show_draft(self._draft, event.position)

    def on_track_moved(self, event: TrackMoved) -> None:
        """Move the requested track in the current draft.

        :param event: The track moved event.
        """
        if self._draft is None:
            return
        entry = self._draft.entries[event.position]
        self._draft = self._draft.move(event.position, event.delta)
        highlighted = self._draft.entries.index(entry)
        self._subtitle_list().show_draft(self._draft, highlighted)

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

    async def on_subtitle_list_committed(self, _event: SubtitleListCommitted) -> None:
        """Remember the edited state for the current video.

        :param _event: The commit message.
        """
        if self._draft is None:
            return
        updated = self.browser.commit(self._draft.path, self._draft.entries)
        video_list = self._video_list()
        index = next(
            index
            for index in range(len(video_list.options))
            if video_list.get_option_at_index(index).value == updated.path
        )
        video_list.replace_option_prompt_at_index(
            index,
            video_row_prompt(updated.path, updated),
        )
        await self._close_editor()
        video_list.focus()

    async def on_subtitle_list_cancelled(self, _event: SubtitleListCancelled) -> None:
        """Discard the edit and return to the video list.

        :param _event: The cancellation message.
        """
        await self._close_editor()
        self._video_list().focus()

    async def on_unmount(self) -> None:
        """Cancel any in-flight preview load and wait for cleanup on exit."""
        if self._preview_worker is not None:
            if not self._preview_worker.is_cancelled:
                self._preview_worker.cancel()
            with contextlib.suppress(WorkerCancelled):
                await self._preview_worker.wait()
        else:
            self._preview_loader.cancel()

    def action_force_exit(self) -> None:
        """Exit immediately, discarding all changes."""
        self.exit(None)

    async def action_request_exit(self) -> None:
        """Prompt to save when there are changes, else exit immediately."""
        if isinstance(self.screen, ConfirmScreen):
            self.screen.dismiss("cancel")
            return
        if self._draft is not None:
            await self._close_editor()
            self._video_list().focus()
        if not self.browser.has_changes:
            self.exit(None)
            return
        self.push_screen(ConfirmScreen(), self._handle_confirm)

    def _handle_confirm(
        self,
        result: Literal["save", "discard", "cancel"] | None,
    ) -> None:
        """Act on the modal choice.

        :param result: The selected modal action, or ``None`` if dismissed.
        """
        if result == "save":
            self.exit(self.browser.save_summary())
        elif result == "discard":
            self.exit(None)
        else:
            self._video_list().focus()
