"""Exercise the bundled MCP fixture. Set RP_DEMO_WEB=1 to fetch one public page."""

import asyncio
import json
import os

from researchpilot.core.contracts import ToolCall
from researchpilot.mcp import MCPClient, ServerConfig, register_external
from researchpilot.mcp._fixture import loopback
from researchpilot.mcp.web import DEFAULT_URL
from researchpilot.tools.dispatcher import ToolDispatcher
from researchpilot.tools.registry import ToolRegistry


async def main():
    online = os.getenv("RP_DEMO_WEB") == "1"
    profiles = ["local_docs"] + (["public_docs"] if online else [])
    events = []

    def audit(name, data):
        events.append({"name": name, **data})

    async def approve(name, args):
        if name == "web_fetch":
            return online and args["url"] == DEFAULT_URL
        return args["server"] in {"local_docs", "loopback_fixture"}

    registry = ToolRegistry()
    register_external(registry, profiles, approve, audit)
    dispatcher = ToolDispatcher(registry, timeout_s=20)

    async def invoke(name, **args):
        result = await dispatcher.execute(ToolCall(id=name, name=name, arguments=args))
        if not result.ok:
            raise RuntimeError(result.error)
        return result.output

    result = {"stdio": await invoke("mcp_lookup", topic="workspace")}
    async with loopback() as url:
        remote = MCPClient(ServerConfig("loopback_fixture", url=url), approve, audit)
        result["streamable_http"] = {
            "catalog": await remote.discover(),
            "resource": await remote.read_resource("docs://guide/workspace"),
            "prompt": await remote.get_prompt("outline", {"topic": "workspace"}),
        }
    if online:
        page = await invoke("web_fetch", url=DEFAULT_URL)
        result["public_docs"] = {key: page[key] for key in ("title", "url", "sha256")}
    result["completed"] = [e["name"] for e in events if e["status"] == "completed"]
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
