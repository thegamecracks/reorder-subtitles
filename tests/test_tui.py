"""Tests for the public TUI boundary driven through Textual's pilot."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from textual.pilot import Pilot

from reorder_subtitles.cli import main
from reorder_subtitles.tui import (
    ConfirmScreen,
    ReorderSubtitlesApp,
    SubtitleList,
    VideoList,
)
from tests.conftest import Workspace


def _load_videos(workspace: Workspace) -> list[Any]:
    """Load videos through the CLI seam so fixtures use real temp files."""
    captured: list[Any] = []

    def run_app(videos: list[Any]) -> str | None:
        """Capture the loaded videos and produce no output."""
        captured.extend(videos)
        return None

    code = main(
        [str(workspace.root)],
        ffprobe_runner=workspace.runner,
        run_app=run_app,
    )
    assert code == 0
    return captured


def _run(
    videos: list[Any],
    scenario: Callable[[ReorderSubtitlesApp, Pilot], Awaitable[None]],
) -> ReorderSubtitlesApp:
    """Run the TUI with *scenario* under a test pilot and return the app."""
    app = ReorderSubtitlesApp(videos)

    async def run() -> None:
        """Execute the scenario inside a mounted app."""
        async with app.run_test() as pilot:
            await scenario(app, pilot)

    asyncio.run(run())
    return app


def _video_prompts(app: ReorderSubtitlesApp) -> list[str]:
    """Return the visible video-list prompts."""
    video_list = app.query_one("#video-list", VideoList)
    return [
        str(video_list.get_option_at_index(index).prompt)
        for index in range(len(video_list.options))
    ]


def _subtitle_prompts(app: ReorderSubtitlesApp) -> list[str]:
    """Return the visible subtitle-list prompts."""
    subtitle_list = app.query_one(SubtitleList)
    return [str(option.prompt) for option in subtitle_list.options]


def _selected_tracks(app: ReorderSubtitlesApp) -> list[int]:
    """Return the selected (kept) track values in list order."""
    return list(app.query_one(SubtitleList).selected)


def test_startup_focuses_video_list_and_space_is_a_noop(
    workspace: Workspace,
) -> None:
    """Startup highlights the first video and Space does not open an editor."""
    workspace.video("b.mkv", [])
    workspace.video(
        "a.mkv",
        [workspace.stream(1), workspace.stream(2)],
    )
    workspace.video("c.mkv", [workspace.stream(3)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Check initial focus, prompts, and Space behavior."""
        video_list = app.query_one("#video-list", VideoList)
        assert video_list.has_focus
        assert video_list.highlighted == 0
        assert _video_prompts(app) == [
            "a.mkv  (2 tracks)",
            "b.mkv  (no subtitle tracks)",
            "c.mkv  (1 track)",
        ]

        await pilot.press("space")
        await pilot.pause()

        assert len(app.query(SubtitleList)) == 0
        assert video_list.highlighted == 0
        assert video_list.has_focus
        assert _video_prompts(app) == [
            "a.mkv  (2 tracks)",
            "b.mkv  (no subtitle tracks)",
            "c.mkv  (1 track)",
        ]

    _run(_load_videos(workspace), scenario)


def test_opening_video_shows_tracks_labels_and_focus(
    workspace: Workspace,
) -> None:
    """Opening a video lists its tracks with fallbacks and focuses the editor."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            {"index": 2},
            workspace.stream(3, codec="ass", language="jpn", title=""),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video and inspect the subtitle list."""
        await pilot.press("enter")
        await pilot.pause()

        subtitle_list = app.query_one(SubtitleList)
        assert subtitle_list.has_focus
        assert subtitle_list.highlighted == 0
        assert _subtitle_prompts(app) == [
            "[1] subrip eng — English",
            "[2] ? und",
            "[3] ass jpn",
        ]

    _run(_load_videos(workspace), scenario)


