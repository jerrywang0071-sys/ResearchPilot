"""Small UTF-8 files under an explicitly selected local workspace."""

import ntpath
import os
import stat
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath

from researchpilot.tools.dispatcher import ToolError

MAX_BYTES = 1_048_576
_READ_ONLY = {"src", "tests", "scripts"}
_PROTECTED = {
    "node_modules",
    "venv",
    "__pycache__",
    "ssh",
    "auth.json",
}
_PRIVATE = (
    "credential",
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "api-key",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "private_key",
    "private-key",
    "privatekey",
    "bearer",
)
_KEY_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".kdbx", ".asc", ".ppk", ".env")


def check_name(part: str, *, writing: bool) -> None:
    """Apply one component policy to workspace tools and flat file imports."""
    key = part.casefold()
    if (
        not part
        or part.startswith(".")
        or part.endswith((".", " "))
        or key in _PROTECTED
        or (writing and key in _READ_ONLY)
        or any(token in key for token in _PRIVATE)
        or key.endswith(_KEY_SUFFIXES)
        or any(char in '/\\:*?"<>|~,' or ord(char) < 32 for char in part)
        or (
            ntpath.isreserved(part)
            if hasattr(ntpath, "isreserved")
            else PureWindowsPath(part).is_reserved()
        )
    ):
        raise ToolError("unsafe_path")


def _check_entry(path: Path):
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ToolError("unsafe_path")
    if not (
        stat.S_ISDIR(info.st_mode)
        or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    ):
        raise ToolError("unsafe_path")
    return info


class WorkspaceFiles:
    def __init__(self, root: Path):
        self.root = Path(root).absolute()
        if self.root == self.root.parent or not self.root.is_dir():
            raise ValueError("Choose a dedicated workspace directory")
        for directory in self.root.parents:
            _check_entry(directory)
        self._identity = _check_entry(self.root)

    def path(self, relative: str, *, create=False, directory=False) -> Path:
        current = self.root
        if not os.path.samestat(self._identity, _check_entry(current)):
            raise ToolError("unsafe_path")
        if directory and relative == ".":
            return current
        parts = relative.split("/")
        for part in parts:
            check_name(part, writing=create)
        for index, part in enumerate(parts):
            current /= part
            last = index == len(parts) - 1
            try:
                info = _check_entry(current)
            except FileNotFoundError:
                if create and last:
                    return current
                raise
            if stat.S_ISDIR(info.st_mode) != (not last or directory):
                raise ToolError("unsafe_path")
        return current

    @contextmanager
    def _open(self, relative: str, writing: bool, *, exclusive=False):
        path = self.path(relative, create=writing)
        flags = (os.O_WRONLY if writing else os.O_RDONLY) | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        if writing and (exclusive or not path.exists()):
            flags |= os.O_CREAT | os.O_EXCL
        fd = os.open(path, flags, 0o600)
        try:
            checked = self.path(relative)
            if not os.path.samestat(os.fstat(fd), _check_entry(checked)):
                raise ToolError("unsafe_path")
            yield fd
        finally:
            os.close(fd)

    def read(self, path: str) -> str:
        with self._open(path, False) as fd:
            with os.fdopen(fd, "rb", closefd=False) as file:
                data = file.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ToolError("file_too_large")
            return data.decode("utf-8")

    def write(self, path: str, content: str) -> dict:
        data = content.encode("utf-8")
        if len(data) > MAX_BYTES:
            raise ToolError("file_too_large")
        with self._open(path, True) as fd:
            with os.fdopen(fd, "wb", closefd=False) as file:
                file.write(data)
                file.truncate()
        return {"path": path, "bytes": len(data)}

    def create(self, path: str, content: str) -> None:
        """Publish a new file without opening an existing file for writing."""
        data = content.encode("utf-8")
        if len(data) > MAX_BYTES:
            raise ToolError("file_too_large")
        with self._open(path, True, exclusive=True) as fd:
            with os.fdopen(fd, "wb", closefd=False) as file:
                file.write(data)

    def list(self, path: str) -> list[str]:
        names = []
        for entry in self.path(path, directory=True).iterdir():
            try:
                relative = entry.relative_to(self.root).as_posix()
                self.path(relative, directory=stat.S_ISDIR(_check_entry(entry).st_mode))
            except (OSError, ToolError):
                continue
            names.append(entry.name)
        return sorted(names)
