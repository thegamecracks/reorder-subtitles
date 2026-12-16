"""Tests for the Textual UI adapter."""

from __future__ import annotations

import asyncio
from pathlib import Path

from reorder_subtitles.core import Track, TrackEntry, VideoState
from reorder_subtitles.tui import (
    ConfirmScreen,
    ReorderSubtitlesApp,
    SubtitleList,
    VideoList,
)


def _entry(index: int, *, checked: bool = True, title: str = "") -> TrackEntry:
    """Build a track entry with readable test defaults."""
    return TrackEntry(
        track=Track(index=index, codec="subrip", language="eng", title=title),
        checked=checked,
    )


def _video(
    entries: tuple[TrackEntry, ...] = (),
    committed: tuple[TrackEntry, ...] | None = None,
) -> VideoState:
    """Build a video state with original and committed entries."""
    if committed is None:
        committed = entries
    return VideoState(
        path=Path("movies/clip.mkv"),
        original=entries,
        committed=committed,
    )


def test_opening_video_without_tracks_does_not_open_subtitle_editor() -> None:
    """Videos without subtitle tracks cannot open the editor."""
    app = ReorderSubtitlesApp([_video()])

    async def scenario() -> None:
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            assert len(app.query(SubtitleList)) == 0

    asyncio.run(scenario())


def test_opening_video_shows_its_subtitle_tracks() -> None:
    """Opening a video lists its subtitle tracks with labels."""
    entries = (_entry(1, title="English"), _entry(2, title="Japanese"))
    app = ReorderSubtitlesApp([_video(entries)])

    async def scenario() -> None:
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            subtitle_list = app.query_one(SubtitleList)
            assert [str(option.prompt) for option in subtitle_list.options] == [
                "[1] subrip eng — English",
                "[2] subrip eng — Japanese",
            ]

    asyncio.run(scenario())


def test_committing_toggled_and_reordered_tracks_marks_video_changed() -> None:
    """Committing an edit updates state and marks the video changed."""
    first = _entry(1, title="English")
    second = _entry(2, title="Japanese")
    app = ReorderSubtitlesApp([_video((first, second))])

    async def scenario() -> None:
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            await pilot.press("space")
            await pilot.press("ctrl+down")
            await pilot.press("enter")
            await pilot.pause()
            prompt = str(
                app.query_one("#video-list", VideoList).get_option_at_index(0).prompt,
            )
            assert (prompt, app.videos[0].committed) == (
                "clip.mkv  (2 tracks) *",
                (_entry(2, title="Japanese"), _entry(1, checked=False, title="English")),
            )

    asyncio.run(scenario())


def test_cancelling_subtitle_edit_leaves_video_unchanged() -> None:
    """Reverting closes the editor without changing committed state."""
    first = _entry(1, title="English")
    second = _entry(2, title="Japanese")
    app = ReorderSubtitlesApp([_video((first, second))])

    async def scenario() -> None:
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            await pilot.press("space")
            await pilot.press("escape")
            await pilot.pause()
            prompt = str(
                app.query_one("#video-list", VideoList).get_option_at_index(0).prompt,
            )
            assert (
                prompt,
                app.videos[0].committed,
                len(app.query(SubtitleList)),
            ) == (
                "clip.mkv  (2 tracks)",
                (first, second),
                0,
            )

    asyncio.run(scenario())


def test_exit_with_no_changes_exits_without_modal() -> None:
    """Exiting an unchanged session returns no result immediately."""
    app = ReorderSubtitlesApp([_video((_entry(1),))])

    async def scenario() -> None:
        async with app.run_test() as pilot:
            await pilot.press("escape")
            await pilot.pause()

    asyncio.run(scenario())
    assert app.return_value is None


def test_exit_with_changes_shows_confirm_modal() -> None:
    """Exiting a changed session asks whether to save or discard."""
    app = ReorderSubtitlesApp(
        [_video((_entry(1),), (_entry(1, checked=False),))],
    )

    async def scenario() -> None:
        async with app.run_test() as pilot:
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)

    asyncio.run(scenario())


def test_save_choice_returns_save_summary() -> None:
    """Choosing Save exits with the planned output summary."""
    app = ReorderSubtitlesApp(
        [_video((_entry(1, title="English"),), (_entry(1, checked=False, title="English"),))],
    )

    async def scenario() -> None:
        async with app.run_test() as pilot:
            await pilot.press("escape")
            await pilot.pause()
            await pilot.click("#save")
            await pilot.pause()

    asyncio.run(scenario())
    assert app.return_value == (
        "movies/clip.mkv -> reorder_subtitles_output/clip.mkv\n"
        "  subtitles (in order):\n"
        "    (none)\n"
        "  dropped:\n"
        "    [1] subrip eng — English"
    )


def test_discard_choice_returns_none() -> None:
    """Choosing Discard exits without a result."""
    app = ReorderSubtitlesApp(
        [_video((_entry(1),), (_entry(1, checked=False),))],
    )

    async def scenario() -> None:
        async with app.run_test() as pilot:
            await pilot.press("escape")
            await pilot.pause()
            await pilot.click("#discard")
            await pilot.pause()

    asyncio.run(scenario())
    assert app.return_value is None


def test_cancel_choice_returns_to_app() -> None:
    """Choosing Cancel dismisses the modal and keeps the app open."""
    app = ReorderSubtitlesApp(
        [_video((_entry(1),), (_entry(1, checked=False),))],
    )

    async def scenario() -> None:
        async with app.run_test() as pilot:
            await pilot.press("escape")
            await pilot.pause()
            await pilot.click("#cancel")
            await pilot.pause()
            assert not isinstance(app.screen, ConfirmScreen)

    asyncio.run(scenario())
