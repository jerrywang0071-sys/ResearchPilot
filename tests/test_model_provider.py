import pytest
from pydantic import ValidationError

from researchpilot.core.contracts import Message, ModelResponse, ToolCall
from researchpilot.models.fake import ScriptedFakeProvider
from researchpilot.models.provider import ModelProvider, ModelProviderError


@pytest.mark.asyncio
async def test_fake_provider_returns_responses_in_order():
    first = ModelResponse(content="checking", input_tokens=2)
    second = ModelResponse(content="done", output_tokens=1)
    provider: ModelProvider = ScriptedFakeProvider((first, second))
    assert await provider.complete([], []) == first
    assert await provider.complete([], []) == second


@pytest.mark.asyncio
async def test_fake_provider_isolates_reused_script_entries():
    call = ToolCall(id="1", name="add", arguments={"a": 2})
    response = ModelResponse(content="", tool_calls=[call])
    script = [response, response]
    provider = ScriptedFakeProvider(script)
    script.clear()
    response.tool_calls.clear()
    first = await provider.complete([], [])
    assert first.tool_calls == [call]
    first.tool_calls[0].arguments.clear()
    second = await provider.complete([], [])
    assert second.tool_calls[0].arguments == {"a": 2}


@pytest.mark.asyncio
async def test_fake_provider_records_request_snapshot():
    provider = ScriptedFakeProvider([ModelResponse(content="ok")] * 2)
    call = ToolCall(id="1", name="add", arguments={"a": 2})
    messages = [Message(role="assistant", content="", tool_calls=[call])]
    tools = [{"name": "add", "parameters": {"required": ["a"]}}]
    await provider.complete(messages, tools)
    messages[0].tool_calls[0].arguments["a"] = 3
    tools[0]["parameters"]["required"].append("b")
    await provider.complete(tuple(messages), tuple(tools))
    messages.clear()
    tools.clear()

    (previous, old_tools), (current, new_tools) = provider.requests
    assert previous[0].tool_calls[0].arguments == {"a": 2}
    assert old_tools[0]["parameters"]["required"] == ["a"]
    assert current[0].tool_calls[0].arguments == {"a": 3}
    assert new_tools[0]["parameters"]["required"] == ["a", "b"]


@pytest.mark.asyncio
async def test_fake_provider_exhaustion_raises():
    provider = ScriptedFakeProvider([ModelResponse(content="once")])
    await provider.complete([], [])
    question = Message(role="user", content="again?")
    with pytest.raises(ModelProviderError):
        await provider.complete([question], [])
    assert provider.requests == [([], []), ([question], [])]


@pytest.mark.asyncio
@pytest.mark.parametrize("schema", [{"parameters": {"bad": object()}}, {"\ud800": 1}])
async def test_invalid_tools_do_not_consume_script(schema):
    provider = ScriptedFakeProvider([ModelResponse(content="once")])
    with pytest.raises(ValidationError):
        await provider.complete([], [schema])
    assert provider.requests == []
    assert (await provider.complete([], [])).content == "once"
