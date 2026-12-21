"""Subtitle preview pane and its app-side controller."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from textual.widgets import TextArea
from textual.worker import Worker, WorkerCancelled

from reorder_subtitles._browser import track_label
from reorder_subtitles._preview import (
    SubtitlePreviewLoader,
    SubtitleTextLoaded,
    SubtitleTextOutcome,
)

from ._tracks import SubtitleTrackSelector

if TYPE_CHECKING:
    from pathlib import Path

    from ._app import ReorderSubtitlesApp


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

    def show_placeholder(self, label: str | None = None) -> None:
        """Show that pressing Enter will load the preview.

        :param label: The display label of the highlighted track, if any.
        """
        if label is None:
            self.border_title = "Subtitle preview"
        else:
            self.border_title = label
        self.load_text("Press Enter to load preview")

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


class PreviewController:
    """Drive subtitle preview loading for the app's selector."""

    def __init__(self, host: ReorderSubtitlesApp, loader: SubtitlePreviewLoader) -> None:
        """Bind the controller to *host* and its preview *loader*.

        :param host: The app that owns the preview widgets and workers.
        :param loader: The app-lifetime subtitle preview loader.
        """
        self._host = host
        self._loader = loader
        self._current_key: tuple[Path, int] | None = None
        self._worker: Worker[None] | None = None

    def start(self) -> None:
        """Start the loader worker for the app's lifetime."""
        self._worker = self._host.run_worker(
            self._loader.run(),
            name="preview",
            group="preview",
        )

    def cancel(self) -> None:
        """Cancel pending extraction and forget the current preview target."""
        self._loader.cancel()
        self._current_key = None

    def is_current(self, path: Path, track_index: int) -> bool:
        """Return whether *path*'s *track_index* is the current preview target.

        :param path: The video path.
        :param track_index: The track's stream index.
        :returns: Whether that track is already the current preview target.
        """
        return self._current_key == (path, track_index)

    def show_for(
        self,
        path: Path,
        selector: SubtitleTrackSelector,
        *,
        extract: bool,
    ) -> None:
        """Show or load the preview for *selector*'s highlighted track.

        :param path: The highlighted video path.
        :param selector: The subtitle track selector to preview.
        :param extract: Whether uncached text may be extracted.
        """
        preview = self._host.query_one("#subtitle-preview", SubtitlePreview)
        position = selector.highlighted
        if position is None:
            self._current_key = None
            preview.show_placeholder()
            return
        track = selector.track_at(position)
        key = (path, track.index)
        self._current_key = key
        label = track_label(track)

        def show_outcome(outcome: SubtitleTextOutcome) -> None:
            self._show_outcome(preview, label, outcome)

        if not extract:
            outcome = self._loader.cached(path, track)
            if outcome is not None:
                self._show_outcome(preview, label, outcome)
            else:
                preview.show_placeholder(label)
            return
        outcome = self._loader.request(path, track, show_outcome)
        if outcome is not None:
            self._show_outcome(preview, label, outcome)
        else:
            preview.show_loading(label)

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

    async def shutdown(self) -> None:
        """Cancel the loader worker and wait for its cleanup."""
        if self._worker is not None:
            if not self._worker.is_cancelled:
                self._worker.cancel()
            with contextlib.suppress(WorkerCancelled):
                await self._worker.wait()
        else:
            self._loader.cancel()
