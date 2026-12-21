"""Sequential ffmpeg saving with progress state and cooperative cancellation."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Literal

import anyio

from ._browser import ChangedVideo
from ._errors import FFmpegError
from ._process import CommandRunner, run_command

type VideoSaver = Callable[[ChangedVideo], Awaitable[None]]
type StateListener = Callable[[SaveState], None]
type SaveDecision = Literal["retry", "skip", "abort"]


class SaveOutcome(StrEnum):
    """Final result of a save session."""

    COMPLETED = "completed"
    CANCELLED = "cancelled"
    ABORTED = "aborted"


@dataclass(frozen=True)
class SaveFailure:
    """A video that failed while saving."""

    change: ChangedVideo
    error: Exception


@dataclass(frozen=True)
class SaveState:
    """Frozen snapshot of a save session's progress."""

    current: ChangedVideo | None
    position: int
    total: int
    processed: int
    skipped: int
    failure: SaveFailure | None
    cancelling: bool


async def save_video(
    change: ChangedVideo,
    *,
    runner: CommandRunner = run_command,
) -> None:
    """Write one changed video to its destination with ffmpeg.

    The output is written to a temporary sibling and atomically replaces the
    destination on success. The temporary file is removed on failure or
    cancellation.

    :param change: The changed video and its planned output.
    :param runner: The callable used to execute the ffmpeg command.
    :raises ExecutableNotFoundError: If ffmpeg is not found on PATH.
    :raises FFmpegError: If ffmpeg exits with an error.
    """
    destination = change.destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path = destination.with_name(
        f".{destination.stem}.{uuid.uuid4().hex}{destination.suffix}",
    )
    command = _ffmpeg_command(change, temp_path)
    try:
        result = await runner(command)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    if result.returncode != 0:
        temp_path.unlink(missing_ok=True)
        raise FFmpegError(
            change.path,
            returncode=result.returncode or 1,
            stderr=result.stderr,
        )
    try:
        temp_path.replace(destination)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def _ffmpeg_command(change: ChangedVideo, output: Path) -> list[str]:
    """Build the ffmpeg command that copies streams and reorders subtitles.

    :param change: The changed video whose streams to map.
    :param output: The destination temp file to write.
    :returns: The ffmpeg command and arguments.
    """
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(change.path),
        "-map",
        "0",
        "-map",
        "-0:s",
    ]
    for track in change.kept:
        command.extend(["-map", f"0:{track.index}"])
    command.extend(["-c", "copy", str(output)])
    return command


