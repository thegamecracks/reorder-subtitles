"""Integration tests for the public TUI boundary against real sample videos."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import anyio
import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Input, Label, TabbedContent

from reorder_subtitles._browser import VideoBrowser
from reorder_subtitles._ffmpeg import extract_subtitle_text
from reorder_subtitles._ffprobe import probe_subtitles
from reorder_subtitles.tui import ReorderSubtitlesApp
from reorder_subtitles.tui._browsing import VideoTree
from reorder_subtitles.tui._changes import ChangesView
from reorder_subtitles.tui._modals import SavedScreen
from reorder_subtitles.tui._preview import SubtitlePreview
from reorder_subtitles.tui._save import SaveChangesScreen
from reorder_subtitles.tui._tracks import SubtitleTrackSelector
from tests.integration.conftest import SampleVideos
from tests.integration.sample_content import BITMAP, MOV_TEXT, MULTI_TRACK, WEBVTT

pytestmark = pytest.mark.integration


async def _load_browser(directory: Path) -> VideoBrowser:
    """Build a browser backed by real ffprobe."""
    return VideoBrowser(directory, probe_subtitles)


async def _wait_for_preview(
    app: ReorderSubtitlesApp,
    pilot: Pilot,
    expected: str,
) -> None:
    """Wait until the preview pane contains *expected*, reporting its text on failure."""
    preview = app.query_one(SubtitlePreview)
    timed_out = False
    try:
        with anyio.fail_after(5):
            while expected not in preview.text:
                await pilot.pause()
    except TimeoutError:
        timed_out = True
    if timed_out:
        pytest.fail(
            "Preview did not contain the expected text before timing out.\n"
            f"Expected to find: {expected!r}\n"
            f"Actual preview text: {preview.text!r}",
            pytrace=False,
        )


def _srt_bodies(text: str) -> list[str]:
    """Return the cue payloads from extracted SRT text."""
    bodies: list[str] = []
    for block in text.strip().split("\n\n"):
        lines = block.splitlines()
        if len(lines) >= 3:
            bodies.append("\n".join(lines[2:]))
    return bodies


async def _run(
    browser: VideoBrowser,
    scenario: Callable[[ReorderSubtitlesApp, Pilot], Awaitable[None]],
) -> ReorderSubtitlesApp:
    """Run the TUI with *scenario* under a test pilot and return the app."""
    app = ReorderSubtitlesApp(browser, preview_debounce=0.0)
    async with app.run_test() as pilot:
        await _wait_for_tree_ready(app, pilot)
        await scenario(app, pilot)
    return app


async def _wait_for_tree_ready(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
    """Wait for the root listing and its probes to finish."""
    tree = app.query_one("#video-tree", VideoTree)
    with anyio.fail_after(5):
        while tree.root.data is None or not tree.root.data.loaded:
            await pilot.pause()
        while True:
            nodes = [tree.get_node_at_line(line) for line in range(tree.last_line + 1)]
            if not any(node is not None and "(probing…" in str(node.label) for node in nodes):
                break
            await pilot.pause()
        await pilot.pause()


async def _subtitle_prompts(app: ReorderSubtitlesApp) -> list[str]:
    """Return the visible subtitle-list prompts."""
    subtitle_list = app.query_one(SubtitleTrackSelector)
    return [str(option.prompt) for option in subtitle_list.options]


async def _wait_until(pilot: Pilot, predicate: Callable[[], bool]) -> None:
    """Pause until *predicate* is true, failing after five seconds."""
    with anyio.fail_after(5):
        while not predicate():
            await pilot.pause()


@pytest.mark.parametrize(
    ("sample", "expected_labels"),
    [
        pytest.param(
            MULTI_TRACK.name,
            MULTI_TRACK.expected_labels,
            id="mkv-multiple-subrip",
        ),
        pytest.param(
            MOV_TEXT.name,
            MOV_TEXT.expected_labels,
            id="mp4-mov-text",
        ),
        pytest.param(
            WEBVTT.name,
            WEBVTT.expected_labels,
            id="webm-webvtt",
        ),
        pytest.param(
            BITMAP.name,
            BITMAP.expected_labels,
            id="mkv-pgs-bitmap",
        ),
    ],
)
async def test_tui_probes_real_sample_tracks(
    samples: SampleVideos,
    tmp_path: Path,
    sample: str,
    expected_labels: tuple[str, ...],
) -> None:
    """Real ffprobe discovers the exact ordered subtitle track labels."""
    staged = samples.copy(tmp_path, sample)
    browser = await _load_browser(staged)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Inspect the revealed selector's subtitle labels."""
        assert not app.query_one(SubtitleTrackSelector).has_focus
        await pilot.press("enter")
        await pilot.pause()
        assert tuple(await _subtitle_prompts(app)) == expected_labels

    await _run(browser, scenario)


