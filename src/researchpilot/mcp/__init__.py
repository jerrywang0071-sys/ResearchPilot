"""Trusted local profiles for MCP and public documentation."""

import sys
from pathlib import Path

from pydantic import BaseModel, Field

from researchpilot.tools.registry import ToolRegistry, ToolSpec

from . import web
from .client import MCPClient, ServerConfig

__all__ = ["catalog", "register_external", "MCPClient", "ServerConfig"]


class _Topic(BaseModel):
    topic: str = Field(min_length=1, max_length=256)


class _Resource(BaseModel):
    uri: str = "docs://guide/workspace"


class _Url(BaseModel):
    url: str = Field(max_length=2048)


def catalog() -> list[dict]:
    return [
        dict(
            id="local_docs",
            name="本地只读文档",
            tools=["mcp_lookup"],
            resources=["docs://guide/workspace"],
            prompts=["outline"],
        ),
        dict(
            id="public_docs",
            name="公开 HTTPS 文档",
            tools=["web_fetch"],
            resources=[],
            prompts=[],
        ),
    ]


def register_external(registry: ToolRegistry, enabled: list[str], approve, audit):
    if len(set(enabled)) != len(enabled) or not set(enabled) <= {
        entry["id"] for entry in catalog()
    }:
        raise ValueError("Unknown or duplicate external profile")
    config = ServerConfig(
        "local_docs",
        command=(
            sys.executable,
            "-I",
            "-B",
            str(Path(__file__).with_name("_fixture.py")),
        ),
    )
    client = MCPClient(config, approve, audit)

    async def lookup(topic):
        return await client._request("mcp_lookup", "tools", "lookup", {"topic": topic})

    async def read(uri):
        return await client.read_resource(uri)

    async def prompt(topic):
        return await client.get_prompt("outline", {"topic": topic})

    async def fetch(url):
        return await web.fetch(url, approve, audit)

    specs = []
    if "local_docs" in enabled:
        specs.extend(
            [
                ToolSpec(
                    "mcp_lookup",
                    "Look up the workspace topic in local docs.",
                    _Topic,
                    lookup,
                    backend="stdio",
                    risk="medium",
                    side_effects=True,
                ),
                ToolSpec(
                    "mcp_read",
                    "Read the local workspace guide.",
                    _Resource,
                    read,
                    backend="stdio",
                    risk="medium",
                    side_effects=True,
                ),
                ToolSpec(
                    "mcp_prompt",
                    "Retrieve a local guide outline prompt.",
                    _Topic,
                    prompt,
                    backend="stdio",
                    risk="medium",
                    side_effects=True,
                ),
            ]
        )
    if "public_docs" in enabled:
        specs.append(
            ToolSpec(
                "web_fetch",
                "Read approved Python, MDN or RFC HTTPS documentation.",
                _Url,
                fetch,
                backend="https",
                risk="medium",
                side_effects=True,
            )
        )
    if any(registry.get(spec.name) for spec in specs):
        raise ValueError("External tool name already registered")
    for spec in specs:
        registry.register(spec)
