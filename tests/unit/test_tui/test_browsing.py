"""TUI unit tests for browsing and probing videos."""

from __future__ import annotations

import json
from collections.abc import Sequence
from functools import partial
from pathlib import Path

import anyio
import pytest
from textual.pilot import Pilot
from textual.widgets import Label

from reorder_subtitles._browser import VideoBrowser
from reorder_subtitles._ffprobe import probe_subtitles
from reorder_subtitles._process import CommandResult
from reorder_subtitles.tui import ReorderSubtitlesApp
from reorder_subtitles.tui._browsing import VideoTree
from reorder_subtitles.tui._preview import SubtitlePreview
from reorder_subtitles.tui._tracks import SubtitleTrackSelector
from tests.conftest import Workspace
from tests.unit.test_tui._helpers import (
    _load_browser,
    _run,
    _subtitle_prompts,
    _video_prompts,
    _visible_labels,
    _wait_until,
)

pytestmark = pytest.mark.unit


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
