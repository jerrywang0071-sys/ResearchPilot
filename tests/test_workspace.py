import asyncio
import os
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import BaseModel

from researchpilot.core.contracts import ToolCall
from researchpilot.tools.dispatcher import ToolDispatcher
from researchpilot.tools.registry import ToolRegistry, ToolSpec
from researchpilot.tools.workspace import register_workspace


class Child(BaseModel):
    value: str


class Nested(BaseModel):
    child: Child
    labels: dict[str, str]
    metadata: dict


def test_nested_schema_forbids_extra_only_in_models():
    registry = ToolRegistry()
    registry.register(ToolSpec("nested", "Nested", Nested, asyncio.sleep))
    schema = registry.schemas()[0]["parameters"]
    assert schema["$defs"]["Child"]["additionalProperties"] is False
    assert schema["properties"]["labels"]["additionalProperties"] == {"type": "string"}
    assert schema["properties"]["metadata"]["additionalProperties"] is True


class Empty(BaseModel):
    pass


@pytest.mark.asyncio
async def test_parallel_calls_complete_before_next_serial_tool():
    registry = ToolRegistry()
    ready = asyncio.Event()
    events = []

    async def parallel():
        events.append("start")
        if events.count("start") == 2:
            ready.set()
        await ready.wait()
        events.append("done")

    async def barrier():
        events.append("serial")

    registry.register(
        ToolSpec("parallel", "Parallel", Empty, parallel, parallel_safe=True)
    )
    registry.register(ToolSpec("barrier", "Serial", Empty, barrier))
    calls = [
        ToolCall(id=str(i), name=name, arguments={})
        for i, name in enumerate(["parallel", "parallel", "barrier"])
    ]
    results = await ToolDispatcher(registry, timeout_s=0.5).execute_many(calls)
    assert [result.call_id for result in results if result.ok] == ["0", "1", "2"]
    assert events == ["start", "start", "done", "done", "serial"]


@pytest.fixture
def root():
    # Keep fixtures isolated on the project drive.
    path = (
        Path(__file__).resolve().parents[1] / ".local" / "test-workspaces" / uuid4().hex
    )
    path.mkdir(parents=True)
    return path


def setup_workspace(
    root, mode="agent", permission="standard", decision=True, **options
):
    registry = ToolRegistry()
    approvals, audit = [], []

    async def approve(name, arguments):
        approvals.append((name, arguments))
        return decision

    policy = register_workspace(
        registry,
        root,
        mode,
        permission,
        options.pop("approve", approve),
        lambda name, data: audit.append((name, data)),
        **options,
    )
    dispatcher = ToolDispatcher(registry, timeout_s=5)

    async def execute(name, **arguments):
        return await dispatcher.execute(
            ToolCall(id="c", name=name, arguments=arguments)
        )

    return execute, policy, approvals, audit


@pytest.mark.asyncio
async def test_workspace_roundtrip_approval_and_private_audit(root):
    run, _, approval, audit = setup_workspace(root)
    (root / "data").mkdir()
    path, content = "data/private.txt", "中文测试内容"
    result = await run("write_file", path=path, content=content)
    assert result.ok and result.output == {"path": path, "bytes": len(content.encode())}
    assert (root / path).read_text(encoding="utf8") == content
    assert (await run("list_files", path="data")).output == ["private.txt"]
    assert (await run("read_file", path=path)).output == content
    assert approval == [("write_file", {"path": path, "content": content})]
    assert [name for name, data in audit if data["status"] == "completed"] == [
        "write_file",
        "list_files",
        "read_file",
    ]
    assert content not in str(audit) and "private.txt" not in str(audit)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,permission", [("plan", "full_access"), ("autonomous", "read_only")]
)
async def test_read_only_intersection(root, mode, permission):
    run, _, approvals, audit = setup_workspace(root, mode, permission)
    assert (await run("list_files")).ok
    assert (await run("write_file", path="x", content="a")).error == "permission_denied"
    assert (await run("run_command", argv=["unavailable"])).error == "permission_denied"
    assert not (root / "x").exists() and approvals == []
    assert audit[-1][1]["status"] == "denied"


