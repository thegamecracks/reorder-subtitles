"""Tests for the public TUI boundary driven through Textual's pilot."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from functools import partial
from pathlib import Path

import anyio
import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Input, Label, ProgressBar, TabbedContent

from reorder_subtitles import _process
from reorder_subtitles._browser import ChangedVideo, VideoBrowser
from reorder_subtitles._ffmpeg import extract_subtitle_text
from reorder_subtitles._ffprobe import probe_subtitles
from reorder_subtitles._process import CommandResult, CommandRunner
from reorder_subtitles._save import SaveRun, VideoSaver, save_video
from reorder_subtitles.tui import (
    CanceledScreen,
    ChangesView,
    ConfirmScreen,
    ReorderSubtitlesApp,
    SaveChangesScreen,
    SavedScreen,
    SaveErrorScreen,
    SaveProgressScreen,
    SubtitlePreview,
    SubtitleTrackSelector,
    VideoTree,
)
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


async def test_startup_focuses_video_tree_and_space_is_a_noop(
    workspace: Workspace,
) -> None:
    """Startup highlights the first video, reveals its selector, and keeps tree focus."""
    workspace.video("b.mkv", [])
    workspace.video(
        "a.mkv",
        [workspace.stream(1), workspace.stream(2)],
    )
    workspace.video("c.mkv", [workspace.stream(3)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Check initial focus, prompts, and Space behavior."""
        video_tree = app.query_one("#video-tree", VideoTree)
        assert video_tree.has_focus
        assert video_tree.cursor_node is not None
        assert video_tree.cursor_node.data is not None
        assert video_tree.cursor_node.data.path == workspace.root / "a.mkv"
        assert _video_prompts(app) == [
            "a.mkv  (2 tracks)",
            "b.mkv  (no subtitle tracks)",
            "c.mkv  (1 track)",
        ]

        selector = app.query_one(SubtitleTrackSelector)
        assert not selector.has_focus
        assert selector.highlighted is None
        assert app.query_one(SubtitlePreview).text == "Press Enter to load preview"

        await pilot.press("space")

        assert len(app.query(SubtitleTrackSelector)) == 1
        assert video_tree.cursor_node is not None
        assert video_tree.cursor_node.data is not None
        assert video_tree.cursor_node.data.path == workspace.root / "a.mkv"
        assert video_tree.has_focus
        assert _video_prompts(app) == [
            "a.mkv  (2 tracks)",
            "b.mkv  (no subtitle tracks)",
            "c.mkv  (1 track)",
        ]

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_opening_video_shows_tracks_labels_and_focus(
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

        subtitle_list = app.query_one(SubtitleTrackSelector)
        assert subtitle_list.has_focus
        assert subtitle_list.highlighted == 0
        assert _subtitle_prompts(app) == [
            "[1] subrip eng — English",
            "[2] ? und",
            "[3] ass jpn",
        ]

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_opening_video_shows_read_only_preview_and_keeps_list_focus(
    workspace: Workspace,
) -> None:
    """The preview pane is read-only, non-focusable, and titled with the first track."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video and inspect the preview pane."""
        await pilot.press("enter")

        preview = app.query_one(SubtitlePreview)
        assert preview.read_only
        assert not preview.can_focus
        assert not preview.has_focus
        assert app.query_one(SubtitleTrackSelector).has_focus
        assert preview.border_title == "[1] subrip eng — English"

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_preview_title_follows_keyboard_and_mouse_highlight(
    workspace: Workspace,
) -> None:
    """Moving the highlight with keys or the mouse updates the preview title."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Highlight tracks with keys and hover, then close the editor."""
        await pilot.press("enter")
        preview = app.query_one(SubtitlePreview)

        await pilot.press("down")
        assert preview.border_title == "[2] subrip eng — Japanese"

        await pilot.hover(SubtitleTrackSelector, offset=(2, 1))
        assert app.query_one(SubtitleTrackSelector).highlighted == 0
        assert preview.border_title == "[1] subrip eng — English"

        await pilot.press("escape")
        assert len(app.query(SubtitleTrackSelector)) == 1
        assert app.query_one("#video-tree", VideoTree).has_focus
        assert app.query_one(SubtitleTrackSelector).highlighted == 0
        assert preview.border_title == "[1] subrip eng — English"

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_preview_shows_raw_srt_for_highlighted_track(
    workspace: Workspace,
) -> None:
    """Highlighting a track loads and shows its raw SRT text."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    first = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"
    second = "1\n00:00:03,000 --> 00:00:04,000\nWorld\n"
    workspace.subtitle_text("movie.mkv", 1, first)
    workspace.subtitle_text("movie.mkv", 2, second)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video and move between tracks."""
        await pilot.press("enter")
        await pilot.pause()

        preview = app.query_one(SubtitlePreview)
        assert preview.border_title == "[1] subrip eng — English"
        assert preview.text == first

        await pilot.press("down")
        await pilot.pause()

        assert preview.border_title == "[2] subrip eng — Japanese"
        assert preview.text == second

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=workspace.extractor)


