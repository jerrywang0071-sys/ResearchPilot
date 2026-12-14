"""Exercise the actual workspace, context builder, cloud adapter and proxy policy."""

import json

import httpx
import pytest

from test_api import client, session, start, wait
from test_cloud_protocols import completion
from test_cloud_settings import SECRET, clear_cloud, config  # noqa: F401


def configure(c, key):
    assert c.post(
        f"/api/models/{key}", json={"model": "demo", "api_key": SECRET}
    ).is_success
    return config(c, key)["revision"]


@pytest.mark.parametrize("key", ["gpt", "gemini", "deepseek"])
@pytest.mark.parametrize("paged", [False, True])
def test_read_local_source_across_model_turns(tmp_path, monkeypatch, key, paged):
    root = tmp_path / "项目"
    (root / "src").mkdir(parents=True)
    # Force a page boundary in the middle of a UTF-8 character.
    source = "x" * 20002 + ("汉字" * 1940 if paged else "") + "\nEnd\n"
    (root / "src" / "App.vue").write_text(source, encoding="utf-8", newline="")
    pieces, routes = [], []

    class TrackingClient(httpx.AsyncClient):
        def __init__(self, **kw):
            routes.append(kw["trust_env"])
            super().__init__(**kw)

    async def respond(self, request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [], "models": []})
        last = json.loads(request.content)["messages"][-1]
        args = {"path": "src/App.vue"}
        if last["role"] == "tool":
            out = json.loads(last["content"])["output"]
            if isinstance(out, dict):
                pieces.append(out["text"])
                args["offset"] = out["next_offset"]
            else:
                pieces.append(out)
            if not args.get("offset"):
                return completion([{"content": "Received"}], "stop", None)
        call = dict(
            index=0,
            type="function",
            id=f"read_{len(pieces)}",
            function=dict(name="read_file", arguments=json.dumps(args)),
        )
        return completion([{"tool_calls": [call]}], "tool_calls", None)

    monkeypatch.setattr(httpx, "AsyncClient", TrackingClient)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    with client(tmp_path / "data") as c:
        pid = c.post("/api/projects/import", json={"path": str(root)}).json()["id"]
        sid = c.post(f"/api/projects/{pid}/sessions", json={"name": "s"}).json()["id"]
        rev = configure(c, key)
        assert c.post(f"/api/models/{key}/check", json={}).is_success
        url = start(
            c, sid, "Read src/App.vue", model=key, model_revision=rev, mode="chat",
            permission="read_only",
        )
        run = wait(c, url)
        assert run["status"] == "completed", run["answer"]
        assert run["answer"] == "Received"
        assert len(pieces) == (2 if paged else 1)
        assert "".join(pieces) == source
        assert routes == [True] * (2 + len(pieces))
        assert run["snapshots"][-1]["budget"] == 32768


def test_stale_cloud_tab_cannot_use_replaced_key(tmp_path):
    with client(tmp_path) as c:
        sid = session(c)
        revision = configure(c, "gpt")
        assert c.post(
            "/api/models/gpt", json={"model": "demo", "api_key": "other"}
        ).is_success
        assert config(c, "gpt")["revision"] != revision
        for rev in [None, revision]:
            r = c.post(
                f"/api/sessions/{sid}/runs",
                json={"goal": "计算 2 + 3", "model": "gpt", "model_revision": rev},
            )
            assert r.status_code == 409
        assert c.get(f"/api/sessions/{sid}/runs").json() == []