@pytest.mark.asyncio
async def test_ask_denies_every_unapproved_call(root):
    run, _, approvals, _ = setup_workspace(root, "chat", "ask", decision=False)
    for _ in range(2):
        assert (await run("list_files")).error == "permission_denied"
    assert len(approvals) == 2


@pytest.mark.asyncio
async def test_revocation_during_approval_prevents_write(root):
    async def approve(name, arguments):
        policy.revoke()
        return True

    run, policy, _, _ = setup_workspace(root, approve=approve)
    assert (await run("write_file", path="x", content="a")).error == "permission_denied"
    assert not (root / "x").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "../outside",
        "hello/../x",
        "/absolute",
        "C:/windows",
        r"folder\..\x",
        "abc:stream",
        "foo.",
        "aux",
        ".env",
        "credentials.json",
        "file.key",
        ".git/config",
        "secret.txt",
        "SENSIT~1",
    ],
)
async def test_unsafe_paths_rejected_for_read_and_write(root, path):
    run, _, _, _ = setup_workspace(root, permission="auto")
    assert (await run("read_file", path=path)).error == "unsafe_path"
    assert (await run("write_file", path=path, content="new")).error == "unsafe_path"


@pytest.mark.asyncio
async def test_links_and_sensitive_entries_are_neither_listed_nor_opened(root):
    outside = root.parent / uuid4().hex
    outside.mkdir()
    source = outside / "target"
    source.write_text("unchanged")
    os.link(source, root / "hard")
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside), str(root / "link"))
    else:
        (root / "link").symlink_to(outside, target_is_directory=True)
    (root / "ordinary").write_text("ok")
    (root / ".env").write_text("private")
    (root / "src").mkdir()
    run, _, _, _ = setup_workspace(root, permission="auto")
    assert (await run("list_files")).output == ["ordinary", "src"]
    assert (
        await run("write_file", path="src/main.py", content="new")
    ).error == "unsafe_path"
    for path in ("hard", "link/target"):
        assert (await run("read_file", path=path)).error == "unsafe_path"
        assert (
            await run("write_file", path=path, content="lost")
        ).error == "unsafe_path"
    assert source.read_text() == "unchanged"


@pytest.mark.asyncio
async def test_recheck_after_approval_and_reject_caller_mutation(root):
    original = root / "original"
    original.write_text("original")

    async def approve(name, arguments):
        arguments["path"] = "other"
        os.link(original, root / "approved")
        return True

    run, _, _, _ = setup_workspace(root, approve=approve)
    assert (
        await run("write_file", path="approved", content="x")
    ).error == "unsafe_path"
    assert not (root / "other").exists()
    assert original.read_text() == "original"


def test_unrecognized_mode_permission_and_missing_root_fail_closed(root):
    with pytest.raises(ValueError):
        setup_workspace(root, mode="other")
    with pytest.raises(ValueError):
        setup_workspace(root, permission="host")
    with pytest.raises((ValueError, OSError)):
        setup_workspace(root / "absent")


@pytest.mark.asyncio
async def test_docker_command_is_restricted_to_approved_inputs(root, monkeypatch):
    from researchpilot.execution import commands

    (root / "data").mkdir()
    (root / "data" / "item.txt").write_text("allowed")
    recorded = []

    async def run(args, **options):
        recorded.append(args)
        return 0, "ok", "", False

    monkeypatch.setattr(commands, "_run", run)
    execute, _, approvals, audit = setup_workspace(
        root,
        docker_prefix=("wsl", "--exec", "docker"),
        docker_image="local/test:1",
        docker_path=lambda path: "/mnt/example/" + path.name,
    )
    args = {"argv": ["cat", "data/item.txt"], "inputs": ["data/item.txt"]}
    result = await execute("run_command", **args)
    assert result.output == dict(
        backend="docker", exit_code=0, stdout="ok", stderr="", truncated=False
    )
    assert approvals == [("run_command", args)]
    (command,) = recorded
    assert command[:4] == ["wsl", "--exec", "docker", "run"]
    assert command[-3:] == ["local/test:1", "cat", "data/item.txt"]
    for flag in (
        "--rm",
        "--read-only",
        "--network=none",
        "--pull=never",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
    ):
        assert flag in command
    assert all(
        any(part.startswith(flag) for part in command)
        for flag in ("--pids-limit=", "--cpus=", "--memory=")
    )
    assert (
        "type=bind,src=/mnt/example/item.txt,dst=/workspace/data/item.txt,readonly"
        in command
    )
    assert str(root) not in str(command)
    assert "item.txt" not in str(audit)
    assert (
        await execute("run_command", argv=["cat"], inputs=[".env"])
    ).error == "unsafe_path"
    assert len(recorded) == 1