async def test_probe_failure_for_corrupt_video_is_nonfatal(
    tmp_path: Path,
) -> None:
    """A corrupt video fails per-row with an inline status instead of blocking."""
    corrupt = tmp_path / "corrupt.mkv"
    corrupt.write_bytes(b"this is not a video\n")
    browser = await _load_browser(tmp_path)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Check the inline failure status and that Enter does nothing."""
        status = app.query_one("#selector-status", Label)
        message = str(status.render())
        assert message.startswith(
            f"Probe failed: ffprobe failed for {corrupt}: ",
        )

        await pilot.press("enter")

        assert len(app.query(SubtitleTrackSelector)) == 0
        assert app.query_one("#video-tree", VideoTree).has_focus

    await _run(browser, scenario)


@pytest.mark.parametrize(
    ("sample", "position", "expected_label", "expected_body"),
    [
        pytest.param(
            MULTI_TRACK.name,
            0,
            MULTI_TRACK.tracks[0].expected_label,
            MULTI_TRACK.subtitle_text(0),
            id="mkv-eng-subrip",
        ),
        pytest.param(
            MULTI_TRACK.name,
            1,
            MULTI_TRACK.tracks[1].expected_label,
            MULTI_TRACK.subtitle_text(1),
            id="mkv-jpn-subrip",
        ),
        pytest.param(
            MOV_TEXT.name,
            0,
            MOV_TEXT.tracks[0].expected_label,
            MOV_TEXT.subtitle_text(0),
            id="mp4-mov-text",
        ),
        pytest.param(
            WEBVTT.name,
            0,
            WEBVTT.tracks[0].expected_label,
            WEBVTT.subtitle_text(0),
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
    expected_body: str,
) -> None:
    """Highlighting a textual track previews its extracted subtitle text body."""
    staged = samples.copy(tmp_path, sample)
    browser = await _load_browser(staged)

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video, highlight the track, and check its preview."""
        await pilot.press("enter")
        await pilot.pause()
        for _ in range(position):
            await pilot.press("down")
            await pilot.pause()
        await _wait_for_preview(app, pilot, expected_body)

        preview = app.query_one(SubtitlePreview)
        assert preview.border_title == expected_label
        assert _srt_bodies(preview.text) == [expected_body]

    await _run(browser, scenario)