class SaveRun:
    """Sequential save run over a snapshot of changed videos."""

    def __init__(
        self,
        changes: Sequence[ChangedVideo],
        *,
        save_video: VideoSaver = save_video,
    ) -> None:
        """Store the change snapshot and the callable that writes one video.

        :param changes: The changed videos to save.
        :param save_video: The async callable that writes one changed video.
        """
        self._save_video = save_video
        self._changes = tuple(changes)
        self._skip_existing = False
        self._work: tuple[ChangedVideo, ...] = ()
        self._state = SaveState(
            current=None,
            position=0,
            total=0,
            processed=0,
            skipped=0,
            failure=None,
            cancelling=False,
        )
        self._cancel_requested = False
        self._finished = False
        self._awaiting_decision = False
        self._decision: SaveDecision | None = None
        self._decision_event: anyio.Event | None = None
        self._on_state: StateListener | None = None

    @property
    def conflict_count(self) -> int:
        """Return how many destinations already exist on disk."""
        return sum(1 for change in self._changes if change.destination.exists())

    @property
    def state(self) -> SaveState:
        """Return the current progress snapshot."""
        return self._state

    @property
    def work_total(self) -> int:
        """Return the number of videos to write after upfront filtering."""
        return len(self._work)

    def prepare(self, *, overwrite_existing: bool) -> int:
        """Apply the overwrite or skip policy and return the pending work count.

        :param overwrite_existing: Whether existing destinations are overwritten.
        :returns: The number of changed videos left to write.
        """
        self._skip_existing = not overwrite_existing
        work: list[ChangedVideo] = []
        skipped = 0
        for change in self._changes:
            if self._skip_existing and change.destination.exists():
                skipped += 1
            else:
                work.append(change)
        self._work = tuple(work)
        self._state = replace(
            self._state,
            total=len(self._work),
            skipped=skipped,
        )
        return len(self._work)

    async def run(self, on_state: StateListener) -> SaveOutcome:
        """Save work items sequentially, reporting state transitions.

        :param on_state: Callback invoked synchronously on every state change.
        :returns: The final outcome of the save run.
        """
        self._on_state = on_state
        self._emit()
        if not self._work:
            return self._finish(SaveOutcome.COMPLETED)
        index = 0
        while index < len(self._work):
            outcome, index = await self._run_item(index)
            if outcome is not None:
                return self._finish(outcome)
        return self._finish(SaveOutcome.COMPLETED)

    async def _run_item(self, index: int) -> tuple[SaveOutcome | None, int]:
        """Process one work item and return the next outcome and index.

        :param index: The position of the work item to process.
        :returns: An optional terminal outcome and the updated work index.
        """
        if self._cancel_requested:
            return SaveOutcome.CANCELLED, index
        change = self._work[index]
        if self._skip_existing and change.destination.exists():
            self._state = replace(
                self._state,
                current=None,
                position=index + 1,
                processed=self._state.processed + 1,
                skipped=self._state.skipped + 1,
                failure=None,
                cancelling=self._cancel_requested,
            )
            self._emit()
            return None, index + 1

        self._state = replace(
            self._state,
            current=change,
            position=index + 1,
            failure=None,
            cancelling=self._cancel_requested,
        )
        self._emit()
        try:
            await self._save_video(change)
        except Exception as exc:  # noqa: BLE001
            return await self._handle_failure(change, index, exc)
        self._state = replace(
            self._state,
            current=None,
            processed=self._state.processed + 1,
            failure=None,
        )
        if self._cancel_requested:
            return SaveOutcome.CANCELLED, index
        return None, index + 1

    async def _handle_failure(
        self,
        change: ChangedVideo,
        index: int,
        error: Exception,
    ) -> tuple[SaveOutcome | None, int]:
        """Pause on a video failure until retry, skip, or abort is chosen.

        :param change: The changed video that failed.
        :param index: Its position in the work list.
        :param error: The raised failure.
        :returns: An optional terminal outcome and the updated work index.
        """
        if self._cancel_requested:
            return SaveOutcome.CANCELLED, index
        self._awaiting_decision = True
        self._decision = None
        self._decision_event = anyio.Event()
        self._state = replace(
            self._state,
            failure=SaveFailure(change, error),
        )
        self._emit()
        decision = await self._wait_for_decision()
        if decision == "retry":
            return None, index
        if decision == "skip":
            self._state = replace(
                self._state,
                current=None,
                processed=self._state.processed + 1,
                skipped=self._state.skipped + 1,
                failure=None,
            )
            self._emit()
            return None, index + 1
        if self._cancel_requested:
            return SaveOutcome.CANCELLED, index
        return SaveOutcome.ABORTED, index

    async def _wait_for_decision(self) -> SaveDecision:
        """Wait for the app to choose a failure action.

        :returns: The selected decision.
        """
        assert self._decision_event is not None
        await self._decision_event.wait()
        decision = self._decision
        self._awaiting_decision = False
        self._decision = None
        self._decision_event = None
        assert decision is not None
        return decision

    def request_cancel(self) -> None:
        """Request cooperative cancellation after the current video finishes."""
        if self._cancel_requested or self._finished:
            return
        self._cancel_requested = True
        self._state = replace(self._state, cancelling=True)
        if self._awaiting_decision:
            self._decide("abort")
        else:
            self._emit()

    def retry(self) -> None:
        """Retry the video that failed."""
        self._decide("retry")

    def skip(self) -> None:
        """Skip the video that failed and continue with the next one."""
        self._decide("skip")

    def abort(self) -> None:
        """Stop after the video that failed and return to the Changes tab."""
        self._decide("abort")

    def _decide(self, decision: SaveDecision) -> None:
        """Record a failure decision and wake up a paused run.

        :param decision: The chosen failure action.
        """
        if not self._awaiting_decision or self._decision_event is None:
            return
        if self._decision is not None:
            return
        self._decision = decision
        self._decision_event.set()

    def _emit(self) -> None:
        """Send the current snapshot to the listener, if any."""
        if self._on_state is not None:
            self._on_state(self._state)

    def _finish(self, outcome: SaveOutcome) -> SaveOutcome:
        """Transition to a terminal state and return *outcome*.

        :param outcome: The terminal outcome.
        :returns: The same outcome.
        """
        self._finished = True
        self._state = replace(
            self._state,
            current=None,
            failure=None,
            cancelling=(outcome is SaveOutcome.CANCELLED),
        )
        self._emit()
        return outcome
