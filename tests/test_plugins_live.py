from fastapi.testclient import TestClient
from pydantic import BaseModel

from researchpilot import ToolSpec
from researchpilot.api.app import create_app
from researchpilot.core.contracts import ModelResponse, ToolCall
from researchpilot.models.fake import ScriptedFakeProvider
from researchpilot.workbench import Workbench
from test_api import session, start, wait


def test_local_manifest_drives_next_run_and_requires_approval(tmp_path, monkeypatch):
    folder = tmp_path / "plugins"
    folder.mkdir()
    (folder / "size.json").write_text(
        '{"id":"size","name":"Size","entry":"trusted.size","kind":"tool","description":"Count","version":"1","permissions":["compute"]}'
    )
    calls = []

    class Text(BaseModel):
        text: str

    def factory(options):
        async def size(text):
            calls.append(text)
            return len(text) * options["scale"]

        return ToolSpec("size", "Character count", Text, size, retry_safe=True)

    def provider(self, ev):
        return ScriptedFakeProvider(
            [
                ModelResponse(
                    content="",
                    tool_calls=[
                        ToolCall(id="x", name="size", arguments={"text": "abc"})
                    ],
                ),
                ModelResponse(content="6"),
            ]
        )

    monkeypatch.setattr(Workbench, "provider", provider)
    app = create_app(
        tmp_path,
        plugin_factories={"trusted.size": factory},
        plugin_options={"size": {"scale": 2}},
    )
    with TestClient(app, base_url="http://127.0.0.1:9909") as c:
        c.headers["x-rp-token"] = c.get("/api/bootstrap").json()["token"]
        sid = session(c)
        assert c.post("/api/plugins/size", json={"enabled": True}).is_success
        path = start(c, sid, "count", mode="chat", permission="ask")
        pending = wait(c, path)
        assert not calls and pending["approval"]["name"] == "size"
        c.post(path + "/approve", json={"id": pending["approval"]["id"], "allow": True})
        done = wait(c, path)
        assert calls == ["abc"] and done["status"] == "completed"
        assert '"output":6' in done["snapshots"][-1]["messages"][-1]["content"]
        assert c.post("/api/plugins/size", json={"enabled": False}).is_success
        done = wait(c, start(c, sid, "count", mode="chat"))
        assert calls == ["abc"] and done["status"] == "failed"
