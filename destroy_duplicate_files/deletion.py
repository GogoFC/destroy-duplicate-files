"""Plan and verify permanent deletion against one completed scan."""

from __future__ import annotations

import errno
import json
import os
import stat
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Set
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO
from uuid import uuid4

from .directories import directory_digest, file_record
from .hashing import HasherFactory, digest_stream, hasher_for
from .filesystem import (
    check_delete, directory_entries, exclusive_lock, identity, mount_id, open_entry, open_root, open_stream,
    remove_entry, stat_handle, stream_handle,
)
from .scanner import DuplicateFile, DuplicateGroup, ScanCancelled, ScanResult, ScanRoot


class DeletionError(ValueError):
    pass


class FilesystemChanged(DeletionError):
    pass


@dataclass(frozen=True, slots=True)
class DeletionEntry:
    file: DuplicateFile
    keeper: DuplicateFile
    size: int
    digest: str


@dataclass(frozen=True, slots=True)
class DeletionPlan:
    roots: tuple[ScanRoot, ...]
    algorithm: str
    entries: tuple[DeletionEntry, ...]
    folder: Path | None = None
    counterpart: Path | None = None
    tree_digest: str | None = None


@dataclass(frozen=True, slots=True)
class FolderEntry:
    path: Path
    file_id: tuple[int, int]
    parent_id: tuple[int, int]
    mount: int


@dataclass(frozen=True, slots=True)
class Outcome:
    path: Path
    status: str
    detail: str = ""
    keeper: Path | None = None
    logical_bytes: int = 0
    estimated_freed_bytes: int = 0


@dataclass(frozen=True, slots=True)
class Batch:
    outcomes: tuple[Outcome, ...]
    folders: tuple[FolderEntry, ...] = ()
    preserved_folders: tuple[FolderEntry, ...] = ()


def preserves_copies(group: DuplicateGroup, selected: Set[Path]) -> bool:
    kept = {file.file_id for file in group.files if file.path not in selected}
    return bool(kept) and all(
        len(kept) > 1 or file.file_id not in kept for file in group.files if file.path in selected
    )


def _reclaimable_allocations(files: Iterable[DuplicateFile]) -> list[int]:
    links: dict[tuple[int, int], dict[Path, DuplicateFile]] = defaultdict(dict)
    for file in files:
        links[file.file_id][file.path] = file
    allocations = []
    for paths in links.values():
        if any(file.link_count != len(paths) or file.allocated_bytes is None for file in paths.values()):
            continue
        allocations.append(min(file.allocated_bytes for file in paths.values()))
    return allocations


def estimate_reclaimable_bytes(files: Iterable[DuplicateFile]) -> int:
    """Estimate space from the allocations of files whose links are all selected."""
    return sum(_reclaimable_allocations(files))


def estimate_group_savings(group: DuplicateGroup) -> int:
    if group.digest is None:
        return 0
    allocations = _reclaimable_allocations(group.files)
    total = sum(allocations)
    if allocations and len(allocations) == group.independent_copies:
        total -= min(allocations)
    return total


def plan_deletion(
    result: ScanResult, selected: Set[Path], *, folder: Path | None = None, counterpart: Path | None = None,
) -> DeletionPlan:
    if not result.roots:
        raise DeletionError("Run a fresh scan before deleting files.")
    if not result.checksum:
        raise DeletionError("Enable full-checksum matching and rescan before deleting files.")
    tree_digest = None
    if folder is not None:
        if folder == folder.parent:
            raise DeletionError("Choose a subfolder. A filesystem root cannot be deleted.")
        candidate = next((entry for entry in result.directories if entry.path == folder), None)
        if candidate is None:
            raise DeletionError("Choose a folder from the Duplicate folders tab.")
        counterpart = counterpart or candidate.counterpart
        if (folder.is_relative_to(counterpart) or counterpart.is_relative_to(folder)
                or not any(entry.path == counterpart and entry.digest == candidate.digest
                           for entry in result.directories)):
            raise DeletionError("Choose a matching folder to preserve from the current scan.")
        tree_digest = candidate.digest
        selected = {file.path for group in result.groups for file in group.files if file.path.is_relative_to(folder)}
        if len(selected) != candidate.file_count:
            raise DeletionError("The scan did not verify every file in this folder.")
    entries = []
    for group in result.groups:
        targets = [file for file in group.files if file.path in selected]
        if not targets:
            continue
        if group.digest is None or group.size is None:
            raise DeletionError("Selected files must have a verified checksum.")
        if not preserves_copies(group, selected):
            raise DeletionError("Keep an independent copy of each selected file.")
        keepers = {file.file_id: file for file in reversed(group.files) if file.path not in selected}
        first_two = list(keepers.values())[:2]
        by_path = {file.path: file for file in group.files} if folder is not None else {}
        for file in targets:
            if folder is None:
                keeper = next(copy for copy in first_two if copy.file_id != file.file_id)
            else:
                keeper = by_path.get(counterpart / file.path.relative_to(folder))
                if keeper is None or keeper.file_id == file.file_id:
                    raise DeletionError("The matching tree lacks an independent copy for a selected file.")
            entries.append(DeletionEntry(file, keeper, group.size, group.digest))
    if not entries or len(entries) != len(selected):
        raise DeletionError("Select files from the current scan.")
    return DeletionPlan(result.roots, result.algorithm, tuple(entries), folder, counterpart, tree_digest)


