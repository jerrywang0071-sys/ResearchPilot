from test_api import client, session, start, wait
from researchpilot.core.contracts import ToolCall, ModelResponse
from researchpilot.execution.commands import CommandBackend
from researchpilot.models.fake import ScriptedFakeProvider
from researchpilot.tools.dispatcher import ToolError
from researchpilot.workbench import Workbench


def call(key, name, **args):
    return ModelResponse(
        content="", tool_calls=[ToolCall(id=key, name=name, arguments=args)]
    )


def test_effect_timeout_stops_even_when_id_changes(tmp_path, monkeypatch):
    calls = []

    async def unknown(self, argv, inputs):
        calls.append(argv)
        raise ToolError("timeout")

    fake = ScriptedFakeProvider(
        [call(i, "run_command", argv=["dry-run"]) for i in ("a", "b")]
    )
    monkeypatch.setattr(Workbench, "provider", lambda self, ev: fake)
    monkeypatch.setattr(CommandBackend, "execute", unknown)
    with client(tmp_path) as c:
        path = start(c, session(c), "运行受控脚本", permission="auto")
        approval = wait(c, path)["approval"]
        assert approval["name"] == "run_command"
        c.post(path + "/approve", json={"id": approval["id"], "allow": True})
        r = wait(c, path)
        assert calls == [["dry-run"]]
        assert r["pending_effects"] == ["a"] and r["status"] == "failed"


def test_correction_within_a_single_attempt(tmp_path, monkeypatch):
    fake = ScriptedFakeProvider(
        [
            call("a", "add", a=2, b="3"),
            call("b", "add", a=2, b=3),
            ModelResponse(content="5"),
        ]
    )
    monkeypatch.setattr(Workbench, "provider", lambda self, ev: fake)
    with client(tmp_path) as c:
        r = wait(c, start(c, session(c), "2+3"))
        assert r["model_calls"] == 3 and r["verified"] and r["tool_calls"] == 2


def test_wrong_operands_with_correct_answer_do_not_pass(tmp_path, monkeypatch):
    fake = ScriptedFakeProvider(
        [call("a", "add", a=1, b=4), ModelResponse(content="5")]
    )
    monkeypatch.setattr(Workbench, "provider", lambda self, ev: fake)
    with client(tmp_path) as c:
        r = wait(c, start(c, session(c), "2+3"))
        assert not r["verified"]


def test_unsafe_replay_after_permission_denied(tmp_path, monkeypatch):
    fake = ScriptedFakeProvider(
        [call(i, "write_file", path="note.md", content="test") for i in ("a", "b")]
    )
    monkeypatch.setattr(Workbench, "provider", lambda self, ev: fake)
    with client(tmp_path) as c:
        path = start(c, session(c), "写入笔记")
        first = wait(c, path)
        c.post(path + "/approve", json={"id": first["approval"]["id"], "allow": False})
        r = wait(c, path)
        assert r["status"] == "failed" and not list(tmp_path.rglob("note.md"))


def test_auto_excludes_unrelated_side_effects(tmp_path, monkeypatch):
    for goal in ("计算 2+3", "分析 sales.csv 并生成报告"):
        fake = ScriptedFakeProvider(
            [
                call("x", "write_file", path="note.md", content="test"),
                call("b", "add", a=2, b=3),
                ModelResponse(content="5"),
            ]
        )
        monkeypatch.setattr(Workbench, "provider", lambda self, ev: fake)
        with client(tmp_path) as c:
            r = wait(c, start(c, session(c), goal, permission="auto"))
            assert not r["verified"] and not list(tmp_path.rglob("note.md"))


def test_explicit_grouping_applies_without_enabled_skills(tmp_path):
    with client(tmp_path) as c:
        r = wait(c, start(c, session(c), "按地区汇总销售报告", permission="auto"))
        assert r["verified"] and "华东：2083.00" in r["answer"]
