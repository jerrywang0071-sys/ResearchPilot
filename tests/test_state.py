from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.fixture
def area():
    path = Path(__file__).resolve().parents[1] / ".local" / "test-state" / uuid4().hex
    path.mkdir(parents=True)
    return path


def test_store_reopen_snapshot_order_and_failed_write(area):
    from researchpilot.storage import Store

    path = area / "state" / "data.sqlite"
    store = Store(path)
    assert store.get("sessions", "b") is None
    data = {"goal": ["初稿"]}
    store.put("sessions", "b", data)
    data["goal"].append("未保存")
    assert store.get("sessions", "b") == {"goal": ["初稿"]}
    store.put("sessions", "a", {"goal": 2})
    store.put("sessions", "b", {"goal": 3})
    store.put("events", "a", {"goal": 4})
    with pytest.raises(ValueError):
        store.put("sessions", "b", {"bad": float("nan")})
    reopened = Store(path)
    assert reopened.all("sessions") == [{"goal": 3}, {"goal": 2}]
    assert reopened.get("events", "a") == {"goal": 4}


def test_store_concurrent_writes_from_multiple_clients(area):
    from researchpilot.storage import Store

    stores = [Store(area / "data.db") for _ in range(2)]

    def write(index):
        client = stores[index % 2]
        client.put("events", str(index), {"id": index})
        return client.get("events", str(index))

    with ThreadPoolExecutor(max_workers=8) as threads:
        assert list(threads.map(write, range(32))) == [{"id": n} for n in range(32)]
    assert len(stores[0].all("events")) == 32


def test_memory_distinguishes_same_session_name_in_two_projects(area):
    from researchpilot.memory import Memory
    from researchpilot.storage import Store

    memory = Memory(Store(area / "data.db"))
    shared = memory.save("p", "s", scope="global", kind="semantic", content="中文 API")
    project = memory.save("p", "s", scope="project", kind="procedural",
                          content="先检查 API", source="review")
    private = memory.save("p", "s", scope="session", kind="working", content="复查 50%")
    again = Memory(Store(area / "data.db"))
    assert again.list("p", "s") == [shared, project, private]
    assert again.list("p", "b", "api") == [shared, project]
    assert again.list("q", "s") == [shared]
    assert again.list("p", "s", "检查") == [project]
    assert again.list("p", "s", "%") == [private]
    assert project["source"] == "review" and shared["source"] == "user"
    assert not again.remove("q", "s", private["id"])
    assert not again.remove("q", "s", project["id"])
    assert not again.remove("p", "b", private["id"])
    with pytest.raises(ValueError):
        again.save("q", "s", scope="session", kind="working", content="越权", id=private["id"])
    with pytest.raises(ValueError):
        again.save("p", "s", scope="global", kind="working", content="泄露", id=private["id"])
    assert memory.list("p", "s") == [shared, project, private]
    amended = again.save("p", "s", scope="session", kind="episodic", content="已复查", id=private["id"])
    assert amended["id"] == private["id"] and amended["kind"] == "episodic"
    assert memory.list("p", "s", "已复查") == [amended]
    assert again.remove("p", "s", private["id"])
    assert memory.list("p", "s") == [shared, project]


def test_memory_off_and_invalid_metadata(area):
    from researchpilot.memory import Memory
    from researchpilot.storage import Store

    store = Store(area / "state.db")
    memory = Memory(store)
    defaults = dict(scope="project", kind="semantic", content="记录")
    item = memory.save("project", "session", **defaults)
    disabled = Memory(store, enabled=False)
    assert disabled.list("project", "session") == []
    with pytest.raises(PermissionError):
        disabled.save("project", "session", **defaults)
    with pytest.raises(PermissionError):
        disabled.remove("project", "session", item["id"])
    for override in (dict(scope="world"), dict(kind="note"), dict(content=" "), dict(source="")):
        with pytest.raises(ValueError):
            memory.save("project", "session", **(defaults | override))
    assert memory.list("project", "session") == [item]


