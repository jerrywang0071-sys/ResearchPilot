"""Read only regular files and plain directory trees, including on Windows."""

import os
import stat
from pathlib import Path


def plain(path: Path):
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode)
                    or stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise OSError("Unsafe project entry")
    return info


def directory(path: Path):
    path = path.absolute()
    for parent in (*reversed(path.parents), path):
        info = plain(parent)
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError
    return info


def read(path: Path, limit: int, *, prefix: bool = False) -> bytes:
    parent = directory(path.parent)
    before = plain(path)
    if not stat.S_ISREG(before.st_mode) or not prefix and before.st_size > limit:
        raise OSError("Not a small file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags | getattr(os, "O_NONBLOCK", 0)), "rb") as stream:
        if not (os.path.samestat(parent, directory(path.parent))
                and os.path.samestat(before, os.fstat(stream.fileno()))
                and os.path.samestat(before, plain(path))):
            raise OSError("Project changed while opening file")
        content = stream.read(limit if prefix else limit + 1)
        if len(content) > limit or before.st_mtime_ns != os.fstat(stream.fileno()).st_mtime_ns:
            raise OSError("File changed during scan")
        return content
