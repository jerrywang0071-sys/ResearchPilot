"""Model-specific budgets through the public API, wire format and inspector."""

import json
from collections import Counter
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from researchpilot.api.app import create_app
from researchpilot.models.adapters import ModelCapabilities
from researchpilot.storage import Store
from test_api import client, session, start
from test_cloud_settings import SECRET, bootstrap, clear_cloud, config  # noqa: F401
from test_team_runtime import neutral_reviews, poll

# Pin independent expectations instead of copying the resolved service catalog.
CLOUD = {
    "gpt": ("gpt-6.3-astra", 1_050_000, 128_000),
    "gemini": ("gemini-4-neon", 1_048_576, 65_536),
    "deepseek": ("deepseek-flash", 1_048_576, 393_216),
}
CUSTOM = {"custom-openai": "chat-test", "custom-anthropic": "messages-test"}


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    async def fail(self, request):
        pytest.fail("Unexpected model request")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)


def overrides(provider):
    budget = provider["budgets"][provider["model"]]
    return budget["context_window"], budget["max_tokens"]


@pytest.mark.parametrize("key", CLOUD)
def test_cloud_limits_persist_by_model_and_clear_independently(tmp_path, key):
    model, window, maximum = CLOUD[key]
    url = "/api/models/" + key
    with client(tmp_path) as c:
        assert c.post(url, json=dict(model=model, api_key=SECRET)).is_success
        info = config(c, key)
        current = next(m for m in bootstrap(c)["models"] if m["id"] == key)
        assert current["max_input"] == (922000 if key == "gpt" else None)
        defaults = info["budgets"][model]
        assert overrides(info) == (None, None)
        assert defaults["recommended_context"] == window
        assert defaults["recommended_output"] == 32_768
        assert defaults["max_output"] == maximum
        assert c.post(
            url, json=dict(model=model, context_window=900_000, max_tokens=maximum)
        ).is_success
        assert c.post(url, json=dict(model="unknown", max_tokens=9000)).is_success
        other = config(c, key)
        assert other["budgets"]["unknown"]["recommended_context"] == 32_768
        assert overrides(other) == (None, 9000)
        assert c.post(url, json=dict(model=model)).is_success
        assert overrides(config(c, key)) == (900_000, maximum)
        assert SECRET not in str(Store(tmp_path / "pilot.sqlite3").all("config"))

    with client(tmp_path) as c:
        saved = config(c, key)
        assert saved["model"] == model and not saved["configured"]
        assert overrides(saved) == (900_000, maximum)
        assert c.post(
            url, json=dict(model=model, api_key=SECRET, max_tokens=None)
        ).is_success
        assert overrides(config(c, key)) == (900_000, None)
        assert c.post(url, json=dict(model=model, context_window=None)).is_success
        assert config(c, key)["budgets"][model] == defaults
        assert config(c, key)["budgets"]["unknown"]["max_tokens"] == 9000


@pytest.mark.parametrize("key", CLOUD)
def test_bad_limits_do_not_replace_working_profile(tmp_path, monkeypatch, key):
    model, _, maximum = CLOUD[key]
    url = "/api/models/" + key
    with client(tmp_path) as c:
        assert c.post(
            url, json=dict(model=model, api_key=SECRET, max_tokens=8000)
        ).is_success
        before = config(c, key)
        for invalid in [
            dict(context_window=1),
            dict(context_window=2**31),
            dict(context_window=8000),
            dict(context_window=7000, max_tokens=8001),
            dict(context_window="100000"),
            dict(max_tokens=True),
            dict(max_tokens=0),
            dict(max_tokens=maximum + 1),
            dict(max_tokens=2**31),
            dict(model="unknown", context_window=4096, max_tokens=None),
        ]:
            r = c.post(
                url, json=dict(model=model, api_key=SECRET + "-changed") | invalid
            )
            assert r.status_code == 422 and SECRET not in r.text
            assert config(c, key) == before
        if key == "gpt":
            assert c.post(url, json=dict(model=model, max_tokens=15)).status_code == 422
            assert config(c, key) == before

        # The public catalog intentionally hides the active secret. Check the
        # next outbound request to ensure rejected edits did not rotate it.
        async def check(self, request):
            if key == "gemini":
                assert request.headers["x-goog-api-key"] == SECRET
            else:
                assert request.headers["authorization"] == "Bearer " + SECRET
            return httpx.Response(200, json=dict(models=[], data=[]))

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", check)
        assert c.post(url + "/check", json={}).is_success


@contextmanager
def gateways(home, host="gateway.invalid"):
    profiles = {
        key: dict(
            protocol=key.removeprefix("custom-"),
            base_url="https://" + host,
            model=model,
            api_key=SECRET,
            capabilities=ModelCapabilities(context_window=120_000),
            max_tokens=12_345,
        )
        for key, model in CUSTOM.items()
    }
    profiles["local"] = dict(
        protocol="openai", base_url="http://127.0.0.1:18086", model="local"
    )
    with TestClient(
        create_app(home, models=profiles), base_url="http://127.0.0.1:9070"
    ) as c:
        c.headers["x-rp-token"] = bootstrap(c)["token"]
        yield c


def provider(c, key):
    if key in CLOUD:
        return config(c, key)
    return next(row for row in bootstrap(c)["custom_providers"] if row["id"] == key)


