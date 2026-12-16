"""Textual widgets, modal, and app for subtitle reordering."""

from __future__ import annotations

from typing import ClassVar, Literal

from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Container, Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widgets import Button, Footer, Label, SelectionList
from textual.widgets.selection_list import Selection

from ._core import (
    SubtitleDraft,
    TrackEntry,
    VideoState,
    build_save_summary,
    video_prompt,
)


class VideoList(SelectionList[str]):
    """Video picker without checkboxes; Enter opens the highlighted video."""

    # SelectionList inherits OptionList's Enter -> "select" toggle, so override
    # Enter (and Space here) via BINDINGS to keep them from toggling.
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "choose", "Edit subtitles"),
        Binding("space", "noop", show=False),
    ]

    class Chosen(Message):
        """Posted when the user presses Enter on a video."""

        def __init__(self, path: str) -> None:
            """Store the chosen video's path.

            :param path: The string path of the chosen video.
            """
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

    class Committed(Message):
        """Posted with the final ordered entries when Enter is pressed."""

        def __init__(self, entries: tuple[TrackEntry, ...]) -> None:
            """Store the committed entries.

            :param entries: The final ordered track entries.
            """
            super().__init__()
            self.entries = entries

    class Cancelled(Message):
        """Posted when Escape reverts the edit."""

    def __init__(self, draft: SubtitleDraft, video_label: str) -> None:
        """Build the list from the draft of a video.

        :param draft: The subtitle draft to display.
        :param video_label: The label of the video being edited.
        """
        self.draft = draft
        self.video_label = video_label
        super().__init__(
            *[
                Selection(entry.track.label(), entry.track.index, entry.checked)
                for entry in self.draft.entries
            ],
            id="subtitle-list",
        )

    def _rebuild(self, highlight: int) -> None:
        """Rebuild options from the draft and restore the highlight.

        :param highlight: The option index to highlight after rebuilding.
        """
        # clear_options()/add_options() loses widget state; Selection's
        # initial_state restores checked state, so restore only the highlight.
        self.clear_options()
        self.add_options(
            [
                Selection(entry.track.label(), entry.track.index, entry.checked)
                for entry in self.draft.entries
            ],
        )
        self.highlighted = highlight

    def _move(self, delta: int) -> None:
        """Swap the highlighted entry with its neighbour, clamped at ends.

        :param delta: The number of positions to move the highlighted entry.
        """
        index = self.highlighted
        if index is None:
            return
        target = index + delta
        if not 0 <= target < len(self.draft.entries):
            return
        self.draft = self.draft.move(index, delta)
        self._rebuild(target)

    def action_toggle_track(self) -> None:
        """Toggle the highlighted track."""
        index = self.highlighted
        if index is None:
            return
        self.draft = self.draft.toggle(index)
        self._rebuild(index)

    def action_move_up(self) -> None:
        """Move the highlighted track up one position."""
        self._move(-1)

    def action_move_down(self) -> None:
        """Move the highlighted track down one position."""
        self._move(1)

    def action_commit(self) -> None:
        """Tell the app to remember the current draft."""
        self.post_message(self.Committed(self.draft.entries))

    def action_cancel(self) -> None:
        """Tell the app to discard this edit."""
        self.post_message(self.Cancelled())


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
        Binding("ctrl+c", "force_exit", "Exit", show=False, priority=True),
    ]
    ESCAPE_TO_MINIMIZE = False  # let Escape reach app bindings

    def __init__(self, videos: list[VideoState]) -> None:
        """Store the video states to edit.

        :param videos: The video states to display and edit.
        """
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
            *[Selection(video_prompt(video), str(video.path)) for video in self.videos],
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
        """Update one video row's prompt after its state changes.

        :param video: The updated video state.
        """
        video_list = self._video_list()
        for index in range(len(video_list.options)):
            selection = video_list.get_option_at_index(index)
            if selection.value == str(video.path):
                video_list.replace_option_prompt_at_index(
                    index,
                    video_prompt(video),
                )
                break

    def _close_subtitle_list(self) -> None:
        """Remove the subtitle editor and clear the editing state."""
        panel = self.query_one("#subtitle-panel", Container)
        panel.remove_children()
        self.query_one("#subtitle-title", Label).update("")
        self._editing = None

    def on_video_list_chosen(self, event: VideoList.Chosen) -> None:
        """Open the subtitle editor for the chosen video.

        :param event: The message containing the chosen video's path.
        """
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
        subtitle_list = SubtitleList(SubtitleDraft(video.committed), video.label)
        panel.mount(subtitle_list)
        subtitle_list.highlighted = 0
        subtitle_list.focus()

    def on_subtitle_list_committed(self, event: SubtitleList.Committed) -> None:
        """Remember the edited state for the current video.

        :param event: The message containing the committed track entries.
        """
        if self._editing is None:
            return
        video = self._editing
        updated = video.with_committed(event.entries)
        self._by_path[str(updated.path)] = updated
        for index, existing in enumerate(self.videos):
            if existing.path == updated.path:
                self.videos[index] = updated
                break
        self._refresh_video_prompt(updated)
        self._close_subtitle_list()
        self._video_list().focus()

    def on_subtitle_list_cancelled(self, _event: SubtitleList.Cancelled) -> None:
        """Discard the edit and return to the video list.

        :param _event: The cancellation message.
        """
        self._close_subtitle_list()
        self._video_list().focus()

    def _has_changes(self) -> bool:
        """Whether any video's committed state differs from the original."""
        return any(video.changed for video in self.videos)

    def action_force_exit(self) -> None:
        """Exit immediately, discarding all changes."""
        self.exit(None)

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
        self,
        result: Literal["save", "discard", "cancel"] | None,
    ) -> None:
        """Act on the modal choice.

        :param result: The selected modal action, or ``None`` if dismissed.
        """
        if result == "save":
            self.exit(build_save_summary(self.videos))
        elif result == "discard":
            self.exit(None)
        else:
            self._video_list().focus()