async def test_preview_caches_successes_and_failures(workspace: Workspace) -> None:
    """Cached successes and failures display immediately on re-highlight."""
    movie = workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    first = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"
    workspace.subtitle_text("movie.mkv", 1, first)
    workspace.subtitle_text(
        "movie.mkv",
        2,
        returncode=1,
        stderr="\nInvalid data\nmore detail\n",
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Visit both tracks twice and reopen the video."""
        await pilot.press("enter")
        await pilot.pause()
        preview = app.query_one(SubtitlePreview)
        assert preview.text == first

        await pilot.press("down")
        await pilot.pause()
        assert preview.text == ("Preview unavailable: ffmpeg exited with status 1: Invalid data")

        await pilot.press("up")
        await pilot.pause()
        assert preview.text == first

        await pilot.press("down")
        await pilot.pause()
        assert preview.text.startswith("Preview unavailable:")

        await pilot.press("escape")
        await pilot.pause()
        assert preview.text.startswith("Preview unavailable:")

        await pilot.press("enter")
        await pilot.pause()
        assert preview.text.startswith("Preview unavailable:")

        await pilot.press("up")
        await pilot.pause()
        assert preview.text == first

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=workspace.extractor)
    assert workspace.extraction_requests == [
        (movie, 1),
        (movie, 2),
    ]


async def test_preview_shows_placeholder_for_empty_subtitle_text(
    workspace: Workspace,
) -> None:
    """An empty extracted track shows a placeholder."""
    workspace.video("movie.mkv", [workspace.stream(1)])
    workspace.subtitle_text("movie.mkv", 1, "")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video and check the empty preview."""
        await pilot.press("enter")
        await pilot.pause()

        assert app.query_one(SubtitlePreview).text == "(no subtitle text)"

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=workspace.extractor)


async def test_preview_debounces_highlight_changes(workspace: Workspace) -> None:
    """Only the latest highlighted track is extracted after the debounce."""
    movie = workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    workspace.subtitle_text("movie.mkv", 1, "first")
    workspace.subtitle_text("movie.mkv", 2, "second")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open, highlight another track quickly, and wait out the debounce."""
        await pilot.press("enter")
        preview = app.query_one(SubtitlePreview)
        assert preview.text == "Loading subtitles…"
        assert workspace.extraction_requests == []

        await pilot.press("down")
        assert preview.text == "Loading subtitles…"
        assert preview.border_title == "[2] subrip eng — Japanese"
        assert workspace.extraction_requests == []

        await _wait_until(pilot, lambda: preview.text == "second")

        assert preview.text == "second"
        assert workspace.extraction_requests == [(movie, 2)]

    await _run(
        await _load_browser(workspace),
        scenario,
        extractor=workspace.extractor,
        preview_debounce=0.2,
    )


async def test_cached_preview_shows_immediately_without_debounce(
    workspace: Workspace,
) -> None:
    """Re-highlighting a cached track bypasses the debounce and loading state."""
    movie = workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    workspace.subtitle_text("movie.mkv", 1, "first")
    workspace.subtitle_text("movie.mkv", 2, "second")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Load the first track, start the second, then return to the first."""
        await pilot.press("enter")
        preview = app.query_one(SubtitlePreview)
        await _wait_until(pilot, lambda: preview.text == "first")

        await pilot.press("down")
        assert preview.text == "Loading subtitles…"

        await pilot.press("up")
        assert preview.text == "first"

        await pilot.pause()
        assert preview.text == "first"
        assert workspace.extraction_requests == [(movie, 1)]

    await _run(
        await _load_browser(workspace),
        scenario,
        extractor=workspace.extractor,
        preview_debounce=0.2,
    )


