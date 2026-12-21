"""Shared track metadata and instruction text for integration sample videos."""

from __future__ import annotations

from dataclasses import dataclass

MULTI_TRACK_ENGLISH = (
    "Step 1: Press Enter to open the subtitle tracks. Use Up and Down to preview each track."
)
MULTI_TRACK_JAPANESE = (
    "ステップ1: Enterを押して字幕トラックを開きます。UpとDownで各トラックをプレビューできます。"
)
MOV_TEXT_ENGLISH = "Step 2: Press Space to drop a track, then press ] to open the Changes tab."
WEBVTT_JAPANESE = "ステップ3: 保存先ルートを入力してEnterを押し、Ctrl+Sで保存します。"


@dataclass(frozen=True)
class TrackContent:
    """One subtitle track's metadata and optional instruction text."""

    stream_index: int
    codec_name: str
    language_code: str
    title: str | None
    subtitle_text: str | None

    @property
    def expected_label(self) -> str:
        """Return the label expected from the TUI's subtitle track selector."""
        label = f"[{self.stream_index}] {self.codec_name} {self.language_code}"
        if self.title:
            label = f"{label} — {self.title}"
        return label


@dataclass(frozen=True)
class SampleContent:
    """One sample video's filename and subtitle tracks."""

    name: str
    tracks: tuple[TrackContent, ...]

    @property
    def expected_labels(self) -> tuple[str, ...]:
        """Return the expected subtitle track labels in order."""
        return tuple(track.expected_label for track in self.tracks)

    def subtitle_text(self, position: int) -> str:
        """Return the instruction text for the track at *position*."""
        text = self.tracks[position].subtitle_text
        assert text is not None, f"{self.name} track {position} has no subtitle text"
        return text


MULTI_TRACK = SampleContent(
    name="multi_track.mkv",
    tracks=(
        TrackContent(
            stream_index=2,
            codec_name="subrip",
            language_code="eng",
            title="English",
            subtitle_text=MULTI_TRACK_ENGLISH,
        ),
        TrackContent(
            stream_index=3,
            codec_name="subrip",
            language_code="jpn",
            title=None,
            subtitle_text=MULTI_TRACK_JAPANESE,
        ),
    ),
)

MOV_TEXT = SampleContent(
    name="mov_text.mp4",
    tracks=(
        TrackContent(
            stream_index=1,
            codec_name="mov_text",
            language_code="eng",
            title=None,
            subtitle_text=MOV_TEXT_ENGLISH,
        ),
    ),
)

WEBVTT = SampleContent(
    name="webvtt.webm",
    tracks=(
        TrackContent(
            stream_index=1,
            codec_name="webvtt",
            language_code="jpn",
            title="Japanese",
            subtitle_text=WEBVTT_JAPANESE,
        ),
    ),
)

BITMAP = SampleContent(
    name="bitmap.mkv",
    tracks=(
        TrackContent(
            stream_index=0,
            codec_name="hdmv_pgs_subtitle",
            language_code="eng",
            title="Bitmap",
            subtitle_text=None,
        ),
    ),
)

SAMPLE_CONTENTS = (MULTI_TRACK, MOV_TEXT, WEBVTT, BITMAP)
