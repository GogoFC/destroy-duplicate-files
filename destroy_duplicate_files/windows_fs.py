"""Handle-relative access to local Windows NTFS volumes."""

import ctypes as C
import msvcrt
import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as W
from dataclasses import dataclass
from pathlib import Path
from struct import Struct

_kernel = C.WinDLL("kernel32", use_last_error=True)
_ntdll = C.WinDLL("ntdll")

_READ_DATA = 0x0001  # Also FILE_LIST_DIRECTORY for a directory.
_READ_ATTRIBUTES = 0x0080
_DELETE = 0x00010000
_SYNCHRONIZE = 0x00100000
_SHARE_READ = 1
_SHARE_WRITE = 2
_SHARE_DELETE = 4
_SHARE_ALL = _SHARE_READ | _SHARE_WRITE | _SHARE_DELETE
_OPEN_EXISTING = 3
_BACKUP_SEMANTICS = 0x02000000
_OPEN_REPARSE_POINT = 0x00200000
_SYNCHRONOUS_IO = 0x20
_DIRECTORY_ONLY = 1
_CASE_INSENSITIVE = 0x40
_INVALID_HANDLE = C.c_void_p(-1).value

_FILE_BASIC_INFO = 0
_FILE_STANDARD_INFO = 1
_FILE_STREAM_INFO = 7
_FILE_FULL_DIRECTORY_INFO = 14
_FILE_FULL_DIRECTORY_RESTART_INFO = 15
_FILE_ID_INFO = 18
_FILE_DISPOSITION_INFO_EX = 21
_FILE_CASE_SENSITIVE_INFO = 23
_NO_MORE_FILES = 18
_HANDLE_EOF = 38
_EPOCH_TICKS = 116444736000000000


class _UnicodeString(C.Structure):
    _fields_ = [("length", W.USHORT), ("capacity", W.USHORT), ("buffer", C.c_void_p)]


class _ObjectAttributes(C.Structure):
    _fields_ = [
        ("length", W.ULONG), ("root", W.HANDLE), ("name", C.POINTER(_UnicodeString)),
        ("flags", W.ULONG), ("security", C.c_void_p), ("quality_of_service", C.c_void_p),
    ]


class _StatusBlock(C.Structure):
    _fields_ = [("status_or_pointer", C.c_void_p), ("information", C.c_size_t)]


class _BasicInfo(C.Structure):
    _fields_ = [
        ("created", C.c_int64), ("accessed", C.c_int64), ("modified", C.c_int64),
        ("changed", C.c_int64), ("attributes", W.DWORD),
    ]


class _StandardInfo(C.Structure):
    _fields_ = [
        ("allocated", C.c_int64), ("size", C.c_int64), ("links", W.DWORD),
        ("delete_pending", C.c_ubyte), ("directory", C.c_ubyte),
    ]


class _FileId(C.Structure):
    _fields_ = [("volume", C.c_uint64), ("identifier", C.c_ubyte * 16)]


def _bind(library, name, return_type, *argument_types):
    function = getattr(library, name)
    function.restype = return_type
    function.argtypes = argument_types
    return function


_create_file = _bind(_kernel, "CreateFileW", W.HANDLE, W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p,
                     W.DWORD, W.DWORD, W.HANDLE)
_close = _bind(_kernel, "CloseHandle", W.BOOL, W.HANDLE)
_process = _bind(_kernel, "GetCurrentProcess", W.HANDLE)
_duplicate = _bind(_kernel, "DuplicateHandle", W.BOOL, W.HANDLE, W.HANDLE, W.HANDLE, C.POINTER(W.HANDLE),
                   W.DWORD, W.BOOL, W.DWORD)
_drive_type = _bind(_kernel, "GetDriveTypeW", W.UINT, W.LPCWSTR)
_volume_info = _bind(_kernel, "GetVolumeInformationByHandleW", W.BOOL, W.HANDLE, W.LPWSTR, W.DWORD,
                     C.POINTER(W.DWORD), C.POINTER(W.DWORD), C.POINTER(W.DWORD), W.LPWSTR, W.DWORD)
_get_info = _bind(_kernel, "GetFileInformationByHandleEx", W.BOOL, W.HANDLE, C.c_int, C.c_void_p, W.DWORD)
_set_info = _bind(_kernel, "SetFileInformationByHandle", W.BOOL, W.HANDLE, C.c_int, C.c_void_p, W.DWORD)
_nt_open = _bind(_ntdll, "NtOpenFile", C.c_long, C.POINTER(W.HANDLE), W.ULONG, C.POINTER(_ObjectAttributes),
                 C.POINTER(_StatusBlock), W.ULONG, W.ULONG)
