"""Integration tests for the public CLI boundary against real sample videos."""

from __future__ import annotations

from pathlib import Path

import pytest

from reorder_subtitles._core import TrackEntry, VideoCollection, VideoState
from reorder_subtitles._ffprobe import Track
from reorder_subtitles.cli import main
from tests.integration.conftest import SampleVideos

pytestmark = pytest.mark.integration


async def _unexpected_app(_videos: object) -> str | None:
    """Fail if the app is launched when it should not be."""
    pytest.fail("app should not have been launched")


async def _capture_videos(directory: Path) -> tuple[int, list[VideoState]]:
    """Run the CLI with real ffprobe and capture the loaded videos."""
    captured: list[VideoState] = []

    async def run_app(videos: VideoCollection) -> str | None:
        """Capture the loaded videos and produce no output."""
        captured.extend(videos)
        return None

    code = await main([str(directory)], run_app=run_app)
    return code, captured


@pytest.mark.parametrize(
    ("sample", "expected_tracks"),
    [
        pytest.param(
            "multi_track.mkv",
            (
                Track(2, "subrip", "eng", "English"),
                Track(3, "subrip", "jpn", None),
            ),
            id="mkv-multiple-subrip",
        ),
        pytest.param(
            "mov_text.mp4",
            (Track(1, "mov_text", "eng", None),),
            id="mp4-mov-text",
        ),
        pytest.param(
            "webvtt.webm",
            (Track(1, "webvtt", "jpn", "Japanese"),),
            id="webm-webvtt",
        ),
        pytest.param(
            "bitmap.mkv",
            (Track(0, "hdmv_pgs_subtitle", "eng", "Bitmap"),),
            id="mkv-pgs-bitmap",
        ),
    ],
)
async def test_cli_probes_real_sample_tracks(
    samples: SampleVideos,
    tmp_path: Path,
    sample: str,
    expected_tracks: tuple[Track, ...],
) -> None:
    """Real ffprobe discovers the exact ordered subtitle tracks and metadata."""
    staged = samples.copy(tmp_path, sample)

    code, videos = await _capture_videos(staged)

    assert code == 0
    assert len(videos) == 1
    assert videos[0].path == staged / sample
    assert videos[0].original == tuple(TrackEntry(track, checked=True) for track in expected_tracks)


async def test_cli_reports_ffprobe_failure_for_corrupt_video(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A non-media file with a video extension fails through real ffprobe."""
    corrupt = tmp_path / "corrupt.mkv"
    corrupt.write_bytes(b"this is not a video\n")

    code = await main([str(tmp_path)], run_app=_unexpected_app)
    captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    assert captured.err.startswith(f"error: ffprobe failed for {corrupt}: ")
    assert captured.err.endswith("\n")


async def test_cli_reports_missing_ffprobe_from_real_path(
    samples: SampleVideos,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A missing real ffprobe executable becomes a clean CLI error."""
    staged = samples.copy(tmp_path, "multi_track.mkv")
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))

    code = await main([str(staged)], run_app=_unexpected_app)
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (
        1,
        "",
        "error: ffprobe is required but was not found on PATH\n",
    )
