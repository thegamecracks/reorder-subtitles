"""Textual app composing the subtitle reordering widgets and controllers."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar, Literal

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.reactive import Reactive
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import (
    DirectoryTree,
    Footer,
    Input,
    Label,
    TabbedContent,
    TabPane,
    Tree,
)
from textual.widgets._directory_tree import DirEntry
from textual.widgets._tabbed_content import ContentTabs
from textual.worker import Worker, WorkerCancelled

from reorder_subtitles._browser import (
    DEFAULT_DESTINATION_ROOT,
    ProbeFailure,
    ProbeOutcome,
    VideoBrowser,
    VideoState,
    format_changes,
)
from reorder_subtitles._ffmpeg import extract_subtitle_text
from reorder_subtitles._preview import SubtitleExtractor, SubtitlePreviewLoader
from reorder_subtitles._save import SaveOutcome, SaveRun

from ._browsing import VideoTree, VideoTreeLoaded
from ._changes import (
    ChangesView,
    DestinationRootInput,
    SaveRequested,
    parse_destination_root,
)
from ._modals import CanceledScreen, ConfirmScreen, SavedScreen
from ._preview import PreviewController, SubtitlePreview
from ._save import (
    SaveController,
    SaveErrorScreen,
    SaveProgressReady,
    SaveProgressScreen,
)
from ._tracks import (
    SubtitleTrackSelector,
    TrackHighlighted,
    TrackMemory,
    TrackMoved,
    TrackSelectorLeft,
    TrackToggled,
)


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
        save_session_factory: Callable[..., SaveRun] = SaveRun,
    ) -> None:
        """Store the video browser, extractor, preview delay, and save factory.

        :param browser: The video browser to display and edit.
        :param extractor: The async callable that extracts subtitle text.
        :param preview_debounce: Seconds to wait before extracting uncached text.
        :param save_session_factory: The callable that builds a Save run.
        """
        super().__init__()
        self.browser = browser
        self._preview = PreviewController(
            self,
            SubtitlePreviewLoader(extractor, debounce=preview_debounce),
        )
        self._save = SaveController(
            self,
            save_session_factory,
            on_finished=self._save_finished,
        )
        self._highlighted_path: Path | None = None
        self._track_memory = TrackMemory()
        self._browse_focus: Widget | None = None
        self._probe_worker: Worker[None] | None = None
        self._revealing_path: Path | None = None
        self._destination_root = DEFAULT_DESTINATION_ROOT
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
        self._preview.start()
        self._probe_worker = self.run_worker(
            self.browser.run(self._on_probe_outcome),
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
        self.browser.queue_probes(event.videos)

    async def _on_probe_outcome(self, path: Path, outcome: ProbeOutcome) -> None:
        """Update the tree row and any highlighted selector for a probe outcome.

        :param path: The video path whose probe completed.
        :param outcome: The completed probe outcome.
        """
        self._video_tree().update_video(path, outcome)
        if self._highlighted_path == path and self._revealing_path != path:
            await self._show_video_outcome(path, outcome)

    def _selector(self) -> SubtitleTrackSelector | None:
        """Return the mounted subtitle track selector, if any."""
        return next(iter(self.query(SubtitleTrackSelector)), None)

    async def _clear_selector_content(self) -> None:
        """Remove the selector or status widget from the subtitle area."""
        await self.query_one("#subtitle-content", Vertical).remove_children()

    async def _hide_selector(self) -> None:
        """Hide the subtitle area and clear the highlighted video."""
        self._highlighted_path = None
        self._preview.cancel()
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
        self._preview.cancel()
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
            self._preview.cancel()
            await self._clear_selector_content()
            if self._highlighted_path != path:
                return
            content = self.query_one("#subtitle-content", Vertical)
            content.display = True
            self.query_one("#subtitle-title", Label).update(
                f"Subtitles — {outcome.label}  (Space/Enter toggle · Ctrl+↑/↓ reorder · Esc back)",
            )
            selector = SubtitleTrackSelector(outcome)
            await content.mount(selector)
            if self._highlighted_path != path:
                return
            highlighted = self._track_memory.position(path, outcome)
            if highlighted is None:
                self.query_one(SubtitlePreview).show_placeholder()
            else:
                selector.highlighted = highlighted
                self._preview.show_for(path, selector, extract=False)

    def _remember_highlight(self, selector: SubtitleTrackSelector) -> None:
        """Remember *selector*'s highlighted track for the current video.

        :param selector: The focused subtitle track selector.
        """
        if self._highlighted_path is None:
            return
        position = selector.highlighted
        if position is None or not 0 <= position < len(selector.options):
            return
        self._track_memory.remember(
            self._highlighted_path,
            selector.track_at(position).index,
        )

    async def _reveal_video(self, path: Path) -> None:
        """Reveal the selector or probing status for a highlighted video.

        :param path: The highlighted video path.
        """
        self._highlighted_path = path
        self._preview.cancel()
        self._revealing_path = path
        try:
            outcome = self.browser.outcome(path)
            if outcome is not None:
                await self._show_video_outcome(path, outcome)
                return
            await self._show_status(path, "Probing subtitle tracks…")
            if self._highlighted_path != path:
                return
            outcome = self.browser.outcome(path)
            if outcome is not None:
                await self._show_video_outcome(path, outcome)
            else:
                self.browser.probe_now(path)
        finally:
            if self._revealing_path == path:
                self._revealing_path = None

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
        self._preview.show_for(self._highlighted_path, widget, extract=True)

    def on_descendant_blur(self, event: events.DescendantBlur) -> None:
        """Cancel extraction and show only the cached preview on blur.

        :param event: The descendant blur event.
        """
        widget = event.widget
        if not isinstance(widget, SubtitleTrackSelector) or widget is not self._selector():
            return
        self._preview.cancel()
        if self._highlighted_path is None:
            return
        if widget.highlighted is None:
            self.query_one(SubtitlePreview).show_placeholder()
        else:
            self._preview.show_for(self._highlighted_path, widget, extract=False)

    def on_track_highlighted(self, event: TrackHighlighted) -> None:
        """Remember the track and update its preview or cached placeholder.

        :param event: The track highlighted event.
        """
        path = self._highlighted_path
        selector = self._selector()
        if path is None or selector is None:
            return
        if selector.has_focus:
            self._track_memory.remember(path, event.track.index)
            if self._preview.is_current(path, event.track.index):
                return
            self._preview.show_for(path, selector, extract=True)
            return
        if self._preview.is_current(path, event.track.index):
            return
        self._preview.show_for(path, selector, extract=False)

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
        self._track_memory.remember(
            path,
            updated.committed[event.position].track.index,
        )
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
        self._track_memory.remember(path, track.index)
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
        # Keep focus inside Changes before pushing a modal; otherwise ScreenResume
        # auto-focuses the video tree and TabbedContent switches to Browse.
        if self.focused is None:
            self._changes_view().focus()
        self._save_focus = self.focused
        self._save.prompt(
            self.browser.changes(self._destination_root),
            self._destination_root,
        )

    def on_save_progress_ready(self, _event: SaveProgressReady) -> None:
        """Start the save worker once the progress modal is mounted.

        :param _event: The progress-ready message.
        """
        self._save.on_progress_ready()

    def _save_finished(
        self,
        outcome: SaveOutcome,
        skipped: int,
        destination_root: Path,
    ) -> None:
        """Show the save outcome screen or return to the Changes tab.

        :param outcome: The Save run's final outcome.
        :param skipped: The number of videos skipped by the save run.
        :param destination_root: The destination root the Save run used.
        """
        if outcome is SaveOutcome.COMPLETED:
            self.push_screen(
                SavedScreen(destination_root, skipped),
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
        await self._save.shutdown()
        if self._probe_worker is not None:
            if not self._probe_worker.is_cancelled:
                self._probe_worker.cancel()
            with contextlib.suppress(WorkerCancelled):
                await self._probe_worker.wait()
        await self._preview.shutdown()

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
