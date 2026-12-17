"""Tests for the public CLI boundary."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from reorder_subtitles._core import (
    VideoCollection,
    VideoState,
)
from reorder_subtitles.cli import main
from tests.conftest import Workspace

pytestmark = pytest.mark.unit


async def _unexpected_app(_videos: object) -> str | None:
    """Fail if the app is launched when it should not be."""
    pytest.fail("app should not have been launched")


async def _capture_videos(
    workspace: Workspace,
    argv: Sequence[str],
) -> tuple[int, list[VideoState]]:
    """Run the CLI with an app stub that captures loaded videos."""
    captured: list[VideoState] = []

    async def run_app(videos: VideoCollection) -> str | None:
        """Capture the loaded videos and produce no output."""
        captured.extend(videos)
        return None

    code = await main([*argv], ffprobe_runner=workspace.runner, run_app=run_app)
    return code, captured


async def test_cli_prints_app_result_and_returns_zero(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A successful run prints the app result and exits cleanly."""
    workspace.video("movie.mkv")

    async def run_app(_videos: object) -> str | None:
        """Return a canned save summary."""
        return "planned output"

    code = await main(
        [str(workspace.root)],
        ffprobe_runner=workspace.runner,
        run_app=run_app,
    )
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (0, "planned output\n", "")


