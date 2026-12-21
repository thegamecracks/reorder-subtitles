"""TUI unit tests for the Changes tab and destination root."""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.pilot import Pilot
from textual.widgets import Input, Label, TabbedContent

from reorder_subtitles._browser import ChangedVideo
from reorder_subtitles.tui import ReorderSubtitlesApp
from reorder_subtitles.tui._changes import ChangesView
from reorder_subtitles.tui._modals import SavedScreen
from reorder_subtitles.tui._save import (
    SaveChangesScreen,
)
from reorder_subtitles.tui._tracks import SubtitleTrackSelector
from tests.conftest import Workspace
from tests.unit.test_tui._helpers import (
    _load_browser,
    _run,
    _selected_tracks,
    _wait_until,
)

pytestmark = pytest.mark.unit


async def test_changes_tab_shows_live_committed_changes_and_empty_state(
    workspace: Workspace,
) -> None:
    """The changes tab starts empty and lists only changed videos in tree order."""
    first = workspace.video(
        "a.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    second = workspace.video(
        "b.mkv",
        [
            workspace.stream(3, title="French"),
            workspace.stream(4, title="Spanish"),
        ],
    )
    workspace.video("c.mkv", [workspace.stream(5, title="Unchanged")])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Edit two videos, then inspect the changes tab."""
        changes = app.query_one(ChangesView)
        assert changes.text == "No changes yet"

        await pilot.press("enter", "space", "ctrl+down", "escape")
        await pilot.press("down", "enter", "ctrl+down", "escape")

        await pilot.press("]")
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"
        assert changes.text == (
            f"{first} -> reorder_subtitles_output/a.mkv\n"
            "  subtitles (in order):\n"
            "    [2] subrip eng — Japanese\n"
            "  dropped:\n"
            "    [1] subrip eng — English\n"
            f"{second} -> reorder_subtitles_output/b.mkv\n"
            "  subtitles (in order):\n"
            "    [4] subrip eng — Spanish\n"
            "    [3] subrip eng — French"
        )

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_changes_tab_switching_preserves_selector_and_escape_returns(
    workspace: Workspace,
) -> None:
    """Switching tabs preserves selector state, and Escape on Changes returns."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Auto-commit a toggle, switch tabs both ways, and return with Escape."""
        await pilot.press("enter", "space")
        selector = app.query_one(SubtitleTrackSelector)
        assert selector.has_focus
        assert _selected_tracks(app) == [2]

        await pilot.press("]")
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"
        assert app.focused is None
        assert len(app.query(SubtitleTrackSelector)) == 1
        assert _selected_tracks(app) == [2]

        await pilot.press("[")
        assert app.query_one("#tabs", TabbedContent).active == "browse-tab"
        assert selector.has_focus
        assert _selected_tracks(app) == [2]

        await pilot.press("]")
        await pilot.press("escape")

        assert app.query_one("#tabs", TabbedContent).active == "browse-tab"
        assert selector.has_focus
        assert _selected_tracks(app) == [2]

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


@pytest.mark.parametrize("save_key", ["enter", "ctrl+s"])
@pytest.mark.parametrize("dismiss", ["enter", "escape", "click"])
async def test_changes_tab_save_flow_shows_success_prompt_then_exits(
    workspace: Workspace,
    save_key: str,
    dismiss: str,
) -> None:
    """Enter or Ctrl+S saves from Changes, shows the OK prompt, then exits."""
    movie = workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
            workspace.stream(3, title="Spanish"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Drop track 1, move it to the end, commit, and save from Changes."""
        await pilot.press("enter", "space", "ctrl+down", "ctrl+down")
        await pilot.press("]")

        await pilot.press(save_key)
        assert isinstance(app.screen, SaveChangesScreen)
        assert app.focused is not None
        assert app.focused.id == "save"

        await pilot.press("enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        message = app.screen.query_one(Label)
        assert str(message.render()) == ("Successfully saved to reorder_subtitles_output!")

        if dismiss == "click":
            await pilot.click("#ok")
        else:
            await pilot.press(dismiss)

    saved: list[ChangedVideo] = []

    async def saver(change: ChangedVideo) -> None:
        saved.append(change)

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None
    assert len(saved) == 1
    assert saved[0].path == movie
    assert [track.title_text for track in saved[0].kept] == ["Japanese", "Spanish"]
    assert [track.title_text for track in saved[0].dropped] == ["English"]


async def test_changes_tab_save_cancel_returns_focus_to_changes(
    workspace: Workspace,
) -> None:
    """Cancelling the save prompt keeps the app open on the Changes tab."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Make a change, open the save prompt on Changes, and cancel."""
        await pilot.press("enter", "space", "]", "tab", "tab")
        await pilot.press("enter")
        assert isinstance(app.screen, SaveChangesScreen)

        await pilot.press("escape")

        assert not isinstance(app.screen, SaveChangesScreen)
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"
        assert app.query_one(ChangesView).has_focus

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario)
    assert app.return_value is None


