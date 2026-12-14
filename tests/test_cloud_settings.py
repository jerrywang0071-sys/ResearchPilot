import json
import httpx
import pytest
from fastapi.testclient import TestClient
from researchpilot.api.app import create_app
from researchpilot.storage import Store
from test_api import client, session, start, wait


SECRET = "key-this-is-a-synthetic-token-12345678"


@pytest.fixture(autouse=True)
def clear_cloud(monkeypatch):
    for key in (
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "DEEPSEEK_API_KEY",
        "RP_GPT_KEY",
        "RP_GEMINI_KEY",
        "RP_DEEPSEEK_KEY",
        "RP_CLAUDE_KEY",
        "RP_KIMI_KEY",
        "RP_GLM_KEY",
        "ANTHROPIC_API_KEY",
        "MOONSHOT_API_KEY",
        "ZHIPUAI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)


def bootstrap(c):
    return c.get("/api/bootstrap").json()


def config(c, key):
    return next(p for p in bootstrap(c)["providers"] if p["id"] == key)


@pytest.mark.parametrize(
    "key,variable",
    [
        ("claude", "ANTHROPIC_API_KEY"),
        ("kimi", "MOONSHOT_API_KEY"),
        ("glm", "ZHIPUAI_API_KEY"),
    ],
)
def test_cloud_key_from_environment_and_session_override(
    tmp_path, monkeypatch, key, variable
):
    monkeypatch.setenv(variable, SECRET)
    with client(tmp_path) as c:
        cfg = config(c, key)
        assert cfg["source"] == "environment" and cfg["configured"]
        path = f"/api/models/{key}"
        assert c.post(
            path, json={"model": cfg["model"], "api_key": SECRET + "-tmp"}
        ).is_success
        assert config(c, key)["source"] == "session" and SECRET not in str(bootstrap(c))
        assert c.post(path + "/clear", json={}).is_success
        assert config(c, key)["source"] == "environment" and SECRET not in str(
            bootstrap(c)
        )


def test_older_model_override_can_be_repaired_after_new_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("ZHIPUAI_API_KEY", SECRET)
    with client(tmp_path) as c:
        alias = config(c, "glm")["model"]
    db = Store(tmp_path / "pilot.sqlite3")
    db.put("config", "limits/glm", {"value": {alias: {"max_tokens": 200000}}})
    with client(tmp_path) as c:
        cfg = config(c, "glm")
        assert cfg["invalid_budget"] and not cfg["configured"]
        assert c.post(
            "/api/models/glm", json={"model": alias, "max_tokens": 32000}
        ).is_success
        assert config(c, "glm")["configured"]


@pytest.mark.parametrize("key", ["kimi", "claude", "glm"])
def test_bad_environment_and_old_budget_keys_are_not_exposed(
    tmp_path, monkeypatch, key
):
    monkeypatch.setenv(f"RP_{key.upper()}_KEY", SECRET)
    monkeypatch.setenv(f"RP_{key.upper()}_MODEL", SECRET)
    with client(tmp_path) as c:
        assert SECRET not in str(bootstrap(c))
        assert not config(c, key)["configured"] and not config(c, key)["model"]
    db = Store(tmp_path / "pilot.sqlite3")
    db.put("config", "limits/" + key, {"value": {SECRET: {"max_tokens": 2000}}})
    db.put("config", "model/" + key, {"value": SECRET})
    with client(tmp_path) as c:
        assert SECRET not in str(bootstrap(c))
        assert c.post(f"/api/models/{key}", json={"model": "corrected"}).is_success
        assert config(c, key)["configured"]
        assert SECRET not in str(bootstrap(c))


@pytest.mark.parametrize("key", ["gpt", "gemini", "deepseek", "claude", "kimi", "glm"])
def test_configure_in_memory_does_not_replace_local_or_expose_key(
    tmp_path, key, local_protocols
):
    with client(tmp_path) as c:
        assert not config(c, key)["configured"]
        sid = session(c)
        response = c.post(
            f"/api/sessions/{sid}/runs", json={"goal": "hello", "model": key}
        )
        assert response.status_code == 422 and "密钥" in response.text
        url = "/api/models/" + key
        r = c.post(url, json={"model": "demo-model", "api_key": SECRET})
        assert r.status_code == 200 and SECRET not in r.text
        b = bootstrap(c)
        assert SECRET not in str(b)
        assert {"openai", "anthropic", "offline", key} <= {m["id"] for m in b["models"]}
        assert config(c, key)["configured"]
        assert c.post(url, json={"model": "another-model"}).is_success
        assert config(c, key)["model"] == "another-model"
        assert SECRET not in str(Store(tmp_path / "pilot.sqlite3").all("config"))
    with client(tmp_path) as c:
        assert not config(c, key)["configured"]
        assert config(c, key)["model"] == "another-model"
        assert c.post(url, json={"model": "demo-model", "api_key": SECRET}).is_success
        assert c.post(url + "/clear", json={}).is_success
        assert not config(c, key)["configured"]


def test_cloud_rejects_untrusted_endpoints_validation_echoes_and_no_token(tmp_path):
    with client(tmp_path) as c:
        for obj in [
            {"model": "demo", "api_key": SECRET, "base_url": "https://bad.invalid"},
            {"model": "../private", "api_key": SECRET},
            {"model": "a", "api_key": {"key": SECRET}},
            {"model": "demo", "api_key": SECRET + "\ninvalid"},
            {"model": "a" * 32 + "." + "b" * 16, "api_key": SECRET},
        ]:
            r = c.post("/api/models/gpt", json=obj)
            assert r.status_code == 422 and SECRET not in r.text
        assert not config(c, "gpt")["configured"]
        c.headers.pop("x-rp-token")
        assert (
            c.post(
                "/api/models/gpt", json={"api_key": SECRET, "model": "demo"}
            ).status_code
            == 403
        )


def test_environment_and_injected_local_profiles_can_coexist(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    profiles = {
        "local": dict(
            protocol="openai",
            base_url="http://localhost:8087",
            model="local",
            api_key="loop-key",
        )
    }
    with TestClient(
        create_app(tmp_path, models=profiles), base_url="http://127.0.0.1:9070"
    ) as c:
        c.headers["x-rp-token"] = bootstrap(c)["token"]
        assert config(c, "gemini")["source"] == "environment"
        assert SECRET not in str(bootstrap(c)) and "loop-key" not in str(bootstrap(c))
        assert "local" in {m["id"] for m in bootstrap(c)["models"]}
        assert "gemini" not in profiles


@pytest.mark.parametrize(
    "key,host",
    [
        ("gpt", "api.openai.com"),
        ("gemini", "generativelanguage.googleapis.com"),
        ("deepseek", "api.deepseek.com"),
        ("claude", "api.anthropic.com"),
        ("kimi", "api.moonshot.cn"),
        ("glm", "open.bigmodel.cn"),
    ],
)
def test_list_models_only_sends_auth_to_official_host(monkeypatch, tmp_path, key, host):
    got = []

    async def get(self, url, **kwargs):
        got.append((url, kwargs))
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "my-model"},
                    {"id": "sk-misplaced"},
                    {"id": "a" * 32 + "." + "b" * 16},
                ],
                "models": [
                    {"name": "models/my-model"},
                    {"name": "models/sk-misplaced"},
                ],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    with client(tmp_path) as c:
        resp = c.post("/api/models/" + key + "/check", json={"api_key": SECRET})
        assert resp.status_code == 200 and resp.json()["models"] == ["my-model"]
        assert len(got) == 1 and got[0][0].startswith("https://" + host + "/")
        assert SECRET not in got[0][0] and SECRET in str(got[0][1]["headers"])
        if key == "claude":
            assert got[0][0].endswith("/v1/models")
            assert got[0][1]["headers"] == {
                "x-api-key": SECRET,
                "anthropic-version": "2023-06-01",
            }
        if key in ("kimi", "glm"):
            assert got[0][0].endswith(
                "/v1/models" if key == "kimi" else "/api/paas/v4/models"
            )
            assert got[0][1]["headers"] == {"Authorization": "Bearer " + SECRET}
        assert "sales.csv" not in str(got)
        assert not config(c, key)["configured"]


def test_bad_api_key_is_not_retried_or_leaked(tmp_path, monkeypatch):
    calls = []

    async def respond(self, request):
        calls.append(request)
        return httpx.Response(401, json={"error": {"message": SECRET}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    with client(tmp_path) as c:
        assert c.post(
            "/api/models/gpt", json={"model": "gpt-demo", "api_key": SECRET}
        ).is_success
        rev = config(c, "gpt")["revision"]
        run = wait(c, start(c, session(c), "2+3", model="gpt", model_revision=rev))
        assert len(calls) == 1
        assert calls[0].url.host == "api.openai.com"
        assert run["status"] == "failed" and "密钥" in run["answer"]
        assert SECRET not in json.dumps(run)
        assert SECRET not in str(Store(tmp_path / "pilot.sqlite3").all("runs"))
