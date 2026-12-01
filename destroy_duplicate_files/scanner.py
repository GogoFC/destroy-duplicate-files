"""Enumerate and compare regular files without modifying the scanned directories."""

import os
import stat
from collections import defaultdict
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, replace
from itertools import islice
from pathlib import Path
from threading import Lock
from time import monotonic

from .directories import DirectoryCoverage, DuplicateDirectory, find_duplicate_directories, independent_folder_pairs
from .hashing import HasherFactory, digest_stream, hasher_for, sample_digest
from .filesystem import (
    directory_entries, identity, mount_id, open_directory, open_entry, open_root, open_stream, read_link,
    stat_entry, stat_handle, stat_stream,
)


class ScanError(ValueError):
    """A scan could not complete or one of its inputs changed."""


class ScanCancelled(Exception):
    """The caller cancelled the scan."""


@dataclass(frozen=True, slots=True)
class DuplicateFile:
    path: Path
    side: str
    modified_ns: int
    device: int
    inode: int
    link_count: int
    changed_ns: int | None = None
    parent_id: tuple[int, int] | None = None
    parent_mount: int | None = None
    allocated_bytes: int | None = None
    size: int | None = None

    @property
    def file_id(self) -> tuple[int, int]:
        return self.device, self.inode


@dataclass(frozen=True, slots=True)
class DuplicateGroup:
    size: int | None
    digest: str | None
    independent_copies: int
    files: tuple[DuplicateFile, ...]

    def size_of(self, file: DuplicateFile) -> int:
        size = file.size if file.size is not None else self.size
        assert size is not None
        return size

    def by_folder(self) -> dict[Path, list[DuplicateFile]]:
        folders: dict[Path, list[DuplicateFile]] = defaultdict(list)
        for file in self.files:
            folders[file.path.parent].append(file)
        return dict(folders)


@dataclass(frozen=True, slots=True)
class ScanIssue:
    path: Path
    stage: str
    message: str


@dataclass(frozen=True, slots=True)
class ScanRoot:
    path: Path
    recursive: bool
    directory_id: tuple[int, int]
    mount: int


@dataclass(frozen=True, slots=True)
class ScanFilters:
    include_hidden: bool = False
    excluded_directories: tuple[Path, ...] = ()
    right_excluded_directories: tuple[Path, ...] | None = None

    def exclusions_for(self, side: str) -> tuple[Path, ...]:
        if side == "right" and self.right_excluded_directories is not None:
            return self.right_excluded_directories
        return self.excluded_directories


@dataclass(frozen=True, slots=True)
class ScanProgress:
    stage: str
    completed: int
    total: int | None
    unit: str
    path: Path | None
    elapsed: float
    remaining: float | None


@dataclass(frozen=True, slots=True)
class FolderComparison:
    differences: tuple[tuple[Path, str], ...]
    errors: tuple[ScanIssue, ...]
    file_counts: tuple[int, int]
    shared_file_paths: int
    matching_files: int

    @property
    def identical(self) -> bool:
        return not (self.differences or self.errors)