def test_opening_video_without_tracks_warns_and_keeps_editor_closed(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A trackless video shows a warning and does not open the editor."""
    workspace.video("empty.mkv", [])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Press Enter on the trackless video and capture notifications."""
        notifications: list[tuple[str, str]] = []

        def record(
            message: str,
            *,
            severity: str = "information",
            **_: object,
        ) -> None:
            """Record notification calls."""
            notifications.append((message, severity))

        monkeypatch.setattr(app, "notify", record)
        await pilot.press("enter")
        await pilot.pause()

        assert notifications == [("empty.mkv has no subtitle tracks", "warning")]
        assert len(app.query(SubtitleList)) == 0
        assert app.query_one("#video-list", VideoList).has_focus

    _run(_load_videos(workspace), scenario)


def test_committing_toggled_and_reordered_tracks_marks_video_changed(
    workspace: Workspace,
) -> None:
    """Committing an edit updates the prompt and persists when reopened."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Toggle, move, commit, and reopen the video."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("ctrl+down")
        await pilot.pause()

        assert _subtitle_prompts(app) == [
            "[2] subrip eng — Japanese",
            "[1] subrip eng — English",
        ]
        assert _selected_tracks(app) == [2]

        await pilot.press("enter")
        await pilot.pause()

        assert len(app.query(SubtitleList)) == 0
        assert app.query_one("#video-list", VideoList).has_focus
        assert _video_prompts(app) == ["movie.mkv  (2 tracks) *"]

        await pilot.press("enter")
        await pilot.pause()

        assert _subtitle_prompts(app) == [
            "[2] subrip eng — Japanese",
            "[1] subrip eng — English",
        ]
        assert _selected_tracks(app) == [2]

    _run(_load_videos(workspace), scenario)


def test_cancelling_subtitle_edit_reverts_to_opened_snapshot(
    workspace: Workspace,
) -> None:
    """Reverting closes the editor without changing committed state."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Make an uncommitted edit, cancel, and reopen."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("ctrl+down")
        await pilot.press("escape")
        await pilot.pause()

        assert len(app.query(SubtitleList)) == 0
        assert app.query_one("#video-list", VideoList).has_focus
        assert _video_prompts(app) == ["movie.mkv  (2 tracks)"]

        await pilot.press("enter")
        await pilot.pause()

        assert _subtitle_prompts(app) == [
            "[1] subrip eng — English",
            "[2] subrip eng — Japanese",
        ]
        assert _selected_tracks(app) == [1, 2]

    _run(_load_videos(workspace), scenario)


def test_reopening_after_commit_reverts_to_committed_state(
    workspace: Workspace,
) -> None:
    """Escape restores the state from when the editor opened, not the original."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Commit a toggle, reopen, edit, cancel, and reopen again."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("enter")
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("escape")
        await pilot.pause()

        assert _video_prompts(app) == ["movie.mkv  (2 tracks) *"]

        await pilot.press("enter")
        await pilot.pause()

        assert _selected_tracks(app) == [2]

    _run(_load_videos(workspace), scenario)


def test_editing_back_to_original_clears_changed_mark(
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
        """Toggle off, commit, toggle back on, commit, and exit."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("enter")
        await pilot.pause()
        assert _video_prompts(app) == ["movie.mkv  (2 tracks) *"]

        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("enter")
        await pilot.pause()
        assert _video_prompts(app) == ["movie.mkv  (2 tracks)"]

        await pilot.press("escape")
        await pilot.pause()

    app = _run(_load_videos(workspace), scenario)
    assert app.return_value is None


def test_reorder_clamps_at_ends_and_follows_highlight(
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
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.pause()
        assert _selected_tracks(app) == [2, 3]

        await pilot.press("ctrl+down")
        await pilot.pause()
        assert _subtitle_prompts(app) == [
            "[2] subrip eng — B",
            "[1] subrip eng — A",
            "[3] subrip eng — C",
        ]
        assert app.query_one(SubtitleList).highlighted == 1
        assert _selected_tracks(app) == [2, 3]

        await pilot.press("ctrl+down")
        await pilot.pause()
        assert _subtitle_prompts(app) == [
            "[2] subrip eng — B",
            "[3] subrip eng — C",
            "[1] subrip eng — A",
        ]
        assert app.query_one(SubtitleList).highlighted == 2

        await pilot.press("ctrl+down")
        await pilot.pause()
        assert _subtitle_prompts(app) == [
            "[2] subrip eng — B",
            "[3] subrip eng — C",
            "[1] subrip eng — A",
        ]
        assert app.query_one(SubtitleList).highlighted == 2

        await pilot.press("ctrl+up")
        await pilot.pause()
        assert _subtitle_prompts(app) == [
            "[2] subrip eng — B",
            "[1] subrip eng — A",
            "[3] subrip eng — C",
        ]
        assert app.query_one(SubtitleList).highlighted == 1

        await pilot.press("ctrl+up")
        await pilot.pause()
        assert _subtitle_prompts(app) == [
            "[1] subrip eng — A",
            "[2] subrip eng — B",
            "[3] subrip eng — C",
        ]
        assert app.query_one(SubtitleList).highlighted == 0

        await pilot.press("ctrl+up")
        await pilot.pause()
        assert app.query_one(SubtitleList).highlighted == 0

    _run(_load_videos(workspace), scenario)


def test_ctrl_c_discards_open_editor_and_exits_without_changes(
    workspace: Workspace,
) -> None:
    """Ctrl+C with only uncommitted edits discards them and exits."""
    workspace.video(
        "movie.mkv",
        [workspace.stream(1), workspace.stream(2)],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the editor, edit without committing, and press Ctrl+C."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("ctrl+c")
        await pilot.pause()

    app = _run(_load_videos(workspace), scenario)
    assert app.return_value is None


def test_ctrl_c_discards_open_editor_and_committed_changes(
    workspace: Workspace,
) -> None:
    """Ctrl+C discards an open editor and committed changes and exits."""
    workspace.video("a.mkv", [workspace.stream(1)])
    workspace.video("b.mkv", [workspace.stream(2), workspace.stream(3)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Commit a change on a.mkv, start editing b.mkv, then press Ctrl+C."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("enter")
        await pilot.pause()

        await pilot.press("down")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("ctrl+c")
        await pilot.pause()

    app = _run(_load_videos(workspace), scenario)
    assert app.return_value is None


def test_exit_with_changes_shows_modal_and_enter_saves(
    workspace: Workspace,
) -> None:
    """Escape prompts, Save is focused, and Enter returns the save summary."""
    movie = workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
            workspace.stream(3, title="Spanish"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Drop track 1, move it to the end, commit, exit, and save."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("ctrl+down")
        await pilot.press("ctrl+down")
        await pilot.press("enter")
        await pilot.pause()

        await pilot.press("escape")
        await pilot.pause()

        assert isinstance(app.screen, ConfirmScreen)
        assert app.focused is not None
        assert app.focused.id == "save"

        await pilot.press("enter")
        await pilot.pause()

    app = _run(_load_videos(workspace), scenario)
    assert app.return_value == (
        f"{movie} -> reorder_subtitles_output/movie.mkv\n"
        "  subtitles (in order):\n"
        "    [2] subrip eng — Japanese\n"
        "    [3] subrip eng — Spanish\n"
        "  dropped:\n"
        "    [1] subrip eng — English"
    )


def test_save_summary_reports_none_kept_when_all_tracks_dropped(
    workspace: Workspace,
) -> None:
    """Dropping every track shows an empty kept list."""
    movie = workspace.video(
        "movie.mkv",
        [workspace.stream(1, title="English")],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Drop the only track, commit, exit, and click Save."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        await pilot.click("#save")
        await pilot.pause()

    app = _run(_load_videos(workspace), scenario)
    assert app.return_value == (
        f"{movie} -> reorder_subtitles_output/movie.mkv\n"
        "  subtitles (in order):\n"
        "    (none)\n"
        "  dropped:\n"
        "    [1] subrip eng — English"
    )


def test_save_summary_lists_changed_videos_in_list_order(
    workspace: Workspace,
) -> None:
    """Summary sections follow the video list and omit unchanged videos."""
    first = workspace.video(
        "a.mkv",
        [workspace.stream(1, title="A")],
    )
    second = workspace.video(
        "b.mkv",
        [workspace.stream(2, title="B")],
    )
    workspace.video("c.mkv", [workspace.stream(3, title="C")])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Change b.mkv first, then a.mkv, then save."""
        await pilot.press("down")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("enter")
        await pilot.pause()

        await pilot.press("up")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("enter")
        await pilot.pause()

        assert _video_prompts(app) == [
            "a.mkv  (1 track) *",
            "b.mkv  (1 track) *",
            "c.mkv  (1 track)",
        ]

        await pilot.press("escape")
        await pilot.pause()
        await pilot.click("#save")
        await pilot.pause()

    app = _run(_load_videos(workspace), scenario)
    assert app.return_value == (
        f"{first} -> reorder_subtitles_output/a.mkv\n"
        "  subtitles (in order):\n"
        "    (none)\n"
        "  dropped:\n"
        "    [1] subrip eng — A\n"
        f"{second} -> reorder_subtitles_output/b.mkv\n"
        "  subtitles (in order):\n"
        "    (none)\n"
        "  dropped:\n"
        "    [2] subrip eng — B"
    )


def test_discard_choice_returns_none(workspace: Workspace) -> None:
    """Choosing Discard after Ctrl+C exits without a result."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Make a change, exit with Escape, and click Discard."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        await pilot.click("#discard")
        await pilot.pause()

    app = _run(_load_videos(workspace), scenario)
    assert app.return_value is None


def test_cancel_choice_returns_to_app_and_focuses_video_list(
    workspace: Workspace,
) -> None:
    """Choosing Cancel dismisses the modal and refocuses the video list."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the modal and click Cancel."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()

        assert isinstance(app.screen, ConfirmScreen)

        await pilot.click("#cancel")
        await pilot.pause()

        assert not isinstance(app.screen, ConfirmScreen)
        assert app.query_one("#video-list", VideoList).has_focus
        assert _video_prompts(app) == ["movie.mkv  (1 track) *"]

    _run(_load_videos(workspace), scenario)


def test_modal_escape_cancels_without_exiting(
    workspace: Workspace,
) -> None:
    """Escape inside the modal returns to the app."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the modal and dismiss it with Escape."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("enter")
        await pilot.pause()

        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmScreen)
        assert app.query_one("#video-list", VideoList).has_focus

    _run(_load_videos(workspace), scenario)


def test_modal_ctrl_c_exits_discarding_changes(workspace: Workspace) -> None:
    """Ctrl+C inside the modal exits immediately without saving."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the modal and press Ctrl+C."""
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await pilot.press("enter")
        await pilot.pause()

        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)

        await pilot.press("ctrl+c")
        await pilot.pause()

    app = _run(_load_videos(workspace), scenario)
    assert app.return_value is None