def test_restart_detects_same_size_edits_and_never_replays_unknown_effect(area):
    from researchpilot.projects import scan
    from researchpilot.storage import Store

    root = area / "project"
    (root / "src").mkdir(parents=True)
    task = root / "PLAN.md"
    task.write_text("# 当前任务\n- [x] 初稿\n- [ ] 校对", encoding="utf-8")
    module = root / "src" / "main.py"
    module.write_text("print(1)")
    before = scan(root)
    before["pending_effects"] = ["external-order"]
    Store(area / "application.db").put("snapshots", "p", before)
    module.write_text("print(2)")
    (root / "result.txt").write_text("3 passed")
    previous = Store(area / "application.db").get("snapshots", "p")
    current = scan(root, previous)
    assert current["changes"] == ["result.txt", "src/main.py"]
    assert current["needs_review"] and current["pending_effects"] == ["external-order"]
    assert "核验" in current["summary"] and "不重放" in current["summary"]
    assert current["tasks"] == {"done": ["初稿"], "open": ["校对"]}
    assert module.read_text() == "print(2)"
    assert scan(root, current)["changes"] == []


def test_project_scan_omits_private_content_links_and_large_files(area):
    import json
    import os

    from researchpilot.projects import scan

    project = area / "sandbox"
    project.mkdir()
    private = area / "outside.md"
    private.write_text("leaked")
    os.link(private, project / "link.md")
    for name in (".env", "secret.txt", "id_rsa", "credentials.json", "leak.key", "s.sqlite"):
        (project / name).write_text("leaked")
    (project / "README.md").write_text("# Title\n- [ ] password=leaked\napi_key=leaked")
    (project / "large.txt").write_bytes(b"x" * 1_100_000)
    snapshot = scan(project)
    assert snapshot["files"] == ["README.md"]
    assert "leaked" not in json.dumps(snapshot)
    assert snapshot["warnings"] and snapshot["needs_review"]


def test_git_observation_does_not_run_project_commands(area):
    import shutil
    import subprocess

    from researchpilot.projects import scan

    git_path = shutil.which("git")
    if not git_path:
        pytest.skip("Git is unavailable")

    def git(*args):
        return subprocess.check_output(
            [git_path, "-c", "user.email=test@example.invalid", "-c", "user.name=Tester",
             "-c", "commit.gpgsign=false", "-c", "core.hooksPath=disabled", *args],
            cwd=area,
        )

    git("init", "-q")
    (area / "README.md").write_bytes(b"# initial")
    git("add", "README.md")
    git("commit", "-qm", "baseline")
    head = git("rev-parse", "HEAD").decode().strip()
    initial = scan(area)
    assert initial["git"]["head"] == head and initial["git"]["log"][0] == head
    assert initial["git"]["modified"] == []
    git("config", "core.fsmonitor", "echo ran > marker")
    (area / "README.md").write_bytes(b"# changed")
    new = scan(area, initial)
    assert not (area / "marker").exists()
    assert new["git"]["modified"] == ["README.md"]
    assert "README.md" in new["changes"]


def test_observation_distinguishes_test_evidence_from_current_verification(area):
    from researchpilot.projects import scan

    (area / "test-output.txt").write_text("88 passed, 2 failed in 1.4s")
    (area / "pyproject.toml").write_text("ignored = 'config body'")
    (area / "PLAN.md").write_text("- [ ] auth=example\n- [ ] 确认验收", encoding="utf-8")
    snapshot = scan(area)
    assert snapshot["test_evidence"] == {"test-output.txt": {"passed": 88, "failed": 2}}
    assert snapshot["tasks"]["open"] == ["确认验收"]
    assert "pyproject.toml" in snapshot["files"]
    assert snapshot["needs_review"] and "历史测试" in snapshot["summary"]
    assert "config body" not in str(snapshot)
