import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from researchpilot.api.boundary import protect
from researchpilot.plugins import Plugins, Manifest


def test_only_same_origin_with_token():
    app = FastAPI()
    token = protect(app)
    app.get("/api/bootstrap")(lambda: token)
    app.post("/api/test")(lambda: 5)
    client = TestClient(app, base_url="http://127.0.0.1:9020")
    headers = {"X-RP-Token": token, "Origin": "http://127.0.0.1:9020"}
    assert client.get("/api/bootstrap").json() == token
    assert client.post("/api/test", headers=headers).json() == 5
    assert client.post("/api/test").status_code == 403
    for key, val in [
        ("Host", "evil.net"),
        ("Origin", "http://localhost:9020"),
        ("Origin", "null"),
        ("Sec-Fetch-Site", "cross-site"),
    ]:
        assert client.get("/api/bootstrap", headers={key: val}).status_code == 403
        assert (
            client.post("/api/test", headers={**headers, key: val}).status_code == 403
        )


def test_manifest_allowlist_and_toggle(tmp_path):
    (tmp_path / "sample.json").write_text(
        '{"id":"stats","name":"Statistics","entry":"trusted.stats","description":"Count","version":"1","kind":"tool","permissions":["compute"]}'
    )
    plugins = Plugins()
    with pytest.raises(ValueError):
        plugins.discover(tmp_path, {})
    plugins.discover(tmp_path, {"trusted.stats": lambda options: options["limit"]})
    assert not plugins.active("stats")
    plugins.configure("stats", True, {"limit": 8})
    assert plugins.load("stats") == 8
    plugins.configure("stats", False)
    with pytest.raises(PermissionError):
        plugins.load("stats")
    with pytest.raises(ValueError):
        Manifest(
            id="shell",
            entry="danger",
            name="x",
            description="x",
            kind="tool",
            version="1",
            permissions=["host"],
        )
