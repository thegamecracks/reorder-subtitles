"""Tests for the CLI entrypoint."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from reorder_subtitles.cli import main
from reorder_subtitles.core import CommandResult, VideoState


def _unexpected_app(_videos: list[VideoState]) -> str | None:
    """Fail if the app is launched when it should not be."""
    raise AssertionError("app should not have been launched")


def test_cli_prints_app_result_and_returns_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A successful run prints the app result and exits cleanly."""
    (tmp_path / "movie.mkv").touch()

    def runner(_command: Sequence[str]) -> CommandResult:
        """Return a video with no subtitle tracks."""
        return CommandResult(returncode=0, stdout=json.dumps({"streams": []}), stderr="")

    def run_app(_videos: list[VideoState]) -> str | None:
        """Return a canned save summary."""
        return "planned output"

    code = main([str(tmp_path)], ffprobe_runner=runner, run_app=run_app)
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (0, "planned output\n", "")


def test_cli_reports_no_videos_and_returns_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An empty directory reports that no videos were found."""
    code = main([str(tmp_path)], run_app=_unexpected_app)
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (
        0,
        "",
        f"No video files found in {tmp_path}\n",
    )


def test_cli_reports_load_error_and_returns_one(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A load failure is printed to stderr and returns a failure code."""
    file_path = tmp_path / "not-a-directory.txt"
    file_path.touch()

    code = main([str(file_path)], run_app=_unexpected_app)
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (
        1,
        "",
        f"error: Not a directory: {file_path}\n",
    )


def test_cli_loads_videos_from_requested_directory(tmp_path: Path) -> None:
    """The parsed directory argument is used to load videos."""
    (tmp_path / "movie.mkv").touch()
    seen: list[list[VideoState]] = []

    def runner(_command: Sequence[str]) -> CommandResult:
        """Return a video with one subtitle track."""
        stdout = json.dumps({"streams": [{"index": 0}]})
        return CommandResult(returncode=0, stdout=stdout, stderr="")

    def run_app(videos: list[VideoState]) -> str | None:
        """Capture the loaded videos."""
        seen.append(videos)
        return None

    code = main([str(tmp_path)], ffprobe_runner=runner, run_app=run_app)

    assert (code, [video.path for video in seen[0]]) == (
        0,
        [tmp_path / "movie.mkv"],
    )


def test_cli_defaults_to_current_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Omitting the directory argument scans the current working directory."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "movie.mkv").touch()
    seen: list[list[VideoState]] = []

    def runner(_command: Sequence[str]) -> CommandResult:
        """Return a video with no subtitle tracks."""
        return CommandResult(returncode=0, stdout=json.dumps({"streams": []}), stderr="")

    def run_app(videos: list[VideoState]) -> str | None:
        """Capture the loaded videos."""
        seen.append(videos)
        return None

    code = main([], ffprobe_runner=runner, run_app=run_app)

    assert (code, [video.path for video in seen[0]]) == (
        0,
        [Path("movie.mkv")],
    )
