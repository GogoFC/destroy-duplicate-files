"""Use the native filesystem operations for the running platform."""

import os

if os.name == "nt":
    from .windows_fs import (
        check_delete, directory_entries, exclusive_lock, mount_id, open_directory, open_entry, open_root, open_stream,
        read_link, remove_entry, stat_entry, stat_handle, stream_handle,
    )
else:
    from .linux_fs import (
        check_delete, directory_entries, exclusive_lock, mount_id, open_directory, open_entry, open_root, open_stream,
        read_link, remove_entry, stat_entry, stat_handle, stream_handle,
    )


def identity(info) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def stat_stream(stream):
    return stat_handle(stream_handle(stream))
