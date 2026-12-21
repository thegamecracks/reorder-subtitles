"""Generic modal screens."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Literal

from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Label


class ButtonModalScreen[ResultT](ModalScreen[ResultT]):
    """Modal screen whose buttons can be reached with the arrow keys."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("left,up", "app.focus_previous", "Previous", show=False, priority=True),
        Binding("right,down", "app.focus_next", "Next", show=False, priority=True),
    ]


class ConfirmScreen(ButtonModalScreen[Literal["discard", "cancel"]]):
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


class CanceledScreen(ButtonModalScreen[None]):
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


class SavedScreen(ButtonModalScreen[None]):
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
