"""Tests for the public CLI boundary."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

import pytest

from reorder_subtitles._errors import AppError
from reorder_subtitles.cli import main
from tests.conftest import Workspace

pytestmark = pytest.mark.unit


async def _unexpected_app(_directory: Path) -> str | None:
    """Fail if the app is launched when it should not be."""
    pytest.fail("app should not have been launched")


async def _capture_directory(
    argv: Sequence[str],
    *,
    run_app: Callable[[Path], Awaitable[str | None]] | None = None,
) -> tuple[int, list[Path], str | None]:
    """Run the CLI with an app stub that captures the requested directory."""
    captured: list[Path] = []

    async def capture(directory: Path) -> str | None:
        """Capture the directory and optionally delegate to *run_app*."""
        captured.append(directory)
        if run_app is not None:
            return await run_app(directory)
        return None

    code = await main([*argv], run_app=capture)
    return code, captured, None


async def test_cli_prints_app_result_and_returns_zero(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A successful run prints the app result and exits cleanly."""

    async def run_app(_directory: Path) -> str | None:
        """Return a canned save summary."""
        return "planned output"

    code = await main([str(workspace.root)], run_app=run_app)
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (0, "planned output\n", "")


async def test_cli_opens_app_for_empty_directory(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An empty directory is a valid browsing root and still opens the app."""
    code, captured, _ = await _capture_directory([str(workspace.root)])
    output = capsys.readouterr()

    assert (code, captured, output.out, output.err) == (
        0,
        [workspace.root],
        "",
        "",
    )


async def test_cli_reports_invalid_directory_and_returns_one(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A non-directory input is printed to stderr and returns a failure code."""
    file_path = workspace.file("not-a-directory.txt")

    code = await main([str(file_path)], run_app=_unexpected_app)
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (
        1,
        "",
        f"error: Not a directory: {file_path}\n",
    )


async def test_cli_reports_missing_ffprobe_and_returns_one(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A missing ffprobe executable becomes a clean CLI error."""
    empty_bin = workspace.directory("empty-bin")
    monkeypatch.setenv("PATH", str(empty_bin))

    code = await main([str(workspace.root)], run_app=_unexpected_app)
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (
        1,
        "",
        "error: ffprobe is required but was not found on PATH\n",
    )


async def test_cli_reports_app_error_and_returns_one(
    workspace: Workspace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An expected app startup error is printed to stderr and returns one."""

    async def run_app(_directory: Path) -> str | None:
        """Raise an expected application error."""
        raise AppError("boom")

    code = await main([str(workspace.root)], run_app=run_app)
    captured = capsys.readouterr()

    assert (code, captured.out, captured.err) == (1, "", "error: boom\n")


async def test_cli_uses_requested_directory(workspace: Workspace) -> None:
    """The parsed directory argument is passed to the app."""
    code, captured, _ = await _capture_directory([str(workspace.root)])

    assert (code, captured) == (0, [workspace.root])


async def test_cli_defaults_to_current_directory(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Omitting the directory argument uses the current working directory."""
    monkeypatch.chdir(workspace.root)

    code, captured, _ = await _capture_directory([])

    assert (code, captured) == (0, [Path()])
