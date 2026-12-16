"""Tests for the pure subtitle core and its ffprobe boundary."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path

import pytest

from reorder_subtitles.core import (
    CommandResult,
    SubtitleDraft,
    Track,
    TrackEntry,
    VideoState,
    build_save_summary,
    find_videos,
    load_videos,
    probe_subtitles,
    video_prompt,
)


def _track(
    index: int,
    codec: str = "subrip",
    language: str = "eng",
    title: str = "",
) -> Track:
    """Build a track with readable test defaults."""
    return Track(index=index, codec=codec, language=language, title=title)


def _entry(track: Track, *, checked: bool = True) -> TrackEntry:
    """Build a track entry with readable test defaults."""
    return TrackEntry(track=track, checked=checked)


def _video(
    entries: tuple[TrackEntry, ...] = (),
    committed: tuple[TrackEntry, ...] | None = None,
) -> VideoState:
    """Build a video state with original and committed entries."""
    if committed is None:
        committed = entries
    return VideoState(
        path=Path("movies/clip.mkv"),
        original=entries,
        committed=committed,
    )


def test_track_label_includes_index_codec_language_and_title() -> None:
    """A titled track is labelled with all identifying fields."""
    assert _track(2, "subrip", "eng", "English").label() == "[2] subrip eng — English"


def test_track_label_omits_separator_when_title_is_missing() -> None:
    """An untitled track ends after its language."""
    assert _track(3, "ass", "und").label() == "[3] ass und"


def test_toggling_a_track_flips_only_its_checked_state() -> None:
    """Toggling one entry leaves the other entries untouched."""
    first = _track(0, title="English")
    second = _track(1, title="Japanese")
    draft = SubtitleDraft((_entry(first), _entry(second)))

    assert draft.toggle(1).entries == (
        _entry(first),
        _entry(second, checked=False),
    )


def test_moving_a_track_up_reorders_it_and_preserves_checked_state() -> None:
    """Moving an entry upward swaps it with its predecessor."""
    first = _track(0, title="English")
    second = _track(1, title="Japanese")
    third = _track(2, title="Spanish")
    draft = SubtitleDraft(
        (_entry(first), _entry(second, checked=False), _entry(third)),
    )

    assert draft.move(1, -1).entries == (
        _entry(second, checked=False),
        _entry(first),
        _entry(third),
    )


def test_moving_a_track_down_reorders_it_and_preserves_checked_state() -> None:
    """Moving an entry downward swaps it with its successor."""
    first = _track(0, title="English")
    second = _track(1, title="Japanese")
    third = _track(2, title="Spanish")
    draft = SubtitleDraft(
        (_entry(first), _entry(second, checked=False), _entry(third)),
    )

    assert draft.move(1, 1).entries == (
        _entry(first),
        _entry(third),
        _entry(second, checked=False),
    )


def test_moving_a_track_past_the_top_leaves_the_draft_unchanged() -> None:
    """Moving the first entry upward is clamped."""
    draft = SubtitleDraft((_entry(_track(0)), _entry(_track(1))))

    assert draft.move(0, -1) == draft


def test_moving_a_track_past_the_bottom_leaves_the_draft_unchanged() -> None:
    """Moving the last entry downward is clamped."""
    draft = SubtitleDraft((_entry(_track(0)), _entry(_track(1))))

    assert draft.move(1, 1) == draft


def test_toggling_does_not_mutate_the_original_draft() -> None:
    """Toggling returns a new draft without changing the receiver."""
    first = _track(0, title="English")
    original = SubtitleDraft((_entry(first),))

    original.toggle(0)

    assert original.entries == (_entry(first),)


def test_toggling_an_invalid_position_raises_index_error() -> None:
    """Toggling outside the draft is a programming error."""
    draft = SubtitleDraft((_entry(_track(0)),))

    with pytest.raises(IndexError):
        draft.toggle(1)


def test_video_state_is_changed_when_committed_entries_differ_from_original() -> None:
    """Changed reports a different committed ordering or checked state."""
    first = _track(0, title="English")
    second = _track(1, title="Japanese")
    original = (_entry(first), _entry(second))
    video = _video(original, (_entry(second), _entry(first, checked=False)))

    assert video.changed is True


def test_video_state_is_unchanged_when_committed_entries_match_original() -> None:
    """Unchanged state compares equal to its original entries."""
    entries = (_entry(_track(0)), _entry(_track(1)))
    video = _video(entries, tuple(entries))

    assert video.changed is False


def test_with_committed_returns_state_with_new_entries() -> None:
    """with_committed replaces only the committed entries."""
    first = _track(0, title="English")
    second = _track(1, title="Japanese")
    original = (_entry(first), _entry(second))
    committed = (_entry(second), _entry(first, checked=False))
    video = _video(original)

    assert video.with_committed(committed) == VideoState(
        path=video.path,
        original=original,
        committed=committed,
    )


@pytest.mark.parametrize(
    "entries",
    [
        pytest.param((_entry(_track(0)),), id="missing-track"),
        pytest.param(
            (_entry(_track(0)), _entry(_track(2))),
            id="extra-track",
        ),
        pytest.param(
            (_entry(_track(0)), _entry(_track(0), checked=False)),
            id="duplicate-track",
        ),
    ],
)
def test_with_committed_rejects_entries_not_matching_original_tracks(
    entries: tuple[TrackEntry, ...],
) -> None:
    """Committed entries must be a permutation of the original tracks."""
    video = _video((_entry(_track(0)), _entry(_track(1))))

    with pytest.raises(ValueError, match="same tracks as original"):
        video.with_committed(entries)


def test_video_label_is_the_filename() -> None:
    """Video labels show the filename rather than the full path."""
    assert _video().label == "clip.mkv"


def test_video_prompt_reports_no_subtitle_tracks() -> None:
    """A video without tracks is marked as having none."""
    assert video_prompt(_video()) == "clip.mkv  (no subtitle tracks)"


def test_video_prompt_uses_singular_track() -> None:
    """One subtitle track uses the singular noun."""
    assert video_prompt(_video((_entry(_track(0)),))) == "clip.mkv  (1 track)"


def test_video_prompt_uses_plural_tracks() -> None:
    """Multiple subtitle tracks use the plural noun."""
    entries = (_entry(_track(0)), _entry(_track(1)))

    assert video_prompt(_video(entries)) == "clip.mkv  (2 tracks)"


def test_video_prompt_marks_changed_video_with_asterisk() -> None:
    """A changed video gets a trailing asterisk."""
    entry = _entry(_track(0))
    video = _video((entry,), (_entry(_track(0), checked=False),))

    assert video_prompt(video) == "clip.mkv  (1 track) *"


def test_save_summary_omits_unchanged_videos() -> None:
    """Videos whose state matches the original produce no summary."""
    assert build_save_summary([_video((_entry(_track(0)),))]) == ""


def test_save_summary_lists_kept_tracks_in_order() -> None:
    """Kept tracks appear in committed order under the destination."""
    first = _track(1, "subrip", "eng", "English")
    second = _track(2, "ass", "jpn", "Japanese")
    video = _video(
        (_entry(first), _entry(second)),
        (_entry(second), _entry(first)),
    )

    assert build_save_summary([video]) == (
        "movies/clip.mkv -> reorder_subtitles_output/clip.mkv\n"
        "  subtitles (in order):\n"
        "    [2] ass jpn — Japanese\n"
        "    [1] subrip eng — English"
    )


def test_save_summary_lists_dropped_tracks() -> None:
    """Dropped tracks are listed after the kept tracks."""
    kept = _track(1, "subrip", "eng", "English")
    dropped = _track(2, "ass", "jpn", "Japanese")
    video = _video(
        (_entry(kept), _entry(dropped)),
        (_entry(kept), _entry(dropped, checked=False)),
    )

    assert build_save_summary([video]) == (
        "movies/clip.mkv -> reorder_subtitles_output/clip.mkv\n"
        "  subtitles (in order):\n"
        "    [1] subrip eng — English\n"
        "  dropped:\n"
        "    [2] ass jpn — Japanese"
    )


def test_save_summary_reports_none_when_no_tracks_are_kept() -> None:
    """A video with every track dropped shows an empty kept list."""
    dropped = _track(1, "subrip", "eng", "English")
    video = _video(
        (_entry(dropped),),
        (_entry(dropped, checked=False),),
    )

    assert build_save_summary([video]) == (
        "movies/clip.mkv -> reorder_subtitles_output/clip.mkv\n"
        "  subtitles (in order):\n"
        "    (none)\n"
        "  dropped:\n"
        "    [1] subrip eng — English"
    )


def test_save_summary_uses_given_output_directory() -> None:
    """The destination directory is taken from the output_dir argument."""
    entry = _entry(_track(0, "subrip", "eng", "English"))
    video = _video((entry,), (_entry(_track(0, "subrip", "eng", "English"), checked=False),))

    assert build_save_summary([video], output_dir=Path("custom/out")) == (
        "movies/clip.mkv -> custom/out/clip.mkv\n"
        "  subtitles (in order):\n"
        "    (none)\n"
        "  dropped:\n"
        "    [0] subrip eng — English"
    )


def test_find_videos_returns_supported_videos_sorted_by_name(tmp_path: Path) -> None:
    """Supported videos are returned in filename order."""
    for name in ("c.webm", "a.mp4", "b.mkv"):
        (tmp_path / name).touch()

    assert find_videos(tmp_path) == [
        tmp_path / "a.mp4",
        tmp_path / "b.mkv",
        tmp_path / "c.webm",
    ]


def test_find_videos_matches_extensions_case_insensitively(tmp_path: Path) -> None:
    """Uppercase extensions are treated as supported videos."""
    (tmp_path / "UPPER.MKV").touch()

    assert find_videos(tmp_path) == [tmp_path / "UPPER.MKV"]


def test_find_videos_ignores_unsupported_files_and_subdirectories(tmp_path: Path) -> None:
    """Non-video files and nested videos are ignored."""
    (tmp_path / "movie.mkv").touch()
    (tmp_path / "notes.txt").touch()
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "nested.mkv").touch()

    assert find_videos(tmp_path) == [tmp_path / "movie.mkv"]


def test_find_videos_rejects_non_directory(tmp_path: Path) -> None:
    """Passing a file where a directory is expected fails."""
    file_path = tmp_path / "movie.mkv"
    file_path.touch()

    with pytest.raises(NotADirectoryError, match="Not a directory"):
        find_videos(file_path)


def test_probe_subtitles_parses_streams_with_tags() -> None:
    """Ffprobe streams become tracks with their codec, language, and title."""
    stdout = json.dumps(
        {
            "streams": [
                {
                    "index": 2,
                    "codec_name": "subrip",
                    "tags": {"language": "eng", "title": "English"},
                },
                {
                    "index": 3,
                    "codec_name": "ass",
                    "tags": {"language": "jpn", "title": "Japanese"},
                },
            ],
        },
    )

    def runner(_command: Sequence[str]) -> CommandResult:
        """Return canned ffprobe output."""
        return CommandResult(returncode=0, stdout=stdout, stderr="")

    assert probe_subtitles(Path("movie.mkv"), runner=runner) == [
        Track(2, "subrip", "eng", "English"),
        Track(3, "ass", "jpn", "Japanese"),
    ]


def test_probe_subtitles_defaults_missing_codec_language_and_title() -> None:
    """Missing stream metadata falls back to placeholder values."""
    stdout = json.dumps({"streams": [{"index": 0}]})

    def runner(_command: Sequence[str]) -> CommandResult:
        """Return canned ffprobe output."""
        return CommandResult(returncode=0, stdout=stdout, stderr="")

    assert probe_subtitles(Path("movie.mkv"), runner=runner) == [
        Track(0, "?", "und", ""),
    ]


def test_probe_subtitles_returns_no_tracks_for_empty_output() -> None:
    """Empty ffprobe output means the video has no subtitle tracks."""

    def runner(_command: Sequence[str]) -> CommandResult:
        """Return empty ffprobe output."""
        return CommandResult(returncode=0, stdout="", stderr="")

    assert probe_subtitles(Path("movie.mkv"), runner=runner) == []


def test_probe_subtitles_reports_missing_ffprobe() -> None:
    """A missing ffprobe executable becomes a runtime error."""

    def runner(_command: Sequence[str]) -> CommandResult:
        """Simulate a missing ffprobe executable."""
        raise FileNotFoundError

    with pytest.raises(
        RuntimeError,
        match=re.escape("ffprobe is required but was not found on PATH"),
    ):
        probe_subtitles(Path("movie.mkv"), runner=runner)


def test_probe_subtitles_reports_ffprobe_failure_with_stderr() -> None:
    """A failing ffprobe command includes its stderr in the error."""

    def runner(_command: Sequence[str]) -> CommandResult:
        """Simulate a failing ffprobe command."""
        return CommandResult(returncode=1, stdout="", stderr="Invalid data found\n")

    with pytest.raises(
        RuntimeError,
        match=re.escape("ffprobe failed for movie.mkv: Invalid data found"),
    ):
        probe_subtitles(Path("movie.mkv"), runner=runner)


def test_probe_subtitles_rejects_invalid_json() -> None:
    """Malformed ffprobe output raises a JSON decoding error."""

    def runner(_command: Sequence[str]) -> CommandResult:
        """Return malformed ffprobe output."""
        return CommandResult(returncode=0, stdout="not json", stderr="")

    with pytest.raises(json.JSONDecodeError, match="Expecting value"):
        probe_subtitles(Path("movie.mkv"), runner=runner)


def test_load_videos_builds_all_checked_state_for_each_video(tmp_path: Path) -> None:
    """Loading probes each video and starts every track checked."""
    (tmp_path / "b.mkv").touch()
    (tmp_path / "a.mp4").touch()
    outputs = {
        "a.mp4": json.dumps(
            {"streams": [{"index": 2, "codec_name": "subrip", "tags": {"language": "eng"}}]},
        ),
        "b.mkv": json.dumps({"streams": []}),
    }

    def runner(command: Sequence[str]) -> CommandResult:
        """Return canned ffprobe output based on the file name."""
        path = Path(command[-1])
        return CommandResult(returncode=0, stdout=outputs[path.name], stderr="")

    first = Track(2, "subrip", "eng", "")
    assert load_videos(tmp_path, runner=runner) == [
        VideoState(
            path=tmp_path / "a.mp4",
            original=(TrackEntry(first, checked=True),),
            committed=(TrackEntry(first, checked=True),),
        ),
        VideoState(path=tmp_path / "b.mkv", original=(), committed=()),
    ]


def test_load_videos_returns_empty_list_for_empty_directory(tmp_path: Path) -> None:
    """An empty directory yields no video states."""
    assert load_videos(tmp_path) == []
