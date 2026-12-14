"""The demo is deterministic sample content. It never opens user projects."""

import json
import re

import pytest

from researchpilot.context import redact
from researchpilot.team.demo import DEMO_NAMES, respond


MEMBERS = ("demo-course", "demo-design", "demo-code")
PATHS = ("index.html", "style.css", "app.js")
DATA = {"goal": "搭建学习系统"}


def test_demo_planning_and_bidding():
    assert tuple(DEMO_NAMES) == MEMBERS
    plan = respond(MEMBERS[0], "planning", DATA)
    assert len(plan["tasks"]) == 3
    assert all(path in plan["contract"] for path in PATHS)
    for index, model in enumerate(MEMBERS):
        intro = respond(model, "proposing", DATA)
        assert intro["strength"] and intro["proposal"]
        bid = respond(model, "bidding", DATA | plan)
        assert bid["reason"] and set(bid["scores"]) == {"t1", "t2", "t3"}
        assert all(0 <= n <= 100 for n in bid["scores"].values())
        assert max(bid["scores"], key=bid["scores"].get) == f"t{index + 1}"


@pytest.mark.parametrize("index,topic", [(0, "单栏"), (1, "答题"), (2, "#tasks")])
def test_consultation_connects_request_to_next_members_commitment(index, topic):
    sender = MEMBERS[index]
    target = MEMBERS[(index + 1) % 3]
    peer = dict(
        model=target, name=DEMO_NAMES[target], **respond(target, "proposing", DATA)
    )
    question = respond(sender, "discussing", DATA | {"peer": peer})["message"]
    assert peer["name"] in question and topic in question
    incoming = dict(model=sender, name=DEMO_NAMES[sender], text=question)
    resolution = respond(target, "responding", DATA | {"incoming": incoming})
    assert resolution["decision"] == "agree"
    assert incoming["name"] in resolution["reply"] and topic in resolution["reply"]
    original = respond(target, "bidding", DATA)["scores"]
    final = resolution["scores"]
    assert set(final) == set(original) and final != original
    assert max(original, key=original.get) == max(final, key=final.get)
    assert all(0 <= score <= 100 for score in final.values())
    incoming["text"] = "这条消息不在既定接口中。"
    unknown = respond(target, "responding", DATA | {"incoming": incoming})
    assert unknown["decision"] == "clarify" and unknown["scores"] == original


def test_demo_bundle_is_offline_consistent_and_redaction_safe():
    contents = {}
    for model, path in zip(MEMBERS, PATHS, strict=True):
        reply = respond(model, "working", DATA)
        assert json.loads(json.dumps(reply)) == reply == redact(reply)
        (file,) = reply["files"]
        assert file["path"] == path
        body = contents[path] = file["content"]
        assert 0 < len(body.encode()) <= 12_000
        assert not re.search(r"https?://|\bfetch\(|\.innerHTML|eval\(", body)
    html, css, js = contents.values()
    assert 'href="style.css"' in html and 'src="app.js"' in html
    assert "@media" in css
    ids = re.findall(r'\bid="([\w-]+)"', html)
    assert len(ids) == len(set(ids))
    assert set(re.findall(r'byId\("([\w-]+)"\)', js)) <= set(ids)
    answer = respond(MEMBERS[0], "synthesizing", DATA)["answer"]
    assert all(path in answer for path in PATHS)
    assert "离线" in answer


@pytest.mark.parametrize("index", range(3))
def test_review_depends_on_the_peer_file(index):
    author = MEMBERS[(index + 1) % 3]
    peer = respond(author, "working", DATA) | {"model": author}
    request = DATA | {"peer": peer}
    review = respond(MEMBERS[index], "reviewing", request)
    assert review["review"] and not review["needs_revision"]
    peer["files"][0]["content"] = "placeholder"
    assert respond(MEMBERS[index], "reviewing", request)["needs_revision"]
    peer["files"] = []
    assert respond(MEMBERS[index], "reviewing", request)["needs_revision"]
    assert respond(author, "working", DATA)["files"]


@pytest.mark.parametrize("member,phase", [("gpt", "working"), ("demo-code", "go")])
def test_no_silent_fallback(member, phase):
    with pytest.raises(ValueError):
        respond(member, phase, DATA)
