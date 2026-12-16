"""Domain exceptions raised by subtitle discovery and editing logic."""

from __future__ import annotations

from pathlib import Path


class AppError(Exception):
    """Base class for expected application errors."""


class ExecutableNotFoundError(AppError):
    """An external executable required by the application is missing."""

    def __init__(self, executable: str) -> None:
        """Build the error for *executable*.

        :param executable: The name of the missing executable.
        """
        super().__init__(f"{executable} is required but was not found on PATH")
        self.executable = executable


class FFprobeError(AppError):
    """ffprobe exited with a failure status."""

    def __init__(self, path: Path, *, returncode: int, stderr: str) -> None:
        """Build the error for the failed probe of *path*.

        :param path: The video file that was probed.
        :param returncode: The non-zero exit status returned by ffprobe.
        :param stderr: The captured standard error output.
        """
        detail = stderr.strip() or f"exit status {returncode}"
        super().__init__(f"ffprobe failed for {path}: {detail}")
        self.path = path
        self.returncode = returncode
        self.stderr = stderr


class FFmpegError(AppError):
    """ffmpeg exited with a failure status."""

    def __init__(self, path: Path, *, returncode: int, stderr: str) -> None:
        """Build the error for the failed extraction from *path*.

        :param path: The video file that was read.
        :param returncode: The non-zero exit status returned by ffmpeg.
        :param stderr: The captured standard error output.
        """
        detail = stderr.strip() or f"exit status {returncode}"
        super().__init__(f"ffmpeg failed for {path}: {detail}")
        self.path = path
        self.returncode = returncode
        self.stderr = stderr


class FFprobeInvalidDataError(AppError):
    """ffprobe returned output that could not be interpreted."""

    def __init__(self, path: Path, reason: str) -> None:
        """Build the error for invalid output from probing *path*.

        :param path: The video file that was probed.
        :param reason: Why the output is considered invalid.
        """
        super().__init__(f"ffprobe returned invalid data for {path}: {reason}")
        self.path = path
        self.reason = reason


class InvalidDirectoryError(AppError):
    """The requested path is not a directory."""

    def __init__(self, directory: Path) -> None:
        """Build the error for *directory*.

        :param directory: The path that is not a directory.
        """
        super().__init__(f"Not a directory: {directory}")
        self.directory = directory


class TrackPositionError(AppError):
    """A track position is outside the bounds of a draft."""

    def __init__(self) -> None:
        """Build the error with its fixed message."""
        super().__init__("track position out of range")


class TrackMismatchError(AppError):
    """Committed entries do not match the original track set."""

    def __init__(self) -> None:
        """Build the error with its fixed message."""
        super().__init__("committed entries must contain the same tracks as original")
