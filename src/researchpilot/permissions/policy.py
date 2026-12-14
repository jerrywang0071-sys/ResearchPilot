"""Per-workspace authorization with deny-by-default operation handling."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from copy import deepcopy

from researchpilot.tools.dispatcher import ToolError


class WorkspacePolicy:
    def __init__(
        self,
        mode: str,
        permission: str,
        approve: Callable[[str, dict], Awaitable[bool]],
        audit: Callable[[str, dict], None],
    ):
        if mode not in {"chat", "plan", "agent", "autonomous"}:
            raise ValueError("Unknown execution mode")
        if permission not in {"read_only", "standard", "ask", "auto", "full_access"}:
            raise ValueError("Unknown permission")
        self._mode = mode
        self._permission = permission
        self._approve = approve
        self._audit = audit
        self._revoked = False
        self._lock = asyncio.Lock()

    def revoke(self) -> None:
        self._revoked = True

    @asynccontextmanager
    async def authorize(self, name: str, arguments: dict, backend: str, *, review=False):
        def log(status):
            self._audit(
                name,
                dict(
                    status=status,
                    mode=self._mode,
                    permission=self._permission,
                    backend=backend,
                ),
            )

        reads = {"list_files", "read_file"}
        restricted = self._permission == "read_only" or self._mode == "plan"
        ask = review or self._permission == "ask" or (
            self._permission == "standard" and name not in reads
        )
        try:
            async with self._lock:
                if self._revoked or name not in reads | {"write_file", "run_command"}:
                    raise ToolError("permission_denied")
                if restricted and name not in reads:
                    raise ToolError("permission_denied")
                if backend == "host" and self._permission != "full_access":
                    raise ToolError("permission_denied")
                if ask:
                    log("approval_requested")
                    if await self._approve(name, deepcopy(arguments)) is not True:
                        raise ToolError("permission_denied")
                log("authorized")
                if self._revoked:
                    raise ToolError("permission_denied")
                yield
        except asyncio.CancelledError:
            log("cancelled")
            raise
        except ToolError as exc:
            log(
                "denied"
                if exc.code in {"permission_denied", "unsafe_path"}
                else exc.code
            )
            raise
        except Exception:
            log("failed")
            raise
        else:
            log("completed")