_nt_error = _bind(_ntdll, "RtlNtStatusToDosError", W.ULONG, C.c_long)


def _query(handle: int, kind: int, info):
    if not _get_info(handle, kind, C.byref(info), C.sizeof(info)):
        raise C.WinError()
    return info


@dataclass(frozen=True, slots=True)
class _Stat:
    st_mode: int
    st_dev: int
    st_ino: int
    st_size: int
    st_mtime_ns: int
    st_ctime_ns: int
    st_nlink: int
    st_blocks: int
    st_file_attributes: int


def stat_handle(handle: int) -> _Stat:
    basic = _query(handle, _FILE_BASIC_INFO, _BasicInfo())
    standard = _query(handle, _FILE_STANDARD_INFO, _StandardInfo())
    file_id = _query(handle, _FILE_ID_INFO, _FileId())
    if basic.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or standard.delete_pending:
        mode = 0  # Do not treat a reparse point or a pending removal as a file or directory.
    else:
        mode = stat.S_IFDIR if standard.directory else stat.S_IFREG
    return _Stat(
        mode, file_id.volume, int.from_bytes(file_id.identifier, "little"), standard.size,
        (basic.modified - _EPOCH_TICKS) * 100, (basic.changed - _EPOCH_TICKS) * 100,
        standard.links, standard.allocated // 512, basic.attributes,
    )


def mount_id(handle: int) -> int:
    return _query(handle, _FILE_ID_INFO, _FileId()).volume


def _check_directory(handle: int) -> None:
    if not stat.S_ISDIR(stat_handle(handle).st_mode):
        raise OSError("A directory component is a reparse point or has changed.")
    if _query(handle, _FILE_CASE_SENSITIVE_INFO, W.ULONG()).value & 1:
        raise OSError("Case-sensitive Windows folders are not supported.")


@contextmanager
def open_entry(parent: int, name: str, *, read=False, delete=False, protect=False, directory=False):
    if not name or name in (".", "..") or any(char in name for char in "\\/:\0"):
        raise OSError("Each Windows path component must name a single file or folder.")
    raw = name.encode("utf-16-le", errors="surrogatepass")
    storage = C.create_string_buffer(raw)
    unicode_name = _UnicodeString(len(raw), len(raw), C.addressof(storage))
    attributes = _ObjectAttributes(C.sizeof(_ObjectAttributes), parent, C.pointer(unicode_name),
                                   _CASE_INSENSITIVE, None, None)
    handle = W.HANDLE()
    status = _StatusBlock()
    access = _READ_ATTRIBUTES | _SYNCHRONIZE
    if read or directory:
        access |= _READ_DATA
    if delete:
        access |= _DELETE
    sharing = _SHARE_READ if protect else _SHARE_ALL
    if directory and not protect:
        sharing &= ~_SHARE_DELETE  # Keep opened parents from being renamed while in use.
    options = _OPEN_REPARSE_POINT | _SYNCHRONOUS_IO | (_DIRECTORY_ONLY if directory else 0)
    result = _nt_open(C.byref(handle), access, C.byref(attributes), C.byref(status), sharing, options)
    if result < 0:
        raise C.WinError(_nt_error(result))
    try:
        if directory:
            _check_directory(handle.value)
        yield handle.value
    finally:
        _close(handle)


@contextmanager
def open_directory(root: int, parts: tuple[str, ...]) -> Iterator[int]:
    with ExitStack() as stack:
        handle = root
        for part in parts:
            handle = stack.enter_context(open_entry(handle, part, directory=True))
        yield handle


@contextmanager
def open_root(path: Path) -> Iterator[int]:
    if len(path.drive) != 2 or not path.is_absolute() or _drive_type(path.anchor) not in (2, 3):
        raise OSError("Choose a local Windows drive. This version supports NTFS volumes.")
    handle = _create_file("\\\\?\\" + path.anchor, _READ_DATA | _READ_ATTRIBUTES | _SYNCHRONIZE,
                          _SHARE_READ | _SHARE_WRITE, None, _OPEN_EXISTING,
                          _BACKUP_SEMANTICS | _OPEN_REPARSE_POINT, None)
    if handle == _INVALID_HANDLE:
        raise C.WinError()
    try:
        filesystem = C.create_unicode_buffer(32)
        if not _volume_info(handle, None, 0, None, None, None, filesystem, len(filesystem)):
            raise C.WinError()
        if filesystem.value != "NTFS":
            raise OSError("Choose a local NTFS volume.")
        _check_directory(handle)
        with open_directory(handle, path.parts[1:]) as folder:
            yield folder
    finally:
        _close(handle)


