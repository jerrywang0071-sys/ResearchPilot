import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest

from researchpilot.core.contracts import ToolCall
from researchpilot.mcp import (
    MCPClient,
    ServerConfig,
    catalog,
    client,
    register_external,
    web,
)
from researchpilot.mcp._fixture import loopback
from researchpilot.tools.dispatcher import ToolDispatcher, ToolError
from researchpilot.tools.registry import ToolRegistry


async def yes(name, arguments):
    return True


def setup_external(enabled, approve=yes):
    registry = ToolRegistry()
    audit = []
    register_external(
        registry, enabled, approve, lambda name, data: audit.append((name, data))
    )
    dispatcher = ToolDispatcher(registry, 20)

    async def invoke(name, **arguments):
        return await dispatcher.execute(
            ToolCall(id="c", name=name, arguments=arguments)
        )

    return registry, invoke, audit


def test_catalog_is_independent_and_only_enabled_tools_registered():
    snapshot = catalog()
    snapshot[0]["tools"].clear()
    assert {item["id"] for item in catalog()} == {"local_docs", "public_docs"}
    registry, _, _ = setup_external(["local_docs"])
    assert registry.get("web_fetch") is None
    assert all(registry.get(s["name"]).side_effects for s in registry.schemas())
    assert {s["name"] for s in registry.schemas()} == {
        "mcp_lookup",
        "mcp_read",
        "mcp_prompt",
    }
    for extra in ("local_docs", "unknown"):
        empty = ToolRegistry()
        with pytest.raises(ValueError):
            register_external(empty, ["local_docs", extra], yes, lambda *args: None)
        assert empty.schemas() == []


@pytest.mark.asyncio
async def test_approval_precedes_process_network_and_resource_access(monkeypatch):
    calls, starts = [], []

    async def deny(name, args):
        calls.append(name)
        return False

    def forbidden(*args, **kwargs):
        starts.append(True)
        raise AssertionError

    monkeypatch.setattr(client, "stdio_client", forbidden)
    monkeypatch.setattr(web, "_resolve", forbidden)
    _, invoke, audit = setup_external(["local_docs", "public_docs"], deny)
    for name, arguments in [
        ("mcp_lookup", {"topic": "workspace"}),
        ("mcp_read", {"uri": "docs://guide/workspace"}),
        ("mcp_prompt", {"topic": "workspace"}),
        ("web_fetch", {"url": web.DEFAULT_URL}),
    ]:
        result = await invoke(name, **arguments)
        assert result.error == "permission_denied"
    assert calls == ["mcp_lookup", "mcp_read", "mcp_prompt", "web_fetch"]
    assert not starts and "workspace" not in str(audit)


@pytest.mark.asyncio
async def test_stdio_tool_via_registry():
    _, invoke, audit = setup_external(["local_docs"])
    result = await invoke("mcp_lookup", topic="workspace")
    assert result.ok and "workspace" in str(result.output).lower()
    assert audit[-1][1]["status"] == "completed"
    assert "workspace" not in str(audit)


@pytest.mark.asyncio
async def test_streamable_http_discovery_tool_resource_prompt_and_unlisted_denial(
    caplog,
):
    async with loopback() as url:
        remote = MCPClient(ServerConfig("local_http", url=url), yes, lambda *args: None)
        entries = await remote.discover()
        assert entries == dict(
            tools=["lookup"], resources=["docs://guide/workspace"], prompts=["outline"]
        )
        assert (
            "workspace"
            in str(await remote.call_tool("lookup", {"topic": "workspace"})).lower()
        )
        assert (
            "workspace"
            in str(await remote.read_resource("docs://guide/workspace")).lower()
        )
        assert (
            "workspace"
            in str(await remote.get_prompt("outline", {"topic": "workspace"})).lower()
        )
        with pytest.raises(ToolError, match="invalid_arguments"):
            await remote.call_tool("not_discovered", {})
    assert not [log for log in caplog.records if log.levelname == "ERROR"]


@pytest.mark.asyncio
async def test_connection_retry_bounded_and_reapproved(monkeypatch):
    started, approvals = [], []

    @asynccontextmanager
    async def disconnected(config):
        started.append(config.id)
        raise ConnectionError("private connection information")
        yield

    async def allow(name, args):
        approvals.append(name)
        return True

    monkeypatch.setattr(client, "_session", disconnected)
    _, invoke, audit = setup_external(["local_docs"], allow)
    result = await invoke("mcp_lookup", topic="private")
    assert result.error == "backend_unavailable"
    assert approvals == ["mcp_lookup"] * 2
    assert started == ["local_docs"] * 2
    assert "private" not in str(audit)


