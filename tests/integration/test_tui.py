"""Integration tests for the public TUI boundary against real sample videos."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import anyio
import pytest
from textual.pilot import Pilot

from reorder_subtitles._core import VideoCollection
from reorder_subtitles.cli import main
from reorder_subtitles.tui import (
    ConfirmScreen,
    ReorderSubtitlesApp,
    SubtitlePreview,
)
from tests.integration.conftest import SampleVideos

pytestmark = pytest.mark.integration

SRT_HELLO = "1\n00:00:00,000 --> 00:00:01,000\nHello, world!\n\n"
SRT_KONNICHIWA = "1\n00:00:00,000 --> 00:00:01,000\nこんにちは\n\n"


async def _load_videos(directory: Path) -> VideoCollection:
    """Load videos through the CLI seam with real ffprobe."""
    captured: list[VideoCollection] = []

    async def run_app(videos: VideoCollection) -> str | None:
        """Capture the loaded video collection and produce no output."""
        captured.append(videos)
        return None

    code = await main([str(directory)], run_app=run_app)
    assert code == 0
    return captured[0]


async def _wait_for_preview(
    app: ReorderSubtitlesApp,
    pilot: Pilot,
    expected: str,
) -> None:
    """Wait until the preview pane displays *expected*."""
    preview = app.query_one(SubtitlePreview)
    with anyio.fail_after(5):
        while preview.text != expected:
            await pilot.pause()


async def _run(
    videos: VideoCollection,
    scenario: Callable[[ReorderSubtitlesApp, Pilot], Awaitable[None]],
) -> ReorderSubtitlesApp:
    """Run the TUI with *scenario* under a test pilot and return the app."""
    app = ReorderSubtitlesApp(videos, preview_debounce=0.0)
    async with app.run_test() as pilot:
        await scenario(app, pilot)
    return app


@pytest.mark.parametrize(
    ("sample", "position", "expected_label", "expected_text"),
    [
        pytest.param(
            "multi_track.mkv",
            0,
            "[2] subrip eng — English",
            SRT_HELLO,
            id="mkv-eng-subrip",
        ),
        pytest.param(
            "multi_track.mkv",
            1,
            "[3] subrip jpn",
            SRT_KONNICHIWA,
            id="mkv-jpn-subrip",
        ),
        pytest.param(
            "mov_text.mp4",
            0,
            "[1] mov_text eng",
            SRT_HELLO,
            id="mp4-mov-text",
        ),
        pytest.param(
            "webvtt.webm",
            0,
            "[1] webvtt jpn — Japanese",
            SRT_KONNICHIWA,
            id="webm-webvtt",
        ),
    ],
)
async def test_preview_extracts_raw_srt_with_real_ffmpeg(
    samples: SampleVideos,
    tmp_path: Path,
    sample: str,
    position: int,
    expected_label: str,
    expected_text: str,
) -> None:
    """Highlighting a textual track previews its exact extracted SRT text."""
    staged = samples.copy(tmp_path, sample)
    videos = await _load_videos(staged)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video, highlight the track, and check its preview."""
        await pilot.press("enter")
        await pilot.pause()
        for _ in range(position):
            await pilot.press("down")
            await pilot.pause()
        await _wait_for_preview(app, pilot, expected_text)

        preview = app.query_one(SubtitlePreview)
        assert preview.border_title == expected_label
        assert preview.text == expected_text

    await _run(videos, scenario)


async def test_preview_reports_bitmap_track_unavailable(
    samples: SampleVideos,
    tmp_path: Path,
) -> None:
    """A real PGS track is reported unavailable instead of being extracted."""
    staged = samples.copy(tmp_path, "bitmap.mkv")
    videos = await _load_videos(staged)
    expected = "Preview unavailable: bitmap subtitles cannot be previewed"

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the bitmap video and check the unavailable preview."""
        await pilot.press("enter")
        await pilot.pause()
        await _wait_for_preview(app, pilot, expected)

        preview = app.query_one(SubtitlePreview)
        assert preview.border_title == "[0] hdmv_pgs_subtitle eng — Bitmap"
        assert preview.text == expected

    await _run(videos, scenario)


async def test_preview_reports_missing_ffmpeg_from_real_path(
    samples: SampleVideos,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing real ffmpeg executable becomes an unavailable preview."""
    staged = samples.copy(tmp_path, "multi_track.mkv")
    videos = await _load_videos(staged)
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    expected = "Preview unavailable: ffmpeg is required but was not found on PATH"

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video and check the unavailable preview."""
        await pilot.press("enter")
        await pilot.pause()
        await _wait_for_preview(app, pilot, expected)

        preview = app.query_one(SubtitlePreview)
        assert preview.text == expected

    await _run(videos, scenario)


async def test_edit_reorder_commit_and_save_summary(
    samples: SampleVideos,
    tmp_path: Path,
) -> None:
    """A pilot session edits real tracks and returns the exact save summary."""
    staged = samples.copy(tmp_path, "multi_track.mkv")
    videos = await _load_videos(staged)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Preview, drop the first track, move the second up, commit, and save."""
        await pilot.press("enter")
        await pilot.pause()
        await _wait_for_preview(app, pilot, SRT_HELLO)

        await pilot.press("space")
        await pilot.press("down")
        await pilot.press("ctrl+up")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("escape")

        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("enter")

    app = await _run(videos, scenario)
    assert app.return_value == (
        f"{staged / 'multi_track.mkv'} -> reorder_subtitles_output/multi_track.mkv\n"
        "  subtitles (in order):\n"
        "    [3] subrip jpn\n"
        "  dropped:\n"
        "    [2] subrip eng — English"
    )
