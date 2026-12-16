"""External command execution and output capture."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from subprocess import DEVNULL, PIPE

import anyio
from anyio import open_process
from anyio.abc import ByteReceiveStream, Process

from ._errors import ExecutableNotFoundError

_TERMINATE_GRACE_PERIOD = 1.0


@dataclass(frozen=True)
class CommandResult:
    """Captured result of running an external command."""

    returncode: int
    stdout: str
    stderr: str


type CommandRunner = Callable[[Sequence[str]], Awaitable[CommandResult]]


async def run_command(command: Sequence[str]) -> CommandResult:
    """Run *command* and capture its output.

    :param command: The command and arguments to execute.
    :returns: The captured return code, standard output, and standard error.
    :raises ExecutableNotFoundError: If the executable is not found on PATH.
    """
    try:
        process = await open_process(
            command,
            stdin=DEVNULL,
            stdout=PIPE,
            stderr=PIPE,
        )
    except FileNotFoundError as exc:
        raise ExecutableNotFoundError(command[0]) from exc

    try:
        stdout, stderr, returncode = await _communicate(process)
    except anyio.get_cancelled_exc_class():
        with anyio.CancelScope(shield=True):
            await _terminate(process)
        raise
    finally:
        with anyio.CancelScope(shield=True):
            await process.aclose()
    return CommandResult(
        returncode=returncode,
        stdout=stdout.decode("utf-8", errors="replace"),
        stderr=stderr.decode("utf-8", errors="replace"),
    )


async def _communicate(process: Process) -> tuple[bytes, bytes, int]:
    """Drain both output streams and wait for *process* to exit.

    :param process: The subprocess whose output to capture.
    :returns: The standard output, standard error, and exit status.
    """
    stdout = bytearray()
    stderr = bytearray()

    async def drain(stream: ByteReceiveStream | None, target: bytearray) -> None:
        if stream is None:
            return
        async for chunk in stream:
            target.extend(chunk)

    async with anyio.create_task_group() as tg:
        tg.start_soon(drain, process.stdout, stdout)
        tg.start_soon(drain, process.stderr, stderr)
        returncode = await process.wait()
    return bytes(stdout), bytes(stderr), returncode


async def _terminate(process: Process) -> None:
    """Stop *process*, escalating from terminate to kill after a grace period.

    :param process: The subprocess to stop.
    """
    if process.returncode is not None:
        return
    process.terminate()
    with anyio.move_on_after(_TERMINATE_GRACE_PERIOD):
        await process.wait()
    if process.returncode is None:
        process.kill()
        await process.wait()