@dataclass(frozen=True, slots=True)
class ScanResult:
    algorithm: str
    mode: str
    groups: tuple[DuplicateGroup, ...]
    errors: tuple[ScanIssue, ...]
    directories: tuple[DuplicateDirectory, ...] = ()
    roots: tuple[ScanRoot, ...] = ()
    filters: ScanFilters = ScanFilters()
    exact_filename: bool = False
    file_counts: tuple[int, ...] = ()
    checksum: bool = True
    match_size: bool = False

    def side_of(self, path: Path) -> str:
        if self.mode != "cross-directory":
            return "folder"
        first, second = self.roots
        if path.is_relative_to(second.path) and (
            not path.is_relative_to(first.path) or second.path.is_relative_to(first.path)
        ):
            return "right"
        return "left"

    def with_exclusions(self, excluded: set[Path] | ScanFilters) -> "ScanResult":
        """Narrow a completed scan using its recorded paths and identities."""
        requested = excluded if isinstance(excluded, ScanFilters) else replace(
            self.filters, excluded_directories=tuple(sorted(excluded)),
        )
        sides = ("left", "right") if self.mode == "cross-directory" else ("folder",)
        added = {side: set(requested.exclusions_for(side)).difference(self.filters.exclusions_for(side))
                 for side in sides}
        if not any(added.values()):
            return self

        def included(path: Path, side: str) -> bool:
            excluded_on_side = added[side]
            return path not in excluded_on_side and excluded_on_side.isdisjoint(path.parents)

        groups = []
        for group in self.groups:
            files = tuple(file for file in group.files if included(file.path, file.side))
            if len(files) == len(group.files):
                groups.append(group)
                continue
            copies = len({file.file_id for file in files})
            if copies >= 2 and (self.mode != "cross-directory" or len({file.side for file in files}) == 2):
                size = group.size
                if size is None:
                    sizes = {group.size_of(file) for file in files}
                    size = next(iter(sizes)) if len(sizes) == 1 else None
                groups.append(replace(group, size=size, files=files, independent_copies=copies))

        # A whole-folder operation also covers its descendants, including empty subfolders.
        ancestors = {side: {parent for folder in paths for parent in folder.parents}
                     for side, paths in added.items()}
        eligible = {}
        for directory in self.directories:
            side = self.side_of(directory.path)
            if directory.path not in ancestors[side] and included(directory.path, side):
                eligible[directory.path] = directory
        directories = self.directories
        if len(eligible) < len(directories):
            matching = defaultdict(list)
            for entry in eligible.values():
                matching[entry.digest].append(entry.path)

            ids = {file.path: file.file_id for group in self.groups for file in group.files}
            partners = dict(independent_folder_pairs(matching.values(), ids, self.side_of))
            directories = tuple(replace(entry, counterpart=partners[path]) for path, entry in eligible.items()
                                if path in partners)

        filters = replace(
            self.filters,
            excluded_directories=tuple(sorted(set(self.filters.excluded_directories).union(added[sides[0]]))),
        )
        if self.mode == "cross-directory" and requested.right_excluded_directories is not None:
            filters = replace(filters, right_excluded_directories=tuple(sorted(
                set(self.filters.exclusions_for("right")).union(added["right"]),
            )))
        return replace(self, groups=tuple(groups), directories=directories, filters=filters,
                       errors=tuple(issue for issue in self.errors if included(issue.path, self.side_of(issue.path))))


@dataclass(frozen=True, slots=True)
class _Root:
    path: Path
    fd: int
    side: str
    recursive: bool