@pytest.mark.asyncio
async def test_cancelled_session_exits_without_retry(monkeypatch):
    started = asyncio.Event()

    @asynccontextmanager
    async def blocked(config):
        started.set()
        await asyncio.Event().wait()
        yield

    monkeypatch.setattr(client, "_session", blocked)
    _, invoke, audit = setup_external(["local_docs"])
    task = asyncio.create_task(invoke("mcp_lookup", topic="workspace"))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert audit[-1][1]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_failed_approval_callback_does_not_trigger_reconnect():
    attempts = []

    async def broken(name, args):
        attempts.append(name)
        raise RuntimeError("private approval details")

    _, invoke, audit = setup_external(["local_docs"], broken)
    result = await invoke("mcp_lookup", topic="workspace")
    assert not result.ok and attempts == ["mcp_lookup"]
    assert "private" not in str(audit)


@pytest.mark.asyncio
async def test_dispatched_tool_never_replayed_on_disconnect(monkeypatch):
    calls = []

    class Remote:
        async def call_tool(self, name, arguments):
            calls.append(name)
            raise ConnectionError()

    @asynccontextmanager
    async def connected(config):
        yield Remote()

    async def discover(session):
        return {"tools": ["lookup"]}

    monkeypatch.setattr(client, "_session", connected)
    monkeypatch.setattr(client, "_discover", discover)
    _, invoke, _ = setup_external(["local_docs"])
    assert not (await invoke("mcp_lookup", topic="workspace")).ok
    assert calls == ["lookup"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"url": "http://example.com/mcp"},
        {"url": "https://user@example.com/mcp"},
        {"url": "https://example.com/a?token=x"},
        {"command": ("relative.exe",)},
        {"command": ()},
    ],
)
def test_untrusted_mcp_configuration_rejected(kwargs):
    with pytest.raises(ValueError):
        ServerConfig("untrusted", **kwargs)


def test_server_command_cannot_be_replaced_via_a_mutable_list():
    import sys

    with pytest.raises(ValueError):
        ServerConfig("mutable", command=[sys.executable])


@pytest.mark.parametrize(
    "url",
    [
        "http://docs.python.org/",
        "https://127.0.0.1/",
        "https://[::1]/",
        "https://docs.python.org.evil.example/",
        "https://user@docs.python.org/",
        "https://docs.python.org:4444/",
        "https://docs.python.org/?token=bad",
    ],
)
@pytest.mark.asyncio
async def test_unapproved_addresses_rejected_before_dns(url, monkeypatch):
    calls = []
    monkeypatch.setattr(web, "_resolve", lambda host: calls.append(host))
    _, invoke, _ = setup_external(["public_docs"])
    assert (await invoke("web_fetch", url=url)).error == "permission_denied"
    assert not calls


@pytest.mark.asyncio
async def test_mixed_private_and_public_dns_rejected(monkeypatch):
    async def mixed(host):
        return ["151.101.192.223", "10.1.2.3"]

    monkeypatch.setattr(web, "_resolve", mixed)
    _, invoke, _ = setup_external(["public_docs"])
    assert (await invoke("web_fetch", url=web.DEFAULT_URL)).error == "permission_denied"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["ok", "redirect", "big", "compressed", "binary"])
async def test_fetch_pins_address_limits_content_and_preserves_source(
    monkeypatch, case
):
    requests = []

    async def resolve(host):
        return ["151.101.192.223"]

    def handle(request):
        requests.append(request)
        headers = {"content-type": "text/html"}
        page = b"<title>Sample</title><script>bad()</script><p>Approved text</p>"
        if case == "redirect":
            return httpx.Response(
                302, headers={"location": "https://127.0.0.1/internal"}
            )
        if case == "big":
            page = b"z" * (web.MAX_BYTES + 1)
        if case == "compressed":
            headers["content-encoding"] = "br"
        if case == "binary":
            headers["content-type"] = "application/octet-stream"
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(page))

    monkeypatch.setattr(web, "_resolve", resolve)
    monkeypatch.setattr(
        web, "_http", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle))
    )
    _, invoke, audit = setup_external(["public_docs"])
    result = await invoke("web_fetch", url=web.DEFAULT_URL)
    (request,) = requests
    assert request.url.host == "151.101.192.223"
    assert (
        request.headers["host"]
        == request.extensions["sni_hostname"]
        == "docs.python.org"
    )
    if case == "ok":
        assert result.ok and result.output["url"] == web.DEFAULT_URL
        assert result.output["title"] == "Sample"
        assert (
            "Approved text" in result.output["text"]
            and "bad()" not in result.output["text"]
        )
        assert len(result.output["sha256"]) == 64
        assert "Approved text" not in str(audit)
    else:
        assert not result.ok and result.output is None
