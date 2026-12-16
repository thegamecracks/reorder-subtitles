"""Textual widgets, modal, and app for subtitle reordering."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Literal

import anyio
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Container, Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widgets import Button, Footer, Label, SelectionList, TextArea
from textual.widgets.selection_list import Selection
from textual.worker import Worker, WorkerCancelled

from ._core import (
    SubtitleDraft,
    TrackEntry,
    VideoCollection,
    track_label,
    video_prompt,
)
from ._ffmpeg import extract_subtitle_text
from ._ffprobe import Track
from ._preview import (
    SubtitleExtractor,
    SubtitleTextCache,
    SubtitleTextLoaded,
    SubtitleTextOutcome,
    SubtitleTextUnavailable,
)


@dataclass(frozen=True)
class _PreviewRequest:
    """One pending subtitle preview extraction."""

    path: Path
    track: Track
    label: str
    generation: int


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
    """Posted with the final ordered entries when Enter is pressed."""

    def __init__(self, entries: tuple[TrackEntry, ...]) -> None:
        """Store the committed entries.

        :param entries: The final ordered track entries.
        """
        super().__init__()
        self.entries = entries


class SubtitleListCancelled(Message):
    """Posted when Escape reverts the edit."""


class TrackHighlighted(Message):
    """Posted when the highlighted subtitle track changes."""

    def __init__(self, track_index: int) -> None:
        """Store the highlighted track's stream index.

        :param track_index: The stream index of the highlighted subtitle track.
        """
        super().__init__()
        self.track_index = track_index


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

    def __init__(self, draft: SubtitleDraft, video_label: str) -> None:
        """Build the list from the draft of a video.

        :param draft: The subtitle draft to display.
        :param video_label: The label of the video being edited.
        """
        self.draft = draft
        self.video_label = video_label
        super().__init__(
            *[
                Selection(track_label(entry.track), entry.track.index, entry.checked)
                for entry in self.draft.entries
            ],
            id="subtitle-list",
        )

    def watch_highlighted(self, highlighted: int | None) -> None:
        """Post TrackHighlighted when the highlighted option changes.

        :param highlighted: The newly highlighted option index, if any.
        """
        super().watch_highlighted(highlighted)
        if highlighted is None or not 0 <= highlighted < len(self.draft.entries):
            return
        self.post_message(
            TrackHighlighted(self.draft.entries[highlighted].track.index),
        )

    def on_mouse_move(self, event: events.MouseMove) -> None:
        """Highlight the subtitle track under the pointer.

        :param event: The mouse move event.
        """
        hovered = event.style.meta.get("option")
        if isinstance(hovered, int) and 0 <= hovered < len(self.options):
            self.highlighted = hovered

    def _rebuild(self, highlight: int) -> None:
        """Rebuild options from the draft and restore the highlight.

        :param highlight: The option index to highlight after rebuilding.
        """
        # clear_options()/add_options() loses widget state; Selection's
        # initial_state restores checked state, so restore only the highlight.
        self.clear_options()
        self.add_options(
            [
                Selection(track_label(entry.track), entry.track.index, entry.checked)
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
        self.post_message(SubtitleListCommitted(self.draft.entries))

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
        height: 1fr;
    }

    #subtitle-content {
        height: 1fr;
    }

    #subtitle-list {
        width: 1fr;
        height: auto;
        max-height: 12;
        border: solid $accent;
    }

    #subtitle-preview {
        width: 1fr;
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
        videos: VideoCollection,
        *,
        extractor: SubtitleExtractor = extract_subtitle_text,
        preview_debounce: float = 0.15,
    ) -> None:
        """Store the video collection, extractor, and preview debounce delay.

        :param videos: The video collection to display and edit.
        :param extractor: The async callable that extracts subtitle text.
        :param preview_debounce: Seconds to wait before extracting uncached text.
        """
        super().__init__()
        self.collection = videos
        self._subtitle_text_cache = SubtitleTextCache(extractor)
        self._preview_debounce = preview_debounce
        self._editing_path: Path | None = None
        self._preview_generation = 0
        self._preview_wakeup = anyio.Event()
        self._preview_request: _PreviewRequest | None = None
        self._preview_scope: anyio.CancelScope | None = None
        self._preview_stopping = False
        self._preview_worker: Worker[None] | None = None

    def compose(self) -> ComposeResult:
        """Show the video list, subtitle panel placeholder, and footer."""
        yield Label(
            "Select a video and press Enter to edit its subtitle tracks.",
            id="video-title",
        )
        yield VideoList(
            *[Selection(video_prompt(video), video.path) for video in self.collection],
            id="video-list",
        )
        yield Label("", id="subtitle-title")
        with Container(id="subtitle-panel"), Horizontal(id="subtitle-content"):
            yield SubtitlePreview()
        yield Footer()

    def on_mount(self) -> None:
        """Focus the video list, highlight the first video, and start the preview worker."""
        self.query_one("#subtitle-content", Horizontal).display = False
        video_list = self.query_one("#video-list", VideoList)
        if self.collection:
            video_list.highlighted = 0
        video_list.focus()
        self._preview_worker = self.run_worker(
            self._run_preview_worker(),
            name="preview",
            group="preview",
        )

    def _video_list(self) -> VideoList:
        """Return the video SelectionList."""
        return self.query_one("#video-list", VideoList)

    def _cancel_preview_load(self) -> int:
        """Cancel any pending preview load and return the new generation.

        :returns: The incremented preview generation token.
        """
        self._preview_generation += 1
        self._preview_request = None
        if self._preview_scope is not None:
            self._preview_scope.cancel()
        return self._preview_generation

    async def _close_subtitle_list(self) -> None:
        """Remove the subtitle editor and clear the editing state."""
        self._cancel_preview_load()
        if subtitle_list := list(self.query(SubtitleList)):
            await subtitle_list[0].remove()
        self.query_one("#subtitle-content", Horizontal).display = False
        self.query_one(SubtitlePreview).clear_preview()
        self.query_one("#subtitle-title", Label).update("")
        self._editing_path = None

    async def on_video_list_chosen(self, event: VideoListChosen) -> None:
        """Open the subtitle editor for the chosen video.

        :param event: The message containing the chosen video's path.
        """
        video = self.collection.get(event.path)
        if not video.committed:
            self.notify(f"{video.label} has no subtitle tracks", severity="warning")
            return
        await self._close_subtitle_list()
        self._editing_path = video.path
        self.query_one("#subtitle-title", Label).update(
            f"Subtitles — {video.label}  "
            "(Space toggle · Ctrl+↑/↓ reorder · Enter confirm · Esc revert)",
        )
        content = self.query_one("#subtitle-content", Horizontal)
        preview = self.query_one(SubtitlePreview)
        content.display = True
        subtitle_list = SubtitleList(SubtitleDraft(video.committed), video.label)
        content.mount(subtitle_list, before=preview)
        subtitle_list.highlighted = 0
        subtitle_list.focus()

    def on_track_highlighted(self, event: TrackHighlighted) -> None:
        """Load and display the highlighted track's subtitle text.

        :param event: The track highlighted event.
        """
        if self._editing_path is None:
            return
        video = self.collection.get(self._editing_path)
        track = next(
            (entry.track for entry in video.committed if entry.track.index == event.track_index),
            None,
        )
        if track is None:
            return
        generation = self._cancel_preview_load()
        preview = self.query_one(SubtitlePreview)
        label = track_label(track)
        if (outcome := self._subtitle_text_cache.get(video.path, track)) is not None:
            self._show_outcome(preview, label, outcome)
            return
        preview.show_loading(label)
        self._preview_request = _PreviewRequest(
            path=video.path,
            track=track,
            label=label,
            generation=generation,
        )
        self._preview_wakeup.set()

    async def _run_preview_worker(self) -> None:
        """Extract requested tracks one at a time until the app unmounts."""
        while not self._preview_stopping:
            await self._preview_wakeup.wait()
            self._preview_wakeup = anyio.Event()
            request = self._preview_request
            self._preview_request = None
            if request is None:
                continue
            with anyio.CancelScope() as scope:
                self._preview_scope = scope
                try:
                    await self._load_preview(request)
                except Exception as error:  # noqa: BLE001 - keep the worker alive
                    self._show_unexpected_error(request, error)
                finally:
                    if self._preview_scope is scope:
                        self._preview_scope = None

    async def _load_preview(self, request: _PreviewRequest) -> None:
        """Extract the requested track's text and show it if still current.

        :param request: The preview request to process.
        """
        if request.generation != self._preview_generation:
            return
        if self._preview_debounce > 0:
            await anyio.sleep(self._preview_debounce)
        if request.generation != self._preview_generation:
            return
        outcome = await self._subtitle_text_cache.load(request.path, request.track)
        if request.generation != self._preview_generation or self._editing_path != request.path:
            return
        self._show_outcome(self.query_one(SubtitlePreview), request.label, outcome)

    def _show_unexpected_error(
        self,
        request: _PreviewRequest,
        error: Exception,
    ) -> None:
        """Show an unexpected extraction error if *request* is still current.

        :param request: The preview request that failed.
        :param error: The unexpected error raised during extraction.
        """
        if request.generation != self._preview_generation or self._editing_path != request.path:
            return
        detail = str(error) or type(error).__name__
        outcome = SubtitleTextUnavailable(f"unexpected error: {detail}")
        self._show_outcome(self.query_one(SubtitlePreview), request.label, outcome)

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

    async def on_subtitle_list_committed(self, event: SubtitleListCommitted) -> None:
        """Remember the edited state for the current video.

        :param event: The message containing the committed track entries.
        """
        if self._editing_path is None:
            return
        index, updated = self.collection.commit(self._editing_path, event.entries)
        self._video_list().replace_option_prompt_at_index(index, video_prompt(updated))
        await self._close_subtitle_list()
        self._video_list().focus()

    async def on_subtitle_list_cancelled(self, _event: SubtitleListCancelled) -> None:
        """Discard the edit and return to the video list.

        :param _event: The cancellation message.
        """
        await self._close_subtitle_list()
        self._video_list().focus()

    async def on_unmount(self) -> None:
        """Cancel any in-flight preview load and wait for cleanup on exit."""
        self._preview_stopping = True
        self._cancel_preview_load()
        self._preview_wakeup.set()
        if self._preview_worker is not None:
            with contextlib.suppress(WorkerCancelled):
                await self._preview_worker.wait()

    def action_force_exit(self) -> None:
        """Exit immediately, discarding all changes."""
        self._cancel_preview_load()
        self.exit(None)

    async def action_request_exit(self) -> None:
        """Prompt to save when there are changes, else exit immediately."""
        if isinstance(self.screen, ConfirmScreen):
            self.screen.dismiss("cancel")
            return
        if self._editing_path is not None:
            await self._close_subtitle_list()
            self._video_list().focus()
        if not self.collection.has_changes:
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
            self.exit(self.collection.save_summary())
        elif result == "discard":
            self.exit(None)
        else:
            self._video_list().focus()
