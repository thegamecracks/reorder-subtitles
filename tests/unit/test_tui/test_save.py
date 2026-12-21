"""TUI unit tests for save runs and save dialogs."""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from pathlib import Path

import anyio
import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Input, Label, ProgressBar, TabbedContent

from reorder_subtitles._browser import ChangedVideo
from reorder_subtitles._process import CommandResult
from reorder_subtitles._save import save_video
from reorder_subtitles.tui import ReorderSubtitlesApp
from reorder_subtitles.tui._changes import ChangesView
from reorder_subtitles.tui._modals import CanceledScreen, SavedScreen
from reorder_subtitles.tui._save import (
    SaveChangesScreen,
    SaveErrorScreen,
    SaveProgressScreen,
)
from tests.conftest import Workspace
from tests.unit.test_tui._helpers import (
    _change_both_videos,
    _LateSaveError,
    _load_browser,
    _run,
    _save_from_changes_tab,
    _video_prompts,
    _wait_until,
)

pytestmark = pytest.mark.unit


async def test_save_prompt_arrow_keys_navigate_buttons(
    workspace: Workspace,
) -> None:
    """Arrow keys move focus between Save and Cancel and Enter presses the choice."""
    workspace.video("a.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await pilot.press("enter", "space", "escape", "]")
        await pilot.press("enter")

        assert isinstance(app.screen, SaveChangesScreen)
        save = app.screen.query_one("#save", Button)
        cancel = app.screen.query_one("#cancel", Button)
        assert save.has_focus

        await pilot.press("right")
        assert cancel.has_focus

        await pilot.press("down")
        assert save.has_focus

        await pilot.press("up")
        assert cancel.has_focus

        await pilot.press("left")
        assert save.has_focus

        await pilot.press("right")
        assert cancel.has_focus
        await pilot.press("enter")
        await pilot.pause()
        assert not isinstance(app.screen, SaveChangesScreen)
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_conflict_prompt_arrow_keys_navigate_three_buttons(
    workspace: Workspace,
) -> None:
    """Arrow keys walk through Overwrite, Skip, and Cancel and wrap around."""
    workspace.video("a.mkv", [workspace.stream(1)])
    out = workspace.root / "out"
    (out / "a.mkv").parent.mkdir(parents=True)
    (out / "a.mkv").touch()

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await pilot.press("enter", "space", "escape", "]")
        app.query_one("#destination-root", Input).value = str(out)
        await pilot.pause()
        await pilot.press("enter")

        assert isinstance(app.screen, SaveChangesScreen)
        overwrite = app.screen.query_one("#overwrite", Button)
        skip = app.screen.query_one("#skip", Button)
        cancel = app.screen.query_one("#cancel", Button)
        assert overwrite.has_focus

        await pilot.press("right")
        assert skip.has_focus

        await pilot.press("down")
        assert cancel.has_focus

        await pilot.press("right")
        assert overwrite.has_focus

        await pilot.press("left")
        assert cancel.has_focus

        await pilot.press("up")
        assert skip.has_focus

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_save_error_arrow_keys_navigate_and_press_skip(
    workspace: Workspace,
) -> None:
    """Arrow keys navigate Retry, Skip, and Cancel; Enter chooses the focused button."""
    workspace.video("a.mkv", [workspace.stream(1)])
    attempts: list[str] = []

    async def saver(change: ChangedVideo) -> None:
        attempts.append(change.path.name)
        raise RuntimeError("boom")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await pilot.press("enter", "space", "escape", "]")
        await pilot.press("enter")
        await pilot.press("enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SaveErrorScreen))

        assert isinstance(app.screen, SaveErrorScreen)
        retry = app.screen.query_one("#retry", Button)
        skip = app.screen.query_one("#skip", Button)
        cancel = app.screen.query_one("#cancel", Button)
        assert retry.has_focus

        await pilot.press("right")
        assert skip.has_focus

        await pilot.press("down")
        assert cancel.has_focus

        await pilot.press("up")
        assert skip.has_focus

        await pilot.press("left")
        assert retry.has_focus

        await pilot.press("right")
        assert skip.has_focus
        await pilot.press("enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        assert attempts == ["a.mkv"]
        await pilot.press("enter")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None


async def test_save_passes_all_dropped_change_to_saver(
    workspace: Workspace,
) -> None:
    """Dropping every track passes an empty kept list to the saver."""
    movie = workspace.video(
        "movie.mkv",
        [workspace.stream(1, title="English")],
    )
    saved: list[ChangedVideo] = []

    async def saver(change: ChangedVideo) -> None:
        saved.append(change)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Drop the only track, auto-commit, and save from Changes."""
        await pilot.press("enter", "space")
        await _save_from_changes_tab(app, pilot)

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None
    assert len(saved) == 1
    assert saved[0].path == movie
    assert saved[0].destination == Path("reorder_subtitles_output/movie.mkv")
    assert saved[0].kept == ()
    assert [track.title_text for track in saved[0].dropped] == ["English"]


async def test_save_passes_changed_videos_in_list_order(
    workspace: Workspace,
) -> None:
    """The saver receives changed videos in list order and omits unchanged ones."""
    first = workspace.video(
        "a.mkv",
        [workspace.stream(1, title="A")],
    )
    second = workspace.video(
        "b.mkv",
        [workspace.stream(2, title="B")],
    )
    workspace.video("c.mkv", [workspace.stream(3, title="C")])
    saved: list[ChangedVideo] = []

    async def saver(change: ChangedVideo) -> None:
        saved.append(change)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Change b.mkv first, then a.mkv, then save."""
        await pilot.press("down", "enter", "space", "escape")

        await pilot.press("up", "enter", "space", "escape")

        assert _video_prompts(app) == [
            "a.mkv  (1 track) *",
            "b.mkv  (1 track) *",
            "c.mkv  (1 track)",
        ]

        await _save_from_changes_tab(app, pilot)

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None
    assert [(change.path, [track.title_text for track in change.dropped]) for change in saved] == [
        (first, ["A"]),
        (second, ["B"]),
    ]


async def test_save_mirrors_relative_paths_in_tree_preorder(
    workspace: Workspace,
) -> None:
    """Changed videos from subdirectories save under mirrored paths in tree order."""
    workspace.video("z.mkv", [workspace.stream(1, title="Z")])
    workspace.video("a.mkv", [workspace.stream(1, title="A")])
    workspace.directory("sub")
    nested = workspace.video("sub/b.mkv", [workspace.stream(1, title="B")])
    saved: list[ChangedVideo] = []

    async def saver(change: ChangedVideo) -> None:
        saved.append(change)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Change z.mkv and sub/b.mkv, then save."""
        await pilot.press("down", "enter", "space", "escape")

        await pilot.press("up", "up", "enter")
        with anyio.fail_after(5):
            while "b.mkv  (1 track)" not in _video_prompts(app):
                await pilot.pause()
        await pilot.press("down", "enter", "space", "escape")

        await _save_from_changes_tab(app, pilot)

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None
    assert [(change.path, change.destination) for change in saved] == [
        (nested, Path("reorder_subtitles_output/sub/b.mkv")),
        (workspace.root / "z.mkv", Path("reorder_subtitles_output/z.mkv")),
    ]


async def test_save_prompt_offers_overwrite_and_skip_for_existing_destinations(
    workspace: Workspace,
) -> None:
    """Conflicting destinations replace Save with overwrite/skip choices."""
    workspace.video("a.mkv", [workspace.stream(1)])
    workspace.video("b.mkv", [workspace.stream(2)])
    out = workspace.root / "out"
    (out / "a.mkv").parent.mkdir(parents=True)
    (out / "a.mkv").touch()
    (out / "b.mkv").touch()

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open Save after changes were refreshed before the conflicts existed."""
        await pilot.press("enter", "space", "escape")
        await pilot.press("down", "enter", "space", "escape")
        await pilot.press("]")
        app.query_one("#destination-root", Input).value = str(out)
        await pilot.pause()

        await pilot.press("enter")
        assert isinstance(app.screen, SaveChangesScreen)
        labels = [str(label.render()) for label in app.screen.query(Label)]
        assert labels == ["2 destination files already exist."]
        assert app.screen.query_one("#overwrite", Button).has_focus
        assert app.screen.query_one("#skip", Button).label.plain == "Skip existing"
        assert app.screen.query_one("#cancel", Button).label.plain == "Cancel"

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, SaveChangesScreen)
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_save_prompt_detects_conflicts_created_after_changes_refresh(
    workspace: Workspace,
) -> None:
    """Pressing Save re-checks the filesystem instead of trusting stale markers."""
    workspace.video("a.mkv", [workspace.stream(1)])
    out = workspace.root / "out"

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Refresh changes with no output file, create it, then open Save."""
        await pilot.press("enter", "space", "escape")
        await pilot.press("]")
        app.query_one("#destination-root", Input).value = str(out)
        await pilot.pause()
        assert " *" not in app.query_one(ChangesView).text

        (out / "a.mkv").parent.mkdir(parents=True, exist_ok=True)
        (out / "a.mkv").touch()
        await pilot.press("enter")

        assert isinstance(app.screen, SaveChangesScreen)
        label = app.screen.query_one(Label)
        assert str(label.render()) == "1 destination file already exists."

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_save_progress_shows_spinner_bar_and_waits_for_each_video(
    workspace: Workspace,
) -> None:
    """Saving shows per-video progress and waits for each saver call in order."""
    workspace.video("a.mkv", [workspace.stream(1, title="A")])
    workspace.video("b.mkv", [workspace.stream(2, title="B")])
    first_started = anyio.Event()
    release_first = anyio.Event()
    second_started = anyio.Event()
    release_second = anyio.Event()
    saved: list[str] = []

    async def saver(change: ChangedVideo) -> None:
        saved.append(change.path.name)
        if change.path.name == "a.mkv":
            first_started.set()
            await release_first.wait()
        else:
            second_started.set()
            await release_second.wait()

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await _change_both_videos(pilot)
        await pilot.press("]", "enter", "enter")
        await _wait_until(
            pilot,
            lambda: isinstance(app.screen, SaveProgressScreen) and first_started.is_set(),
        )
        progress = app.screen
        assert isinstance(progress, SaveProgressScreen)
        bar = progress.query_one(ProgressBar)
        label = progress.query_one("#save-progress-label", Label)
        assert progress.query_one("#save-spinner") is not None
        assert bar.total == 2
        assert bar.progress == 0
        assert str(label.render()) == "Saving 1 of 2: a.mkv"
        assert not isinstance(app.screen, SavedScreen)

        release_first.set()
        await _wait_until(pilot, second_started.is_set)
        assert bar.progress == 1
        assert str(label.render()) == "Saving 2 of 2: b.mkv"
        assert saved == ["a.mkv", "b.mkv"]

        release_second.set()
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        await pilot.press("enter")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None
    assert saved == ["a.mkv", "b.mkv"]


async def test_save_overwrite_all_writes_all_conflicting_destinations(
    workspace: Workspace,
) -> None:
    """Overwrite all replaces conflicts and passes every change to the saver."""
    workspace.video("a.mkv", [workspace.stream(1)])
    workspace.video("b.mkv", [workspace.stream(2)])
    out = workspace.root / "out"
    (out / "a.mkv").parent.mkdir(parents=True)
    (out / "a.mkv").touch()
    (out / "b.mkv").touch()
    saved: list[ChangedVideo] = []

    async def saver(change: ChangedVideo) -> None:
        saved.append(change)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await _change_both_videos(pilot)
        await pilot.press("]")
        app.query_one("#destination-root", Input).value = str(out)
        await pilot.pause()
        await pilot.press("enter")
        assert isinstance(app.screen, SaveChangesScreen)
        assert app.screen.query_one("#overwrite", Button).has_focus
        await pilot.press("enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        message = app.screen.query_one(Label)
        assert str(message.render()) == f"Successfully saved to {out}!"
        await pilot.press("enter")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None
    assert [change.path.name for change in saved] == ["a.mkv", "b.mkv"]


async def test_save_skip_existing_writes_only_new_and_reports_skips(
    workspace: Workspace,
) -> None:
    """Skip existing excludes initial and later-existing destinations."""
    workspace.video("a.mkv", [workspace.stream(1)])
    workspace.video("b.mkv", [workspace.stream(2)])
    workspace.video("c.mkv", [workspace.stream(3)])
    out = workspace.root / "out"
    (out / "a.mkv").parent.mkdir(parents=True)
    (out / "a.mkv").touch()
    saved: list[str] = []

    async def saver(change: ChangedVideo) -> None:
        saved.append(change.path.name)
        if change.path.name == "b.mkv":
            (out / "c.mkv").touch()

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await pilot.press("enter", "space", "escape")
        await pilot.press("down", "enter", "space", "escape")
        await pilot.press("down", "enter", "space", "escape")
        await pilot.press("]")
        app.query_one("#destination-root", Input).value = str(out)
        await pilot.pause()
        await pilot.press("enter")
        assert isinstance(app.screen, SaveChangesScreen)
        await pilot.click("#skip")
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        message = app.screen.query_one(Label)
        assert str(message.render()) == f"Successfully saved to {out}! (2 videos skipped)"
        await pilot.press("enter")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None
    assert saved == ["b.mkv"]


async def test_save_skip_existing_with_no_work_notifies_and_stays(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Skipping every existing destination notifies without showing progress."""
    workspace.video("a.mkv", [workspace.stream(1)])
    out = workspace.root / "out"
    (out / "a.mkv").parent.mkdir(parents=True)
    (out / "a.mkv").touch()
    saved: list[ChangedVideo] = []

    async def saver(change: ChangedVideo) -> None:
        saved.append(change)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        notifications: list[tuple[str, str]] = []

        def record(
            message: str,
            *,
            severity: str = "information",
            **_: object,
        ) -> None:
            notifications.append((message, severity))

        monkeypatch.setattr(app, "notify", record)
        await pilot.press("enter", "space", "escape", "]")
        app.query_one("#destination-root", Input).value = str(out)
        await pilot.pause()
        await pilot.press("enter")
        assert isinstance(app.screen, SaveChangesScreen)
        await pilot.click("#skip")
        await pilot.pause()

        assert notifications == [("No files to save", "information")]
        assert not isinstance(app.screen, SaveProgressScreen)
        assert not isinstance(app.screen, SavedScreen)
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"

    browser = await _load_browser(workspace)
    await _run(browser, scenario, save_video=saver)
    assert saved == []


async def test_save_error_retry_reruns_failed_video_then_completes(
    workspace: Workspace,
) -> None:
    """A failed video can be retried before continuing with the next one."""
    movie = workspace.video("a.mkv", [workspace.stream(1, title="A")])
    workspace.video("b.mkv", [workspace.stream(2, title="B")])
    attempts: list[str] = []

    async def saver(change: ChangedVideo) -> None:
        attempts.append(change.path.name)
        if change.path.name == "a.mkv" and attempts.count("a.mkv") == 1:
            raise RuntimeError("boom")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await _change_both_videos(pilot)
        await pilot.press("]", "enter", "enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SaveErrorScreen))
        error_screen = app.screen
        label = error_screen.query_one(Label)
        assert str(label.render()) == f"Save failed for {movie}: boom"
        assert error_screen.query_one("#retry", Button).has_focus

        await pilot.press("enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        message = app.screen.query_one(Label)
        assert str(message.render()) == "Successfully saved to reorder_subtitles_output!"
        await pilot.press("enter")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None
    assert attempts == ["a.mkv", "a.mkv", "b.mkv"]


async def test_save_error_skip_continues_and_counts_skipped(
    workspace: Workspace,
) -> None:
    """Skipping a failed video continues saving and reports it as skipped."""
    workspace.video("a.mkv", [workspace.stream(1)])
    workspace.video("b.mkv", [workspace.stream(2)])
    attempts: list[str] = []

    async def saver(change: ChangedVideo) -> None:
        attempts.append(change.path.name)
        if change.path.name == "a.mkv":
            raise RuntimeError("boom")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await _change_both_videos(pilot)
        await pilot.press("]", "enter", "enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SaveErrorScreen))
        await pilot.click("#skip")
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        message = app.screen.query_one(Label)
        assert str(message.render()) == (
            "Successfully saved to reorder_subtitles_output! (1 video skipped)"
        )
        await pilot.press("enter")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None
    assert attempts == ["a.mkv", "b.mkv"]


async def test_save_error_cancel_returns_to_changes_without_playing_rest(
    workspace: Workspace,
) -> None:
    """Cancelling from the error modal stops the run and returns to Changes."""
    workspace.video("a.mkv", [workspace.stream(1)])
    workspace.video("b.mkv", [workspace.stream(2)])
    attempts: list[str] = []

    async def saver(change: ChangedVideo) -> None:
        attempts.append(change.path.name)
        raise RuntimeError("boom")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await _change_both_videos(pilot)
        await pilot.press("]", "enter", "enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SaveErrorScreen))
        await pilot.click("#cancel")
        await pilot.pause()

        assert not isinstance(app.screen, SaveErrorScreen)
        assert not isinstance(app.screen, SaveProgressScreen)
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"
        assert app.query_one(ChangesView).has_focus

    browser = await _load_browser(workspace)
    await _run(browser, scenario, save_video=saver)
    assert attempts == ["a.mkv"]


@pytest.mark.parametrize("trigger", ["click", "ctrl+c", "escape"])
async def test_save_cancel_waits_for_current_video_and_shows_canceled_screen(
    workspace: Workspace,
    trigger: str,
) -> None:
    """Cancel waits for the active saver call, skips remaining videos, then returns."""
    workspace.video("a.mkv", [workspace.stream(1)])
    workspace.video("b.mkv", [workspace.stream(2)])
    workspace.video("c.mkv", [workspace.stream(3)])
    second_started = anyio.Event()
    release_second = anyio.Event()
    calls: list[str] = []

    async def saver(change: ChangedVideo) -> None:
        calls.append(change.path.name)
        if change.path.name == "b.mkv":
            second_started.set()
            await release_second.wait()

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await pilot.press("enter", "space", "escape")
        await pilot.press("down", "enter", "space", "escape")
        await pilot.press("down", "enter", "space", "escape")
        await pilot.press("]", "enter", "enter")
        await _wait_until(pilot, second_started.is_set)
        assert calls == ["a.mkv", "b.mkv"]

        if trigger == "click":
            await pilot.click("#cancel-save")
        elif trigger == "ctrl+c":
            await pilot.press("ctrl+c")
        else:
            await pilot.press("escape")
        await pilot.pause()

        assert isinstance(app.screen, SaveProgressScreen)
        label = app.screen.query_one("#save-progress-label", Label)
        assert str(label.render()) == "Cancelling after current video…"
        assert app.screen.query_one("#cancel-save", Button).disabled
        assert release_second.is_set() is False
        assert calls == ["a.mkv", "b.mkv"]

        release_second.set()
        await _wait_until(pilot, lambda: isinstance(app.screen, CanceledScreen))
        label = app.screen.query_one(Label)
        assert str(label.render()) == "Save cancelled"
        assert calls == ["a.mkv", "b.mkv"]

        await pilot.press("enter")
        await pilot.pause()
        assert not isinstance(app.screen, CanceledScreen)
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"
        assert app.query_one(ChangesView).has_focus

        await pilot.press("enter")
        assert isinstance(app.screen, SaveChangesScreen)
        await pilot.press("escape")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None


async def test_save_cancel_suppresses_failure_of_inflight_video(
    workspace: Workspace,
) -> None:
    """A late failure after cancellation was requested finishes as cancelled."""
    workspace.video("a.mkv", [workspace.stream(1)])
    workspace.video("b.mkv", [workspace.stream(2)])
    started = anyio.Event()
    release = anyio.Event()
    calls: list[str] = []

    async def saver(change: ChangedVideo) -> None:
        calls.append(change.path.name)
        started.set()
        await release.wait()
        raise _LateSaveError

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await _change_both_videos(pilot)
        await pilot.press("]", "enter", "enter")
        await _wait_until(pilot, started.is_set)
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert isinstance(app.screen, SaveProgressScreen)
        release.set()
        await _wait_until(pilot, lambda: isinstance(app.screen, CanceledScreen))
        assert not isinstance(app.screen, SaveErrorScreen)
        assert calls == ["a.mkv"]
        await pilot.press("escape")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None


async def test_save_unmount_cancels_worker_and_waits_for_cleanup(
    workspace: Workspace,
) -> None:
    """Exiting while saving cancels and awaits the save worker cleanup."""
    workspace.video("a.mkv", [workspace.stream(1)])
    started = anyio.Event()
    cleaned = anyio.Event()

    async def saver(change: ChangedVideo) -> None:
        started.set()
        try:
            await anyio.sleep_forever()
        finally:
            cleaned.set()

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await pilot.press("enter", "space", "escape", "]", "enter", "enter")
        await _wait_until(pilot, started.is_set)

    browser = await _load_browser(workspace)
    await _run(browser, scenario, save_video=saver)
    assert cleaned.is_set()


async def test_save_writer_builds_ffmpeg_command_and_replaces_temp_file(
    workspace: Workspace,
) -> None:
    """The real writer maps kept tracks in order and atomically replaces output."""
    movie = workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
            workspace.stream(3, title="Spanish"),
        ],
    )
    destination = workspace.root / "out" / "movie.mkv"
    commands: list[tuple[str, ...]] = []

    async def runner(command: Sequence[str]) -> CommandResult:
        commands.append(tuple(command))
        await anyio.Path(command[-1]).write_text("saved", encoding="utf-8")
        return CommandResult(returncode=0, stdout="", stderr="")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await pilot.press("enter", "space", "ctrl+down", "ctrl+down", "escape")
        await pilot.press("]")
        app.query_one("#destination-root", Input).value = str(workspace.root / "out")
        await pilot.pause()
        await pilot.press("enter", "enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        await pilot.press("enter")

    writer = partial(save_video, runner=runner)
    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=writer)
    assert app.return_value is None
    assert len(commands) == 1
    command = commands[0]
    assert command[:-1] == (
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(movie),
        "-map",
        "0",
        "-map",
        "-0:s",
        "-map",
        "0:2",
        "-map",
        "0:3",
        "-c",
        "copy",
    )
    temp_path = Path(command[-1])
    assert temp_path.parent == destination.parent
    assert temp_path.suffix == ".mkv"
    assert temp_path.name != destination.name
    assert await anyio.Path(destination).read_text(encoding="utf-8") == "saved"
    assert not await anyio.Path(temp_path).exists()


async def test_save_writer_failure_cleans_temp_and_shows_error(
    workspace: Workspace,
) -> None:
    """A failed real write removes its temp file and surfaces the ffmpeg detail."""
    movie = workspace.video("movie.mkv", [workspace.stream(1)])
    destination = workspace.root / "out" / "movie.mkv"
    commands: list[tuple[str, ...]] = []

    async def runner(command: Sequence[str]) -> CommandResult:
        commands.append(tuple(command))
        await anyio.Path(command[-1]).write_text("partial", encoding="utf-8")
        return CommandResult(returncode=1, stdout="", stderr="bad codec")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        await pilot.press("enter", "space", "escape", "]")
        app.query_one("#destination-root", Input).value = str(workspace.root / "out")
        await pilot.pause()
        await pilot.press("enter", "enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SaveErrorScreen))
        label = app.screen.query_one(Label)
        assert str(label.render()) == f"Save failed for {movie}: bad codec"
        await pilot.click("#cancel")
        await pilot.pause()
        assert not await anyio.Path(destination).exists()
        assert list(destination.parent.glob(".movie.*.mkv")) == []

    writer = partial(save_video, runner=runner)
    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=writer)
    assert app.return_value is None
    assert len(commands) == 1
