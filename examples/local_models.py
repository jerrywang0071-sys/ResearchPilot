"""Explicit loopback probe. No environment profiles, paid endpoints or keys."""

import argparse
import asyncio
import json
from pathlib import Path

import httpx
from minimal_agent import Numbers, add
from researchpilot import AgentRuntime, RunBudget, ToolRegistry, ToolSpec
from researchpilot.core.contracts import ToolResult
from researchpilot.models.adapters import HTTPProvider
from researchpilot.telemetry.events import EventCollector
from researchpilot.verification import VerifierAgent
from researchpilot.verification.schema_provider import SchemaReviewProvider

URL = "http://127.0.0.1:18086"
GOAL = "Use the add tool to add 2 and 3."


class ObservedTransport(httpx.AsyncHTTPTransport):
    """Observe the actual outbound request and use the real loopback transport."""

    def __init__(self):
        super().__init__(trust_env=False)
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append(json.loads(request.content))
        return await super().handle_async_request(request)


def print_record(**record):
    print(json.dumps(record, ensure_ascii=False), flush=True)


def usage_reported(usage):
    return all(
        type(row.get(field)) is int and row[field] > 0
        for row in usage
        for field in ("input_tokens", "output_tokens")
    )


def tool_exchange(protocol, request):
    _, assistant, feedback = request["messages"]
    if protocol == "openai":
        (call,) = assistant["tool_calls"]
        name = call["function"]["name"]
        arguments = json.loads(call["function"]["arguments"])
        feedback_id = feedback["tool_call_id"]
        content = feedback["content"]
    else:
        (call,) = [
            block for block in assistant["content"] if block["type"] == "tool_use"
        ]
        name, arguments = call["name"], call["input"]
        (block,) = feedback["content"]
        feedback_id = block["tool_use_id"]
        content = block["content"]
    outcome = ToolResult.model_validate_json(content)
    if call["id"] != feedback_id or feedback_id != outcome.call_id:
        raise RuntimeError("Mismatched tool call IDs")
    return call["id"], name, arguments, outcome


async def round_trip(model, protocol, streaming):
    registry, events = ToolRegistry(), EventCollector()
    executed, chunks = [], []

    async def traced_add(a, b):
        value = await add(a, b)
        executed.append((a, b, value))
        return value

    registry.register(
        ToolSpec("add", "Add two integers and return the sum.", Numbers, traced_add)
    )
    transport = ObservedTransport()
    provider = HTTPProvider(
        protocol,
        URL,
        model,
        max_tokens=128,
        transport=transport,
        on_delta=chunks.append if streaming else None,
    )
    budget = RunBudget(max_model_calls=2, max_tool_calls=1)
    result = await AgentRuntime(
        provider, registry, emit=events.emit, budget=budget
    ).run(GOAL)
    if len(transport.requests) != 2 or result.status != "completed":
        print_record(
            protocol=protocol, stream=streaming, passed=False, **result.model_dump()
        )
        raise RuntimeError("Expected two completed model turns")
    call_id, name, arguments, outcome = tool_exchange(protocol, transport.requests[1])
    trace = events.snapshot()
    requests = [e.data for e in trace if e.kind == "tool.requested"]
    completed = [e.data for e in trace if e.kind == "tool.completed"]
    usage = [e.data for e in trace if e.kind == "model.responded"]
    passed = (
        result.model_calls == 2
        and result.tool_calls == 1
        and name == "add"
        and arguments == {"a": 2, "b": 3}
        and executed == [(2, 3, 5)]
        and requests == [{"call_id": call_id, "name": name}]
        and completed == [{"call_id": call_id, "ok": True, "error": None}]
        and outcome.ok
        and type(outcome.output) is int
        and outcome.output == 5
        and result.answer.strip() in {"5", "The result of adding 2 and 3 is 5."}
        and (
            len(chunks) > 1 and "".join(chunks) == result.answer
            if streaming
            else not chunks
        )
        and len(usage) == 2
        and usage_reported(usage)
    )
    print_record(
        probe="tools",
        protocol=protocol,
        stream=streaming,
        passed=passed,
        call_id=call_id,
        tool=name,
        arguments=arguments,
        output=outcome.output,
        chunks=len(chunks),
        usage=usage,
        **result.model_dump(),
    )
    if not passed:
        raise RuntimeError("Tool round trip, token report or text callback mismatch")
    return result.answer, dict(
        kind="sum", tools=[name], a=2, b=3, operands=list(executed[0][:2])
    )


class ObservedReview:
    def __init__(self, provider):
        self.provider = provider
        self.replies = []

    async def complete(self, messages, tools):
        response = await self.provider.complete(messages, tools)
        self.replies.append(response)
        return response


async def review(model, answer, evidence, protocol, structured):
    transport = ObservedTransport()
    cls = SchemaReviewProvider if structured else HTTPProvider
    provider = ObservedReview(
        cls(protocol, URL, model, max_tokens=200, transport=transport)
    )
    reviewer = VerifierAgent(Path(__file__).resolve().parent, provider)
    wrong = await reviewer.verify(GOAL, "15", evidence)
    if wrong["status"] != "FAILED" or transport.requests:
        raise RuntimeError("Objective mismatch did not block the model request")
    verdict = await reviewer.verify(GOAL, answer, evidence)
    if len(provider.replies) != 1 or len(transport.requests) != 1:
        print_record(
            probe="review", protocol=protocol, schema=structured, verdict=verdict
        )
        raise RuntimeError("Expected an independent model response")
    (request,) = transport.requests
    (reply,) = provider.replies
    usage = dict(input_tokens=reply.input_tokens, output_tokens=reply.output_tokens)
    roles = [m["role"] for m in request["messages"]]
    print_record(
        probe="review",
        protocol=protocol,
        schema=structured,
        negative=wrong["status"],
        verdict=verdict,
        raw=reply.content,
        usage=usage,
        roles=roles,
    )
    expected_roles = ["system", "user"] if protocol == "openai" else ["user"]
    context = json.loads(request["messages"][-1]["content"])
    if (
        roles != expected_roles
        or request.get("tools")
        or not usage_reported([usage])
        or context != {"goal": GOAL, "answer": answer, "checks": verdict["evidence"]}
        or structured != ("response_format" in request)
    ):
        raise RuntimeError("Invalid review context, request format or token report")
    if structured and verdict["status"] != "PASSED":
        raise RuntimeError("Structured review did not pass")


async def main(model, probe):
    sample = await round_trip(model, "openai", False)
    if probe != "review":
        await round_trip(model, "openai", True)
        await round_trip(model, "anthropic", False)
        await round_trip(model, "anthropic", True)
    if probe != "tools":
        await review(model, *sample, "openai", False)
        await review(model, *sample, "anthropic", False)
        await review(model, *sample, "openai", True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Model ID served on 127.0.0.1:18086")
    parser.add_argument("--probe", choices=["tools", "review", "all"], default="all")
    args = parser.parse_args()
    asyncio.run(main(args.model, args.probe))
