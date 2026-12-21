"""Changes tab widgets and destination root parsing."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from textual.binding import Binding, BindingType
from textual.message import Message
from textual.widgets import Input, TextArea

from reorder_subtitles._browser import DEFAULT_DESTINATION_ROOT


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
