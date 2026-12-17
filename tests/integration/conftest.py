"""Shared fixtures for staging real sample videos into temporary directories."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

SAMPLE_DIR = Path(__file__).parent / "videos"


class SampleVideos:
    """Checked-in sample videos that can be copied into a temporary directory."""

    def __init__(self, source_dir: Path) -> None:
        """Store the directory containing the sample videos."""
        self._source_dir = source_dir

    def source(self, name: str) -> Path:
        """Return the checked-in path for sample *name*."""
        path = self._source_dir / name
        if not path.is_file():
            pytest.fail(f"unknown sample video: {name}")
        return path

    def copy(self, destination: Path, *names: str) -> Path:
        """Copy the named samples into *destination* and return it."""
        destination.mkdir(parents=True, exist_ok=True)
        for name in names:
            shutil.copy2(self.source(name), destination / name)
        return destination


@pytest.fixture
def samples() -> SampleVideos:
    """Return the checked-in sample videos."""
    return SampleVideos(SAMPLE_DIR)


@pytest.fixture(autouse=True, scope="session")
def _require_ffmpeg_tools() -> None:
    """Skip integration tests when real ffmpeg or ffprobe is unavailable."""
    missing = [tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None]
    if missing:
        pytest.skip(f"missing required executables: {', '.join(missing)}")
