"""Team files are proposals until a user authorizes each exact payload."""

import asyncio
from unittest.mock import AsyncMock, call

import pytest

from researchpilot.execution.files import MAX_BYTES, WorkspaceFiles
from researchpilot.team.publish import publish
from researchpilot.workbench import Workbench


pytestmark = pytest.mark.asyncio


def make_job(root, *paths, permission="standard"):
    drafts = [
        dict(path=p, content=f"第{i}份交付 🏫\n", model="gemini", status="draft")
        for i, p in enumerate(paths, 1)
    ]
    job = Workbench(
        dict(
            id="test",
            mode="team",
            permission=permission,
            events=[],
            tool_calls=0,
            artifacts=drafts,
            status="running",
        ),
        root,
        lambda: None,
        models={},
        plugins=None,
        skills=None,
        external=[],
        context="",
    )
    job.team_files = WorkspaceFiles(root)
    return job


def statuses(job):
    return [a["status"] for a in job.run["artifacts"]]


@pytest.mark.parametrize("permission", ["auto", "standard", "ask"])
async def test_exact_content_approval_per_file_even_in_auto(tmp_path, permission):
    job = make_job(tmp_path, "课程.md", "quiz.js", permission=permission)
    job.approve = AsyncMock(return_value=True)
    assert await publish(job)
    expected = []
    for item in job.run["artifacts"]:
        path, content = item["path"], item["content"]
        expected.append(call("write_file", {"path": path, "content": content}))
        assert (tmp_path / path).read_bytes() == content.encode("utf8")
        assert content.strip() not in str(job.run["events"])
        assert path not in str(job.run["events"])
    assert job.approve.call_args_list == expected
    assert statuses(job) == ["saved", "saved"]
    assert job.run["tool_calls"] == 2
    assert not job.run.get("pending_effects")
    for kind in ("tool.requested", "tool.completed"):
        assert len([e for e in job.run["events"] if e["kind"] == kind]) == 2


async def test_empty_and_read_only_drafts_do_not_write(tmp_path):
    for paths in [(), ("index.html", "style.css")]:
        job = make_job(tmp_path, *paths, permission="read_only")
        job.approve = AsyncMock()
        assert await publish(job)
        assert statuses(job) == ["read_only"] * len(paths)
        assert job.run["tool_calls"] == 0
        job.approve.assert_not_called()
    assert not list(tmp_path.iterdir())


async def test_readonly_existing_file_does_not_conflict_with_draft(tmp_path):
    (tmp_path / "index.html").write_bytes(b"original")
    job = make_job(tmp_path, "index.html", permission="read_only")
    assert await publish(job)
    assert statuses(job) == ["read_only"]
    assert (tmp_path / "index.html").read_bytes() == b"original"


async def test_denial_keeps_previous_delivery_and_skips_rest(tmp_path):
    job = make_job(tmp_path, "first.md", "second.md", "last.md")
    job.approve = AsyncMock(side_effect=[True, False])
    assert not await publish(job)
    assert statuses(job) == ["saved", "denied", "draft"]
    assert [p.name for p in tmp_path.iterdir()] == ["first.md"]
    assert job.run["tool_calls"] == job.approve.await_count == 2
    assert not job.run.get("pending_effects")
    assert not await publish(job)
    assert statuses(job) == ["saved", "denied", "draft"]
    assert job.approve.await_count == 2


async def test_existing_and_casefold_conflicts_block_whole_batch(tmp_path):
    (tmp_path / "INDEX.HTML").write_text("keep")
    job = make_job(tmp_path, "first.md", "Quiz.js", "quiz.JS", "index.html")
    job.approve = AsyncMock(return_value=True)
    assert not await publish(job)
    assert statuses(job) == ["draft", "conflict", "conflict", "conflict"]
    job.approve.assert_not_called()
    assert [p.name for p in tmp_path.iterdir()] == ["INDEX.HTML"]
    assert (tmp_path / "INDEX.HTML").read_text() == "keep"


@pytest.mark.parametrize(
    "path,content",
    [
        ("sub/file.txt", "x"),
        ("../out.txt", "x"),
        ("auth.json", "x"),
        ("a.exe", "x"),
        ("src", "x"),
        ("CON", "x"),
        ("a.md", "bad\0content"),
        ("a.md", "  \r\n\t"),
        ("a.md", "\ufeff \r\n\u200b"),
        ("a.md", "RP_GPT_KEY = 'hidden'"),
        ("a.md", "a" * (MAX_BYTES + 1)),
    ],
)
async def test_block_unsafe_or_redacted_batch(tmp_path, path, content):
    job = make_job(tmp_path, "first.md", path)
    job.run["artifacts"][1]["content"] = content
    job.approve = AsyncMock(return_value=True)
    assert not await publish(job)
    assert statuses(job)[1] in {"failed", "denied"}
    job.approve.assert_not_called()
    assert not list(tmp_path.iterdir())
    assert "hidden" not in str(job.run["events"])


async def test_file_appearing_during_approval_cannot_be_overwritten(tmp_path):
    job = make_job(tmp_path, "new.md", "other.md")

    async def approve(name, args):
        (tmp_path / "new.md").write_text("user version")
        return True

    job.approve = approve
    assert not await publish(job)
    assert statuses(job) == ["conflict", "draft"]
    assert (tmp_path / "new.md").read_text() == "user version"
    assert not (tmp_path / "other.md").exists()
    with pytest.raises(FileExistsError):
        job.team_files.create("new.md", "overwrite")
    assert (tmp_path / "new.md").read_text() == "user version"


async def test_readback_failure_is_not_success_or_retried(tmp_path, monkeypatch):
    job = make_job(tmp_path, "new.md", "other.md")
    job.approve = AsyncMock(return_value=True)
    monkeypatch.setattr(WorkspaceFiles, "read", lambda self, path: "unexpected")
    assert not await publish(job)
    assert statuses(job) == ["failed", "draft"]
    assert job.run["pending_effects"]
    assert job.approve.await_count == 1


async def test_conflict_after_last_explicit_name_check(tmp_path, monkeypatch):
    job = make_job(tmp_path, "new.md")
    job.approve = AsyncMock(return_value=True)
    create = job.team_files.create

    def other_writer(path, content):
        (tmp_path / path).write_text("another writer")
        create(path, content)

    monkeypatch.setattr(job.team_files, "create", other_writer)
    assert not await publish(job)
    assert statuses(job) == ["conflict"]
    assert (tmp_path / "new.md").read_text() == "another writer"
    assert not job.run.get("pending_effects")


async def test_workspace_identity_is_pinned_across_approvals(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    job = make_job(root, "course.md")

    async def approve(name, args):
        root.rename(tmp_path / "original")
        root.mkdir()
        return True

    job.approve = approve
    assert not await publish(job)
    assert not list(tmp_path.rglob("course.md"))
    assert statuses(job) == ["failed"]


async def test_cancellation_at_real_approval_leaves_draft(tmp_path):
    job = make_job(tmp_path, "new.md")
    task = asyncio.create_task(publish(job))
    await asyncio.sleep(0)
    assert job.run["status"] == "awaiting_approval"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not job.run["approval"] and job.pending is None
    assert statuses(job) == ["draft"] and not list(tmp_path.iterdir())
