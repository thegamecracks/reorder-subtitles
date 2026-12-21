"""TUI unit tests for subtitle track selection and editing."""

from __future__ import annotations

import pytest
from textual.pilot import Pilot

from reorder_subtitles.tui import ReorderSubtitlesApp
from reorder_subtitles.tui._browsing import VideoTree
from reorder_subtitles.tui._preview import SubtitlePreview
from reorder_subtitles.tui._tracks import SubtitleTrackSelector
from tests.conftest import Workspace
from tests.unit.test_tui._helpers import (
    _load_browser,
    _run,
    _selected_tracks,
    _subtitle_prompts,
    _video_prompts,
    _wait_until,
)

pytestmark = pytest.mark.unit


async def test_toggle_and_reorder_auto_commit_immediately(
    workspace: Workspace,
) -> None:
    """Toggle and move auto-commit without Enter and persist after leaving."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Toggle, move, leave the selector, and reopen the video."""
        await pilot.press("enter", "space", "ctrl+down")

        assert _subtitle_prompts(app) == [
            "[2] subrip eng — Japanese",
            "[1] subrip eng — English",
        ]
        assert _selected_tracks(app) == [2]
        assert _video_prompts(app) == ["movie.mkv  (2 tracks) *"]

        await pilot.press("escape")

        assert app.query_one("#video-tree", VideoTree).has_focus
        assert len(app.query(SubtitleTrackSelector)) == 1
        assert app.query_one(SubtitleTrackSelector).highlighted == 1

        await pilot.press("enter")

        assert _subtitle_prompts(app) == [
            "[2] subrip eng — Japanese",
            "[1] subrip eng — English",
        ]
        assert _selected_tracks(app) == [2]

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_unchecked_tracks_render_blank_with_background_matched_gutter(
    workspace: Workspace,
) -> None:
    """Unchecked rows are blank and checkbox gutters match the row background."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Toggle the first track off and inspect both rendered rows."""
        await pilot.press("enter", "space")
        await pilot.pause()
        selector = app.query_one(SubtitleTrackSelector)

        unchecked = list(selector.render_line(0))
        checked = list(selector.render_line(1))

        assert unchecked[1].text == " "
        assert checked[1].text == "X"
        for segments in (unchecked, checked):
            assert "▐" not in "".join(segment.text for segment in segments)
            assert "▌" not in "".join(segment.text for segment in segments)
            row_style = segments[4].style
            assert row_style is not None
            for segment in segments[:4]:
                assert segment.style is not None
                assert segment.style.bgcolor == row_style.bgcolor

        await pilot.press("down")
        await pilot.pause()
        highlighted_checked = list(selector.render_line(1))
        row_style = highlighted_checked[4].style
        mark_style = highlighted_checked[1].style
        assert row_style is not None
        assert mark_style is not None
        assert mark_style.color == row_style.color
        assert mark_style.bgcolor == row_style.bgcolor

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_editing_back_to_original_clears_changed_mark(
    workspace: Workspace,
) -> None:
    """Returning to the original state removes the mark and exits prompt-free."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Toggle off, toggle back on, leave the selector, and exit."""
        await pilot.press("enter", "space")
        assert _video_prompts(app) == ["movie.mkv  (2 tracks) *"]

        await pilot.press("space")
        assert _video_prompts(app) == ["movie.mkv  (2 tracks)"]

        await pilot.press("escape", "escape")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario)
    assert app.return_value is None