def _verify_roots(roots: tuple[ScanRoot, ...], removed: set[Path]) -> None:
    for root in roots:
        if root.path in removed:
            continue
        try:
            with open_root(root.path) as fd:
                if identity(stat_handle(fd)) == root.directory_id and mount_id(fd) == root.mount:
                    continue
        except OSError as exc:
            raise FilesystemChanged(f"Scan folder is unavailable: {str(root.path)!r}") from exc
        raise FilesystemChanged(f"Scan folder or mount changed: {str(root.path)!r}")


def _check_parent(fd: int, file: DuplicateFile) -> None:
    if mount_id(fd) != file.parent_mount:
        raise FilesystemChanged(f"Filesystem mount changed: {str(file.path.parent)!r}")
    if identity(stat_handle(fd)) != file.parent_id:
        raise DeletionError(f"Containing folder changed: {str(file.path.parent)!r}")


def _check_file(fd: int, file: DuplicateFile, size: int) -> None:
    info = stat_handle(fd)
    if (
        not stat.S_ISREG(info.st_mode) or identity(info) != file.file_id or info.st_size != size
        or info.st_mtime_ns != file.modified_ns or info.st_ctime_ns != file.changed_ns
        or info.st_nlink != file.link_count
    ):
        raise DeletionError(f"File changed since the scan: {str(file.path)!r}")
    if mount_id(fd) != file.parent_mount:
        raise FilesystemChanged(f"File mount changed or is mounted separately: {str(file.path)!r}")


def _open_file(
    stack: ExitStack, file: DuplicateFile, size: int, *, verify: bool = False, delete: bool = False,
) -> tuple[int, int]:
    parent_fd = stack.enter_context(open_root(file.path.parent))
    _check_parent(parent_fd, file)
    file_fd = stack.enter_context(open_entry(
        parent_fd, file.path.name, read=verify, delete=delete, protect=verify,
    ))
    _check_file(file_fd, file, size)
    return parent_fd, file_fd


def _verify_hash(
    fd: int, file: DuplicateFile, entry: DeletionEntry, new_hasher: HasherFactory,
    check_cancelled: Callable[[], None],
) -> None:
    with open_stream(fd) as stream:
        readable = stream_handle(stream)
        _check_file(readable, file, entry.size)
        digest = digest_stream(stream, entry.size, new_hasher, check_cancelled)
        _check_file(readable, file, entry.size)
    if digest != entry.digest:
        raise DeletionError(f"Content no longer matches the scan: {str(file.path)!r}")


def _check_paths(entry: DeletionEntry) -> None:
    with ExitStack() as stack:
        _open_file(stack, entry.keeper, entry.size)
        _open_file(stack, entry.file, entry.size)


def _remaining_link(aliases: Iterable[DuplicateFile], entry: DeletionEntry):
    """Read the new NTFS metadata after closing the removed link's handle."""
    for alias in aliases:
        try:
            with open_root(alias.path.parent) as parent:
                _check_parent(parent, alias)
                with open_entry(parent, alias.path.name) as handle:
                    info = stat_handle(handle)
                    if (stat.S_ISREG(info.st_mode) and identity(info) == entry.file.file_id
                            and mount_id(handle) == alias.parent_mount and info.st_size == entry.size
                            and info.st_mtime_ns == entry.file.modified_ns
                            and info.st_nlink == entry.file.link_count - 1):
                        return info
        except (OSError, DeletionError):
            continue
    return None


