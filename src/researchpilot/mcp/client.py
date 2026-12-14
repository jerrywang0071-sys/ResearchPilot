"""One explicitly approved MCP connection per operation, with bounded discovery."""

import asyncio
import os
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from pydantic import AnyUrl

from researchpilot.tools.dispatcher import ToolError


@dataclass(frozen=True)
class ServerConfig:
    """Trusted application configuration. Never populate from model arguments."""

    id: str
    command: tuple[str, ...] = ()
    url: str = ""

    def __post_init__(self):
        if type(self.command) is not tuple or any(
            type(arg) is not str for arg in self.command
        ):
            raise ValueError("Provide immutable executable arguments")
        if not self.id or bool(self.command) == bool(self.url):
            raise ValueError("Configure exactly one MCP transport")
        if self.command and not os.path.isabs(self.command[0]):
            raise ValueError("An absolute executable path is required")
        if self.url:
            parts = urlsplit(self.url)
            if (
                not parts.hostname
                or parts.username is not None
                or parts.query
                or parts.fragment
            ):
                raise ValueError("Use an explicit MCP endpoint without credentials")
            if parts.scheme != "https" and not (
                parts.scheme == "http" and parts.hostname in {"127.0.0.1", "::1"}
            ):
                raise ValueError("Plain HTTP is restricted to loopback")


@asynccontextmanager
async def _session(config: ServerConfig):
    async with AsyncExitStack() as stack:
        if config.command:
            params = StdioServerParameters(
                command=config.command[0], args=list(config.command[1:])
            )
            errors = stack.enter_context(open(os.devnull, "w"))
            transport = stdio_client(params, errlog=errors)
        else:
            http = await stack.enter_async_context(
                httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=10)
            )
            transport = streamable_http_client(config.url, http_client=http)
        read, write, *_ = await stack.enter_async_context(transport)
        session = await stack.enter_async_context(ClientSession(read, write))
        yield session


async def _discover(session) -> dict:
    capabilities = (await session.initialize()).capabilities
    found = {"tools": [], "resources": [], "prompts": []}
    for kind, entries in found.items():
        if getattr(capabilities, kind) is None:
            continue
        cursor = None
        for _ in range(20):
            result = await getattr(session, "list_" + kind)(cursor=cursor)
            entries.extend(
                str(item.uri) if kind == "resources" else item.name
                for item in getattr(result, kind)
            )
            cursor = result.nextCursor
            if not cursor:
                break
        else:
            raise ValueError("Discovery page limit exceeded")
    return found


class MCPClient:
    def __init__(self, config: ServerConfig, approve, audit):
        self._config = config
        self._approve = approve
        self._audit = audit

    async def discover(self):
        return await self._request("mcp_discover", None, "", {})

    async def call_tool(self, name: str, arguments: dict):
        return await self._request("mcp_call", "tools", name, arguments)

    async def read_resource(self, uri: str):
        return await self._request("mcp_read", "resources", uri, {})

    async def get_prompt(self, name: str, arguments: dict):
        return await self._request("mcp_prompt", "prompts", name, arguments)

    async def _request(self, name, kind, target, arguments):
        config = self._config
        arguments = deepcopy(arguments)
        request = dict(server=config.id, target=target, arguments=arguments)

        def log(status):
            self._audit(
                name,
                dict(
                    server=config.id,
                    status=status,
                    attempt=attempt,
                    transport="stdio" if config.command else "streamable_http",
                ),
            )

        for attempt in (1, 2):
            dispatched = False
            connecting = False
            try:
                log("approval_requested")
                if await self._approve(name, deepcopy(request)) is not True:
                    log("denied")
                    raise ToolError("permission_denied")
                log("connecting")
                connecting = True
                async with asyncio.timeout(12), _session(config) as session:
                    found = await _discover(session)
                    connecting = False
                    log("discovered")
                    missing = kind is not None and target not in found[kind]
                    if kind and not missing:
                        dispatched = True
                        if kind == "tools":
                            reply = await session.call_tool(target, arguments)
                        elif kind == "resources":
                            reply = await session.read_resource(AnyUrl(target))
                        else:
                            reply = await session.get_prompt(target, arguments)
                if missing:
                    log("denied")
                    raise ToolError("invalid_arguments")
                output = found
                if dispatched:
                    if (
                        getattr(reply, "isError", False)
                        or len(reply.model_dump_json()) > 512_000
                    ):
                        log("failed")
                        raise ToolError("handler_error")
                    output = reply.model_dump(mode="json", exclude_none=True)
                log("completed")
                return output
            except asyncio.CancelledError:
                log("cancelled")
                raise
            except ToolError:
                raise
            except Exception as exc:
                if not connecting or attempt == 2:
                    log("failed")
                    raise ToolError("backend_unavailable") from exc
                log("reconnecting")