async def test_preview_cancels_stale_load_and_ignores_late_result(
    workspace: Workspace,
) -> None:
    """Changing the highlight cancels the previous extraction and keeps the latest."""
    movie = workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    workspace.subtitle_text("movie.mkv", 2, "second")
    started = anyio.Event()
    late_returned = anyio.Event()

    async def extractor(path: Path, stream_index: int) -> str:
        """Block track 1 until cancelled, then return a stale result."""
        if stream_index == 1:
            workspace.extraction_requests.append((path, stream_index))
            started.set()
            try:
                await anyio.sleep_forever()
            except anyio.get_cancelled_exc_class():
                late_returned.set()
                return "first"
        return await workspace.extractor(path, stream_index)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Start a blocked extraction, switch tracks, and ignore its late result."""
        await pilot.press("enter")
        await _wait_until(pilot, started.is_set)
        preview = app.query_one(SubtitlePreview)
        assert preview.text == "Loading subtitles…"

        await pilot.press("down")
        await _wait_until(pilot, late_returned.is_set)
        await _wait_until(pilot, lambda: preview.text == "second")
        await pilot.pause()
        assert preview.text == "second"
        assert preview.border_title == "[2] subrip eng — Japanese"

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=extractor)
    assert workspace.extraction_requests == [(movie, 1), (movie, 2)]


async def test_preview_worker_survives_unexpected_extractor_error(
    workspace: Workspace,
) -> None:
    """An unexpected extractor error becomes unavailable without killing previews."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )

    async def extractor(_path: Path, stream_index: int) -> str:
        """Fail unexpectedly on the first track and succeed on the second."""
        if stream_index == 1:
            raise RuntimeError("boom")
        return "second"

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video, trigger the error, then highlight the second track."""
        await pilot.press("enter")
        await pilot.pause()

        preview = app.query_one(SubtitlePreview)
        assert preview.text == "Preview unavailable: unexpected error: boom"
        assert preview.border_title == "[1] subrip eng — English"

        await pilot.press("down")
        await pilot.pause()

        assert preview.text == "second"
        assert preview.border_title == "[2] subrip eng — Japanese"

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=extractor)


async def test_leaving_selector_cancels_load_and_shows_placeholder(
    workspace: Workspace,
) -> None:
    """Leaving the selector cancels extraction and shows the uncached placeholder."""
    workspace.video("movie.mkv", [workspace.stream(1)])
    started = anyio.Event()
    late_returned = anyio.Event()

    async def extractor(_path: Path, _stream_index: int) -> str:
        """Block until cancelled, then return a stale result."""
        started.set()
        try:
            await anyio.sleep_forever()
        except anyio.get_cancelled_exc_class():
            pass
        late_returned.set()
        return "late"

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Start a blocked extraction, close the editor, and discard its result."""
        await pilot.press("enter")
        await _wait_until(pilot, started.is_set)
        preview = app.query_one(SubtitlePreview)
        assert preview.text == "Loading subtitles…"

        await pilot.press("escape")
        await _wait_until(pilot, late_returned.is_set)
        await pilot.pause()
        assert preview.text == "Press Enter to load preview"
        assert preview.border_title == "[1] subrip eng"
        assert app.query_one("#video-tree", VideoTree).has_focus

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=extractor)


