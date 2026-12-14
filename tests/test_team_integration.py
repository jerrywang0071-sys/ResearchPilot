"""End-to-end offline collaboration through the same API used by the workbench."""

import httpx
import pytest

from test_api import client, session, start
from test_cloud_settings import clear_cloud  # noqa: F401
from test_team_runtime import poll


ROLES = ("demo-course", "demo-design", "demo-code")
FILES = ("index.html", "style.css", "app.js")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected_request(*args, **kwargs):
        pytest.fail("The offline team attempted an external HTTP request")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", unexpected_request)
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", unexpected_request
    )


def launch(c, sid, permission="standard"):
    return start(
        c,
        sid,
        "搭建一个学习系统",
        mode="team",
        team=[{"model": model} for model in ROLES],
        permission=permission,
    )


def decide(c, url, approval, allow=True):
    return c.post(url + "/approve", json={"id": approval["id"], "allow": allow})


def test_demo_discussion_approval_and_reopened_history(tmp_path):
    with client(tmp_path) as c:
        sid = session(c)
        root = next(tmp_path.rglob("sales.csv")).parent
        url = launch(c, sid)
        approved = {}
        previous = None
        for name in FILES:
            pending = poll(c, url, pending=True)
            assert pending["status"] == "awaiting_approval"
            current = pending["approval"]
            assert current["name"] == "write_file"
            args = current["arguments"]
            assert args["path"] == name
            assert {n for n in FILES if (root / n).exists()} == approved.keys()
            if previous:
                assert decide(c, url, previous).status_code == 409
            approved[name] = args["content"].encode("utf-8")
            assert decide(c, url, current).is_success
            previous = current

        run = poll(c, url)
        assert run["status"] == "completed" and not run["verified"]
        assert run["demo"] and run["team_budget"] == run["model_calls"] == 0
        assert run["tool_calls"] == 3 and run["approval"] is None
        assert len(run["discussion"]) == 6
        questions, replies = run["discussion"][:3], run["discussion"][3:]
        assert all(row["kind"] == "question" for row in questions)
        assert all(
            row["kind"] == "reply" and row["decision"] == "agree" for row in replies
        )
        pairs = {(q["model"], q["to"]) for q in questions}
        assert pairs == set(zip(ROLES, ROLES[1:] + ROLES[:1], strict=True))
        assert pairs == {(r["to"], r["model"]) for r in replies}
        assert {member["task_id"] for member in run["team"]} == {"t1", "t2", "t3"}
        for member in run["team"]:
            task = member["task_id"]
            assert {v["model"] for v in member["peer_reviews"]} == set(ROLES) - {
                member["model"]
            }
            assert member["peer_weight"] == 70
            assert max(member["peer_scores"], key=member["peer_scores"].get) == task
            assert member["initial_scores"][task] < member["scores"][task] == 100
            assert member["review"] and not member["needs_revision"]
            assert member["calls"] == 0
        assert [item["model"] for item in run["artifacts"]] == list(ROLES)
        for item in run["artifacts"]:
            name = item["path"]
            assert item["status"] == "saved"
            assert (
                (root / name).read_bytes() == approved[name] == item["content"].encode()
            )

    with client(tmp_path) as c:
        assert c.get(url).json() == run
        assert c.get(f"/api/sessions/{sid}/runs").json() == [run]


@pytest.mark.parametrize("action", ["deny", "cancel"])
def test_stop_at_second_file_keeps_only_the_approved_first_file(tmp_path, action):
    with client(tmp_path) as c:
        root = next(tmp_path.rglob("sales.csv")).parent
        url = launch(c, session(c))
        first = poll(c, url, pending=True)["approval"]
        assert decide(c, url, first).is_success
        second = poll(c, url, pending=True)["approval"]
        assert second["arguments"]["path"] == "style.css"
        if action == "cancel":
            assert c.post(url + "/cancel", json={}).is_success
        else:
            assert decide(c, url, second, allow=False).is_success
        result = poll(c, url)
        assert result["status"] == (
            "cancelled" if action == "cancel" else "inconclusive"
        )
        assert result["approval"] is None and result["tool_calls"] == 2
        assert result["artifacts"][0]["status"] == "saved"
        assert (root / "index.html").read_bytes() == first["arguments"][
            "content"
        ].encode()
        assert not any((root / name).exists() for name in FILES[1:])


@pytest.mark.parametrize("permission", ["standard", "read_only"])
def test_existing_last_file_blocks_writes_but_allows_read_only_drafts(
    tmp_path, permission
):
    with client(tmp_path) as c:
        root = next(tmp_path.rglob("sales.csv")).parent
        existing = root / "app.js"
        existing.write_bytes(b"// existing work")
        run = poll(c, launch(c, session(c), permission), pending=True)
        assert run["tool_calls"] == 0 and run["approval"] is None
        assert existing.read_bytes() == b"// existing work"
        assert not any((root / name).exists() for name in FILES[:2])
        if permission == "read_only":
            assert run["status"] == "completed"
            assert all(
                a["status"] == "read_only" and a["content"] for a in run["artifacts"]
            )
        else:
            assert run["status"] == "inconclusive"
            assert run["artifacts"][-1]["status"] == "conflict"
