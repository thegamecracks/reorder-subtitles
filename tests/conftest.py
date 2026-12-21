"""Shared fixtures for pairing real temp files with fake ffprobe responses."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import anyio
import pytest
from textual.screen import Screen

from reorder_subtitles._errors import ExecutableNotFoundError, FFmpegError
from reorder_subtitles._process import CommandResult


@dataclass(frozen=True)
class ProbeResponse:
    """Canned ffprobe output for one file."""

    returncode: int = 0
    stdout: str = ""
    stderr: str = ""


@dataclass(frozen=True)
class ExtractionResponse:
    """Canned subtitle extraction result for one video track."""

    text: str = ""
    returncode: int = 0
    stderr: str = ""
    delay: float = 0.0


class Workspace:
    """A temp directory whose dummy files map to fake ffprobe responses."""

    def __init__(self, root: Path) -> None:
        """Store the workspace root and initialize empty responses."""
        self.root = root
        self.missing_ffprobe = False
        self._responses: dict[Path, ProbeResponse] = {}
        self._extractions: dict[tuple[Path, int], ExtractionResponse] = {}
        self.extraction_requests: list[tuple[Path, int]] = []
        self.probe_requests: list[Path] = []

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

    def subtitle_text(
        self,
        name: str,
        stream_index: int,
        text: str = "",
        *,
        returncode: int = 0,
        stderr: str = "",
        delay: float = 0.0,
    ) -> None:
        """Register a fake subtitle text extraction result for one track."""
        path = self.root / name
        self._extractions[(path, stream_index)] = ExtractionResponse(
            text=text,
            returncode=returncode,
            stderr=stderr,
            delay=delay,
        )

    async def extractor(self, path: Path, stream_index: int) -> str:
        """Return the registered extraction result for *path* and *stream_index*."""
        self.extraction_requests.append((path, stream_index))
        if (path, stream_index) not in self._extractions:
            pytest.fail(f"unexpected extraction: {path} track {stream_index}")
        response = self._extractions[(path, stream_index)]
        if response.delay:
            await anyio.sleep(response.delay)
        if response.returncode != 0:
            raise FFmpegError(
                path,
                returncode=response.returncode,
                stderr=response.stderr,
            )
        return response.text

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

    async def runner(self, command: Sequence[str]) -> CommandResult:
        """Return the registered ffprobe result for the probed path."""
        if self.missing_ffprobe:
            raise ExecutableNotFoundError("ffprobe")
        path = await anyio.to_thread.run_sync(Path(command[-1]).resolve)
        self.probe_requests.append(path)
        if path not in self._responses:
            pytest.fail(f"unexpected ffprobe path: {path}")
        response = self._responses[path]
        return CommandResult(
            returncode=response.returncode,
            stdout=response.stdout,
            stderr=response.stderr,
        )


@pytest.fixture(scope="module")
def anyio_backend() -> str:
    """Run async tests on AnyIO's asyncio backend only."""
    return "asyncio"


@pytest.fixture(autouse=True)
def _fast_pilot_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten Textual's idle-sleep granularity so pilot waits cost less."""
    monkeypatch.setattr("textual._wait.SLEEP_GRANULARITY", 0.001)


@pytest.fixture(autouse=True)
def _disable_textual_animations(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip Textual's 300ms tab and screen animations during tests."""
    monkeypatch.setattr("textual.constants.TEXTUAL_ANIMATIONS", "none")


@pytest.fixture(autouse=True)
def _skip_textual_rendering(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip compositor painting in headless tests while keeping layout and events."""

    def _compositor_refresh(self: Screen[object]) -> None:
        """Clear dirty state without rendering segments for a headless display."""
        app = self.app
        if self is app.screen:
            self._dirty_widgets.clear()
            self._compositor._dirty_regions.clear()  # noqa: SLF001
        elif self in app._background_screens and self._compositor._dirty_regions:  # noqa: SLF001
            self._set_dirty(*self._compositor._dirty_regions)  # noqa: SLF001
            app.screen.refresh(*self._compositor._dirty_regions)  # noqa: SLF001
            self._repaint_required = True
            self._compositor._dirty_regions.clear()  # noqa: SLF001
            self._dirty_widgets.clear()
        app._update_mouse_over(self)  # noqa: SLF001

    monkeypatch.setattr(Screen, "_compositor_refresh", _compositor_refresh)


@pytest.fixture(autouse=True)
def _fast_process_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten the terminate-to-kill grace period so cleanup tests stay fast."""
    monkeypatch.setattr("reorder_subtitles._process._TERMINATE_GRACE_PERIOD", 0.01)


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    """Return a Workspace backed by tmp_path."""
    return Workspace(tmp_path)
