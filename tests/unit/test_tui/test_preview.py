"""TUI unit tests for subtitle preview."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import anyio
import pytest
from textual.pilot import Pilot

from reorder_subtitles import _process
from reorder_subtitles._process import CommandResult
from reorder_subtitles.tui import ReorderSubtitlesApp
from reorder_subtitles.tui._browsing import VideoTree
from reorder_subtitles.tui._preview import SubtitlePreview
from reorder_subtitles.tui._tracks import SubtitleTrackSelector
from tests.conftest import Workspace
from tests.unit.test_tui._helpers import (
    _FakeProcess,
    _ffmpeg_extractor,
    _install_fake_processes,
    _load_browser,
    _run,
    _subtitle_prompts,
    _wait_until,
)

pytestmark = pytest.mark.unit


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
