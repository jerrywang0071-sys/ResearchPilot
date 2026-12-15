"""Discovery never imports skill code. Resources are read separately on demand."""

import hashlib
import os
import re
from itertools import islice
from pathlib import Path

import yaml

from researchpilot.projects._files import directory, plain, read

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_HEADER = re.compile(rb"\A---\r?\n(.+?)\r?\n---(?:\r?\n|\Z)", re.S)
_SENSITIVE = re.compile(
    r"secret|password|token|private|credential|api[_-]?key|id_rsa", re.I
)


def metadata(data: bytes) -> tuple[dict, int]:
    match = _HEADER.match(data)
    if not match or b"&" in match[1] or b"*" in match[1]:
        raise ValueError
    meta = yaml.safe_load(match[1].decode("utf-8"))
    if not isinstance(meta, dict):
        raise ValueError
    name, desc, version = (
        meta.get("name"),
        meta.get("description"),
        meta.get("version", 1),
    )
    if not (
        isinstance(name, str)
        and _NAME.fullmatch(name)
        and isinstance(desc, str)
        and 0 < len(desc.strip()) <= 300
        and type(version) is int
        and 1 <= version <= 1_000_000
    ):
        raise ValueError
    return dict(name=name, description=desc.strip(), version=version), match.end()


def _stamp(info: os.stat_result) -> list[int]:
    return [info.st_ino, info.st_size, info.st_mtime_ns]


def discover(folder: Path, scope: str):
    try:
        directory(folder)
        with os.scandir(folder) as entries:
            names = sorted(item.name for item in islice(entries, 100))
    except OSError:
        return
    for name in names:
        if not _NAME.fullmatch(name):
            continue
        path = folder / name / "SKILL.md"
        try:
            directory(path.parent)
            info = plain(path)
            if info.st_size > 32_768:
                continue
            meta, _ = metadata(read(path, 4096, prefix=True))
            if meta["name"] == name:
                yield (
                    dict(**meta, id=f"{scope}:{name}", scope=scope, source="file"),
                    path,
                    _stamp(info),
                )
        except (OSError, ValueError, RecursionError, yaml.YAMLError):
            continue


def load(path: Path, stamp: list[int]) -> tuple[str, str]:
    try:
        raw = read(path, 32768)
        meta, start = metadata(raw[:4096])
        if _stamp(plain(path)) != stamp or meta["name"] != path.parent.name:
            raise ValueError("Skill changed since discovery")
        body = raw[start:].decode("utf-8").strip()
    except (OSError, RecursionError, yaml.YAMLError) as exc:
        raise ValueError("Invalid skill") from exc
    if not body:
        raise ValueError("Empty skill")
    return body, hashlib.sha256(raw).hexdigest()


def resource(folder: Path, name: str, *, script=False) -> bytes:
    prefix, sep, part = name.partition("/")
    if (
        not sep
        or not re.fullmatch(r"[\w-][\w.-]{0,99}", part)
        or part.endswith(".")
        or _SENSITIVE.search(part)
        or re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", part, re.I)
        or (script and (prefix != "scripts" or not part.endswith(".py")))
        or (not script and prefix not in {"references", "assets"})
        or part.casefold().endswith((".pem", ".key", ".p12", ".db", ".sqlite"))
    ):
        raise ValueError("Invalid skill resource")
    try:
        return read(folder / prefix / part, 8192 if script else 128 * 1024)
    except OSError as exc:
        raise ValueError("Unsafe skill resource") from exc
