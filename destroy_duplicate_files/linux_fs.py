"""Descriptor-based filesystem access for the Linux scanner."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_DIRECTORY_FLAGS = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def open_descriptor(path: str, flags: int, *, dir_fd: int | None = None) -> Iterator[int]:
    fd = os.open(path, flags, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def open_directory(directory_fd: int, parts: tuple[str, ...]) -> Iterator[int]:
    """Walk to a directory without following symlinks or holding a descriptor per level."""
    fd = os.dup(directory_fd)
    try:
        for part in parts:
            next_fd = os.open(part, _DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


@contextmanager
def open_root(path: Path) -> Iterator[int]:
    with open_descriptor("/", _DIRECTORY_FLAGS) as filesystem_root:
        with open_directory(filesystem_root, path.parts[1:]) as fd:
            yield fd


def identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def mount_id(fd: int) -> int:
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return int(line.split()[1])
    raise OSError("Cannot determine filesystem mount identity")
