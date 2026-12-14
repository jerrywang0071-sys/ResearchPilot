"""Bind the four workspace tools to one root, grant and audit sink."""

from collections.abc import Awaitable, Callable
from pathlib import Path

from pydantic import BaseModel, Field

from researchpilot.execution.commands import CommandBackend
from researchpilot.execution.files import WorkspaceFiles
from researchpilot.permissions import WorkspacePolicy
from researchpilot.tools.dispatcher import ToolError
from researchpilot.tools.registry import ToolRegistry, ToolSpec


class ReadFile(BaseModel):
    path: str


class ReadPage(ReadFile):
    offset: int = Field(default=0, ge=0, description="Starting character offset")


class WriteFile(ReadFile):
    content: str


class ListFiles(BaseModel):
    path: str = "."


class RunCommand(BaseModel):
    argv: list[str] = Field(min_length=1, max_length=256)
    inputs: list[str] = Field(default_factory=list, max_length=32)


def register_workspace(
    registry: ToolRegistry,
    root: Path,
    mode: str,
    permission: str,
    approve: Callable[[str, dict], Awaitable[bool]],
    audit: Callable[[str, dict], None],
    *,
    docker_prefix: tuple[str, ...] = ("docker",),
    docker_image: str = "python:3.12-alpine",
    docker_path: Callable[[Path], str] = str,
    timeout_s: float = 20,
    review_effects: bool = False,
    confirm_overwrite: bool = False,
    allowed_paths: dict[str, str] | None = None,
    read_page_bytes: int | None = None,
    read_filter: Callable[[str], str] | None = None,
) -> WorkspacePolicy:
    policy = WorkspacePolicy(mode, permission, approve, audit)
    files = WorkspaceFiles(root)
    commands = CommandBackend(
        files,
        permission=permission,
        docker_prefix=docker_prefix,
        docker_image=docker_image,
        docker_path=docker_path,
        timeout_s=timeout_s,
    )
    tools = {
        "read_file": ("Read a UTF-8 file by relative path.", ReadFile, files.read),
        "list_files": (
            "List permitted names in a relative directory.",
            ListFiles,
            files.list,
        ),
        "write_file": ("Write a UTF-8 file by relative path.", WriteFile, files.write),
        "run_command": (
            "Execute argv with optional read-only input files.",
            RunCommand,
            commands.execute,
        ),
    }
    if read_page_bytes is not None:
        if read_page_bytes < 4:
            raise ValueError("A page must fit at least one UTF-8 character")

        def page(path: str, offset: int = 0):
            content = files.read(path)
            if read_filter is not None:
                # Offsets refer to the same filtered document on every page.
                content = read_filter(content)
            if offset > len(content):
                raise ToolError("invalid_arguments")
            chunk = content[offset : offset + read_page_bytes]
            # Remove only the partial code point at the byte boundary.
            chunk = chunk.encode("utf-8")[:read_page_bytes].decode("utf-8", "ignore")
            end = offset + len(chunk)
            if not offset and end == len(content):
                return chunk
            return {
                "text": chunk,
                "offset": offset,
                "next_offset": end if end < len(content) else None,
                "total_characters": len(content),
            }

        tools["read_file"] = (
            "Read a UTF-8 file by relative path. If paged, pass next_offset as "
            "offset to continue. Null next_offset means end of file.",
            ReadPage,
            page,
        )
    if any(registry.get(name) for name in tools):
        raise ValueError("Workspace tool name already registered")

    def register(name, description, model, operation):
        command = name == "run_command"
        backend = commands.name if command else "workspace"
        effect = command or name == "write_file"

        async def handler(**kwargs):
            if allowed_paths is not None and (
                name not in allowed_paths or kwargs.get("path") != allowed_paths[name]
            ):
                audit(name, {"status": "denied", "reason": "outside_goal"})
                raise ToolError("permission_denied")
            review = effect and review_effects
            if name == "write_file" and confirm_overwrite:
                review |= files.path(kwargs["path"], create=True).exists()
            async with policy.authorize(name, kwargs, backend, review=review):
                try:
                    if command:
                        return await operation(**kwargs)
                    return operation(**kwargs)
                except (OSError, UnicodeError) as exc:
                    raise ToolError("file_error") from exc

        registry.register(
            ToolSpec(
                name,
                description,
                model,
                handler,
                backend=backend,
                risk="high" if effect else "low",
                side_effects=effect,
                retry_safe=not effect,
            )
        )

    for name, details in tools.items():
        if allowed_paths is None or name in allowed_paths:
            register(name, *details)
    return policy