def stat_entry(parent: int, name: str) -> _Stat:
    with open_entry(parent, name) as handle:
        return stat_handle(handle)


@contextmanager
def open_stream(handle: int):
    process = _process()
    duplicate = W.HANDLE()
    if not _duplicate(process, handle, process, C.byref(duplicate), 0, False, 2):  # DUPLICATE_SAME_ACCESS
        raise C.WinError()
    try:
        fd = msvcrt.open_osfhandle(duplicate.value, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _close(duplicate)
        raise
    with os.fdopen(fd, "rb", buffering=0) as stream:
        stream.seek(0)
        yield stream


def stream_handle(stream) -> int:
    return msvcrt.get_osfhandle(stream.fileno())


@dataclass(frozen=True, slots=True)
class _DirectoryEntry:
    parent: int
    name: str

    def stat(self, *, follow_symlinks: bool) -> _Stat:
        if follow_symlinks:
            raise ValueError("This directory iterator does not follow links.")
        return stat_entry(self.parent, self.name)


# FILE_FULL_DIR_INFO fields up to (and excluding) the variable-length FileName.
_DIRECTORY_RECORD = Struct("<II6qIII")


def _entries(handle: int) -> Iterator[_DirectoryEntry]:
    buffer = C.create_string_buffer(65536)
    info_class = _FILE_FULL_DIRECTORY_RESTART_INFO
    while _get_info(handle, info_class, buffer, len(buffer)):
        info_class = _FILE_FULL_DIRECTORY_INFO
        offset = 0
        while True:
            next_offset, *_, name_length, _ = _DIRECTORY_RECORD.unpack_from(buffer, offset)
            start = offset + _DIRECTORY_RECORD.size
            limit = offset + next_offset if next_offset else len(buffer)
            if name_length % 2 or not start < start + name_length <= limit <= len(buffer):
                raise OSError("Windows returned an invalid directory entry.")
            name = buffer[start:start + name_length].decode("utf-16-le", errors="surrogatepass")
            if name not in (".", ".."):
                yield _DirectoryEntry(handle, name)
            if not next_offset:
                break
            offset += next_offset
    code = C.get_last_error()
    if code not in (_NO_MORE_FILES, _HANDLE_EOF):
        raise C.WinError(code)


@contextmanager
def directory_entries(handle: int):
    yield _entries(handle)


def read_link(parent: int, name: str) -> str:
    raise OSError("Windows reparse points are excluded from folder comparisons.")


def check_delete(parent: int, target: int) -> None:
    basic = _query(target, _FILE_BASIC_INFO, _BasicInfo())
    if basic.attributes & (stat.FILE_ATTRIBUTE_READONLY | stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise PermissionError("This entry is read-only or is a reparse point. It was kept.")
    # A filename can have additional NTFS streams outside the data we hashed.
    buffer = C.create_string_buffer(65536)
    if not _get_info(target, _FILE_STREAM_INFO, buffer, len(buffer)):
        code = C.get_last_error()
        if code == _HANDLE_EOF:
            return
        raise C.WinError(code)
    next_offset, name_length, *_ = Struct("<IIqq").unpack_from(buffer)
    if next_offset or buffer[24:24 + name_length] != "::$DATA".encode("utf-16-le"):
        raise PermissionError("This entry has an alternate NTFS data stream. It was kept.")


def remove_entry(parent: int, name: str, target: int, *, directory: bool = False) -> _Stat | None:
    check_delete(parent, target)
    flags = W.DWORD(3)  # FILE_DISPOSITION_DELETE | FILE_DISPOSITION_POSIX_SEMANTICS
    if not _set_info(target, _FILE_DISPOSITION_INFO_EX, C.byref(flags), C.sizeof(flags)):
        raise C.WinError()
    if not directory:
        try:
            return stat_handle(target)
        except OSError:
            pass
    return None


@contextmanager
def exclusive_lock(path: Path):
    with path.open("ab") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