async def test_preview_reports_bitmap_track_unavailable(
    samples: SampleVideos,
    tmp_path: Path,
) -> None:
    """A real PGS track is reported unavailable instead of being extracted."""
    staged = samples.copy(tmp_path, BITMAP.name)
    browser = await _load_browser(staged)
    expected = "Preview unavailable: bitmap subtitles cannot be previewed"

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the bitmap video and check the unavailable preview."""
        await pilot.press("enter")
        await pilot.pause()
        await _wait_for_preview(app, pilot, expected)

        preview = app.query_one(SubtitlePreview)
        assert preview.border_title == BITMAP.tracks[0].expected_label
        assert preview.text == expected

    await _run(browser, scenario)


async def test_preview_reports_missing_ffmpeg_from_real_path(
    samples: SampleVideos,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing real ffmpeg executable becomes an unavailable preview."""
    staged = samples.copy(tmp_path, MULTI_TRACK.name)
    browser = await _load_browser(staged)
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    expected = "Preview unavailable: ffmpeg is required but was not found on PATH"

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Open the video and check the unavailable preview."""
        monkeypatch.setenv("PATH", str(empty_bin))
        await pilot.press("enter")
        await pilot.pause()
        await _wait_for_preview(app, pilot, expected)

        preview = app.query_one(SubtitlePreview)
        assert preview.text == expected

    await _run(browser, scenario)


async def test_edit_reorder_commit_and_save_writes_real_output(
    samples: SampleVideos,
    tmp_path: Path,
) -> None:
    """A pilot session edits real tracks and writes the reordered output file."""
    staged = samples.copy(tmp_path, MULTI_TRACK.name)
    browser = await _load_browser(staged)
    destination = tmp_path / "out" / "multi_track.mkv"

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Preview, drop the first track, move the second up, and save."""
        await pilot.press("enter")
        await pilot.pause()
        await _wait_for_preview(app, pilot, MULTI_TRACK.subtitle_text(0))

        await pilot.press("space")
        await pilot.press("down")
        await pilot.press("ctrl+up")
        await pilot.pause()
        await pilot.press("]")
        app.query_one("#destination-root", Input).value = str(tmp_path / "out")
        await pilot.pause()
        await pilot.press("enter")

        assert isinstance(app.screen, SaveChangesScreen)
        await pilot.press("enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        await pilot.press("enter")

    app = await _run(browser, scenario)
    assert app.return_value is None
    assert destination.is_file()
    assert list(destination.parent.glob(".multi_track.*")) == []

    tracks = await probe_subtitles(destination)
    assert len(tracks) == 1
    assert tracks[0].codec_name == "subrip"
    assert tracks[0].language_code == "jpn"
    text = await extract_subtitle_text(destination, tracks[0].index)
    assert MULTI_TRACK.subtitle_text(1) in text
    assert MULTI_TRACK.subtitle_text(0) not in text


async def test_save_overwrites_real_existing_destination(
    samples: SampleVideos,
    tmp_path: Path,
) -> None:
    """Overwrite all replaces a pre-existing destination with the real output."""
    staged = samples.copy(tmp_path, MULTI_TRACK.name)
    browser = await _load_browser(staged)
    destination = tmp_path / "out" / "multi_track.mkv"
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"existing output")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Change the track order, choose Overwrite all, and save."""
        await pilot.press("enter")
        await pilot.pause()
        await _wait_for_preview(app, pilot, MULTI_TRACK.subtitle_text(0))
        await pilot.press("space")
        await pilot.press("escape", "]")
        app.query_one("#destination-root", Input).value = str(tmp_path / "out")
        await pilot.pause()
        assert " *" in app.query_one(ChangesView).text

        await pilot.press("enter")
        assert isinstance(app.screen, SaveChangesScreen)
        assert app.screen.query_one("#overwrite", Button).has_focus
        await pilot.press("enter")
        await _wait_until(pilot, lambda: isinstance(app.screen, SavedScreen))
        message = app.screen.query_one(Label)
        assert str(message.render()) == f"Successfully saved to {tmp_path / 'out'}!"
        await pilot.press("enter")

    app = await _run(browser, scenario)
    assert app.return_value is None
    assert destination.read_bytes() != b"existing output"
    tracks = await probe_subtitles(destination)
    assert len(tracks) == 1
    assert tracks[0].language_code == "jpn"


async def test_save_skip_existing_keeps_real_destination_unchanged(
    samples: SampleVideos,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Skip existing leaves the pre-existing destination untouched."""
    staged = samples.copy(tmp_path, MULTI_TRACK.name)
    browser = await _load_browser(staged)
    destination = tmp_path / "out" / "multi_track.mkv"
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"existing output")

    async def scenario(app: ReorderSubtitlesApp, pilot: Pilot) -> None:
        """Change the tracks, choose Skip existing, and verify no save runs."""
        notifications: list[str] = []

        def record(message: str, **_: object) -> None:
            notifications.append(message)

        monkeypatch.setattr(app, "notify", record)
        await pilot.press("enter")
        await pilot.pause()
        await _wait_for_preview(app, pilot, MULTI_TRACK.subtitle_text(0))
        await pilot.press("space")
        await pilot.press("escape", "]")
        app.query_one("#destination-root", Input).value = str(tmp_path / "out")
        await pilot.pause()

        await pilot.press("enter")
        assert isinstance(app.screen, SaveChangesScreen)
        await pilot.click("#skip")
        await pilot.pause()
        assert notifications == ["No files to save"]
        assert not isinstance(app.screen, SavedScreen)
        assert app.query_one("#tabs", TabbedContent).active == "changes-tab"

    await _run(browser, scenario)
    assert destination.read_bytes() == b"existing output"
