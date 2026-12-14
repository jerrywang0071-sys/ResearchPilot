"""End-to-end effort selection, including the provider-facing request bytes."""

import json
import httpx
import pytest

from test_api import client, session, start, wait
from test_cloud_protocols import completion
from test_cloud_settings import SECRET, clear_cloud, config  # noqa: F401


def configure(c, key, name):
    assert c.post(
        f"/api/models/{key}", json={"model": name, "api_key": SECRET}
    ).is_success
    return config(c, key)["revision"]


def models(c):
    return {m["id"]: m for m in c.get("/api/bootstrap").json()["models"]}


@pytest.mark.parametrize(
    "key,name,levels",
    [
        ("gpt", "gpt-6.3-astra", "low medium high xhigh max"),
        ("gpt", "gpt-6.3-astra-2026-11-28", "low medium high xhigh max"),
        ("gpt", "gpt-5.4-mini", "none low medium high xhigh"),
        ("gpt", "gpt-5-mini", "minimal low medium high"),
        ("gpt", "gpt-5.4-pro", "medium high xhigh"),
        ("gpt", "gpt-4o", ""),
        ("gemini", "gemini-4-neon", "low medium high xhigh"),
        ("gemini", "gemini-4-hydrogen", "low medium high xhigh"),
        ("gemini", "gemini-4-carbon", "low medium high"),
        ("gemini", "gemini-3.8-flash", "low medium high"),
        ("claude", "claude-sonnet-5-5", "low medium high xhigh max"),
        ("claude", "claude-opus-4-6", "low medium high max"),
        ("kimi", "kimi-k3.1-pro", "low high max"),
        ("kimi", "kimi-k2.6", "none enabled"),
        ("glm", "glm-5.4", "low high max"),
        ("glm", "glm-4.7", "none enabled"),
        ("gemini", "gemini-2.5-flash", "low medium high"),
        ("deepseek", "deepseek-flash", "low high max"),
        ("deepseek", "deepseek-v4-pro", "low high max"),
    ],
)
def test_supported_efforts_and_server_rejection(tmp_path, key, name, levels):
    with client(tmp_path) as c:
        sid = session(c)
        rev = configure(c, key, name)
        model = models(c)[key]
        assert model["reasoning_efforts"] == levels.split()
        assert not model.get("reasoning_unverified")
        for bad in ["unknown", "max" if "max" not in levels.split() else "none"]:
            res = c.post(
                f"/api/sessions/{sid}/runs",
                json=dict(
                    goal="check", model=key, model_revision=rev, reasoning_effort=bad
                ),
            )
            assert res.status_code == 422
        assert c.get(f"/api/sessions/{sid}/runs").json() == []


def test_no_model_or_loopback_without_explicit_configuration(tmp_path, monkeypatch):
    with client(tmp_path) as c:
        assert list(models(c)) == ["offline"]
        assert len(c.get("/api/bootstrap").json()["providers"]) == 6
    monkeypatch.setenv("RP_OPENAI_MODEL", "chat-demo")
    monkeypatch.setenv("RP_ANTHROPIC_URL", "https://other.example")
    with client(tmp_path) as c:
        assert list(models(c)) == ["offline"]
    monkeypatch.setenv("RP_OPENAI_URL", "http://127.0.0.1:9000")
    with client(tmp_path) as c:
        cfg = models(c)
        assert set(cfg) == {"offline", "openai"}
        assert cfg["openai"]["name"] == "chat-demo · openai"


def test_local_and_offline_are_not_remote_effort_models(tmp_path, local_protocols):
    with client(tmp_path) as c:
        sid = session(c)
        cfg = models(c)
        for k in ("offline", "openai", "anthropic"):
            assert not cfg[k].get("reasoning_efforts")
            response = c.post(
                f"/api/sessions/{sid}/runs",
                json={"goal": "Hello", "model": k, "reasoning_effort": "low"},
            )
            assert response.status_code == 422


