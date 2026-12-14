"""Bounded, read-only observations for a new run in a user-selected directory."""

import hashlib
import os
import re
import stat
from itertools import islice
from pathlib import Path

from researchpilot.execution.files import check_name
from researchpilot.tools.dispatcher import ToolError

from ._files import directory, plain, read
from ._git import observe

_IGNORED = {"node_modules", "venv", "__pycache__", "dist", "build", "target", "artifacts"}
_PRIVATE = re.compile(
    r"credential|secret|password|passwd|token|api[_-]?key|id_(rsa|ed25519)|"
    r"private[_-]?key|bearer|sk-|://|[\w-]{28,}|[<>{}\x00-\x1f]", re.I,
)
_BINARY = frozenset(
    ".db .sqlite .sqlite3 .exe .dll .zip .png .pdf .jpg .jpeg .gif .mp4 .whl "
    ".tar .gz .7z .docx .xlsx .pptx .pyc .gguf .bin .pkl .pth .pt".split()
)


def visible_name(name: str) -> bool:
    try:
        check_name(name, writing=False)
    except ToolError:
        return False
    return (
        name.casefold() not in _IGNORED
        and not _PRIVATE.search(name)
        and Path(name).suffix.lower() not in _BINARY
    )


_MAX_ENTRIES = 2048
_MAX_FILES = 400
_MAX_BYTES = 8 << 20


def _candidates(root: Path, warnings: set[str]):
    stack = [root]
    remaining = _MAX_ENTRIES
    while stack:
        folder = stack.pop()
        try:
            directory(folder)
            with os.scandir(folder) as entries:
                names = sorted(entry.name for entry in islice(entries, remaining + 1))
        except OSError:
            warnings.add("有目录不可安全读取")
            continue
        for name in names:
            if remaining == 0:
                warnings.add("扫描条目超限")
                return
            remaining -= 1
            if not visible_name(name):
                continue
            path = folder / name
            try:
                info = plain(path)
            except OSError:
                warnings.add("有链接或不可读条目被跳过")
                continue
            if stat.S_ISDIR(info.st_mode):
                if len(path.relative_to(root).parts) < 12:
                    stack.append(path)
                else:
                    warnings.add("目录深度超限")
            else:
                yield path, info.st_size


def _tasks(data: bytes, tasks: dict):
    for line in data[:32768].decode("utf-8-sig", "replace").splitlines():
        match = re.fullmatch(r"[-*] \[([ xX])\] (.{1,100})", line.strip())
        if match and not _PRIVATE.search(line) and not re.search(r"[=@]|auth|密钥|密码|口令", line, re.I):
            bucket = tasks["open" if match[1] == " " else "done"]
            if len(bucket) < 16:
                bucket.append(match[2])


def scan(root: Path, previous: dict | None = None) -> dict:
    root = Path(root).absolute()
    if root == root.parent:
        raise ValueError("Select a dedicated project")
    directory(root)
    fingerprints, blobs, warnings, evidence = {}, {}, set(), {}
    tasks = {"done": [], "open": []}
    budget = _MAX_BYTES
    for path, size in _candidates(root, warnings):
        if len(fingerprints) >= _MAX_FILES:
            warnings.add("文件数量超限")
            break
        if size > min(budget, 1 << 20):
            warnings.add("跳过超过大小或总读取预算的文件")
            continue
        try:
            data = read(path, size)
        except OSError:
            warnings.add("读取失败或扫描期间发生变动")
            continue
        budget -= len(data)
        if b"\0" in data:
            continue
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        key = path.relative_to(root).as_posix()
        fingerprints[key] = hashlib.sha256(data).hexdigest()
        blobs[key] = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        if path.suffix.lower() == ".md":
            _tasks(data, tasks)
        if path.suffix.lower() in {".md", ".txt"}:
            stats = re.findall(rb"\b([0-9]{1,8}) (passed|failed|skipped|errors?)\b", data[-8192:])
            if stats:
                evidence[key] = {label.decode(): int(count) for count, label in stats}
                if any(count != b"0" and label in {b"failed", b"error", b"errors"}
                       for count, label in stats):
                    warnings.add("历史测试含失败记录")

    git = observe(root, blobs, warnings)
    prior = previous or {}
    old = prior.get("fingerprints", fingerprints)
    changes = sorted(name for name in old.keys() | fingerprints.keys()
                     if old.get(name) != fingerprints.get(name))
    pending = list(prior.get("pending_effects", []))
    if prior.get("git", git).get("head") != git["head"]:
        warnings.add("Git HEAD 已变化")
    plan = []
    if pending:
        plan.append("先核验未知副作用，不重放")
    if changes:
        plan.append("比对目标与变更，先确认冲突并保留人工修改")
    if evidence:
        plan.append("复核历史测试记录，重新验证当前实现")
    if warnings:
        plan.append("核对未覆盖的项目状态")
    plan.append("按当前目标复查未完成任务与测试证据")
    summary = (f"已扫描 {len(fingerprints)} 个文件，和前次相比变化 {len(changes)} 项，"
               f"Git 索引差异 {len(git['modified'])} 项，"
               f"文档勾选 {len(tasks['done'])} 项，待办 {len(tasks['open'])} 项。"
               + "。".join(plan))
    return dict(files=sorted(fingerprints), changes=changes, summary=summary,
                fingerprints=fingerprints, git=git, tasks=tasks, warnings=sorted(warnings),
                needs_review=bool(pending or changes or warnings or git["modified"]),
                pending_effects=pending, plan=plan, test_evidence=evidence)
