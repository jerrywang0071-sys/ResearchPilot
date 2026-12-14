"""Cloud requests use sanitized copies while local tasks retain their inputs."""

import json

import httpx
import pytest

from researchpilot.context import ContextProvider, redact
from researchpilot.core.contracts import Message, ToolCall, ToolResult
from researchpilot.models.adapters import HTTPProvider


@pytest.mark.parametrize(
    "name",
    [
        "RP_OPENAI_KEY",
        "RP_GPT_KEY",
        "RP_GEMINI_KEY",
        "RP_DEEPSEEK_KEY",
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "x-goog-api-key",
        "RP_CLAUDE_KEY",
        "RP_KIMI_KEY",
        "RP_GLM_KEY",
        "ANTHROPIC_API_KEY",
        "MOONSHOT_API_KEY",
        "ZHIPUAI_API_KEY",
    ],
)
def test_cloud_key_assignments_and_nested_strings(name):
    output = f'first\n{name} = "synthetic example"\nlast'
    nested = {"settings": json.dumps({"output": output, name: "synthetic example"})}
    safe = redact(nested)
    assert "synthetic example" not in str(safe)
    parsed = json.loads(safe["settings"])
    assert parsed[name] == "[redacted]" and "last" in parsed["output"]
    assert redact(safe) == safe


@pytest.mark.parametrize(
    "secret",
    [
        "AIza" + "x" * 35,
        "sk-proj-" + "x" * 64,
        "sk-" + "x" * 32,
        "a" * 32 + "." + "x" * 16,
    ],
)
def test_raw_keys_are_masked_without_damaging_file_names(secret):
    assert redact(f"密钥{secret} task-data.py") == "密钥[redacted] task-data.py"


@pytest.mark.asyncio
async def test_reference_json_and_protocol_id_are_preserved():
    def handle(request):
        goal, call_msg, result_msg = json.loads(request.content)["messages"]
        section, text = goal["content"].split("\nCurrent goal: ")
        reference = json.loads(section.removeprefix("Reference data (JSON): "))
        assert "sensitive" not in reference["notes"]
        assert reference["title"] == "demo"
        assert text == "demo"
        result = ToolResult.model_validate_json(result_msg["content"])
        assert (
            call_msg["tool_calls"][0]["id"]
            == result_msg["tool_call_id"]
            == result.call_id
            == "sk-test-id"
        )
        assert "sensitive" not in result.output
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "done"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    provider = HTTPProvider(
        "openai",
        "https://api.openai.com",
        "test",
        "placeholder",
        cloud="gpt",
        transport=httpx.MockTransport(handle),
    )
    ctx = ContextProvider(
        provider,
        reference=json.dumps(
            {"notes": 'RP_GPT_KEY = "synthetic sensitive"', "title": "demo"}
        ),
    )
    call = ToolCall(
        id="sk-test-id", name="read_file", arguments={"path": "settings.py"}
    )
    output = ToolResult(call_id=call.id, ok=True, output="GOOGLE_API_KEY=sensitive")
    await ctx.complete(
        [
            Message(role="user", content="demo"),
            Message(role="assistant", content="", tool_calls=[call]),
            Message(
                role="tool", tool_call_id=call.id, content=output.model_dump_json()
            ),
        ],
        [],
    )
    assert "sensitive" not in str(ctx.snapshots)


@pytest.mark.asyncio
@pytest.mark.parametrize("cloud", [True, False])
async def test_wire_and_snapshot_preserve_tool_pair_and_signature(cloud):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "done"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    provider = HTTPProvider(
        "openai",
        "https://generativelanguage.googleapis.com" if cloud else "http://127.0.0.1",
        "test",
        "placeholder",
        cloud="gemini" if cloud else None,
        transport=httpx.MockTransport(handler),
    )
    ctx = ContextProvider(
        provider,
        system="RP_GPT_KEY=synthetic_secret",
        past=[[Message(role="user", content="sk-proj-synthetic_secret")]],
    )
    call = ToolCall(
        id="task-read",
        name="read_file",
        google_signature="opaque-signature",
        arguments={
            "path": "settings.py",
            "nested": {"RP_DEEPSEEK_KEY": "synthetic_secret"},
        },
    )
    output = {
        "text": 'RP_GEMINI_KEY = "AIzasynthetic_secret"\nanswer = 42',
        "json": json.dumps({"password": "synthetic_secret", "count": 3}),
    }
    result = ToolResult(call_id=call.id, ok=True, output=output)
    messages = [
        Message(role="user", content="RP_OPENAI_KEY=synthetic_secret"),
        Message(role="assistant", content="", tool_calls=[call]),
        Message(role="tool", content=result.model_dump_json(), tool_call_id=call.id),
    ]
    await ctx.complete(messages, [])
    sent = requests[0]["messages"]
    assert ("synthetic_secret" not in str(sent)) is cloud
    for audit in [ctx.history, ctx.snapshots]:
        assert "synthetic_secret" not in str(audit)
        assert "opaque-signature" not in str(audit)
    assert ctx.snapshots[0]["redacted"]
    (wire_call,) = sent[-2]["tool_calls"]
    assert ("opaque-signature" in str(wire_call)) is cloud
    assert json.loads(wire_call["function"]["arguments"])["path"] == "settings.py"
    for batch in (sent, ctx.history, ctx.snapshots[0]["messages"]):
        received = ToolResult.model_validate_json(batch[-1]["content"])
        assert (
            received.call_id
            == batch[-1]["tool_call_id"]
            == batch[-2]["tool_calls"][0]["id"]
            == "task-read"
        )
        assert json.loads(received.output["json"])["count"] == 3
        assert "answer = 42" in received.output["text"]
    assert result.model_dump_json() == messages[-1].content
    assert call.arguments["nested"]["RP_DEEPSEEK_KEY"] == "synthetic_secret"
