"""Integration tests for the public CLI boundary against real executables."""

from __future__ import annotations

from pathlib import Path

import pytest

from reorder_subtitles.cli import main
from tests.integration.conftest import SampleVideos
from tests.integration.sample_content import MULTI_TRACK

pytestmark = pytest.mark.integration


async def _unexpected_app(_directory: Path) -> str | None:
    """Fail if the app is launched when it should not be."""
    pytest.fail("app should not have been launched")


async def test_cli_reports_missing_ffprobe_from_real_path(
    samples: SampleVideos,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A missing real ffprobe executable becomes a clean CLI error."""
    staged = samples.copy(tmp_path, MULTI_TRACK.name)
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