async def test_preview_reports_bitmap_tracks_without_extracting(
    workspace: Workspace,
) -> None:
    """Bitmap subtitle codecs are reported unavailable without invoking extraction."""
    workspace.video(
        "movie.mkv",
        [workspace.stream(1, codec="hdmv_pgs_subtitle")],
    )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video and inspect the bitmap track's preview."""
        await pilot.press("enter")
        await pilot.pause()

        assert app.query_one(SubtitlePreview).text == (
            "Preview unavailable: bitmap subtitles cannot be previewed"
        )

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=workspace.extractor)
    assert workspace.extraction_requests == []


async def test_ffmpeg_extracts_mapped_stream_and_shows_raw_srt(
    workspace: Workspace,
) -> None:
    """The default extractor runs ffmpeg for the track's stream and shows its SRT."""
    movie = workspace.video("movie.mkv", [workspace.stream(5, title="English")])
    raw = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"
    commands: list[tuple[str, ...]] = []

    async def runner(command: Sequence[str]) -> CommandResult:
        """Record the ffmpeg command and return canned subtitle text."""
        commands.append(tuple(command))
        return CommandResult(returncode=0, stdout=raw, stderr="")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video and inspect the extracted preview."""
        await pilot.press("enter")
        await pilot.pause()

        assert app.query_one(SubtitlePreview).text == raw

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=_ffmpeg_extractor(runner))
    assert commands == [
        (
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-i",
            str(movie),
            "-map",
            "0:5",
            "-f",
            "srt",
            "-",
        ),
    ]


async def test_ffmpeg_failure_shows_concise_unavailable_message(
    workspace: Workspace,
) -> None:
    """A failing ffmpeg process becomes a concise preview error."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def runner(_command: Sequence[str]) -> CommandResult:
        """Return a failing ffmpeg result."""
        return CommandResult(
            returncode=2,
            stdout="",
            stderr="\nInvalid data\nmore detail\n",
        )

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video and inspect the failure message."""
        await pilot.press("enter")
        await pilot.pause()

        assert app.query_one(SubtitlePreview).text == (
            "Preview unavailable: ffmpeg exited with status 2: Invalid data"
        )

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=_ffmpeg_extractor(runner))


async def test_missing_ffmpeg_shows_unavailable_message(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing ffmpeg executable becomes a clean preview error."""
    workspace.video("movie.mkv", [workspace.stream(1)])

    async def open_process(
        _command: Sequence[str],
        **_: object,
    ) -> _FakeProcess:
        """Simulate ffmpeg missing from PATH."""
        raise FileNotFoundError

    monkeypatch.setattr(_process, "open_process", open_process)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video and inspect the missing-executable message."""
        await pilot.press("enter")
        await pilot.pause()

        assert app.query_one(SubtitlePreview).text == (
            "Preview unavailable: ffmpeg is required but was not found on PATH"
        )

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=None)


async def test_cancelling_preview_terminates_ffmpeg_process(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changing the highlight terminates the previous ffmpeg process."""
    workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    first = _FakeProcess(block=True)
    second = _FakeProcess(stdout=b"second")
    commands = _install_fake_processes(monkeypatch, first, second)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Start a blocking extraction, switch tracks, and check cleanup."""
        await pilot.press("enter")
        await _wait_until(pilot, lambda: bool(commands))
        assert app.query_one(SubtitlePreview).text == "Loading subtitles…"

        await pilot.press("down")
        await _wait_until(
            pilot,
            lambda: app.query_one(SubtitlePreview).text == "second",
        )

        assert first.terminate_calls == 1
        assert first.kill_calls == 0

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=None)


async def test_app_exit_waits_for_inflight_ffmpeg_cleanup(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exiting while ffmpeg runs waits for terminate and kill cleanup."""
    workspace.video("movie.mkv", [workspace.stream(1)])
    process = _FakeProcess(block=True, terminate_stalls=True)
    commands = _install_fake_processes(monkeypatch, process)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Start a blocking extraction and exit the app with Ctrl+C."""
        await pilot.press("enter")
        preview = app.query_one(SubtitlePreview)
        await _wait_until(pilot, lambda: bool(commands))
        assert preview.text == "Loading subtitles…"
        await pilot.press("ctrl+c")

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=None)
    assert process.terminate_calls == 1
    assert process.kill_calls == 1


async def test_cancelling_preview_kills_ffmpeg_after_grace_period(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ffmpeg process that ignores terminate is killed after the grace period."""
    workspace.video("movie.mkv", [workspace.stream(1)])
    process = _FakeProcess(block=True, terminate_stalls=True)
    commands = _install_fake_processes(monkeypatch, process)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Start a blocking extraction, close the editor, and wait for the kill."""
        await pilot.press("enter")
        await _wait_until(pilot, lambda: bool(commands))

        await pilot.press("escape")
        await _wait_until(pilot, lambda: process.kill_calls == 1)

        assert process.terminate_calls == 1
        assert app.query_one(SubtitlePreview).text == "Press Enter to load preview"

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=None)


async def test_trackless_video_shows_inline_status_and_ignores_enter(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A trackless video shows an inline status and Enter does nothing."""
    workspace.video("empty.mkv", [])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Press Enter on the trackless video and check the inline status."""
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
        status = app.query_one("#selector-status", Label)
        assert str(status.render()) == "No subtitle tracks"
        assert app.query_one(SubtitlePreview).text == ""

        await pilot.press("enter")

        assert notifications == []
        assert len(app.query(SubtitleTrackSelector)) == 0
        assert app.query_one("#video-tree", VideoTree).has_focus

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_probe_failure_shows_inline_status_and_ignores_enter(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed probe shows an inline status and Enter does nothing."""
    movie = workspace.video("bad.mkv", returncode=1, stderr="Invalid data found\n")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Check the failure label, inline status, and no notification."""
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
        assert _video_prompts(app) == ["bad.mkv  (probe failed)"]
        status = app.query_one("#selector-status", Label)
        assert str(status.render()) == (
            f"Probe failed: ffprobe failed for {movie}: Invalid data found"
        )

        await pilot.press("enter")

        assert notifications == []
        assert len(app.query(SubtitleTrackSelector)) == 0
        assert app.query_one("#video-tree", VideoTree).has_focus

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_probe_failure_for_missing_ffprobe_shows_inline_status(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An executable failure after preflight becomes an inline probe failure."""
    workspace.video("movie.mkv")
    workspace.missing_ffprobe = True

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Check the failure label and inline status."""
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
        assert _video_prompts(app) == ["movie.mkv  (probe failed)"]
        status = app.query_one("#selector-status", Label)
        assert str(status.render()) == (
            "Probe failed: ffprobe is required but was not found on PATH"
        )

        await pilot.press("enter")

        assert notifications == []

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


@pytest.mark.parametrize(
    ("stdout", "fragments"),
    [
        pytest.param(
            "not json",
            ("1 validation error for FFprobePayload", "Invalid JSON"),
            id="invalid-json",
        ),
        pytest.param(
            "[]",
            ("1 validation error for FFprobePayload", "Input should be an object"),
            id="non-object-payload",
        ),
        pytest.param(
            json.dumps({"streams": None}),
            ("streams", "Input should be a valid array"),
            id="streams-null",
        ),
        pytest.param(
            json.dumps({"streams": ["bad"]}),
            ("streams.0", "Input should be an object"),
            id="stream-not-object",
        ),
        pytest.param(
            json.dumps({"streams": [{"codec_name": "subrip"}]}),
            ("streams.0.index", "Field required"),
            id="missing-index",
        ),
        pytest.param(
            json.dumps({"streams": [{"index": "nope"}]}),
            ("streams.0.index", "Input should be a valid integer"),
            id="invalid-index",
        ),
        pytest.param(
            json.dumps({"streams": [{"index": "3"}]}),
            ("streams.0.index", "Input should be a valid integer"),
            id="strict-index-string",
        ),
        pytest.param(
            json.dumps({"streams": [{"index": 0, "codec_name": 5}]}),
            ("streams.0.codec_name", "Input should be a valid string"),
            id="strict-codec-name",
        ),
        pytest.param(
            json.dumps({"streams": [{"index": 0, "tags": {"language": 5}}]}),
            ("streams.0.tags.language", "Input should be a valid string"),
            id="strict-tag-value",
        ),
    ],
)
async def test_malformed_ffprobe_output_becomes_probe_failure(
    workspace: Workspace,
    stdout: str,
    fragments: tuple[str, ...],
) -> None:
    """Malformed ffprobe output is reported through the inline failure status."""
    movie = workspace.video("movie.mkv", stdout=stdout)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Inspect the failed row's inline status."""
        assert _video_prompts(app) == ["movie.mkv  (probe failed)"]
        status = app.query_one("#selector-status", Label)
        message = str(status.render())
        assert message.startswith(
            f"Probe failed: ffprobe returned invalid data for {movie}: ",
        )
        for fragment in fragments:
            assert fragment in message

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_empty_ffprobe_output_is_treated_as_no_tracks(
    workspace: Workspace,
) -> None:
    """Empty ffprobe output produces a trackless video row."""
    workspace.video("movie.mkv", stdout="")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Check the trackless prompt."""
        assert _video_prompts(app) == ["movie.mkv  (no subtitle tracks)"]

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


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


async def test_reveal_memory_and_preview_stability_within_video(
    workspace: Workspace,
) -> None:
    """Unfocused reveal uses placeholders; moving a track keeps its preview."""
    movie = workspace.video(
        "movie.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    workspace.subtitle_text("movie.mkv", 1, "first")
    workspace.subtitle_text("movie.mkv", 2, "second")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Focus the selector, reorder the second track, and return to it."""
        selector = app.query_one(SubtitleTrackSelector)
        preview = app.query_one(SubtitlePreview)
        assert not selector.has_focus
        assert selector.highlighted is None
        assert preview.text == "Press Enter to load preview"
        assert workspace.extraction_requests == []

        await pilot.press("enter")
        await _wait_until(pilot, lambda: preview.text == "first")
        assert selector.has_focus
        assert selector.highlighted == 0

        await pilot.press("down")
        await _wait_until(pilot, lambda: preview.text == "second")

        await pilot.press("ctrl+up")
        assert _subtitle_prompts(app) == [
            "[2] subrip eng — Japanese",
            "[1] subrip eng — English",
        ]
        assert selector.highlighted == 0
        assert preview.text == "second"
        assert workspace.extraction_requests == [(movie, 1), (movie, 2)]

        await pilot.press("escape")
        assert not selector.has_focus
        assert selector.highlighted == 0
        assert preview.text == "second"

        await pilot.press("enter")
        assert selector.has_focus
        assert selector.highlighted == 0
        assert preview.text == "second"
        assert workspace.extraction_requests == [(movie, 1), (movie, 2)]

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=workspace.extractor)


