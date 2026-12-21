"""Save run UI screens and its app-side controller."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal

from rich.spinner import Spinner
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, Label, ProgressBar, Static
from textual.worker import Worker, WorkerCancelled

from reorder_subtitles._errors import FFmpegError
from reorder_subtitles._save import SaveFailure, SaveOutcome, SaveRun, SaveState
from reorder_subtitles.tui._modals import ButtonModalScreen

if TYPE_CHECKING:
    from reorder_subtitles._browser import ChangedVideo

    from ._app import ReorderSubtitlesApp

    SaveFinished = Callable[[SaveOutcome, int, Path], None]


SaveChoice = Literal["save", "overwrite", "skip", "cancel"]


class SaveChangesScreen(ButtonModalScreen[SaveChoice]):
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


class SaveProgressScreen(ButtonModalScreen[None]):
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


class SaveErrorScreen(ButtonModalScreen[SaveErrorChoice]):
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


class SaveController:
    """Own the save run worker, progress modal, and error decisions."""

    def __init__(
        self,
        host: ReorderSubtitlesApp,
        session_factory: Callable[..., SaveRun],
        *,
        on_finished: SaveFinished,
    ) -> None:
        """Bind the controller to *host* and its save callbacks.

        :param host: The app that owns screens and workers.
        :param session_factory: The callable that builds a Save run.
        :param on_finished: Called with the outcome, skipped count, and
            destination root after the progress modal closes.
        """
        self._host = host
        self._session_factory = session_factory
        self._on_finished = on_finished
        self._run: SaveRun | None = None
        self._worker: Worker[None] | None = None
        self._destination_root = Path()

    def prompt(
        self,
        changes: tuple[ChangedVideo, ...],
        destination_root: Path,
    ) -> None:
        """Prompt to save *changes* under *destination_root*.

        :param changes: The committed changes to save.
        :param destination_root: The destination root to save under.
        """
        self._destination_root = destination_root
        run = self._session_factory(changes)
        self._host.push_screen(
            SaveChangesScreen(run.conflict_count),
            lambda result: self._handle_confirm(run, result),
        )

    def _handle_confirm(
        self,
        run: SaveRun,
        result: SaveChoice | None,
    ) -> None:
        """Start saving on confirmation or return to Changes on Cancel.

        :param run: The Save run prepared for this snapshot.
        :param result: The selected modal action, or ``None`` if dismissed.
        """
        if result not in ("save", "overwrite", "skip"):
            return
        if run.prepare(overwrite_existing=result != "skip") == 0:
            self._host.notify("No files to save")
            return
        self._run = run
        self._host.push_screen(
            SaveProgressScreen(run.work_total, run.request_cancel),
        )

    def on_progress_ready(self) -> None:
        """Start the save worker once the progress modal is mounted."""
        run = self._run
        if run is None:
            return
        self._worker = self._host.run_worker(
            self._run_save(run),
            name="save",
            group="save",
        )

    async def _run_save(self, run: SaveRun) -> None:
        """Run the Save run and present its final screen.

        :param run: The Save run to execute.
        """
        outcome = await run.run(self._on_state)
        await self._finish(run, outcome)

    def _on_state(self, state: SaveState) -> None:
        """Render a save state snapshot and open the error modal on failure.

        :param state: The latest save state snapshot.
        """
        if isinstance(self._host.screen, SaveProgressScreen):
            self._host.screen.show_state(state)
        if state.failure is not None and not isinstance(self._host.screen, SaveErrorScreen):
            self._host.push_screen(
                SaveErrorScreen(state.failure),
                self._handle_error,
            )

    def _handle_error(self, decision: SaveErrorChoice | None) -> None:
        """Forward the failure modal choice to the Save run.

        :param decision: The selected failure action, or ``None`` if dismissed.
        """
        run = self._run
        if run is None:
            return
        if decision == "retry":
            run.retry()
        elif decision == "skip":
            run.skip()
        else:
            run.abort()

    async def _finish(self, run: SaveRun, outcome: SaveOutcome) -> None:
        """Close the progress modals and report the final outcome.

        :param run: The finished Save run.
        :param outcome: The Save run's final outcome.
        """
        if isinstance(self._host.screen, SaveErrorScreen):
            await self._host.pop_screen()
        if isinstance(self._host.screen, SaveProgressScreen):
            await self._host.pop_screen()
        self._on_finished(outcome, run.state.skipped, self._destination_root)

    async def shutdown(self) -> None:
        """Cancel the save worker and wait for its cleanup."""
        if self._worker is not None:
            if not self._worker.is_cancelled:
                self._worker.cancel()
            with contextlib.suppress(WorkerCancelled):
                await self._worker.wait()