async def test_cli_reports_no_videos_and_returns_two(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An empty directory reports that no videos were found and exits 2."""
    code = await main(
        [str(workspace.root)],
        ffprobe_runner=workspace.runner,
        run_app=_unexpected_app,
    )
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (
        2,
        "",
        f"No video files found in {workspace.root}\n",
    )


async def test_cli_reports_load_error_and_returns_one(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A load failure is printed to stderr and returns a failure code."""
    file_path = workspace.file("not-a-directory.txt")

    code = await main(
        [str(file_path)],
        ffprobe_runner=workspace.runner,
        run_app=_unexpected_app,
    )
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (
        1,
        "",
        f"error: Not a directory: {file_path}\n",
    )


async def test_cli_reports_missing_ffprobe_and_returns_one(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A missing ffprobe executable becomes a clean CLI error."""
    workspace.video("movie.mkv")
    workspace.missing_ffprobe = True

    code = await main(
        [str(workspace.root)],
        ffprobe_runner=workspace.runner,
        run_app=_unexpected_app,
    )
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (
        1,
        "",
        "error: ffprobe is required but was not found on PATH\n",
    )


async def test_cli_reports_ffprobe_failure_with_stderr_and_returns_one(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A failing ffprobe command includes its stderr in the error."""
    movie = workspace.video("movie.mkv", returncode=1, stderr="Invalid data found\n")

    code = await main(
        [str(workspace.root)],
        ffprobe_runner=workspace.runner,
        run_app=_unexpected_app,
    )
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (
        1,
        "",
        f"error: ffprobe failed for {movie}: Invalid data found\n",
    )


async def test_cli_reports_ffprobe_failure_without_stderr_and_returns_one(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A failing ffprobe command without stderr reports its exit status."""
    movie = workspace.video("movie.mkv", returncode=2, stderr="")

    code = await main(
        [str(workspace.root)],
        ffprobe_runner=workspace.runner,
        run_app=_unexpected_app,
    )
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (
        1,
        "",
        f"error: ffprobe failed for {movie}: exit status 2\n",
    )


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
async def test_cli_reports_malformed_ffprobe_output(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
    stdout: str,
    fragments: tuple[str, ...],
) -> None:
    """Malformed ffprobe output becomes a clean CLI error."""
    movie = workspace.video("movie.mkv", stdout=stdout)

    code = await main(
        [str(workspace.root)],
        ffprobe_runner=workspace.runner,
        run_app=_unexpected_app,
    )
    captured = capsys.readouterr()

    assert (code, captured.out) == (1, "")
    assert captured.err.startswith(
        f"error: ffprobe returned invalid data for {movie}: ",
    )
    for fragment in fragments:
        assert fragment in captured.err


async def test_cli_passes_through_full_pydantic_validation_error(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The CLI embeds pydantic's full validation error text verbatim."""
    movie = workspace.video(
        "movie.mkv",
        stdout=json.dumps({"streams": [{"index": "nope"}]}),
    )

    code = await main(
        [str(workspace.root)],
        ffprobe_runner=workspace.runner,
        run_app=_unexpected_app,
    )
    captured = capsys.readouterr()
    lines = captured.err.splitlines()

    assert (code, captured.out) == (1, "")
    assert lines[0] == (
        f"error: ffprobe returned invalid data for {movie}: 1 validation error for FFprobePayload"
    )
    assert lines[1] == "streams.0.index"
    assert "Input should be a valid integer" in lines[2]
    assert "input_value='nope'" in lines[2]
    assert lines[3].startswith(
        "    For further information visit https://errors.pydantic.dev/",
    )


async def test_cli_loads_sorted_videos_with_checked_tracks(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Supported videos load in filename order with all tracks checked."""
    workspace.video(
        "c.webm",
        [workspace.stream(5, language="spa", title="Spanish")],
    )
    workspace.video(
        "a.mp4",
        [
            workspace.stream(2, title="English"),
            workspace.stream(3, codec="ass", language="jpn", title="Japanese"),
        ],
    )
    workspace.video("UPPER.MKV", [workspace.stream(0)])
    workspace.file("notes.txt")
    workspace.file("nested/nested.mkv")

    code, captured = await _capture_videos(workspace, [str(workspace.root)])
    output = capsys.readouterr()

    assert (code, output.out, output.err) == (0, "", "")
    assert [video.path for video in captured] == [
        workspace.root / "UPPER.MKV",
        workspace.root / "a.mp4",
        workspace.root / "c.webm",
    ]
    movie = captured[1]
    assert movie.original == movie.committed
    assert [
        (
            entry.track.index,
            entry.track.codec_name,
            entry.track.language_code,
            entry.track.title_text,
            entry.checked,
        )
        for entry in movie.original
    ] == [
        (2, "subrip", "eng", "English", True),
        (3, "ass", "jpn", "Japanese", True),
    ]


async def test_cli_preserves_raw_missing_metadata_and_stream_order(
    workspace: Workspace,
) -> None:
    """Missing metadata stays raw without reordering streams."""
    workspace.video(
        "movie.mkv",
        [
            {"index": 0},
            {"index": 1, "codec_name": "ass", "tags": {"language": "", "title": ""}},
        ],
    )

    code, captured = await _capture_videos(workspace, [str(workspace.root)])

    assert code == 0
    assert [
        (
            entry.track.index,
            entry.track.codec_name,
            entry.track.language_code,
            entry.track.title_text,
        )
        for entry in captured[0].original
    ] == [
        (0, None, None, None),
        (1, "ass", "", ""),
    ]


async def test_cli_treats_empty_ffprobe_output_as_no_tracks(
    workspace: Workspace,
) -> None:
    """Empty ffprobe output produces a video with no subtitle tracks."""
    workspace.video("movie.mkv", stdout="")

    code, captured = await _capture_videos(workspace, [str(workspace.root)])

    assert (code, captured[0].original, captured[0].committed) == (0, (), ())


async def test_cli_loads_videos_from_requested_directory(workspace: Workspace) -> None:
    """The parsed directory argument is used to load videos."""
    workspace.video("movie.mkv", [workspace.stream(0)])

    code, captured = await _capture_videos(workspace, [str(workspace.root)])

    assert (code, [video.path for video in captured]) == (
        0,
        [workspace.root / "movie.mkv"],
    )


async def test_cli_defaults_to_current_directory(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Omitting the directory argument scans the current working directory."""
    monkeypatch.chdir(workspace.root)
    workspace.video("movie.mkv")

    code, captured = await _capture_videos(workspace, [])

    assert (code, [video.path for video in captured]) == (
        0,
        [Path("movie.mkv")],
    )