async def test_changes_tab_save_with_no_changes_notifies_instead_of_prompting(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enter and Ctrl+S notify when there are no committed changes."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Press both save keys on an empty Changes tab."""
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
        await pilot.press("]")

        await pilot.press("enter")
        await pilot.press("ctrl+s")

        assert notifications == [
            ("No changes to save", "information"),
            ("No changes to save", "information"),
        ]
        assert not isinstance(app.screen, SaveChangesScreen)
        assert app.focused is None

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_destination_root_input_updates_changes_live_and_saves(
    workspace: Workspace,
) -> None:
    """Editing the destination root updates destinations and the save result."""
    movie = workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Type a custom root, submit it, then save from the changes view."""
        await pilot.press("enter", "space", "]")
        input_widget = app.query_one("#destination-root", Input)
        changes = app.query_one(ChangesView)
        assert input_widget.value == "reorder_subtitles_output"
        assert "reorder_subtitles_output/movie.mkv" in changes.text

        await pilot.press("tab")
        assert input_widget.has_focus
        await pilot.press("ctrl+shift+a", "backspace", "o", "u", "t")
        assert "out/movie.mkv" in changes.text

        await pilot.press("enter")
        assert changes.has_focus
        assert not isinstance(app.screen, SaveChangesScreen)

        await pilot.press("enter")
        assert isinstance(app.screen, SaveChangesScreen)
        await pilot.press("enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        message = app.screen.query_one(Label)
        assert str(message.render()) == "Successfully saved to out!"
        await pilot.press("enter")

    saved: list[ChangedVideo] = []

    async def saver(change: ChangedVideo) -> None:
        saved.append(change)

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None
    assert len(saved) == 1
    assert saved[0].path == movie
    assert saved[0].destination == Path("out/movie.mkv")
    assert [track.title_text for track in saved[0].dropped] == [None]


async def test_destination_root_input_blank_falls_back_to_default(
    workspace: Workspace,
) -> None:
    """Clearing or whitespace-only input uses the default destination root."""
    movie = workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Clear the input, then enter only spaces."""
        await pilot.press("enter", "space", "]")
        changes = app.query_one(ChangesView)
        input_widget = app.query_one("#destination-root", Input)
        await pilot.press("tab")
        assert input_widget.has_focus

        await pilot.press("ctrl+shift+a", "backspace")
        assert f"{movie} -> reorder_subtitles_output/movie.mkv" in changes.text

        await pilot.press("space")
        assert f"{movie} -> reorder_subtitles_output/movie.mkv" in changes.text

        await pilot.press("enter")
        assert input_widget.value == "reorder_subtitles_output"
        assert changes.has_focus

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_destination_root_input_escape_and_ctrl_s_behavior(
    workspace: Workspace,
) -> None:
    """Escape leaves the input first, and Ctrl+S saves from inside the input."""
    movie = workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Check Escape focus handling and Ctrl+S with a typed root."""
        await pilot.press("enter", "space", "]")
        input_widget = app.query_one("#destination-root", Input)
        await pilot.press("tab")
        assert input_widget.has_focus

        await pilot.press("escape")
        assert app.focused is None
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"

        await pilot.press("escape")
        assert app.query_one("#tabs", TabbedContent).active == "browse-tab"

        await pilot.press("]")
        await pilot.press("tab")
        await pilot.press("ctrl+shift+a", "backspace", "a", "l", "t")
        await pilot.press("ctrl+s")
        assert isinstance(app.screen, SaveChangesScreen)
        await pilot.press("enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        message = app.screen.query_one(Label)
        assert str(message.render()) == "Successfully saved to alt!"
        await pilot.press("enter")

    saved: list[ChangedVideo] = []

    async def saver(change: ChangedVideo) -> None:
        saved.append(change)

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario, save_video=saver)
    assert app.return_value is None
    assert len(saved) == 1
    assert saved[0].path == movie
    assert saved[0].destination == Path("alt/movie.mkv")


async def test_destination_root_input_expands_home(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A leading tilde in the destination root expands to the home directory."""
    workspace.video("movie.mkv", [workspace.stream(1)])
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Type a home-relative destination root and check the destination."""
        await pilot.press("enter", "space", "]")
        changes = app.query_one(ChangesView)
        await pilot.press("tab")
        await pilot.press("ctrl+shift+a", "backspace", "~", "/", "o", "u", "t")
        assert f"{home / 'out' / 'movie.mkv'}" in changes.text

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_changes_tab_starts_unfocused_and_tab_cycles_through_controls(
    workspace: Workspace,
) -> None:
    """Tab from an unfocused Changes tab focuses the input, then the changes view."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Check initial focus, default Tab order, and literal brackets in input."""
        await pilot.press("enter", "space", "]")
        input_widget = app.query_one("#destination-root", Input)
        changes = app.query_one(ChangesView)
        assert app.focused is None

        await pilot.press("tab")
        assert input_widget.has_focus

        await pilot.press("ctrl+shift+a", "backspace", "o", "u", "t", "[", "]")
        assert input_widget.value == "out[]"
        assert "out[]/movie.mkv" in changes.text
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"

        await pilot.press("tab")
        assert changes.has_focus
        await pilot.press("tab")
        assert input_widget.has_focus

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_save_cancel_from_destination_root_restores_input_focus(
    workspace: Workspace,
) -> None:
    """Cancelling the save prompt restores whichever widget opened it."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open Save from the input and cancel."""
        await pilot.press("enter", "space", "]", "tab")
        input_widget = app.query_one("#destination-root", Input)
        assert input_widget.has_focus

        await pilot.press("ctrl+s")
        assert isinstance(app.screen, SaveChangesScreen)

        await pilot.press("escape")
        assert not isinstance(app.screen, SaveChangesScreen)
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"
        assert input_widget.has_focus

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_changes_tab_marks_existing_destinations_with_star(
    workspace: Workspace,
) -> None:
    """Existing destination paths are marked and refresh with the filesystem."""
    workspace.video("a.mkv", [workspace.stream(1, title="A")])
    workspace.video("b.mkv", [workspace.stream(2, title="B")])
    out = workspace.root / "out"
    existing = out / "b.mkv"
    existing.parent.mkdir(parents=True)
    existing.touch()

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Change both videos, inspect markers, then remove and recreate a file."""
        await pilot.press("enter", "space", "escape")
        await pilot.press("down", "enter", "space", "escape")
        await pilot.press("]")
        app.query_one("#destination-root", Input).value = str(out)
        await pilot.pause()

        changes = app.query_one(ChangesView)
        assert f"{workspace.root / 'a.mkv'} -> {out / 'a.mkv'}\n" in changes.text
        assert f"{workspace.root / 'b.mkv'} -> {existing} *\n" in changes.text

        existing.unlink()
        await pilot.press("[", "]")
        assert f"{existing} *\n" not in changes.text
        assert f"{workspace.root / 'b.mkv'} -> {existing}\n" in changes.text

        existing.touch()
        await pilot.press("[", "]")
        assert f"{workspace.root / 'b.mkv'} -> {existing} *\n" in changes.text

    browser = await _load_browser(workspace)
    await _run(browser, scenario)
