"""Local read-only MCP fixture used by the offline demo and tests."""

import asyncio
import socket
from contextlib import asynccontextmanager

import uvicorn
from mcp.server.fastmcp import FastMCP

_GUIDE = "Workspace tools operate on approved files under one local project."


def lookup(topic: str) -> str:
    """Look up a built-in topic."""
    return _GUIDE if topic.casefold() == "workspace" else "Unknown topic"


def workspace() -> str:
    return _GUIDE


def outline(topic: str) -> str:
    return f"Summarize the approved local documentation for {topic}."


def _server():
    server = FastMCP("Local docs", log_level="ERROR", stateless_http=True)
    server.tool()(lookup)
    server.resource("docs://guide/workspace")(workspace)
    server.prompt()(outline)
    return server


@asynccontextmanager
async def loopback():
    """Bind an ephemeral loopback socket only for the duration of the demo."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(
            _server().streamable_http_app(), log_level="error", access_log=False
        )
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Local fixture did not start")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{port}/mcp"
        finally:
            server.should_exit = True
            await task


if __name__ == "__main__":
    _server().run(transport="stdio")
