"""Subtitle track selector widget, messages, and highlight memory."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from rich.segment import Segment
from rich.style import Style
from textual import events
from textual.binding import Binding, BindingType
from textual.message import Message
from textual.strip import Strip
from textual.widgets import OptionList, SelectionList
from textual.widgets._toggle_button import ToggleButton
from textual.widgets.option_list import OptionDoesNotExist
from textual.widgets.selection_list import Selection

from reorder_subtitles._browser import VideoState, track_label
from reorder_subtitles._ffprobe import Track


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


class TrackMemory:
    """Remember one highlighted subtitle track per video."""

    def __init__(self) -> None:
        """Create empty per-video highlight memory."""
        self._by_path: dict[Path, int] = {}

    def remember(self, path: Path, track_index: int) -> None:
        """Remember *track_index* as highlighted for *path*.

        :param path: The video path.
        :param track_index: The stream index of the highlighted track.
        """
        self._by_path[path] = track_index

    def position(self, path: Path, state: VideoState) -> int | None:
        """Resolve *path*'s remembered track identity to its current position.

        :param path: The highlighted video path.
        :param state: Its committed video state.
        :returns: The track's list position, or ``None`` if there is no memory.
        """
        index = self._by_path.get(path)
        if index is None:
            return None
        for position, entry in enumerate(state.committed):
            if entry.track.index == index:
                return position
        return None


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