async def test_video_switch_uses_placeholder_or_cached_remembered_preview(
    workspace: Workspace,
) -> None:
    """Switching videos avoids extraction and restores cached remembered previews."""
    movie_a = workspace.video(
        "a.mkv",
        [
            workspace.stream(1, title="English"),
            workspace.stream(2, title="Japanese"),
        ],
    )
    movie_b = workspace.video("b.mkv", [workspace.stream(9, title="French")])
    workspace.subtitle_text("a.mkv", 1, "first")
    workspace.subtitle_text("a.mkv", 2, "second")
    workspace.subtitle_text("b.mkv", 9, "french")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Browse from a.mkv to b.mkv and back without new extraction."""
        preview = app.query_one(SubtitlePreview)
        await pilot.press("enter")
        await _wait_until(pilot, lambda: preview.text == "first")
        await pilot.press("down")
        await _wait_until(pilot, lambda: preview.text == "second")
        await pilot.press("escape", "down")

        selector_b = app.query_one(SubtitleTrackSelector)
        assert selector_b.highlighted is None
        assert preview.text == "Press Enter to load preview"
        assert workspace.extraction_requests == [(movie_a, 1), (movie_a, 2)]

        await pilot.press("enter")
        await _wait_until(pilot, lambda: preview.text == "french")
        await pilot.press("escape", "up")

        selector_a = app.query_one(SubtitleTrackSelector)
        assert not selector_a.has_focus
        assert selector_a.highlighted == 1
        assert preview.text == "second"
        assert workspace.extraction_requests == [
            (movie_a, 1),
            (movie_a, 2),
            (movie_b, 9),
        ]

        await pilot.press("enter")
        assert selector_a.has_focus
        assert selector_a.highlighted == 1
        assert preview.text == "second"

    browser = await _load_browser(workspace)
    await _run(browser, scenario, extractor=workspace.extractor)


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


async def test_video_tree_hides_non_videos_and_dot_entries(
    workspace: Workspace,
) -> None:
    """The tree shows the root, visible directories, and visible videos only."""
    workspace.video("a.mkv", [workspace.stream(1)])
    workspace.video("b.mkv", [workspace.stream(4)])
    workspace.file("notes.txt")
    workspace.file(".hidden.txt")
    workspace.video(".hidden.mkv", [workspace.stream(2)])
    workspace.directory(".hidden-dir")
    workspace.directory("empty")
    workspace.directory("sub")
    workspace.video("sub/nested.mkv", [workspace.stream(3)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Inspect visible labels, lazy probing, and directory navigation."""
        root_label = workspace.root.resolve().name
        assert _visible_labels(app) == [
            root_label,
            "empty",
            "sub",
            "a.mkv  (1 track)",
            "b.mkv  (1 track)",
        ]
        assert workspace.probe_requests == [
            (workspace.root / "a.mkv").resolve(),
            (workspace.root / "b.mkv").resolve(),
        ]

        tree = app.query_one("#video-tree", VideoTree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.path == workspace.root / "a.mkv"

        await pilot.press("up", "space")
        assert _visible_labels(app) == [
            root_label,
            "empty",
            "sub",
            "a.mkv  (1 track)",
            "b.mkv  (1 track)",
        ]

        await pilot.press("enter")
        with anyio.fail_after(5):
            while "nested.mkv  (1 track)" not in _video_prompts(app):
                await pilot.pause()
        assert _visible_labels(app) == [
            root_label,
            "empty",
            "sub",
            "nested.mkv  (1 track)",
            "a.mkv  (1 track)",
            "b.mkv  (1 track)",
        ]
        assert workspace.probe_requests == [
            (workspace.root / "a.mkv").resolve(),
            (workspace.root / "b.mkv").resolve(),
            (workspace.root / "sub" / "nested.mkv").resolve(),
        ]

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_video_tree_root_cannot_collapse_on_enter(
    workspace: Workspace,
) -> None:
    """Enter on the root row leaves the tree expanded."""
    workspace.video("a.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Move to the root and press Enter."""
        tree = app.query_one("#video-tree", VideoTree)
        await pilot.press("up")
        assert tree.cursor_node is tree.root

        await pilot.press("enter")

        assert tree.root.is_expanded
        assert _video_prompts(app) == ["a.mkv  (1 track)"]

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


async def test_video_tree_reuses_cached_listing_and_probes(
    workspace: Workspace,
) -> None:
    """Collapsing and re-expanding a directory does not reload or re-probe it."""
    workspace.directory("sub")
    nested = workspace.video("sub/nested.mkv", [workspace.stream(1)])

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Expand, collapse, and re-expand the subdirectory."""
        await pilot.press("down", "enter")
        with anyio.fail_after(5):
            while "nested.mkv  (1 track)" not in _video_prompts(app):
                await pilot.pause()
        assert workspace.probe_requests == [nested.resolve()]

        await pilot.press("enter")
        assert _video_prompts(app) == []

        await pilot.press("enter")
        assert _video_prompts(app) == ["nested.mkv  (1 track)"]
        assert workspace.probe_requests == [nested.resolve()]

    browser = await _load_browser(workspace)
    await _run(browser, scenario)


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


async def test_highlighted_unprobed_video_shows_inline_probing_status(
    workspace: Workspace,
) -> None:
    """Highlighting an unprobed video immediately probes it with inline status."""
    workspace.video("movie.mkv", [workspace.stream(1, title="English")])
    started = anyio.Event()
    release = anyio.Event()

    async def delayed_runner(command: Sequence[str]) -> CommandResult:
        """Wait until released before probing the video."""
        started.set()
        await release.wait()
        return await workspace.runner(command)

    browser = VideoBrowser(
        workspace.root,
        partial(probe_subtitles, runner=delayed_runner),
    )
    app = ReorderSubtitlesApp(browser, preview_debounce=0.0)
    async with app.run_test() as pilot:
        tree = app.query_one("#video-tree", VideoTree)
        with anyio.fail_after(5):
            while tree.root.data is None or not tree.root.data.loaded:
                await pilot.pause()
        await _wait_until(pilot, started.is_set)
        await _wait_until(pilot, lambda: bool(app.query("#selector-status")))

        status = app.query_one("#selector-status", Label)
        assert str(status.render()) == "Probing subtitle tracks…"
        assert len(app.query(SubtitleTrackSelector)) == 0

        await pilot.press("enter")
        assert tree.has_focus
        assert len(app.query(SubtitleTrackSelector)) == 0

        release.set()
        await _wait_until(pilot, lambda: bool(app.query(SubtitleTrackSelector)))
        selector = app.query_one(SubtitleTrackSelector)
        assert not selector.has_focus
        assert selector.highlighted is None
        assert app.query_one(SubtitlePreview).text == "Press Enter to load preview"


async def test_highlighted_video_probes_immediately_and_dedupes_queued_request(
    workspace: Workspace,
) -> None:
    """A highlighted video probes while an earlier queued probe is blocked."""
    first = workspace.video("a.mkv", [workspace.stream(1, title="English")])
    second = workspace.video("b.mkv", [workspace.stream(2, title="Japanese")])
    started = anyio.Event()
    release = anyio.Event()
    started_paths: list[Path] = []

    async def delayed_runner(command: Sequence[str]) -> CommandResult:
        """Block the first queued probe until the test releases it."""
        path = await anyio.to_thread.run_sync(Path(command[-1]).resolve)
        started_paths.append(path)
        if path == first.resolve():
            started.set()
            await release.wait()
        return await workspace.runner(command)

    browser = VideoBrowser(
        workspace.root,
        partial(probe_subtitles, runner=delayed_runner),
    )
    app = ReorderSubtitlesApp(browser, preview_debounce=0.0)
    async with app.run_test() as pilot:
        tree = app.query_one("#video-tree", VideoTree)
        with anyio.fail_after(5):
            while tree.root.data is None or not tree.root.data.loaded:
                await pilot.pause()
        await _wait_until(pilot, started.is_set)

        await pilot.press("down")
        await _wait_until(pilot, lambda: bool(app.query(SubtitleTrackSelector)))

        selector = app.query_one(SubtitleTrackSelector)
        assert selector.path == second
        assert _subtitle_prompts(app) == ["[2] subrip eng — Japanese"]
        assert _video_prompts(app) == [
            "a.mkv  (probing…)",
            "b.mkv  (1 track)",
        ]
        assert not release.is_set()

        release.set()
        await _wait_until(
            pilot,
            lambda: "a.mkv  (1 track)" in _video_prompts(app),
        )
        assert started_paths == [first.resolve(), second.resolve()]
        assert sorted(workspace.probe_requests) == sorted(
            [first.resolve(), second.resolve()],
        )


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


async def _change_both_videos(pilot: Pilot) -> None:
    """Drop one track from the first two videos in tree order."""
    await pilot.press("enter", "space", "escape")
    await pilot.press("down", "enter", "space", "escape")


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
