"""Shared fakes and pilot helpers for TUI unit tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from functools import partial
from pathlib import Path

import anyio
import pytest
from textual.pilot import Pilot

from reorder_subtitles import _process
from reorder_subtitles._browser import ChangedVideo, VideoBrowser
from reorder_subtitles._ffmpeg import extract_subtitle_text
from reorder_subtitles._ffprobe import probe_subtitles
from reorder_subtitles._process import CommandRunner
from reorder_subtitles._save import SaveRun, VideoSaver
from reorder_subtitles.tui import ReorderSubtitlesApp
from reorder_subtitles.tui._browsing import VideoTree
from reorder_subtitles.tui._modals import SavedScreen
from reorder_subtitles.tui._tracks import SubtitleTrackSelector
from tests.conftest import Workspace

pytestmark = pytest.mark.unit


async def _load_browser(workspace: Workspace) -> VideoBrowser:
    """Build a browser with fake probing over real temp files."""
    return VideoBrowser(
        workspace.root,
        partial(probe_subtitles, runner=workspace.runner),
    )


async def _empty_extractor(_path: Path, _stream_index: int) -> str:
    """Return no subtitle text so tests without preview assertions stay hermetic."""
    return ""


class _FakeStream:
    """Async stream yielding canned bytes for the fake process."""

    def __init__(self, data: bytes) -> None:
        """Store the bytes to yield."""
        self._data = data

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """Yield the canned bytes once, if any."""
        if self._data:
            yield self._data


class _FakeProcess:
    """Minimal AnyIO process stand-in for ffmpeg process-boundary tests."""

    def __init__(
        self,
        *,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int = 0,
        block: bool = False,
        terminate_stalls: bool = False,
    ) -> None:
        """Store canned output and behavior for the fake process."""
        self.stdout = _FakeStream(stdout)
        self.stderr = _FakeStream(stderr)
        self._returncode = returncode
        self._block = block
        self._terminate_stalls = terminate_stalls
        self.returncode: int | None = None
        self.terminate_calls = 0
        self.kill_calls = 0
        self._exited = anyio.Event()

    async def aclose(self) -> None:
        """Close the fake process."""

    def terminate(self) -> None:
        """Record termination and exit unless configured to stall."""
        self.terminate_calls += 1
        if not self._terminate_stalls:
            self.returncode = -15
            self._exited.set()

    def kill(self) -> None:
        """Record the kill and exit."""
        self.kill_calls += 1
        self.returncode = -9
        self._exited.set()

    async def wait(self) -> int:
        """Wait until the process exits and return its code."""
        if not self._block:
            self.returncode = self._returncode
            self._exited.set()
        await self._exited.wait()
        assert self.returncode is not None
        return self.returncode


def _install_fake_processes(
    monkeypatch: pytest.MonkeyPatch,
    *processes: _FakeProcess,
) -> list[tuple[str, ...]]:
    """Replace AnyIO process creation with a sequence of fake processes."""
    commands: list[tuple[str, ...]] = []
    pending = list(processes)

    async def open_process(
        command: Sequence[str],
        **_: object,
    ) -> _FakeProcess:
        """Record the command and return the next fake process."""
        commands.append(tuple(command))
        return pending.pop(0)

    monkeypatch.setattr(_process, "open_process", open_process)
    return commands


def _ffmpeg_extractor(
    runner: CommandRunner,
) -> Callable[[Path, int], Awaitable[str]]:
    """Bind *runner* to the real ffmpeg extractor for the TUI extractor seam."""

    async def extract(path: Path, stream_index: int) -> str:
        return await extract_subtitle_text(path, stream_index, runner=runner)

    return extract


async def _noop_saver(_change: ChangedVideo) -> None:
    """Do nothing so unit tests never invoke real ffmpeg while saving."""


class _LateSaveError(Exception):
    """Test failure raised after cancellation has already been requested."""


async def _run(
    browser: VideoBrowser,
    scenario: Callable[[ReorderSubtitlesApp, Pilot], Awaitable[None]],
    *,
    extractor: Callable[[Path, int], Awaitable[str]] | None = _empty_extractor,
    preview_debounce: float = 0.0,
    save_video: VideoSaver = _noop_saver,
) -> ReorderSubtitlesApp:
    """Run the TUI with *scenario* under a test pilot and return the app."""
    factory = partial(SaveRun, save_video=save_video)
    if extractor is None:
        app = ReorderSubtitlesApp(
            browser,
            preview_debounce=preview_debounce,
            save_session_factory=factory,
        )
    else:
        app = ReorderSubtitlesApp(
            browser,
            extractor=extractor,
            preview_debounce=preview_debounce,
            save_session_factory=factory,
        )

    async with app.run_test() as pilot:
        await _wait_for_tree_ready(app, pilot)
        await scenario(app, pilot)
    return app


async def _wait_for_tree_ready(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
    """Wait for the root listing and its probes to finish."""
    tree = app.query_one("#video-tree", VideoTree)
    with anyio.fail_after(5):
        while tree.root.data is None or not tree.root.data.loaded:
            await pilot.pause()
    await _wait_for_probes(app, pilot)


async def _wait_for_probes(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
    """Wait until no visible video row is still probing."""
    tree = app.query_one("#video-tree", VideoTree)
    with anyio.fail_after(5):
        while True:
            nodes = [tree.get_node_at_line(line) for line in range(tree.last_line + 1)]
            if not any(node is not None and "(probing…" in str(node.label) for node in nodes):
                break
            await pilot.pause()
        await pilot.pause()


def _visible_labels(app: ReorderSubtitlesApp) -> list[str]:
    """Return every visible tree row label, including the root and directories."""
    tree = app.query_one("#video-tree", VideoTree)
    labels: list[str] = []
    for line in range(tree.last_line + 1):
        node = tree.get_node_at_line(line)
        if node is not None:
            labels.append(str(node.label))
    return labels


def _video_prompts(app: ReorderSubtitlesApp) -> list[str]:
    """Return the visible video-tree row labels."""
    tree = app.query_one("#video-tree", VideoTree)
    prompts: list[str] = []
    for line in range(tree.last_line + 1):
        node = tree.get_node_at_line(line)
        if node is not None and not node.allow_expand:
            prompts.append(str(node.label))
    return prompts


def _subtitle_prompts(app: ReorderSubtitlesApp) -> list[str]:
    """Return the visible subtitle-list prompts."""
    subtitle_list = app.query_one(SubtitleTrackSelector)
    return [str(option.prompt) for option in subtitle_list.options]


def _selected_tracks(app: ReorderSubtitlesApp) -> list[int]:
    """Return the selected (kept) track values in list order."""
    return list(app.query_one(SubtitleTrackSelector).selected)


async def _save_from_changes_tab(
    app: ReorderSubtitlesApp,
    pilot: Pilot,
) -> None:
    """Open Changes, confirm Save, wait for success, and acknowledge it."""
    await pilot.press("]", "enter", "enter")
    await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
    await pilot.press("enter")


async def _wait_until(pilot: Pilot, predicate: Callable[[], bool]) -> None:
    """Pause until *predicate* is true, failing after five seconds."""
    with anyio.fail_after(5):
        while not predicate():
            await pilot.pause()


async def _change_both_videos(pilot: Pilot) -> None:
    """Drop one track from the first two videos in tree order."""
    await pilot.press("enter", "space", "escape")
    await pilot.press("down", "enter", "space", "escape")
