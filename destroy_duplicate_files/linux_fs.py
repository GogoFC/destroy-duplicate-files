"""Descriptor-based filesystem access for the Linux scanner."""

import fcntl
import os
import stat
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


stat_handle = os.fstat


def stream_handle(stream) -> int:
    return stream.fileno()


def stat_entry(parent: int, name: str) -> os.stat_result:
    return os.stat(name, dir_fd=parent, follow_symlinks=False)


def open_entry(parent: int, name: str, *, read=False, delete=False, protect=False, directory=False):
    flags = _DIRECTORY_FLAGS if directory else os.O_PATH | os.O_NOFOLLOW
    return open_descriptor(name, flags, dir_fd=parent)


def open_stream(handle: int):
    return open(f"/proc/self/fd/{handle}", "rb", buffering=0)


@contextmanager
def directory_entries(handle: int):
    with open_descriptor(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=handle) as readable:
        with os.scandir(readable) as entries:
            yield entries


def read_link(parent: int, name: str) -> str:
    return os.readlink(name, dir_fd=parent)


@contextmanager
def exclusive_lock(path: Path):
    with path.open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def check_delete(parent: int, target: int) -> None:
    if os.fstatvfs(parent).f_flag & os.ST_RDONLY:
        raise PermissionError("The containing filesystem is read-only.")
    folder = stat_handle(parent)
    if not os.access(".", os.W_OK | os.X_OK, dir_fd=parent, effective_ids=True):
        raise PermissionError("Write and search permission on the containing folder is required.")
    if folder.st_mode & stat.S_ISVTX and os.geteuid() not in (0, folder.st_uid, stat_handle(target).st_uid):
        raise PermissionError("The containing folder's sticky bit protects this entry.")


def remove_entry(parent: int, name: str, target: int, *, directory: bool = False) -> os.stat_result | None:
    if directory:
        os.rmdir(name, dir_fd=parent)
        return None
    os.unlink(name, dir_fd=parent)
    try:
        return stat_handle(target)
    except OSError:
        return None


def mount_id(fd: int) -> int:
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return int(line.split()[1])
    raise OSError("Cannot determine filesystem mount identity")
