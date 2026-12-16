"""Shared fixtures for pairing real temp files with fake ffprobe responses."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest


@dataclass(frozen=True)
class FakeCommandResult:
    """Captured result returned by the fake ffprobe runner."""

    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class ProbeResponse:
    """Canned ffprobe output for one file."""

    returncode: int = 0
    stdout: str = ""
    stderr: str = ""


class Workspace:
    """A temp directory whose dummy files map to fake ffprobe responses."""

    def __init__(self, root: Path) -> None:
        """Store the workspace root and initialize empty responses."""
        self.root = root
        self.missing_ffprobe = False
        self._responses: dict[Path, ProbeResponse] = {}

    @staticmethod
    def stream(
        index: int,
        *,
        codec: str | None = "subrip",
        language: str | None = "eng",
        title: str | None = None,
    ) -> dict[str, object]:
        """Build an ffprobe stream entry, omitting None metadata fields."""
        stream: dict[str, object] = {"index": index}
        if codec is not None:
            stream["codec_name"] = codec
        tags: dict[str, object] = {}
        if language is not None:
            tags["language"] = language
        if title is not None:
            tags["title"] = title
        if tags:
            stream["tags"] = tags
        return stream

    def video(
        self,
        name: str,
        streams: Sequence[dict[str, object]] | None = None,
        *,
        stdout: str | None = None,
        returncode: int = 0,
        stderr: str = "",
    ) -> Path:
        """Create a dummy video file and register its ffprobe response."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        if stdout is None:
            stdout = json.dumps({"streams": list(streams or [])})
        self._responses[path.resolve()] = ProbeResponse(
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
        )
        return path

    def file(self, name: str) -> Path:
        """Create a non-video file."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def directory(self, name: str) -> Path:
        """Create a subdirectory."""
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def runner(self, command: Sequence[str]) -> Any:  # noqa: ANN401
        """Return the registered ffprobe result for the probed path."""
        if self.missing_ffprobe:
            raise FileNotFoundError
        path = Path(command[-1]).resolve()
        if path not in self._responses:
            raise AssertionError(f"unexpected ffprobe path: {path}")
        response = self._responses[path]
        return FakeCommandResult(
            returncode=response.returncode,
            stdout=response.stdout,
            stderr=response.stderr,
        )


@pytest.fixture(autouse=True)
def _fast_pilot_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten Textual's idle-sleep granularity so pilot waits cost less."""
    monkeypatch.setattr("textual._wait.SLEEP_GRANULARITY", 0.001)


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    """Return a Workspace backed by tmp_path."""
    return Workspace(tmp_path)
