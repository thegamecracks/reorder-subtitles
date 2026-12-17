"""Immutable editing state for one video's subtitle draft."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ._browser import TrackEntry
from ._errors import TrackPositionError


@dataclass(frozen=True)
class SubtitleDraft:
    """An immutable editable view of one video's subtitle entries."""

    path: Path
    entries: tuple[TrackEntry, ...]

    def toggle(self, position: int) -> SubtitleDraft:
        """Return a draft with the track at *position* toggled.

        :param position: The index of the track to toggle.
        :returns: A new draft with the track's checked state inverted.
        :raises TrackPositionError: If *position* is out of range.
        """
        if not 0 <= position < len(self.entries):
            raise TrackPositionError
        entry = self.entries[position]
        entries = list(self.entries)
        entries[position] = TrackEntry(entry.track, not entry.checked)
        return SubtitleDraft(self.path, tuple(entries))

    def move(self, position: int, delta: int) -> SubtitleDraft:
        """Return a draft with the track at *position* moved by *delta*.

        :param position: The index of the track to move.
        :param delta:
            The number of positions to move the track; movement is clamped
            at the ends of the list.
        :returns:
            A new draft with the track moved, or this draft if the move
            would leave the list.
        :raises TrackPositionError: If *position* is out of range.
        """
        if not 0 <= position < len(self.entries):
            raise TrackPositionError
        target = position + delta
        if not 0 <= target < len(self.entries):
            return self
        entries = list(self.entries)
        entries[position], entries[target] = entries[target], entries[position]
        return SubtitleDraft(self.path, tuple(entries))