@pytest.mark.asyncio
async def test_docker_unavailable_never_starts_host(root):
    import sys

    execute, _, _, audit = setup_workspace(
        root, permission="auto", docker_prefix=(str(root / "absent"),)
    )
    result = await execute(
        "run_command", argv=[sys.executable, "-I", "-c", "print(42)"]
    )
    assert result.error == "backend_unavailable"
    assert audit[-1][1]["backend"] == "docker"


@pytest.mark.asyncio
async def test_explicit_host_scoped_to_grant_and_revocable(root):
    import sys

    execute, policy, _, audit = setup_workspace(root, permission="full_access")
    argv = [
        sys.executable,
        "-I",
        "-B",
        "-c",
        "import os; print(os.getcwd()); print('x'*80000)",
    ]
    result = await execute("run_command", argv=argv)
    assert result.ok and result.output["backend"] == "host"
    assert result.output["stdout"].startswith(str(root))
    assert result.output["truncated"] is True
    assert str(root) not in str(audit)
    policy.revoke()
    assert (await execute("run_command", argv=argv)).error == "permission_denied"


@pytest.mark.asyncio
async def test_host_timeout_and_missing_executable(root):
    import sys

    execute, _, _, _ = setup_workspace(root, permission="full_access", timeout_s=0.1)
    assert (
        await execute("run_command", argv=[str(root / "absent")])
    ).error == "backend_unavailable"
    wait = [sys.executable, "-I", "-B", "-c", "import time; time.sleep(30)"]
    assert (await execute("run_command", argv=wait)).error == "timeout"


@pytest.mark.asyncio
async def test_external_cancellation_audited(root):
    started = asyncio.Event()

    async def approve(name, arguments):
        started.set()
        await asyncio.Event().wait()

    execute, _, _, audit = setup_workspace(root, approve=approve)
    task = asyncio.create_task(execute("run_command", argv=["unused"]))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert audit[-1][1]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_failed_docker_client_cannot_leak_errors_or_claim_success(
    root, monkeypatch
):
    from researchpilot.execution import commands

    async def unavailable(*args, **kwargs):
        return 125, "not a result", "engine private data", False

    monkeypatch.setattr(commands, "_run", unavailable)
    execute, _, _, audit = setup_workspace(root)
    result = await execute("run_command", argv=["unused"])
    assert result.error == "backend_unavailable"
    assert "private data" not in str(audit)


@pytest.mark.asyncio
async def test_sensitive_file_substitutions_and_oversized_overwrites_are_rejected(root):
    (root / "result.txt").write_text("unchanged")
    execute, _, _, _ = setup_workspace(root, permission="auto")
    result = await execute("write_file", path="result.txt", content="a" * 1_048_577)
    assert result.error == "file_too_large"
    assert (root / "result.txt").read_text() == "unchanged"
    for path in ["config.env", "private.asc", "auth.json", "id_ecdsa", "private.ppk"]:
        (root / path).write_text("sensitive")
        assert (await execute("read_file", path=path)).error == "unsafe_path"


@pytest.mark.asyncio
async def test_running_host_command_cancelled(root):
    import sys

    run, _, _, audit = setup_workspace(root, permission="full_access")
    process = asyncio.create_task(
        run(
            "run_command",
            argv=[
                sys.executable,
                "-I",
                "-B",
                "-c",
                "import time; open('started','x').close(); time.sleep(30)",
            ],
        )
    )
    async with asyncio.timeout(3):
        while not (root / "started").exists():
            await asyncio.sleep(0.01)
    process.cancel()
    with pytest.raises(asyncio.CancelledError):
        await process
    assert audit[-1][1]["status"] == "cancelled"