@dataclass(frozen=True, slots=True)
class _FileState:
    file_id: tuple[int, int]
    size: int
    modified_ns: int
    changed_ns: int
    link_count: int

    @classmethod
    def from_stat(cls, info: os.stat_result) -> "_FileState":
        return cls(identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


@dataclass(frozen=True, slots=True)
class _Candidate:
    root: _Root
    parts: tuple[str, ...]
    parent_id: tuple[int, int]
    parent_mount: int
    state: _FileState
    allocated_bytes: int

    @property
    def path(self) -> Path:
        return self.root.path.joinpath(*self.parts)

    def as_duplicate(self) -> DuplicateFile:
        device, inode = self.state.file_id
        return DuplicateFile(
            self.path, self.root.side, self.state.modified_ns, device, inode, self.state.link_count,
            self.state.changed_ns, self.parent_id, self.parent_mount, self.allocated_bytes, self.state.size,
        )


def _error_message(exc: OSError | ScanError) -> str:
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return str(exc)


def _select_root(stack: ExitStack, path: str | Path, side: str, recursive: bool) -> _Root:
    absolute = _absolute_path(path)
    try:
        fd = stack.enter_context(open_root(absolute))
    except OSError as exc:
        raise ScanError(f"Cannot open scan folder {str(absolute)!r}: {_error_message(exc)}") from exc
    return _Root(normalized_path(absolute), fd, side, recursive)


def _check_root(root: _Root) -> None:
    try:
        with open_root(root.path) as fd:
            if identity(stat_handle(fd)) == identity(stat_handle(root.fd)) and mount_id(fd) == mount_id(root.fd):
                return
    except OSError as exc:
        raise ScanError(f"Scan folder became unavailable: {str(root.path)!r}") from exc
    raise ScanError(f"Scan folder was replaced: {str(root.path)!r}")


def _overlap(first: _Root, second: _Root) -> ScanError:
    return ScanError(f"Scan folders overlap: {str(first.path)!r} and {str(second.path)!r}")


def _absolute_path(path: str | Path) -> Path:
    absolute = Path(path).expanduser().absolute()
    return Path(absolute.anchor, *absolute.parts[1:]) if os.name == "nt" else Path("/", *absolute.parts[1:])


def normalized_path(path: str | Path) -> Path:
    return Path(os.path.normpath(_absolute_path(path)))


def _enumerate(
    root: _Root,
    visited: dict[tuple[int, int], tuple[_Root, Path]],
    errors: list[ScanIssue],
    coverage: dict[Path, DirectoryCoverage],
    excluded: set[Path],
    include_hidden: bool,
    check_cancelled: Callable[[], None],
    on_folder: Callable[[Path], None],
    *,
    directory_versions: dict[Path, tuple[_FileState, int]] | None = None,
    links: dict[Path, str] | None = None,
) -> Iterator[_Candidate]:
    pending = [((), identity(stat_handle(root.fd)))]
    while pending:
        check_cancelled()
        parts, directory_id = pending.pop()
        path = root.path.joinpath(*parts)
        on_folder(path)
        directory = coverage.setdefault(path, DirectoryCoverage(complete=root.recursive, side=root.side))
        if directory_id in visited:
            previous_root, previous_path = visited[directory_id]
            if previous_root is not root:
                raise _overlap(previous_root, root)
            directory.complete = False
            coverage[previous_path].complete = False
            errors.append(ScanIssue(path, "enumeration", "Skipped an already visited directory alias"))
            continue
        try:
            with open_directory(root.fd, parts) as directory_fd:
                before = stat_handle(directory_fd)
                parent_mount = mount_id(directory_fd)
                if identity(before) != directory_id:
                    raise ScanError("Directory changed during enumeration")
                visited[directory_id] = root, path
                with directory_entries(directory_fd) as entries:
                    for entry in entries:
                        check_cancelled()
                        if ((not include_hidden and entry.name.startswith("."))
                                or (excluded and path / entry.name in excluded)):
                            directory.complete = False
                            continue
                        entry_parts = (*parts, entry.name)
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError as exc:
                            directory.complete = False
                            errors.append(ScanIssue(
                                path / entry.name, "enumeration", _error_message(exc)
                            ))
                            continue
                        if not include_hidden and getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN:
                            directory.complete = False
                            continue
                        if stat.S_ISREG(info.st_mode):
                            directory.file_count += 1
                            directory.logical_bytes += info.st_size
                            if info.st_dev != before.st_dev:
                                directory.complete = False
                            yield _Candidate(
                                root, entry_parts, directory_id, parent_mount, _FileState.from_stat(info),
                                info.st_blocks * 512,
                            )
                        elif root.recursive and stat.S_ISDIR(info.st_mode):
                            if info.st_dev != before.st_dev:
                                coverage[path / entry.name] = DirectoryCoverage(complete=False, side=root.side)
                            pending.append((entry_parts, identity(info)))
                        else:
                            directory.complete = False
                            if links is not None:
                                name = path / entry.name
                                if stat.S_ISLNK(info.st_mode):
                                    try:
                                        links[name] = read_link(directory_fd, entry.name)
                                    except OSError as exc:
                                        errors.append(ScanIssue(name, "enumeration", _error_message(exc)))
                                else:
                                    errors.append(ScanIssue(name, "enumeration", "Unsupported entry type"))
                after = stat_handle(directory_fd)
                if (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
                    raise ScanError("Directory changed during enumeration")
                if directory_versions is not None:
                    directory_versions[path] = _FileState.from_stat(after), parent_mount
        except (OSError, ScanError) as exc:
            directory.complete = False
            errors.append(ScanIssue(path, "enumeration", _error_message(exc)))


def _check_file(candidate: _Candidate, info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or _FileState.from_stat(info) != candidate.state:
        raise ScanError("File changed during the scan")


def _hash_candidate(
    candidate: _Candidate, new_hasher: HasherFactory, check_cancelled: Callable[[], None],
    on_chunk: Callable[[_Candidate, int], None] | None, *, sample: bool = False,
) -> str | ScanIssue:
    parent = candidate.parts[:-1]
    name = candidate.parts[-1]
    try:
        with open_directory(candidate.root.fd, parent) as directory_fd:
            if identity(stat_handle(directory_fd)) != candidate.parent_id or mount_id(directory_fd) != candidate.parent_mount:
                raise ScanError("Containing directory changed during the scan")
            # Pin the object and check its type before opening it for reading.
            with open_entry(directory_fd, name, read=True) as path_fd:
                _check_file(candidate, stat_handle(path_fd))
                with open_stream(path_fd) as stream:
                    _check_file(candidate, stat_stream(stream))
                    if sample:
                        digest = sample_digest(stream, candidate.state.size, new_hasher)
                    elif on_chunk is None:
                        digest = digest_stream(stream, candidate.state.size, new_hasher, check_cancelled)
                    else:
                        digest = digest_stream(stream, candidate.state.size, new_hasher, check_cancelled,
                                               lambda size: on_chunk(candidate, size))
                    _check_file(candidate, stat_stream(stream))
        with open_directory(candidate.root.fd, parent) as directory_fd:
            if identity(stat_handle(directory_fd)) != candidate.parent_id or mount_id(directory_fd) != candidate.parent_mount:
                raise ScanError("Containing directory changed during the scan")
            _check_file(candidate, stat_entry(directory_fd, name))
    except (OSError, ScanError) as exc:
        return ScanIssue(candidate.path, "hashing", _error_message(exc))
    return digest


def _hash_candidates(
    candidates: Iterator[_Candidate], new_hasher: HasherFactory, workers: int,
    check_cancelled: Callable[[], None],
    on_chunk: Callable[[_Candidate, int], None] | None, *, sample: bool = False,
) -> Iterator[tuple[_Candidate, str | ScanIssue]]:
    def hash_one(candidate: _Candidate) -> tuple[_Candidate, str | ScanIssue]:
        check_cancelled()
        return candidate, _hash_candidate(candidate, new_hasher, check_cancelled, on_chunk, sample=sample)

    if workers == 1:
        yield from map(hash_one, candidates)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while batch := list(islice(candidates, workers * 2)):
            yield from pool.map(hash_one, batch)


def _can_match(files: list[_Candidate], cross_directory: bool) -> bool:
    if len(files) < 2:
        return False
    first = files[0]
    if not any(file.state.file_id != first.state.file_id for file in files):
        return False
    return not cross_directory or any(file.root is not first.root for file in files)


def scan(
    left: str | Path,
    right: str | Path | None = None,
    *,
    recursive_left: bool = True,
    recursive_right: bool = True,
    algorithm: str = "blake3",
    exact_filename: bool = False,
    checksum: bool = True,
    match_size: bool = False,
    workers: int = 1,
    cancelled: Callable[[], bool] | None = None,
    progress: Callable[[ScanProgress], None] | None = None,
    filters: ScanFilters = ScanFilters(),
) -> ScanResult:
    """Return matching files and per-path errors for one or two Linux folders."""
    if workers < 1:
        raise ValueError("workers must be at least one")
    if not checksum and not exact_filename:
        raise ScanError("Enable full-checksum matching or require identical filenames.")
    new_hasher = hasher_for(algorithm) if checksum else None
    errors: list[ScanIssue] = []
    cross_directory = right is not None
    buckets: dict[tuple[int, str, str | None], list[_Candidate]] = defaultdict(list)
    coverage: dict[Path, DirectoryCoverage] = {}
    file_counts = []
    excluded = {normalized_path(folder) for folder in filters.excluded_directories}
    right_excluded = excluded if filters.right_excluded_directories is None else {
        normalized_path(folder) for folder in filters.right_excluded_directories
    }
    started = stage_started = monotonic()
    previous_stage = ""
    last_report = 0.0
    last_completed = 0

    def report(stage: str, done: int, total: int | None, unit: str, path: Path | None = None) -> None:
        nonlocal previous_stage, stage_started, last_report, last_completed
        if progress is None:
            return
        now = monotonic()
        if stage != previous_stage:
            previous_stage, stage_started = stage, now
        elif now - last_report < 0.15 and (total is None or done < total or done == last_completed):
            return
        last_report, last_completed = now, done
        duration = now - stage_started
        remaining = None
        if total is not None and 0 < done < total and duration >= 5:
            remaining = (total - done) * duration / done
        progress(ScanProgress(stage, done, total, unit, path, now - started, remaining))

    def check_cancelled() -> None:
        if cancelled is not None and cancelled():
            raise ScanCancelled()

    def candidate_key(file: _Candidate) -> tuple[int, str]:
        size = file.state.size if checksum or match_size else 0
        return size, file.parts[-1] if exact_filename else ""

    with ExitStack() as stack:
        first = _select_root(stack, left, "left" if cross_directory else "folder", recursive_left)
        roots = [first]
        if right is not None:
            second = _select_root(stack, right, "right", recursive_right)
            if first.path == second.path or identity(stat_handle(first.fd)) == identity(stat_handle(second.fd)):
                raise _overlap(first, second)
            roots.append(second)

        scan_roots = tuple(
            ScanRoot(root.path, root.recursive, identity(stat_handle(root.fd)), mount_id(root.fd))
            for root in roots
        )
        exclusions = {root.side: right_excluded if root.side == "right" else excluded for root in roots}
        for root in roots:
            if any(root.path.is_relative_to(folder) for folder in exclusions[root.side]):
                raise ScanError(f"The scan root is excluded: {str(root.path)!r}")
        if right is not None:
            for outer, inner in ((first, second), (second, first)):
                if not outer.recursive or not inner.path.is_relative_to(outer.path):
                    continue
                if any(inner.path.is_relative_to(folder) for folder in exclusions[outer.side]):
                    continue
                if not filters.include_hidden and any(part.startswith(".") for part in
                                                      inner.path.relative_to(outer.path).parts):
                    continue
                raise ScanError(
                    f"Scan folders overlap. Exclude {str(inner.path)!r} from the subfolders of {str(outer.path)!r}."
                )
        active_exclusions = {root.side: {folder for folder in exclusions[root.side]
                                       if folder.is_relative_to(root.path)} for root in roots}
        visited: dict[tuple[int, int], tuple[_Root, Path]] = {}
        found = 0

        def on_folder(path: Path) -> None:
            report("Reading folders", found, None, "files found", path)

        for root in roots:
            previous_count = found
            for file in _enumerate(root, visited, errors, coverage, active_exclusions[root.side], filters.include_hidden,
                                   check_cancelled, on_folder):
                # Enumeration still counts empty entries when checking whole-folder coverage.
                if file.state.size > 0:
                    buckets[(*candidate_key(file), None)].append(file)
                found += 1
                if found % 64 == 0:
                    on_folder(file.path.parent)
            file_counts.append(found - previous_count)

        if new_hasher is not None:
            eligible = []
            large = []
            report("Finding candidates", 0, len(buckets), "size groups")
            for index, ((size, _, _), files) in enumerate(buckets.items(), 1):
                check_cancelled()
                if _can_match(files, cross_directory):
                    if size >= 1024 * 1024:
                        large.extend(files)
                    else:
                        eligible.extend(files)
                report("Finding candidates", index, len(buckets), "size groups")
            buckets.clear()

            if large:
                samples = defaultdict(list)
                report("Sampling large files", 0, len(large), "files")
                for index, (file, result) in enumerate(_hash_candidates(
                    iter(large), new_hasher, workers, check_cancelled, None, sample=True,
                ), 1):
                    if isinstance(result, ScanIssue):
                        errors.append(result)
                    else:
                        samples[(*candidate_key(file), result)].append(file)
                    report("Sampling large files", index, len(large), "files", file.path)
                for files in samples.values():
                    if _can_match(files, cross_directory):
                        eligible.extend(files)
                samples.clear()
                large.clear()

            # Start with substantial sequential reads so many tiny files don't distort the byte-rate ETA.
            eligible.sort(key=lambda file: -file.state.size)
            total_bytes = sum(file.state.size for file in eligible)
            total_files = len(eligible)
            hashed_files = hashed_bytes = 0
            progress_lock = Lock()

            def report_hash(path: Path | None) -> None:
                if total_bytes:
                    report("Hashing files", hashed_bytes, total_bytes, "bytes read", path)
                else:
                    report("Hashing files", hashed_files, total_files, "files", path)

            def on_chunk(candidate: _Candidate, size: int) -> None:
                nonlocal hashed_bytes
                with progress_lock:
                    hashed_bytes += size
                    report_hash(candidate.path)

            report_hash(None)
            for file, result in _hash_candidates(
                iter(eligible), new_hasher, workers, check_cancelled, on_chunk if progress is not None else None,
            ):
                with progress_lock:
                    hashed_files += 1
                    report_hash(file.path)
                if isinstance(result, ScanIssue):
                    errors.append(result)
                else:
                    buckets[(*candidate_key(file), result)].append(file)

        for root in roots:
            _check_root(root)

    groups = []
    report("Grouping matches", 0, len(buckets), "groups")
    for index, ((key_size, _, digest), files) in enumerate(sorted(buckets.items()), 1):
        check_cancelled()
        if _can_match(files, cross_directory):
            ordered = sorted(files, key=lambda file: (file.root.side, file.parts))
            size = key_size or None
            if size is None:
                sizes = {file.state.size for file in files}
                size = next(iter(sizes)) if len(sizes) == 1 else None
            groups.append(DuplicateGroup(
                size,
                digest,
                len({file.state.file_id for file in files}),
                tuple(file.as_duplicate() for file in ordered),
            ))
        report("Grouping matches", index, len(buckets), "groups")
    mode = "cross-directory" if cross_directory else "single-directory"
    groups = tuple(groups)
    directories = ()
    if checksum:
        report("Checking folder candidates", 0, None, "folders")
        directories = find_duplicate_directories(coverage, groups, check_cancelled)
    check_cancelled()
    if cross_directory and filters.right_excluded_directories is not None:
        scan_filters = ScanFilters(filters.include_hidden, tuple(sorted(active_exclusions["left"])),
                                   tuple(sorted(active_exclusions["right"])))
    else:
        scan_filters = ScanFilters(filters.include_hidden, tuple(sorted(set().union(*active_exclusions.values()))))
    return ScanResult(algorithm, mode, groups, tuple(errors), directories, scan_roots, scan_filters,
                      exact_filename, tuple(file_counts), checksum, match_size)


def compare_folders(
    first: str | Path,
    second: str | Path,
    *,
    cancelled: Callable[[], bool] | None = None,
    progress: Callable[[str, int, int], None] | None = None,
) -> FolderComparison:
    """Compare complete directory trees by relative path, type and SHA-256 contents."""
    differences = []
    errors: list[ScanIssue] = []
    new_hasher = hasher_for("sha256")

    def check_cancelled() -> None:
        if cancelled is not None and cancelled():
            raise ScanCancelled()

    def inventory(root: _Root):
        coverage: dict[Path, DirectoryCoverage] = {}
        versions: dict[Path, tuple[_FileState, int]] = {}
        links: dict[Path, str] = {}
        start = len(errors)
        files = {Path(*file.parts): file for file in _enumerate(
            root, {}, errors, coverage, set(), True, check_cancelled, lambda path: None,
            directory_versions=versions, links=links,
        )}
        unreadable = {issue.path.relative_to(root.path) for issue in errors[start:]}
        entries = {path.relative_to(root.path): ("folder", None) for path in coverage}
        entries.update({path.relative_to(root.path): ("symlink", target) for path, target in links.items()})
        entries.update({path: ("file", file) for path, file in files.items()})
        return entries, len(files), versions, unreadable

    with ExitStack() as stack:
        left = _select_root(stack, first, "left", True)
        right = _select_root(stack, second, "right", True)
        if progress:
            progress("Reading first folder…", 0, 0)
        left_entries, left_count, left_versions, left_unreadable = inventory(left)
        if progress:
            progress("Reading second folder…", 0, 0)
        right_entries, right_count, right_versions, right_unreadable = inventory(right)

        paths = sorted(left_entries.keys() | right_entries.keys())
        bytes_total = sum(
            2 * file.state.size for path, (kind, file) in left_entries.items()
            if kind == "file" and path in right_entries and right_entries[path][0] == "file"
            and file.state.size == right_entries[path][1].state.size
        )
        bytes_read = 0
        shared_file_paths = matching_files = 0
        last_report = monotonic()
        if progress:
            progress("Comparing paths and SHA-256 checksums…", 0, bytes_total)

        def on_chunk(_file: _Candidate, size: int) -> None:
            nonlocal bytes_read, last_report
            bytes_read += size
            now = monotonic()
            if progress and now - last_report >= 0.15:
                progress("Comparing paths and SHA-256 checksums…", bytes_read, bytes_total)
                last_report = now

        for path in paths:
            check_cancelled()
            left_kind, left_value = left_entries.get(path, (None, None))
            right_kind, right_value = right_entries.get(path, (None, None))
            if left_kind is None or right_kind is None:
                unreadable = left_unreadable if left_kind is None else right_unreadable
                if path not in unreadable and unreadable.isdisjoint(path.parents):
                    side = "second" if left_kind is None else "first"
                    differences.append((path, f"Only in {side} folder"))
            elif left_kind != right_kind:
                differences.append((path, f"Different types ({left_kind} and {right_kind})"))
            elif left_kind == "symlink" and left_value != right_value:
                differences.append((path, "Different symlink targets"))
            elif left_kind == "file":
                shared_file_paths += 1
                if left_value.state.size != right_value.state.size:
                    differences.append((path, "Different file sizes"))
                    continue
                digests = [_hash_candidate(file, new_hasher, check_cancelled, on_chunk)
                           for file in (left_value, right_value)]
                failed = [digest for digest in digests if isinstance(digest, ScanIssue)]
                if failed:
                    errors.extend(failed)
                elif digests[0] != digests[1]:
                    differences.append((path, "Different file contents"))
                else:
                    matching_files += 1

        if progress:
            progress("Checking for folder changes…", 0, 0)
        for root, versions, entries in ((left, left_versions, left_entries),
                                        (right, right_versions, right_entries)):
            files_by_parent: dict[Path, list[_Candidate]] = defaultdict(list)
            if not differences and not errors:
                for kind, file in entries.values():
                    if kind == "file":
                        files_by_parent[file.path.parent].append(file)
            for path, original in versions.items():
                check_cancelled()
                try:
                    with open_directory(root.fd, path.relative_to(root.path).parts) as fd:
                        if (_FileState.from_stat(stat_handle(fd)), mount_id(fd)) != original:
                            raise ScanError("Directory changed during comparison")
                        for file in files_by_parent.get(path, ()):
                            check_cancelled()
                            try:
                                _check_file(file, stat_entry(fd, file.parts[-1]))
                            except (OSError, ScanError) as exc:
                                errors.append(ScanIssue(file.path, "verification", _error_message(exc)))
                except (OSError, ScanError) as exc:
                    errors.append(ScanIssue(path, "verification", _error_message(exc)))
            _check_root(root)

    return FolderComparison(tuple(differences), tuple(errors), (left_count, right_count),
                            shared_file_paths, matching_files)