def test_explicit_local_profiles_alongside_custom_endpoints(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from researchpilot.api.app import create_app
    from researchpilot.api.service import model_config

    original = {
        p: dict(
            protocol=p,
            base_url="http://127.0.0.1:18086",
            model="qwen3-0.6b",
            api_key="local-only",
        )
        for p in ("openai", "anthropic")
    }
    for p in original:
        monkeypatch.setenv(f"RP_{p.upper()}_URL", "https://example.invalid")
        monkeypatch.setenv(f"RP_{p.upper()}_MODEL", "custom-model")
        monkeypatch.setenv(f"RP_{p.upper()}_KEY", SECRET)
    profiles = original | {f"custom-{p}": v for p, v in model_config().items()}
    with TestClient(
        create_app(tmp_path, models=profiles), base_url="http://127.0.0.1:9070"
    ) as c:
        data = models(c)
        for p in original:
            assert not data[p]["reasoning_efforts"] and not data[p]["external"]
            remote = data["custom-" + p]
            assert remote["external"] and remote["reasoning_unverified"]
            assert "high" in remote["reasoning_efforts"]
        assert SECRET not in str(data) and "local-only" not in str(data)


@pytest.mark.parametrize(
    "key,name,effort",
    [
        ("gpt", "gpt-5.4-mini", "none"),
        ("gpt", "gpt-5.5", "xhigh"),
        ("gemini", "gemini-4-neon", "xhigh"),
        ("gemini", "gemini-4-carbon", "high"),
        ("claude", "claude-sonnet-5-5", "xhigh"),
        ("kimi", "kimi-k3.1-pro", "high"),
        ("glm", "glm-5.4", "max"),
        ("deepseek", "deepseek-flash", "max"),
        ("openai", "other-chat-provider", "medium"),
        ("anthropic", "claude-sonnet-4-6", "max"),
        ("anthropic", "another-messages-provider", "high"),
    ],
)
def test_effort_sent_once_per_request_and_never_sticky(
    tmp_path, monkeypatch, key, name, effort
):
    if key in ("openai", "anthropic"):
        monkeypatch.setenv("RP_" + key.upper() + "_MODEL", name)
        monkeypatch.setenv("RP_" + key.upper() + "_URL", "https://other.example")
    requests = []

    async def respond(self, request):
        body = json.loads(request.content)
        requests.append(body)
        if key in ("anthropic", "claude"):
            data = [
                dict(type="message_start", message=dict(role="assistant")),
                dict(
                    type="content_block_start",
                    index=0,
                    content_block=dict(type="text", text="ok"),
                ),
                dict(type="content_block_stop", index=0),
                dict(type="message_delta", delta=dict(stop_reason="end_turn")),
                dict(type="message_stop"),
            ]
            return httpx.Response(
                200, text="".join("data: " + json.dumps(e) + "\n\n" for e in data)
            )
        return completion([{"content": "ok"}], "stop", None)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    with client(tmp_path) as c:
        sid = session(c)
        kw = dict(model=key, mode="chat")
        if key not in ("openai", "anthropic"):
            kw["model_revision"] = configure(c, key, name)
        info = models(c)[key]
        if "other" in name:
            assert info["reasoning_unverified"]
        assert effort in info["reasoning_efforts"]
        first = wait(c, start(c, sid, "Hello", reasoning_effort=effort, **kw))
        second = wait(c, start(c, sid, "More", **kw))
        assert first["answer"] == second["answer"] == "ok"
        assert (
            first["reasoning_effort"] == effort and second["reasoning_effort"] is None
        )
        assert len(requests) == 2
        configured, default = requests
        if key in ("anthropic", "claude"):
            assert configured["output_config"] == {"effort": effort}
            assert "reasoning_effort" not in configured
        else:
            assert configured["reasoning_effort"] == effort
        assert "reasoning_effort" not in default and "output_config" not in default
        if key == "claude":
            assert configured["thinking"] == {"type": "adaptive", "display": "omitted"}
            assert "thinking" not in default
        if key == "kimi":
            assert "thinking" not in default and "thinking" not in configured
        if key == "deepseek":
            assert configured["thinking"] == {"type": "enabled"}
            assert default["thinking"] == {"type": "disabled"}
        assert (
            c.get(f"/api/sessions/{sid}/runs").json()[0]["reasoning_effort"] == effort
        )


def test_astra_response_effort_and_tool_followup(tmp_path, monkeypatch):
    seen = []

    async def respond(self, request):
        assert request.url.path == "/v1/responses"
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:
            item = dict(
                type="function_call",
                id="fc_1",
                call_id="call_1",
                name="add",
                arguments='{"a":2,"b":3}',
                status="completed",
            )
        else:
            item = dict(
                type="message",
                id="msg_1",
                role="assistant",
                status="completed",
                content=[dict(type="output_text", text="5", annotations=[])],
            )
        event = dict(
            type="response.completed",
            response=dict(id="resp_1", status="completed", output=[item]),
        )
        return httpx.Response(200, text="data: " + json.dumps(event) + "\n\n")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    with client(tmp_path) as c:
        rev = configure(c, "gpt", "gpt-6.3-astra")
        run = wait(
            c,
            start(
                c,
                session(c),
                "计算 2 + 3",
                model="gpt",
                model_revision=rev,
                reasoning_effort="max",
            ),
        )
        assert run["verified"] and run["answer"] == "5", run["answer"]
        assert len(seen) == 2
        assert all(
            b["reasoning"]["effort"] == "max" and b["store"] is False for b in seen
        )
        assert seen[1]["input"][-1]["call_id"] == "call_1"
        assert json.loads(seen[1]["input"][-1]["output"])["output"] == 5


@pytest.mark.parametrize("model", ["gpt-6.3-astra", "gpt-5.5", "claude-opus-4-6"])
def test_reasoning_limit_is_not_charged_twice(monkeypatch, tmp_path, model):
    requests = []

    async def respond(self, request):
        requests.append(request.url.path)
        if model == "gpt-5.5":
            return completion([{"content": "partial"}], "length", None)
        if model.startswith("claude"):
            events = [
                dict(type="message_start", message={"role": "assistant"}),
                dict(type="message_delta", delta={"stop_reason": "max_tokens"}),
                dict(type="message_stop"),
            ]
        else:
            events = [
                dict(
                    type="response.incomplete",
                    response={
                        "status": "incomplete",
                        "incomplete_details": {"reason": "max_output_tokens"},
                    },
                )
            ]
        return httpx.Response(
            200, text="".join("data: " + json.dumps(e) + "\n\n" for e in events)
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    monkeypatch.setenv("RP_ANTHROPIC_URL", "https://other.example")
    monkeypatch.setenv("RP_ANTHROPIC_MODEL", model)
    with client(tmp_path) as c:
        kw = (
            {"model": "anthropic"}
            if model.startswith("claude")
            else {"model": "gpt", "model_revision": configure(c, "gpt", model)}
        )
        run = wait(
            c, start(c, session(c), "Hello", mode="chat", reasoning_effort="high", **kw)
        )
        assert len(requests) == run["model_calls"] == 1
        assert "推理强度" in run["answer"] and run["status"] == "failed"
