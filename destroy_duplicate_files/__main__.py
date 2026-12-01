"""Command-line entry point for scanning without a desktop session."""

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from .hashing import ALGORITHMS
from .scanner import ScanFilters, ScanResult, scan


def _print_result(result: ScanResult) -> None:
    print(f"Duplicate groups: {len(result.groups)} ({result.algorithm})")
    for group in result.groups:
        print(f"\n{group.size:,} bytes per file, {group.independent_copies} independent copies")
        print(f"{result.algorithm}: {group.digest}")
        for folder, files in group.by_folder().items():
            side = f"{files[0].side}: " if result.mode == "cross-directory" else ""
            print(f"  {side}{str(folder)!r}")
            for file in files:
                link = f" [hardlink {file.device}:{file.inode}]" if file.link_count > 1 else ""
                print(f"    {file.path.name!r}{link}")
    print(f"\nFolders with an identical tree: {len(result.directories)}")
    if result.directories:
        print("Each pair has matching paths, subfolders, and full file contents.")
    for directory in result.directories:
        print(f"  {str(directory.path)!r} ↔ {str(directory.counterpart)!r} "
              f"({directory.file_count:,} files, {directory.subfolder_count:,} subfolders, "
              f"{directory.logical_bytes:,} bytes)")
    for error in result.errors:
        print(f"{error.stage}: {str(error.path)!r}: {error.message}", file=sys.stderr)


def _json_path(value: object) -> str:
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Cannot serialize {type(value).__name__}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find duplicate files without deleting anything.")
    parser.add_argument("left", type=Path, help="first folder to scan")
    parser.add_argument("right", nargs="?", type=Path, help="second folder for cross-directory matching")
    parser.add_argument("--algorithm", choices=ALGORITHMS, default="blake3")
    parser.add_argument("--exact-filename", action="store_true", help="also require matching filenames")
    parser.add_argument("--include-hidden", action="store_true", help="scan files and folders beginning with a dot")
    parser.add_argument("--exclude", action="append", type=Path, default=[], metavar="DIRECTORY",
                        help="skip a directory on both sides (repeat to skip more)")
    parser.add_argument("--exclude-left", action="append", type=Path, default=[], metavar="DIRECTORY",
                        help="skip a directory in the first scan folder only")
    parser.add_argument("--exclude-right", action="append", type=Path, default=[], metavar="DIRECTORY",
                        help="skip a directory in the second scan folder only")
    parser.add_argument("--no-recursive", "--no-recursive-left", dest="recursive_left",
                        action="store_false", help="scan only the top level of the first folder")
    parser.add_argument("--no-recursive-right", dest="recursive_right", action="store_false",
                        help="scan only the top level of the second folder")
    parser.add_argument("--workers", type=int, default=1, help="parallel hashing workers (default: 1)")
    parser.add_argument("--json", action="store_true", help="output groups and scan errors as JSON")
    args = parser.parse_args(argv)

    if args.right is None and not args.recursive_right:
        parser.error("--no-recursive-right requires a second folder")
    if args.right is None and args.exclude_right:
        parser.error("--exclude-right requires a second folder")
    right_excluded = tuple(args.exclude + args.exclude_right) if args.exclude_left or args.exclude_right else None
    try:
        result = scan(
            args.left,
            args.right,
            recursive_left=args.recursive_left,
            recursive_right=args.recursive_right,
            algorithm=args.algorithm,
            exact_filename=args.exact_filename,
            workers=args.workers,
            filters=ScanFilters(args.include_hidden, tuple(args.exclude + args.exclude_left), right_excluded),
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        print("Scan interrupted.", file=sys.stderr)
        return 130

    if args.json:
        print(json.dumps(asdict(result), default=_json_path, indent=2))
    else:
        _print_result(result)
    return int(bool(result.errors))


if __name__ == "__main__":
    raise SystemExit(main())