async def test_reorder_clamps_at_ends_and_follows_highlight(
    workspace: Workspace,
) -> None:
    """Reordering clamps at boundaries and preserves checked state."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="A"),
            workspace.stream(2, title="B"),
            workspace.stream(3, title="C"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Toggle a track and move it across both boundaries."""
        await pilot.press("enter", "space")
        assert _selected_tracks(app) == [2, 3]

        await pilot.press("ctrl+down")
        assert _subtitle_prompts(app) == [
            "[2] subrip eng — B",
            "[1] subrip eng — A",
            "[3] subrip eng — C",
        ]
        assert app.query_one(SubtitleTrackSelector).highlighted == 1
        assert _selected_tracks(app) == [2, 3]

        await pilot.press("ctrl+down")
        assert _subtitle_prompts(app) == [
            "[2] subrip eng — B",
            "[3] subrip eng — C",
            "[1] subrip eng — A",
        ]
        assert app.query_one(SubtitleTrackSelector).highlighted == 2

        await pilot.press("ctrl+down")
        assert _subtitle_prompts(app) == [
            "[2] subrip eng — B",
            "[3] subrip eng — C",
            "[1] subrip eng — A",
        ]
        assert app.query_one(SubtitleTrackSelector).highlighted == 2

        await pilot.press("ctrl+up")
        assert _subtitle_prompts(app) == [
            "[2] subrip eng — B",
            "[1] subrip eng — A",
            "[3] subrip eng — C",
        ]
        assert app.query_one(SubtitleTrackSelector).highlighted == 1

        await pilot.press("ctrl+up")
        assert _subtitle_prompts(app) == [
            "[1] subrip eng — A",
            "[2] subrip eng — B",
            "[3] subrip eng — C",
        ]
        assert app.query_one(SubtitleTrackSelector).highlighted == 0

        await pilot.press("ctrl+up")
        assert app.query_one(SubtitleTrackSelector).highlighted == 0

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_unfocused_selector_hover_is_inert_and_click_toggles(
    workspace: Workspace,
) -> None:
    """Hover is inert while unfocused; clicking focuses and toggles a track."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    workspace.subtitle_text("movie.mkv", 1, "first")
    workspace.subtitle_text("movie.mkv", 2, "second")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Hover the unfocused selector, click a track, then hover when focused."""
        selector = app.query_one(SubtitleTrackSelector)
        preview = app.query_one(SubtitlePreview)

        await pilot.hover(SubtitleTrackSelector, offset=(2, 1))
        assert not selector.has_focus
        assert selector.highlighted is None
        assert preview.text == "Press Enter to load preview"
        assert workspace.extraction_requests == []

        await pilot.click(SubtitleTrackSelector, offset=(2, 1))
        await _wait_until(pilot, lambda: preview.text == "first")
        assert selector.has_focus
        assert selector.highlighted == 0
        assert _selected_tracks(app) == [2]
        assert _video_prompts(app) == ["movie.mkv  (2 tracks) *"]

        await pilot.hover(SubtitleTrackSelector, offset=(2, 2))
        await _wait_until(pilot, lambda: preview.text == "second")
        assert selector.highlighted == 1

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=workspace.extractor)


async def test_hiding_selector_on_directory_preserves_memory(
    workspace: Workspace,
) -> None:
    """Highlighting a directory hides the selector but keeps per-video memory."""
    workspace.directory("sub")
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    workspace.subtitle_text("movie.mkv", 1, "first")
    workspace.subtitle_text("movie.mkv", 2, "second")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Remember the second track, hide on the directory, and return."""
        preview = app.query_one(SubtitlePreview)
        await pilot.press("enter", "down")
        await _wait_until(pilot, lambda: preview.text == "second")
        await pilot.press("escape", "up")

        assert len(app.query(SubtitleTrackSelector)) == 0
        assert preview.text == ""
        assert preview.border_title == "Subtitle preview"

        await pilot.press("down")
        selector = app.query_one(SubtitleTrackSelector)
        assert not selector.has_focus
        assert selector.highlighted == 1
        assert preview.text == "second"
        assert preview.border_title == "[2] subrip eng — Japanese"

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=workspace.extractor)


async def test_boundary_move_is_a_noop_without_preview_reload(
    workspace: Workspace,
) -> None:
    """Moving past the top clamps without changing state or reloading preview."""
    movie = workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    workspace.subtitle_text("movie.mkv", 1, "first")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Focus the first track and attempt to move it above the top."""
        preview = app.query_one(SubtitlePreview)
        await pilot.press("enter")
        await _wait_until(pilot, lambda: preview.text == "first")

        await pilot.press("ctrl+up")

        assert _subtitle_prompts(app) == [
            "[1] subrip eng — English",
            "[2] subrip eng — Japanese",
        ]
        assert _video_prompts(app) == ["movie.mkv  (2 tracks)"]
        assert preview.text == "first"
        assert workspace.extraction_requests == [(movie, 1)]

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=workspace.extractor)


async def test_enter_toggles_highlighted_track_after_navigation(
    workspace: Workspace,
) -> None:
    """Enter toggles the highlighted track while arrow keys navigate tracks."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
            workspace.stream(3, title="French"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Navigate with keys and toggle tracks with Enter at each position."""
        await pilot.press("enter")
        selector = app.query_one(SubtitleTrackSelector)
        assert selector.has_focus
        assert selector.highlighted == 0

        await pilot.press("enter")
        assert _selected_tracks(app) == [2, 3]
        assert _video_prompts(app) == ["movie.mkv  (3 tracks) *"]

        await pilot.press("down", "enter")
        assert selector.highlighted == 1
        assert _selected_tracks(app) == [3]
        assert _video_prompts(app) == ["movie.mkv  (3 tracks) *"]

        await pilot.press("up", "enter")
        assert selector.highlighted == 0
        assert _selected_tracks(app) == [1, 3]

        await pilot.press("ctrl+down")
        assert selector.highlighted == 1
        assert _subtitle_prompts(app) == [
            "[2] subrip eng — Japanese",
            "[1] subrip eng — English",
            "[3] subrip eng — French",
        ]

        await pilot.press("enter")
        assert selector.highlighted == 1
        assert _selected_tracks(app) == [3]
        assert _subtitle_prompts(app) == [
            "[2] subrip eng — Japanese",
            "[1] subrip eng — English",
            "[3] subrip eng — French",
        ]

    browser = await _load_browser(workspace)
    await _run(browser, scenario)
