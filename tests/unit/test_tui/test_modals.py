"""TUI unit tests for modal prompts and exit confirmation."""

from __future__ import annotations

import pytest
from textual.pilot import Pilot
from textual.widgets import Button

from reorder_subtitles.tui import ReorderSubtitlesApp
from reorder_subtitles.tui._browsing import VideoTree
from reorder_subtitles.tui._modals import ConfirmScreen
from tests.conftest import Workspace
from tests.unit.test_tui._helpers import (
    _load_browser,
    _run,
    _video_prompts,
)

pytestmark = pytest.mark.unit


async def test_ctrl_c_exits_without_changes(
    workspace: Workspace,
) -> None:
    """Ctrl+C exits immediately when no changes exist."""
    workspace.video(
        "movie.mkv",
        [workspace.stream(1), workspace.stream(2)],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Focus the selector and press Ctrl+C."""
        await pilot.press("enter", "ctrl+c")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario)
    assert app.return_value is None


async def test_ctrl_c_discards_selector_and_committed_changes(
    workspace: Workspace,
) -> None:
    """Ctrl+C discards selector focus and committed changes and exits."""
    workspace.video("a.mkv", [workspace.stream(1)])
    workspace.video("b.mkv", [workspace.stream(2), workspace.stream(3)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Auto-commit a change on a.mkv, start editing b.mkv, then press Ctrl+C."""
        await pilot.press("enter", "space", "escape")

        await pilot.press("down", "enter", "space", "ctrl+c")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario)
    assert app.return_value is None


async def test_browse_escape_prompts_discard_with_cancel_focused(
    workspace: Workspace,
) -> None:
    """Escape with committed changes prompts Discard/Cancel and defaults to Cancel."""
    workspace.video(
        "movie.mkv",
        [workspace.stream(1, title="English"), workspace.stream(2, title="Japanese")],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Auto-commit a change, leave the selector, press Escape, and cancel."""
        await pilot.press("enter", "space", "escape")

        await pilot.press("escape")

        assert isinstance(app.screen, ConfirmScreen)
        assert app.focused is not None
        assert app.focused.id == "cancel"
        assert not app.query("#save")

        await pilot.press("enter")

        assert not isinstance(app.screen, ConfirmScreen)
        assert app.query_one("#video-tree", VideoTree).has_focus
        assert _video_prompts(app) == ["movie.mkv  (2 tracks) *"]

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario)
    assert app.return_value is None


async def test_discard_choice_returns_none(workspace: Workspace) -> None:
    """Choosing Discard on browse exit exits without a result."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Make a change, exit with Escape, and click Discard."""
        await pilot.press("enter", "space", "escape", "escape")
        await pilot.click("#discard")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario)
    assert app.return_value is None


async def test_cancel_choice_returns_to_app_and_focuses_video_list(
    workspace: Workspace,
) -> None:
    """Choosing Cancel dismisses the modal and refocuses the video list."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the modal and click Cancel."""
        await pilot.press("enter", "space", "escape", "escape")

        assert isinstance(app.screen, ConfirmScreen)

        await pilot.click("#cancel")

        assert not isinstance(app.screen, ConfirmScreen)
        assert app.query_one("#video-tree", VideoTree).has_focus
        assert _video_prompts(app) == ["movie.mkv  (1 track) *"]

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_modal_escape_cancels_without_exiting(
    workspace: Workspace,
) -> None:
    """Escape inside the modal returns to the app."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the modal and dismiss it with Escape."""
        await pilot.press("enter", "space", "escape")

        await pilot.press("escape")
        assert isinstance(app.screen, ConfirmScreen)

        await pilot.press("escape")
        assert not isinstance(app.screen, ConfirmScreen)
        assert app.query_one("#video-tree", VideoTree).has_focus

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_modal_ctrl_c_exits_discarding_changes(workspace: Workspace) -> None:
    """Ctrl+C inside the modal exits immediately without saving."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the modal and press Ctrl+C."""
        await pilot.press("enter", "space", "escape")

        await pilot.press("escape")
        assert isinstance(app.screen, ConfirmScreen)

        await pilot.press("ctrl+c")

    browser = await _load_browser(workspace)
    app = await _run(browser, scenario)
    assert app.return_value is None


async def test_confirm_modal_arrow_keys_navigate_buttons(
    workspace: Workspace,
) -> None:
    """Arrow keys move focus between the discard and cancel buttons and wrap."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the exit confirmation modal and walk focus around its buttons."""
        await pilot.press("enter", "space", "escape", "escape")

        assert isinstance(app.screen, ConfirmScreen)
        discard = app.screen.query_one("#discard", Button)
        cancel = app.screen.query_one("#cancel", Button)
        assert cancel.has_focus

        await pilot.press("left")
        assert discard.has_focus

        await pilot.press("up")
        assert cancel.has_focus

        await pilot.press("right")
        assert discard.has_focus

        await pilot.press("down")
        assert cancel.has_focus

    browser = await _load_browser(workspace)
    await _run(browser, scenario)