def _folder_inventory(
    folder: Path, expected: dict[Path, DeletionEntry], expected_digest: str,
    check_cancelled: Callable[[], None], *, removing: bool,
) -> tuple[FolderEntry, ...]:
    seen = set()
    folders = []
    records = defaultdict(list)
    pending = [folder]
    while pending:
        check_cancelled()
        path = pending.pop()
        with open_root(path.parent) as parent, open_root(path) as fd:
            info = stat_handle(fd)
            parent_mount = mount_id(parent)
            mount = mount_id(fd)
            if (mount != parent_mount and (removing or path != folder)) or identity(info) in seen:
                raise FilesystemChanged(f"Mounted folder or alias in deletion tree: {str(path)!r}")
            seen.add(identity(info))
            if removing:
                check_delete(parent, fd)
            folders.append(FolderEntry(path, identity(info), identity(stat_handle(parent)), mount))
            with directory_entries(fd) as children:
                for child in children:
                    check_cancelled()
                    name = path / child.name
                    child_info = child.stat(follow_symlinks=False)
                    if stat.S_ISDIR(child_info.st_mode):
                        pending.append(name)
                    elif stat.S_ISREG(child_info.st_mode) and name in expected:
                        entry = expected.pop(name)
                        records[path].append(file_record(child.name, entry.digest, entry.size))
                    else:
                        raise DeletionError(f"Unexpected entry in folder: {str(name)!r}. Scan again.")
    if expected:
        raise DeletionError(f"A file disappeared from {str(folder)!r}. Scan again.")
    ordered = tuple(sorted(folders, key=lambda entry: (-len(entry.path.parts), entry.path)))
    for entry in ordered:
        check_cancelled()
        digest = directory_digest(records.pop(entry.path, []))
        if entry.path == folder:
            if digest.hex() != expected_digest:
                raise DeletionError(f"The directory structure changed: {str(folder)!r}. Scan again.")
        else:
            records[entry.path.parent].append((entry.path.name, b"D", digest))
    return ordered


def _remove_folder(entry: FolderEntry) -> None:
    with open_root(entry.path.parent) as parent:
        if identity(stat_handle(parent)) != entry.parent_id or mount_id(parent) != entry.mount:
            raise FilesystemChanged(f"Containing folder changed: {str(entry.path.parent)!r}")
        with open_entry(parent, entry.path.name, delete=True, protect=True, directory=True) as fd:
            info = stat_handle(fd)
            if identity(info) != entry.file_id or mount_id(fd) != entry.mount:
                raise FilesystemChanged(f"Folder changed: {str(entry.path)!r}")
            check_delete(parent, fd)
            remove_entry(parent, entry.path.name, fd, directory=True)


@contextmanager
def _journal() -> Iterator[TextIO]:
    state_home = os.environ.get("XDG_STATE_HOME")
    if os.name == "nt":
        state_home = state_home or os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        directory = Path(state_home) / "Destroy Duplicate Files"
    else:
        directory = Path(state_home or Path.home() / ".local/state") / "duplicate-finder"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with exclusive_lock(directory / "deletion.lock"):
        with (directory / "deletions.jsonl").open("a", encoding="utf-8") as journal:
            yield journal


def _record(journal: TextIO, operation: str, outcome: Outcome) -> None:
    journal.write(json.dumps({
        "time": datetime.now(timezone.utc).isoformat(), "operation": operation,
        "path": str(outcome.path), "status": outcome.status, "detail": outcome.detail,
        "keeper": str(outcome.keeper) if outcome.keeper is not None else None,
        "logical_bytes": outcome.logical_bytes,
        "estimated_freed_bytes": outcome.estimated_freed_bytes,
    }) + "\n")
    journal.flush()
    os.fsync(journal.fileno())


def _failed_unlink(exc: OSError) -> str:
    if exc.errno in (errno.EIO, getattr(errno, "ESTALE", errno.EIO), errno.ETIMEDOUT):
        return "uncertain"
    if getattr(exc, "winerror", None) in (21, 64, 121, 1117, 1167):
        return "uncertain"  # Device offline, I/O failure, or timeout.
    return "failed"


