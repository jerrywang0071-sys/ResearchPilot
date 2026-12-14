from researchpilot.core.contracts import ModelResponse
from researchpilot.context import redact
from researchpilot.workbench import Workbench
from researchpilot.models.offline import OfflineProvider
from test_api import client, session, start, wait


class Review:
    def __init__(self, **kw):
        self.requests = []

    async def complete(self, messages, tools):
        self.requests.append(messages)
        assert tools == []
        return ModelResponse(
            content='{"status":"PASSED","reason":"matches"}',
            input_tokens=16,
            output_tokens=7,
        )


def test_count_review_and_stop_at_shared_limit(tmp_path, monkeypatch, local_protocols):
    monkeypatch.setenv("RP_VERIFIER", "openai")
    review = Review()
    monkeypatch.setattr("researchpilot.api.service.HTTPProvider", lambda **kw: review)
    monkeypatch.setattr(Workbench, "provider", lambda self, e: OfflineProvider(e))
    with client(tmp_path) as c:
        sid = session(c)
        r = wait(c, start(c, sid, "2+3\n4+7\n5+6", mode="autonomous", model="openai"))
        assert len(review.requests) == 2 and r["model_calls"] == 8
        assert r["status"] == "budget_exhausted" and not r["verified"]
        assert len([e for e in r["events"] if e["kind"] == "model.requested"]) == 8
        assert "sales.csv" not in str(review.requests)


def test_offline_never_calls_external_verifier(tmp_path, monkeypatch, local_protocols):
    monkeypatch.setenv("RP_VERIFIER", "openai")
    review = Review()
    monkeypatch.setattr("researchpilot.api.service.HTTPProvider", lambda **kw: review)
    with client(tmp_path) as c:
        r = wait(c, start(c, session(c), "2+3"))
        assert r["verified"] and not review.requests


def test_prefixed_secrets_do_not_enter_general_trace(tmp_path):
    assert "sample_value" not in str(
        redact({"USER_API_KEY": "sample_value", "DB_PASSWORD": "sample_value"})
    )
    with client(tmp_path) as c:
        r = wait(
            c,
            start(
                c,
                session(c),
                "Unknown USER_API_KEY=sample_value DB_PASSWORD=sample_value",
            ),
        )
        assert "sample_value" not in str(r)
        assert r["snapshots"][0]["redacted"]
