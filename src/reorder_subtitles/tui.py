"""Textual widgets, modal, and app for subtitle reordering."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar, Literal

from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import Reactive
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import (
    Button,
    DirectoryTree,
    Footer,
    Label,
    SelectionList,
    TabbedContent,
    TabPane,
    TextArea,
)
from textual.widgets._directory_tree import DirEntry
from textual.widgets._tree import TreeNode
from textual.widgets.selection_list import Selection
from textual.worker import Worker, WorkerCancelled

from ._browser import (
    OUTPUT_DIR,
    ProbeFailure,
    ProbeOutcome,
    VideoBrowser,
    format_changes,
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


class SaveChangesScreen(ModalScreen[Literal["save", "cancel"]]):
    """Modal asking whether to save the committed changes."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def compose(self) -> ComposeResult:
        """Lay out the prompt and the Save/Cancel choices."""
        with Vertical(id="save-dialog"):
            yield Label("Save the reordered subtitles?")
            with Horizontal(id="save-buttons"):
                yield Button("Save", variant="primary", id="save")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        """Focus Save so Enter confirms the default choice."""
        self.query_one("#save", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Dismiss with the pressed button's id.

        :param event: The button pressed event.
        """
        button_id = event.button.id
        if button_id in ("save", "cancel"):
            self.dismiss(button_id)

    def action_cancel(self) -> None:
        """Dismiss as Cancel."""
        self.dismiss("cancel")


class SavedScreen(ModalScreen[None]):
    """Modal confirming that the planned output was saved."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "ok", "OK", show=False),
    ]

    def compose(self) -> ComposeResult:
        """Show the saved message and an OK button."""
        with Vertical(id="saved-dialog"):
            yield Label(f"Successfully saved to {OUTPUT_DIR}!")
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

    #changes-view {
        height: 1fr;
        border: round $accent;
    }

    ConfirmScreen {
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

    #save-dialog, #saved-dialog {
        width: auto;
        height: auto;
        padding: 1 2;
        border: round $accent;
        background: $surface;
    }

    #save-buttons, #saved-buttons {
        height: auto;
        margin-top: 1;
    }

    #save-buttons Button, #saved-buttons Button {
        margin: 0 1;
    }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "request_exit", "Exit"),
        Binding("ctrl+c", "force_exit", "Exit", show=False, priority=True),
        Binding("ctrl+tab", "next_tab", "Next tab"),
        Binding("ctrl+shift+tab", "previous_tab", "Previous tab"),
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
        self._browse_focus: Widget | None = None
        self._preview_worker: Worker[None] | None = None
        self._probe_worker: Worker[None] | None = None
        self._probe_queue: asyncio.Queue[Path] = asyncio.Queue()

    def compose(self) -> ComposeResult:
        """Show the browse and changes tabs and the footer."""
        with TabbedContent(id="tabs"):
            with TabPane("Browse", id="browse-tab"), Horizontal(id="main-content"):
                with Vertical(id="left-panel"):
                    yield Label(
                        "Select a video and press Enter to edit its subtitle tracks.",
                        id="video-title",
                    )
                    yield VideoTree(self.browser, widget_id="video-tree")
                    yield Label("", id="subtitle-title")
                    yield Vertical(id="subtitle-content")
                yield SubtitlePreview()
            with TabPane("Changes", id="changes-tab"):
                yield ChangesView()
        yield Footer()

    def on_mount(self) -> None:
        """Focus the video tree and start the preview and probing workers."""
        self.query_one("#subtitle-content", Vertical).display = False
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

    def _refresh_changes(self) -> None:
        """Render the current committed changes in the changes tab."""
        self._changes_view().show_text(format_changes(self.browser.changes()))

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
            self._changes_view().focus()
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

    async def on_directory_tree_file_selected(
        self,
        event: DirectoryTree.FileSelected,
    ) -> None:
        """Probe the chosen video if needed and open its subtitle editor.

        :param event: The file-selected message containing the video path.
        """
        outcome = await self.browser.probe_video(event.path)
        self._video_tree().update_video(event.path, outcome)
        if isinstance(outcome, ProbeFailure):
            self.notify(
                f"{event.path.name} could not be probed: {outcome.message}",
                severity="error",
            )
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
        video_tree = self._video_tree()
        video_tree.update_video(updated.path, updated)
        self._refresh_changes()
        await self._close_editor()
        video_tree.focus()

    async def on_subtitle_list_cancelled(self, _event: SubtitleListCancelled) -> None:
        """Discard the edit and return to the video list.

        :param _event: The cancellation message.
        """
        await self._close_editor()
        self._video_tree().focus()

    def on_save_requested(self, _event: SaveRequested) -> None:
        """Prompt to save the committed changes, or notify when none exist.

        :param _event: The save requested message.
        """
        if not self.browser.has_changes:
            self.notify("No changes to save")
            return
        self.push_screen(SaveChangesScreen(), self._handle_save_confirm)

    def _handle_save_confirm(self, result: Literal["save", "cancel"] | None) -> None:
        """Open the success prompt on Save or refocus Changes on Cancel.

        :param result: The selected modal action, or ``None`` if dismissed.
        """
        if result == "save":
            self.push_screen(SavedScreen(), self._handle_saved)
        else:
            self._changes_view().focus()

    def _handle_saved(self, _result: None) -> None:
        """Exit with the save summary after acknowledging the success prompt.

        :param _result: The dismissed modal result.
        """
        self.exit(self.browser.save_summary())

    async def on_unmount(self) -> None:
        """Cancel in-flight preview and probe work and wait for cleanup."""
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
        """Exit immediately, discarding all changes."""
        self.exit(None)

    async def action_request_exit(self) -> None:
        """Prompt to save when there are changes, else exit immediately."""
        if isinstance(self.screen, ConfirmScreen):
            self.screen.dismiss("cancel")
            return
        if self._tabs().active == "changes-tab":
            self._switch_tab("browse-tab")
            return
        if self._draft is not None:
            await self._close_editor()
            self._video_tree().focus()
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
            self._video_tree().focus()
