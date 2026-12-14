"""No implicit shell. Backend selection is fixed by the application's grant."""

import asyncio
import math
import os
import signal
import subprocess
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from researchpilot.execution.files import WorkspaceFiles
from researchpilot.tools.dispatcher import ToolError

_MAX_OUTPUT = 64 * 1024


async def _capture(stream: asyncio.StreamReader):
    data = bytearray()
    truncated = False
    while chunk := await stream.read(16384):
        available = _MAX_OUTPUT - len(data)
        data.extend(chunk[:available])
        truncated |= len(chunk) > available
    return data.decode("utf-8", errors="replace"), truncated


async def _stop(process, docker_kill):
    if docker_kill:
        try:
            await asyncio.to_thread(
                subprocess.run,
                docker_kill,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    if process.returncode is None:
        try:
            if os.name == "nt":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    await process.wait()


async def _run(args, *, cwd, timeout_s, docker_kill):
    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=os.name != "nt",
        )
    except OSError as exc:
        raise ToolError("backend_unavailable") from exc

    try:
        async with asyncio.timeout(timeout_s):
            out, err, code = await asyncio.gather(
                _capture(process.stdout), _capture(process.stderr), process.wait()
            )
    except (TimeoutError, asyncio.CancelledError):
        await _stop(process, docker_kill)
        raise
    return code, out[0], err[0], out[1] or err[1]


class CommandBackend:
    def __init__(
        self,
        files: WorkspaceFiles,
        *,
        permission: str,
        timeout_s: float,
        docker_prefix: tuple[str, ...],
        docker_image: str,
        docker_path: Callable[[Path], str],
    ):
        if not docker_prefix or not docker_image or docker_image.startswith("-"):
            raise ValueError("A Docker executable and image are required")
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("Positive finite timeout required")
        self.name = "host" if permission == "full_access" else "docker"
        self._files = files
        self._timeout = timeout_s
        self._prefix = tuple(docker_prefix)
        self._image = docker_image
        self._path = docker_path

    async def execute(self, argv: list[str], inputs: list[str]):
        self._files.path(".", directory=True)
        if not argv[0].strip() or any("\x00" in arg for arg in argv):
            raise ToolError("invalid_arguments")
        mounts = []
        for relative in inputs:
            source = self._path(self._files.path(relative))
            if any(char in source for char in ',\n\r"'):
                raise ToolError("unsafe_path")
            mounts.extend(
                [
                    "--mount",
                    f"type=bind,src={source},dst=/workspace/{relative},readonly",
                ]
            )

        if self.name == "host":
            args, cwd, cleanup = argv, self._files.root, None
        else:
            container = "rp-" + uuid4().hex
            args = [
                *self._prefix,
                "run",
                "--name",
                container,
                "--rm",
                "--pull=never",
                "--read-only",
                "--network=none",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--user=65534:65534",
                "--pids-limit=64",
                "--cpus=1",
                "--memory=256m",
                "--tmpfs=/tmp:rw,noexec,nosuid,size=32m",
                "--workdir=/workspace",
                *mounts,
                self._image,
                *argv,
            ]
            cwd, cleanup = None, [*self._prefix, "kill", container]
        try:
            code, stdout, stderr, truncated = await _run(
                args, cwd=cwd, timeout_s=self._timeout, docker_kill=cleanup
            )
        except TimeoutError as exc:
            raise ToolError("timeout") from exc
        if self.name == "docker" and code in (125, 126, 127):
            raise ToolError("backend_unavailable")
        if code != 0:
            raise ToolError("command_failed")
        return dict(
            backend=self.name,
            exit_code=code,
            stdout=stdout,
            stderr=stderr,
            truncated=truncated,
        )