def run_deletion(
    plan: DeletionPlan, *, approved: Batch | None = None, cancelled: Callable[[], bool] | None = None,
) -> Batch:
    """Verify without mutation, or reverify and remove only entries approved in review."""
    dry_run = approved is None
    accepted = {outcome.path for outcome in approved.outcomes if outcome.status == "verified"} if approved else set()
    entries = plan.entries if dry_run else tuple(entry for entry in plan.entries if entry.file.path in accepted)
    if plan.folder is not None and len(entries) != len(plan.entries):
        raise DeletionError("Every file must pass verification before deleting a folder.")
    if not entries:
        raise DeletionError("There are no verified files to delete.")
    operation = uuid4().hex
    outcomes = []
    removed = set()
    link_updates: dict[tuple[int, int], tuple[int, int]] = {}
    windows_aliases: dict[tuple[int, int], dict[Path, DuplicateFile]] = defaultdict(dict)
    if os.name == "nt" and not dry_run:
        for entry in entries:
            for file in (entry.file, entry.keeper):
                if file.link_count > 1:
                    windows_aliases[file.file_id][file.path] = file
    folders = ()
    preserved_folders = ()
    stop = ""
    new_hasher = hasher_for(plan.algorithm)

    def check_cancelled() -> None:
        if cancelled is not None and cancelled():
            raise ScanCancelled()

    def updated(file: DuplicateFile) -> DuplicateFile:
        if file.file_id in link_updates:
            changed_ns, link_count = link_updates[file.file_id]
            return replace(file, changed_ns=changed_ns, link_count=link_count)
        return file

    def report(outcome: Outcome, journal: TextIO | None) -> None:
        nonlocal stop
        if journal is not None:
            try:
                _record(journal, operation, outcome)
            except OSError as exc:
                stop = f"Deletion journal is unavailable: {exc}"
                outcome = replace(outcome, detail=f"{outcome.detail} {stop}".strip())
        outcomes.append(outcome)

    with (nullcontext(None) if dry_run else _journal()) as journal:
        _verify_roots(plan.roots, removed)
        if plan.folder is not None:
            folders = _folder_inventory(
                plan.folder, {entry.file.path: entry for entry in entries}, plan.tree_digest,
                check_cancelled, removing=True,
            )
            preserved_folders = _folder_inventory(
                plan.counterpart, {entry.keeper.path: entry for entry in entries}, plan.tree_digest,
                check_cancelled, removing=False,
            )
            if approved is not None and (approved.folders != folders or approved.preserved_folders != preserved_folders):
                raise DeletionError("The directory tree changed after review. Scan again.")

        for entry in entries:
            entry = replace(entry, file=updated(entry.file), keeper=updated(entry.keeper))
            status, detail = "verified", ""
            estimated_freed = 0
            path = entry.file.path
            if stop:
                status, detail = "skipped", stop
            else:
                try:
                    check_cancelled()
                    _verify_roots(plan.roots, removed)
                    with ExitStack() as stack:
                        parent, target = _open_file(stack, entry.file, entry.size, verify=True, delete=True)
                        _, keeper = _open_file(stack, entry.keeper, entry.size, verify=True)
                        if identity(stat_handle(target)) == identity(stat_handle(keeper)):
                            raise DeletionError("The preserved path is a hardlink to this file.")
                        check_delete(parent, target)
                        _verify_hash(target, entry.file, entry, new_hasher, check_cancelled)
                        _verify_hash(keeper, entry.keeper, entry, new_hasher, check_cancelled)
                        if journal is not None:
                            try:
                                _record(journal, operation, Outcome(path, "pending", keeper=entry.keeper.path))
                            except OSError as exc:
                                raise DeletionError(f"Could not write deletion journal: {exc}") from exc
                        check_cancelled()
                        _verify_roots(plan.roots, removed)
                        _check_paths(entry)
                        if journal is not None:
                            try:
                                info = remove_entry(parent, path.name, target)
                                status = "deleted"
                            except OSError as exc:
                                status, detail = _failed_unlink(exc), str(exc)
                                if status == "uncertain":
                                    stop = detail
                            else:
                                if info is not None and info.st_nlink == 0:
                                    estimated_freed = info.st_blocks * 512
                                if info is not None and info.st_nlink == entry.file.link_count - 1:
                                    link_updates[entry.file.file_id] = info.st_ctime_ns, info.st_nlink
                    if os.name == "nt" and status == "deleted":
                        if entry.file.link_count == 1:
                            estimated_freed = entry.file.allocated_bytes or 0
                        else:
                            aliases = windows_aliases[entry.file.file_id]
                            aliases.pop(path, None)
                            info = _remaining_link(aliases.values(), entry)
                            if info is not None:
                                link_updates[entry.file.file_id] = info.st_ctime_ns, info.st_nlink
                except ScanCancelled:
                    status, detail = "cancelled", "Cancelled before removing this file."
                except FilesystemChanged as exc:
                    status, detail = "skipped", str(exc)
                    stop = detail
                except (OSError, DeletionError) as exc:
                    status, detail = "skipped", str(exc)
                    if isinstance(exc, OSError) and _failed_unlink(exc) == "uncertain":
                        stop = detail
            report(Outcome(path, status, detail, entry.keeper.path, entry.size, estimated_freed), journal)
            if plan.folder is not None and not dry_run and status != "deleted":
                stop = stop or "Folder deletion stopped because a file could not be removed."

        if journal is not None:
            for folder in folders:
                path = folder.path
                try:
                    if stop:
                        raise DeletionError(stop)
                    check_cancelled()
                    _verify_roots(plan.roots, removed)
                    _record(journal, operation, Outcome(path, "pending", "Removing empty folder."))
                    _remove_folder(folder)
                    removed.add(path)
                except ScanCancelled:
                    outcome = Outcome(path, "cancelled", "Cancelled before removing this folder.")
                except (OSError, DeletionError) as exc:
                    stop = str(exc)
                    outcome = Outcome(path, "skipped", stop)
                else:
                    outcome = Outcome(path, "deleted", "Removed empty folder.")
                report(outcome, journal)
    return Batch(tuple(outcomes), folders, preserved_folders)
