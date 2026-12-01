"""Match complete directory trees by relative paths and full file digests."""

from __future__ import annotations

import hashlib
import os
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .scanner import DuplicateGroup


@dataclass(frozen=True, slots=True)
class DuplicateDirectory:
    path: Path
    file_count: int
    logical_bytes: int
    counterpart: Path
    subfolder_count: int
    digest: str


@dataclass(slots=True)
class DirectoryCoverage:
    complete: bool = True
    file_count: int = 0
    logical_bytes: int = 0
    side: str = "folder"


@dataclass(frozen=True, slots=True)
class _Tree:
    digest: bytes
    files: int
    logical_bytes: int
    subfolders: int


def file_record(name: str, digest: str, size: int) -> tuple[str, bytes, bytes]:
    return name, b"F", bytes.fromhex(digest) + size.to_bytes(8, "big")


def directory_digest(entries: Iterable[tuple[str, bytes, bytes]]) -> bytes:
    digest = hashlib.sha256()
    for name, kind, content in sorted(entries):
        raw = os.fsencode(name)
        digest.update(kind)
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
        digest.update(content)
    return digest.digest()


def find_duplicate_directories(
    coverage: dict[Path, DirectoryCoverage], groups: tuple[DuplicateGroup, ...],
    check_cancelled: Callable[[], None],
) -> tuple[DuplicateDirectory, ...]:
    records: dict[Path, list[tuple[str, bytes, bytes]]] = defaultdict(list)
    children: dict[Path, list[tuple[Path, _Tree]]] = defaultdict(list)
    files = {}
    for group in groups:
        check_cancelled()
        for file in group.files:
            files[file.path] = file.file_id
            records[file.path.parent].append(file_record(file.path.name, group.digest, group.size))

    matching: dict[bytes, list[Path]] = defaultdict(list)
    trees = {}
    for path in sorted(coverage, key=lambda path: len(path.parts), reverse=True):
        check_cancelled()
        directory = coverage[path]
        entries = records.pop(path, [])
        below = children.pop(path, [])
        parent = coverage.get(path.parent) if path.parent != path else None
        if parent is not None and parent.side != directory.side:
            parent = None
        if not directory.complete or len(entries) != directory.file_count:
            if parent is not None:
                parent.complete = False
            continue

        entries.extend((child.name, b"D", tree.digest) for child, tree in below)
        tree = _Tree(
            directory_digest(entries),
            directory.file_count + sum(tree.files for _, tree in below),
            directory.logical_bytes + sum(tree.logical_bytes for _, tree in below),
            sum(tree.subfolders + 1 for _, tree in below),
        )
        if parent is not None:
            children[path.parent].append((path, tree))
        if tree.files:
            matching[tree.digest].append(path)
            trees[path] = tree

    results = []
    for folder, other in independent_folder_pairs(matching.values(), files, lambda path: coverage[path].side,
                                                   check_cancelled):
        tree = trees[folder]
        results.append(DuplicateDirectory(folder, tree.files, tree.logical_bytes, other,
                                          tree.subfolders, tree.digest.hex()))
    return tuple(sorted(results, key=lambda directory: directory.path))


def independent_folder_pairs(
    matching: Iterable[list[Path]], files: dict[Path, tuple[int, int]], side_of: Callable[[Path], str],
    check_cancelled: Callable[[], None] | None = None,
) -> Iterator[tuple[Path, Path]]:
    """Pick an independent counterpart for each tree from its content-signature group."""

    paths = sorted(files)

    def identities(folder: Path) -> list[tuple[Path, tuple[int, int]]]:
        result = []
        for index in range(bisect_left(paths, folder), len(paths)):
            file = paths[index]
            if not file.is_relative_to(folder):
                break
            result.append((file.relative_to(folder), files[file]))
        return result

    for matches in matching:
        if len(matches) < 2:
            continue
        matches.sort()
        for folder in matches:
            if check_cancelled is not None:
                check_cancelled()
            side = side_of(folder)
            targets = identities(folder)
            for other in matches:
                if folder == other or (side != "folder" and side == side_of(other)):
                    continue
                if targets and all((other / relative) in files and files[other / relative] != file_id
                                   for relative, file_id in targets):
                    yield folder, other
                    break