def save(c, key, **limits):
    if key in CLOUD:
        url = "/api/models/" + key
        limits.update(model=CLOUD[key][0], api_key=SECRET)
    else:
        url = f"/api/models/{key}/limits"
    response = c.post(url, json=limits)
    assert response.is_success, response.text
    return dict(model=key, model_revision=provider(c, key)["revision"])


def test_custom_limits_are_bound_to_endpoint_and_cannot_change_credentials(tmp_path):
    key = "custom-anthropic"
    url = "/api/models/custom-anthropic/limits"
    with gateways(tmp_path) as c:
        assert {item["id"] for item in bootstrap(c)["custom_providers"]} == set(CUSTOM)
        assert SECRET not in str(bootstrap(c))
        assert c.post("/api/models/local/limits", json={}).status_code == 404
        save(c, key, context_window=100_000, max_tokens=15_000)
        original = provider(c, key)
        assert overrides(original) == (100_000, 15_000)
        for invalid in [
            dict(model="replacement"),
            dict(api_key=SECRET),
            dict(max_tokens=100_000),
        ]:
            r = c.post(url, json=invalid)
            assert r.status_code == 422 and SECRET not in r.text
            assert provider(c, key) == original
        assert overrides(provider(c, "custom-openai")) == (None, None)
    with gateways(tmp_path, "second.invalid") as c:
        assert overrides(provider(c, key)) == (None, None)
    with gateways(tmp_path) as c:
        assert overrides(provider(c, key)) == (100_000, 15_000)
        save(c, key, context_window=None, max_tokens=None)
        assert overrides(provider(c, key)) == (None, None)


@pytest.mark.parametrize("key", [*CLOUD, *CUSTOM])
def test_stale_revision_after_budget_change_rejected_before_any_call(tmp_path, key):
    with gateways(tmp_path) as c:
        path = f"/api/sessions/{session(c)}/runs"
        old = save(c, key, max_tokens=8000)
        current = save(c, key, max_tokens=16_000)
        assert old["model_revision"] != current["model_revision"]
        profile = provider(c, key)
        for params in (old, dict(mode="team", team=[dict(model="local"), old])):
            result = c.post(path, json=dict(goal="test") | params)
            assert result.status_code == 409
        assert provider(c, key) == profile
        assert c.get(path).json() == []


def response(key, text):
    if key == "gpt":
        part = dict(type="output_text", text=text)
        item = dict(type="message", role="assistant", content=[part])
        return dict(status="completed", output=[item])
    if key == "custom-anthropic":
        return dict(
            role="assistant",
            content=[dict(type="text", text=text)],
            stop_reason="end_turn",
        )
    msg = dict(role="assistant", content=text)
    return dict(choices=[dict(message=msg, finish_reason="stop")])


@pytest.mark.parametrize("override", [False, True])
def test_team_dispatch_and_snapshots_use_each_members_limits(
    tmp_path, monkeypatch, override
):
    expected = {key: (name, window, 32_768) for key, (name, window, _) in CLOUD.items()}
    expected.update({key: (name, 120_000, 12_345) for key, name in CUSTOM.items()})
    if override:
        expected = {
            k: (v[0], 100_000 + i, 20_000 + i)
            for i, (k, v) in enumerate(expected.items())
        }
    seen = Counter()

    async def request(self, req):
        body = json.loads(req.content)
        data = json.loads((body.get("input") or body["messages"])[-1]["content"])
        key = data["self"]["model"]
        model, _, output = expected[key]
        assert body["model"] == model
        assert body["max_output_tokens" if key == "gpt" else "max_tokens"] == output
        assert "context_window" not in body and SECRET not in str(body)
        seen[key] += 1
        scores = {f"t{i}": 100 if k == key else 0 for i, k in enumerate(expected, 1)}
        answer = {
            "proposing": dict(strength=key, proposal=key),
            "planning": dict(
                contract="独立交付",
                tasks=[dict(title=k, detail="说明") for k in expected],
            ),
            "peer_scoring": neutral_reviews(data),
            "bidding": dict(reason="适合", scores=scores),
            "discussing": dict(message="同意吗"),
            "responding": dict(reply="同意", decision="agree", scores=scores),
            "working": dict(output=key, files=[]),
            "reviewing": dict(review="通过", needs_revision=False),
            "synthesizing": dict(answer="完成"),
        }[data["phase"]]
        return httpx.Response(200, json=response(key, json.dumps(answer)))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", request)
    with gateways(tmp_path) as c:
        team = []
        for key, (_, window, output) in expected.items():
            limits = dict(context_window=window, max_tokens=output) if override else {}
            team.append(save(c, key, **limits))
        run = poll(
            c,
            start(
                c,
                session(c),
                "学习系统",
                mode="team",
                team=team,
                permission="read_only",
            ),
        )
        assert run["status"] == "completed", run["answer"]
        assert seen == {k: 9 if k == "gpt" else 7 for k in expected}
        assert all(len(m["peer_reviews"]) == 4 for m in run["team"])
        assert len(run["snapshots"]) == run["model_calls"] == sum(seen.values())
        names = {m["name"]: m["model"] for m in run["team"]}
        assert Counter(names[s["member"]] for s in run["snapshots"]) == seen
        for snap in run["snapshots"]:
            _, window, output = expected[names[snap["member"]]]
            assert (snap["budget"], snap["reserved"]) == (window, output)
        assert SECRET not in str(run)
