import asyncio
from dataclasses import dataclass
import os
import signal
import subprocess

from .errors import ProcessFailure, UserError


@dataclass(frozen=True)
class Result:
    stdout: bytes
    stderr: bytes


async def _terminate(process):
    try:
        if os.name == "posix":
            # A parent may already have exited while a child still holds its pipes.
            os.killpg(process.pid, signal.SIGTERM)
        elif process.returncode is None:
            process.terminate()
        else:
            return
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(process.communicate(), timeout=3)
    except asyncio.TimeoutError:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass
        await process.communicate()


async def run_process(args, *, timeout: float, label: str) -> Result:
    options = ({"start_new_session": True} if os.name == "posix"
               else {"creationflags": subprocess.CREATE_NO_WINDOW})
    process = await asyncio.create_subprocess_exec(
        *map(str, args), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **options,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        await _terminate(process)
        raise UserError(f"{label}超时，请稍后重试或选择较短的动图。") from None
    except asyncio.CancelledError:
        await _terminate(process)
        raise
    if process.returncode:
        raise ProcessFailure(label, stderr.decode("utf-8", errors="replace")[-4000:])
    if len(stdout) > 8 * 1024 * 1024:
        raise UserError(f"{label}返回的数据过大。")
    return Result(stdout, stderr)
