"""Exercise model settings and launch validation without the Web UI."""

import httpx
import pytest

from researchpilot.storage import Store
from researchpilot.team.demo import DEMO_NAMES
from test_api import client, session, start, wait
from test_cloud_settings import SECRET, bootstrap, clear_cloud, config  # noqa: F401


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def unexpected_request(self, request):
        pytest.fail("No model request expected")

    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", unexpected_request
    )


def test_embedded_key_pattern_cannot_be_saved_as_a_model(tmp_path):
    value = "alias-" + "a" * 32 + "." + "B" * 16 + "suffix"
    with client(tmp_path) as c:
        url = "/api/models/glm"
        assert c.post(url, json=dict(model="glm-5.4", api_key=SECRET)).is_success
        before = config(c, "glm")
        response = c.post(url, json=dict(model=value, max_tokens=2048))
        assert response.status_code == 422
        assert config(c, "glm") == before
        assert value not in response.text and value not in str(bootstrap(c))
        assert value not in str(Store(tmp_path / "pilot.sqlite3").all("config"))


def test_first_party_revision_required_for_launch_and_tuning(tmp_path, local_protocols):
    with client(tmp_path) as c:
        assert c.post(
            "/api/models/gpt", json=dict(model="gpt-5.5", api_key=SECRET)
        ).is_success
        url = f"/api/sessions/{session(c)}/runs"
        before = config(c, "gpt")
        single = dict(model="gpt")
        team = dict(mode="team", team=[single, dict(model="openai")])
        for fields in (single, team):
            response = c.post(url, json=dict(goal="计算 2 + 3") | fields)
            assert response.status_code == 409
        tune = c.post("/api/models/gpt/limits", json=dict(max_tokens=2048))
        assert tune.status_code == 409
        assert config(c, "gpt") == before
        assert c.get(url).json() == []


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        (dict(model="offline", model_revision="old"), 409),
        (dict(model="openai", model_revision="old"), 409),
        (
            dict(
                mode="team",
                team=[
                    dict(model="openai", model_revision="old"),
                    dict(model="anthropic"),
                ],
            ),
            409,
        ),
        (
            dict(
                mode="team",
                team=[dict(model=name, model_revision="") for name in DEMO_NAMES],
            ),
            422,
        ),
        (dict(permission="read_only", confirm_host=True), 403),
        (dict(skills=["project:missing"]), 422),
        (dict(skills=["builtin:report"]), 422),
    ],
)
def test_inconsistent_launch_rejected_before_queue(
    tmp_path, local_protocols, monkeypatch, fields, status
):
    monkeypatch.setenv("RP_ANTHROPIC_MODEL", "other-test-model")
    with client(tmp_path) as c:
        url = f"/api/sessions/{session(c)}/runs"
        response = c.post(url, json=dict(goal="学习系统") | fields)
        assert response.status_code == status
        assert c.get(url).json() == []
        assert Store(tmp_path / "pilot.sqlite3").all("state") == []


def test_enabled_skill_is_checked_before_launch_and_loaded_at_runtime(tmp_path):
    with client(tmp_path) as c:
        pid = bootstrap(c)["projects"][0]["id"]
        skill = "builtin:report"
        assert c.post(
            f"/api/projects/{pid}/skills/{skill}", json=dict(action="enable")
        ).is_success
        sid = session(c)
        duplicate = c.post(
            f"/api/sessions/{sid}/runs",
            json=dict(goal="计算 2 + 3", skills=[skill, skill]),
        )
        assert duplicate.status_code == 422
        assert c.get(f"/api/sessions/{sid}/runs").json() == []
        run = wait(c, start(c, sid, "计算 2 + 3", skills=[skill]))
        assert run["status"] == "completed"
        assert any(e["kind"] == "skill.loaded" for e in run["events"])
