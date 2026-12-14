"""A bounded read of local Git metadata. No hooks, configuration or subprocesses."""

import hashlib
import re
import struct
from pathlib import Path

from ._files import directory, read


def _head(repo: Path) -> str:
    head = read(repo / "HEAD", 1024).decode("ascii").strip()
    if head.startswith("ref: "):
        ref = head[5:]
        if not re.fullmatch(r"refs/heads/[\w./-]+", ref) or ".." in ref:
            raise ValueError
        try:
            head = read(repo / ref, 128).decode("ascii").strip()
        except FileNotFoundError:
            refs = read(repo / "packed-refs", 1 << 20).decode().splitlines()
            head = next((line.split()[0] for line in refs if line.endswith(" " + ref)), "")
    if not re.fullmatch("[a-f0-9]{40}", head):
        raise ValueError
    return head


def _index(repo: Path) -> dict[str, str]:
    raw = read(repo / "index", 2 << 20)
    magic, version, count = struct.unpack_from(">4sII", raw)
    if (magic != b"DIRC" or version not in (2, 3) or count > 20_000
            or hashlib.sha1(raw[:-20]).digest() != raw[-20:]):
        raise ValueError
    result = {}
    offset = 12
    for _ in range(count):
        flags, = struct.unpack_from(">H", raw, offset + 60)
        if flags & 0x3000:
            raise ValueError  # Unmerged stages.
        start = offset + (64 if flags & 0x4000 else 62)
        end = raw.index(b"\0", start)
        name = raw[start:end].decode("utf-8")
        if not name:
            raise ValueError
        result[name] = raw[offset + 40:offset + 60].hex()
        offset += ((end - offset) // 8 + 1) * 8
    return result


def observe(root: Path, blobs: dict[str, str], warnings: set[str]) -> dict:
    repo = root / ".git"
    git = {"head": None, "log": [], "modified": [], "unindexed": []}
    try:
        directory(repo)
    except FileNotFoundError:
        return git
    except OSError:
        warnings.add("Git 目录不可安全读取")
        return git
    try:
        git["head"] = _head(repo)
        git["log"] = [git["head"]]
        lines = read(repo / "logs/HEAD", 1 << 20).splitlines()
        for line in reversed(lines[-10:]):
            oid = line[41:81].decode("ascii")
            if re.fullmatch("[a-f0-9]{40}", oid) and oid not in git["log"]:
                git["log"].append(oid)
    except (OSError, ValueError):
        warnings.add("Git HEAD 或本地变更历史不完整")
    try:
        index = _index(repo)
        git["modified"] = sorted(k for k in blobs.keys() & index.keys() if blobs[k] != index[k])
        git["unindexed"] = sorted(blobs.keys() - index.keys())
    except (OSError, ValueError, struct.error):
        warnings.add("Git 索引不可用或存在合并冲突")
    return git
