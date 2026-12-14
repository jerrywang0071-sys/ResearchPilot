"""User-initiated local directory links and flat, isolated text-file imports."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from researchpilot.execution.files import MAX_BYTES, check_name
from researchpilot.projects import visible_name
from researchpilot.projects._files import directory
from researchpilot.tools.dispatcher import ToolError


class _Data(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class _Link(_Data):
    path: str = Field(min_length=1, max_length=32767)


class _Text(_Data):
    name: str = Field(min_length=1, max_length=255)
    content: str


class _Copy(_Data):
    name: str = Field(min_length=1, max_length=80)
    files: list[_Text] = Field(min_length=1, max_length=32)


_PICKER = """
import json
import tkinter as tk
from tkinter import filedialog

window = tk.Tk()
window.withdraw()
window.attributes("-topmost", True)
try:
    selected = filedialog.askdirectory(parent=window, title="选择本机项目目录", mustexist=True)
    print(json.dumps(selected or ""))
finally:
    window.destroy()
"""


def _pick_directory() -> str:
    # Tk owns the main thread of a short-lived process, never Uvicorn's loop.
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-c", _PICKER],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf8",
        check=True,
        timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return json.loads(result.stdout)


def _check_location(root: Path) -> None:
    # Reject UNC, device paths and mapped network drives before touching them.
    if (
        not root.is_absolute()
        or root == root.parent
        or str(root).startswith(("\\\\", "//"))
        or ".." in root.parts
        or any(c in str(root) for c in "\0\n\r")
    ):
        raise HTTPException(
            422,
            "请选择本地项目文件夹或输入绝对路径，不支持磁盘根目录、网络路径或上级跳转。",
        )
    if os.name == "nt":
        import ctypes

        if (
            len(root.drive) != 2
            or not root.drive[0].isalpha()
            or any(
                ":" in p or p.endswith((" ", ".")) or "~" in p for p in root.parts[1:]
            )
        ):
            raise HTTPException(422, "请使用本地磁盘上的完整目录路径。")
        if ctypes.windll.kernel32.GetDriveTypeW(root.anchor) not in (2, 3, 6):
            raise HTTPException(422, "请检查本地磁盘是否已连接，网络驱动器不可用。")

    private = {
        ".ssh",
        ".aws",
        ".azure",
        ".kube",
        ".gnupg",
        ".docker",
        ".git",
        ".researchpilot",
        ".config",
        "system volume information",
        "$recycle.bin",
    }
    home = Path.home()
    if (
        root == home
        or root in home.parents
        or any(p.casefold() in private for p in root.parts)
    ):
        raise HTTPException(
            403, "请选择具体项目目录，不能打开用户根目录或私密配置目录。"
        )
    if os.name == "nt":
        reserved = [
            Path(os.environ[key])
            for key in (
                "SYSTEMROOT",
                "PROGRAMFILES",
                "PROGRAMFILES(X86)",
                "PROGRAMDATA",
                "APPDATA",
                "LOCALAPPDATA",
            )
            if os.environ.get(key)
        ]
        reserved.append(home / "AppData")
    else:
        reserved = [
            Path(p)
            for p in (
                "/etc",
                "/sys",
                "/proc",
                "/dev",
                "/boot",
                "/usr",
                "/bin",
                "/sbin",
                "/var/lib",
            )
        ]
    if any(root.is_relative_to(p) for p in reserved):
        raise HTTPException(403, "请使用独立项目目录，不能打开系统或程序数据目录。")


def _identity(root: Path) -> str:
    # directory() checks every ancestor with lstat, including Windows junctions.
    info = directory(root)
    with os.scandir(root):
        pass
    return f"{info.st_dev}:{info.st_ino}"


def project_root(project: dict) -> Path:
    root = Path(project["root"])
    try:
        if project.get("local"):
            _check_location(root)
        identity = _identity(root)
        if project.get("root_id", identity) != identity:
            raise OSError("Local directory replaced")
    except (HTTPException, OSError, ValueError):
        raise HTTPException(
            409, "项目目录已移除、被替换或不可访问。请检查磁盘连接，或重新选择目录。"
        ) from None
    return root


def attach(service, path: str | Path) -> dict:
    """Bind a real directory. Never write fixtures or configuration into it."""
    root = Path(path)
    _check_location(root)
    try:
        identity = _identity(root)
        root = root.resolve(strict=True)
        _check_location(root)
        home = service.home.resolve(strict=True)
    except (OSError, ValueError):
        raise HTTPException(
            422, "文件夹不存在、不可读或包含链接，请填写普通目录的完整路径。"
        ) from None
    if root.is_relative_to(home) or home.is_relative_to(root):
        raise HTTPException(403, "项目与工作台数据目录不能相互包含。请选择独立目录。")
    for project in service.store.all("projects"):
        if (
            Path(project["root"]) == root
            and project.get("root_id", identity) == identity
        ):
            # Migrate an existing RP_WORKSPACE registration in place.
            if not project.get("local"):
                project.update(local=True, root_id=identity)
                service.store.put("projects", project["id"], project)
            return project
    return service.create(
        "projects", name=root.name, root=str(root), local=True, root_id=identity
    )


def _copy(service, data: _Copy) -> dict:
    name = data.name.strip()
    if not name:
        raise HTTPException(422, "请填写项目名称。")
    files = {}
    names = set()
    total = 0
    for index, entry in enumerate(data.files, start=1):
        try:
            check_name(entry.name, writing=True)
        except ToolError:
            raise HTTPException(
                422,
                f"第 {index} 个文件名不受支持。请使用普通文件名，不支持目录、隐藏文件或敏感名称。",
            ) from None
        if not visible_name(entry.name):
            raise HTTPException(
                422,
                f"第 {index} 个文件会被项目扫描器忽略。请选择普通文本文件，避开二进制后缀、保留名称和疑似密钥的长文件名。",
            )
        key = entry.name.casefold()
        if key in names:
            raise HTTPException(422, "存在同名文件，请重命名后导入。")
        if len(entry.name.encode("utf8")) > 255 or "\0" in entry.content:
            raise HTTPException(422, "文件名过长或内容包含二进制数据。")
        names.add(key)
        content = entry.content.encode("utf8")
        total += len(content)
        if len(content) > MAX_BYTES or total > 8 * MAX_BYTES:
            raise HTTPException(413, "单个文件不能超过 1 MiB，全部文件不能超过 8 MiB。")
        files[entry.name] = content

    # No project is published until all paths and data have been checked and saved.
    root = service.home / "projects" / uuid4().hex
    try:
        directory(root.parent)
        root.mkdir(mode=0o700)
        identity = _identity(root)
        for filename, content in files.items():
            with (root / filename).open("xb") as dest:
                dest.write(content)
    except OSError:
        raise HTTPException(
            409, "无法写入项目副本，请检查目录权限、文件名与磁盘空间。"
        ) from None
    return service.create(
        "projects", name=name, root=str(root), root_id=identity, local=False
    )


def mount(router: APIRouter, service):
    picker = asyncio.Lock()
    imports = asyncio.Lock()

    @router.post("/projects/browse")
    async def browse():
        if picker.locked():
            raise HTTPException(409, "已打开文件夹选择窗口，请先完成选择。")
        async with picker:
            try:
                return {"path": await asyncio.to_thread(_pick_directory)}
            except (OSError, subprocess.SubprocessError, ValueError):
                raise HTTPException(
                    503, "无法打开系统选择器，请手动输入本地文件夹的绝对路径。"
                ) from None

    @router.post("/projects/import")
    async def link(data: _Link):
        async with imports:
            return await asyncio.to_thread(attach, service, data.path)

    @router.post("/projects/files")
    async def copy(request: Request):
        # Cap the encoded body as well as decoded files. Never echo uploaded
        # source text in a framework validation response.
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 20 * MAX_BYTES:
                raise HTTPException(413, "请求体过大，请分批导入。")
            raw.extend(chunk)
        try:
            data = _Copy.model_validate_json(raw)
        except ValidationError:
            raise HTTPException(
                422, "请提供项目名称和 1 到 32 个 UTF-8 文本文件。"
            ) from None
        return await asyncio.to_thread(_copy, service, data)
