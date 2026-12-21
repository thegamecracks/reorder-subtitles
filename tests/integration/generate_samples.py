"""Regenerate the minimal sample videos used by the integration tests.

Run manually from the repository root:

    uv run python -m tests.integration.generate_samples

Requires ``ffmpeg`` on PATH with the mpeg4, aac, srt, mov_text, libvpx-vp9,
webvtt, and pgs subtitle muxing support used below. The generated files are
committed to ``tests/integration/videos``; pytest never invokes this script.
"""

from __future__ import annotations

import struct
import tempfile
from pathlib import Path

import anyio

from reorder_subtitles._errors import FFmpegError
from reorder_subtitles._process import run_command
from tests.integration.sample_content import (
    BITMAP,
    MOV_TEXT,
    MULTI_TRACK,
    WEBVTT,
    SampleContent,
)

SAMPLE_DIR = Path(__file__).parent / "videos"


def _srt(body: str) -> str:
    """Wrap one subtitle body in a single one-second SRT cue."""
    return f"1\n00:00:00,000 --> 00:00:01,000\n{body}\n"


def _metadata_args(sample: SampleContent) -> list[str]:
    """Build ffmpeg subtitle stream metadata arguments for *sample*."""
    args: list[str] = []
    for position, track in enumerate(sample.tracks):
        if track.language_code:
            args += [f"-metadata:s:s:{position}", f"language={track.language_code}"]
        if track.title:
            args += [f"-metadata:s:s:{position}", f"title={track.title}"]
    return args


def _pgs_segment(pts: int, segment_type: int, data: bytes) -> bytes:
    """Build one Presentation Graphic Stream segment."""
    header = b"PG" + struct.pack(">II", pts, pts) + bytes([segment_type])
    return header + struct.pack(">H", len(data)) + data


def _minimal_pgs_sup() -> bytes:
    """Return a tiny valid PGS subtitle stream with one 1x1 bitmap object."""
    palette = bytes([0, 0, 1, 235, 128, 128, 255])
    window = bytes([1]) + struct.pack(">BHHHH", 0, 0, 0, 16, 16)
    composition = struct.pack(">HHBHBBB", 16, 16, 0x10, 0, 0x80, 0, 0) + bytes([0])
    rle = bytes([0x01, 0x01, 0x00, 0x00])
    object_data = (
        struct.pack(">HBB", 0, 0, 0xC0)
        + (4 + len(rle)).to_bytes(3, "big")
        + struct.pack(">HH", 1, 1)
        + rle
    )
    return b"".join(
        (
            _pgs_segment(0, 0x16, composition),
            _pgs_segment(0, 0x17, window),
            _pgs_segment(0, 0x14, palette),
            _pgs_segment(0, 0x15, object_data),
            _pgs_segment(0, 0x80, b""),
        ),
    )


async def _ffmpeg(*args: str) -> None:
    """Run ffmpeg with *args*, raising on failure."""
    result = await run_command(["ffmpeg", "-v", "error", "-y", *args])
    if result.returncode != 0:
        raise FFmpegError(Path(args[-1]), returncode=result.returncode, stderr=result.stderr)


async def _generate() -> None:
    """Generate every sample video into SAMPLE_DIR."""
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        temp_dir = Path(tmp)
        english = temp_dir / "english.srt"
        japanese = temp_dir / "japanese.srt"
        mov_text = temp_dir / "mov_text.srt"
        webvtt = temp_dir / "webvtt.srt"
        pgs = temp_dir / "bitmap.sup"
        english.write_text(_srt(MULTI_TRACK.subtitle_text(0)), encoding="utf-8")
        japanese.write_text(_srt(MULTI_TRACK.subtitle_text(1)), encoding="utf-8")
        mov_text.write_text(_srt(MOV_TEXT.subtitle_text(0)), encoding="utf-8")
        webvtt.write_text(_srt(WEBVTT.subtitle_text(0)), encoding="utf-8")
        pgs.write_bytes(_minimal_pgs_sup())

        await _ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=16x16:r=1:d=1",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=8000:cl=mono:d=1",
            "-i",
            str(english),
            "-i",
            str(japanese),
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map",
            "2:s",
            "-map",
            "3:s",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            "-c:s",
            "srt",
            *_metadata_args(MULTI_TRACK),
            str(SAMPLE_DIR / MULTI_TRACK.name),
        )

        await _ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=16x16:r=1:d=1",
            "-i",
            str(mov_text),
            "-map",
            "0:v",
            "-map",
            "1:s",
            "-c:v",
            "mpeg4",
            "-c:s",
            "mov_text",
            *_metadata_args(MOV_TEXT),
            str(SAMPLE_DIR / MOV_TEXT.name),
        )

        await _ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=16x16:r=1:d=1",
            "-i",
            str(webvtt),
            "-map",
            "0:v",
            "-map",
            "1:s",
            "-c:v",
            "libvpx-vp9",
            "-c:s",
            "webvtt",
            *_metadata_args(WEBVTT),
            str(SAMPLE_DIR / WEBVTT.name),
        )

        await _ffmpeg(
            "-i",
            str(pgs),
            "-map",
            "0:s",
            "-c:s",
            "copy",
            *_metadata_args(BITMAP),
            str(SAMPLE_DIR / BITMAP.name),
        )


if __name__ == "__main__":
    anyio.run(_generate, backend="asyncio")
