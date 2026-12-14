"""Gate every new team file on an exact, single-use approval."""

from collections import Counter
import os
import re
from uuid import uuid4

from researchpilot.context import redact
from researchpilot.execution.files import MAX_BYTES, WorkspaceFiles, check_name
from researchpilot.permissions import WorkspacePolicy
from researchpilot.projects import visible_name
from researchpilot.tools.dispatcher import ToolError


def has_file_text(text):
    # Check presence without normalizing or stripping the submitted file.
    return re.search(r"[^\s\ufeff\u200b]", text) is not None


def _existing(files, names):
    # Include links and private entries but only retain conflicting names.
    with os.scandir(files.path(".", directory=True)) as entries:
        return {key for e in entries if (key := e.name.casefold()) in names}


def _preflight(files, drafts, *, read_only):
    names = Counter(item["path"].casefold() for item in drafts)
    existing = set() if read_only else _existing(files, names)
    valid = True
    for item in drafts:
        path, text = item["path"], item["content"]
        try:
            check_name(path, writing=True)
            if (
                len(path.encode()) > 255
                or not visible_name(path)
                or not has_file_text(text)
                or "\0" in text
                or len(text.encode()) > MAX_BYTES
                or redact(text) != text
                or redact(path) != path
            ):
                raise ToolError("invalid_arguments")
            if path.casefold() in existing or names[path.casefold()] > 1:
                item["status"] = "conflict"
                valid = False
        except (ToolError, ValueError, RecursionError):
            item["status"] = "denied"
            valid = False
    return valid


async def _save(job, files, item):
    run = job.run
    path, content = item["path"], item["content"]
    args = dict(path=path, content=content)
    call_id = uuid4().hex
    run["tool_calls"] += 1
    job.event("tool.requested", name="write_file", call_id=call_id)
    error = "cancelled"
    try:
        async with job.policy.authorize("write_file", args, "workspace", review=True):
            if _existing(files, {path.casefold()}):
                raise FileExistsError
            # Persist the pending effect before touching the filesystem. Never
            # replay the operation if writing or subsequent verification fails.
            pending = run.setdefault("pending_effects", [])
            pending.append(call_id)
            job.event("artifact.saving", call_id=call_id)
            try:
                files.create(path, content)
            except FileExistsError:
                pending.remove(call_id)
                raise
            if files.read(path) != content:
                raise ToolError("file_error")
            item["status"] = "saved"
            pending.remove(call_id)
            error = None
    except FileExistsError:
        item["status"] = "conflict"
        error = "file_exists"
    except ToolError as exc:
        item["status"] = "denied" if exc.code == "permission_denied" else "failed"
        error = exc.code
    except (ValueError, OSError):
        item["status"] = "failed"
        error = "file_error"
    finally:
        job.event("tool.completed", call_id=call_id, ok=error is None, error=error)
    return error is None


async def publish(job) -> bool:
    """Preflight together, then save in order. Never roll back approved files."""
    drafts = job.run.get("artifacts", [])
    if not drafts:
        return True
    if any(item["status"] != "draft" for item in drafts):
        return False
    permission = job.run["permission"]
    if permission not in {"read_only", "standard", "ask", "auto"}:
        return False
    try:
        files = getattr(job, "team_files", None) or WorkspaceFiles(job.root)
        if not _preflight(files, drafts, read_only=permission == "read_only"):
            job.event("artifacts.blocked")
            return False
    except (ToolError, ValueError, OSError):
        for item in drafts:
            item["status"] = "failed"
        job.event("artifacts.blocked", reason="workspace_unavailable")
        return False
    if permission == "read_only":
        for item in drafts:
            item["status"] = "read_only"
        job.event("artifacts.read_only", count=len(drafts))
        return True
    job.policy = WorkspacePolicy("agent", permission, job.approve, job.audit)
    for item in drafts:
        if not await _save(job, files, item):
            return False
    return True
