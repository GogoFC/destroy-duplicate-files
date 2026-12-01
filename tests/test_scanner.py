import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from destroy_duplicate_files.filesystem import stat_stream
from destroy_duplicate_files.hashing import digest_stream
from destroy_duplicate_files.scanner import ScanCancelled, ScanError, ScanFilters, compare_folders, scan


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.left = self.root / "left"
        self.right = self.root / "right"
        self.left.mkdir()
        self.right.mkdir()

    def write_file(self, parent, name, contents):
        path = parent / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        return path

    def test_cross_directory_reports_all_matches_and_only_hashes_candidates(self):
        contents = b"cross directory contents"
        matches = [
            self.write_file(self.left, "first.txt", contents),
            self.write_file(self.left, "sub/ü [copy].bin", contents),
            self.write_file(self.right, "different name", contents),
        ]
        leftovers = [
            self.write_file(self.left, "same-side-1", b"only left"),
            self.write_file(self.left, "same-side-2", b"only left"),
            self.write_file(self.right, "unmatched", b"unique"),
        ]
        stats = {file: (file.stat().st_size, file.stat().st_mtime_ns) for file in matches + leftovers}
        with patch("destroy_duplicate_files.scanner.digest_stream", wraps=digest_stream) as hasher:
            result = scan(self.left, self.right, algorithm="sha256", workers=2)

        self.assertEqual(hasher.call_count, 3)
        self.assertEqual(result.errors, ())
        group, = result.groups
        self.assertEqual(group.digest, hashlib.sha256(contents).hexdigest())
        self.assertEqual(group.independent_copies, 3)
        self.assertEqual([file.path for file in group.files], matches)
        self.assertEqual([file.side for file in group.files], ["left", "left", "right"])
        self.assertEqual(stats, {
            file: (file.stat().st_size, file.stat().st_mtime_ns) for file in matches + leftovers
        })

    def test_size_match_with_different_contents_is_not_a_duplicate(self):
        self.write_file(self.left, "name", b"abc")
        self.write_file(self.right, "name", b"abd")
        self.assertEqual(scan(self.left, self.right, algorithm="sha256").groups, ())

    def test_filename_scans_skip_hashing_and_can_require_size(self):
        first = self.write_file(self.left, "report.txt", b"abc")
        second = self.write_file(self.right, "report.txt", b"xyz")
        mixed = self.write_file(self.right, "sub/report.txt", b"different length")
        self.write_file(self.right, "REPORT.txt", b"abc")
        self.write_file(self.left, "empty.txt", b"")
        self.write_file(self.right, "empty.txt", b"")
        progress = []
        with patch("destroy_duplicate_files.scanner._hash_candidates") as hash_candidates:
            result = scan(self.left, self.right, checksum=False, exact_filename=True, progress=progress.append)
            same_size = scan(self.left, self.right, checksum=False, exact_filename=True, match_size=True)
        hash_candidates.assert_not_called()
        self.assertNotIn("Hashing files", {item.stage for item in progress})
        self.assertEqual(result.directories, ())
        group, = result.groups
        self.assertIsNone(group.digest)
        self.assertIsNone(group.size)
        self.assertEqual([file.path for file in group.files], [first, second, mixed])
        narrowed_group, = result.with_exclusions({mixed.parent}).groups
        sized_group, = same_size.groups
        self.assertEqual(narrowed_group, sized_group)
        self.assertEqual(sized_group.size, 3)
        self.assertIsNone(sized_group.digest)

    def test_empty_files_are_skipped_regardless_of_name_and_count_for_folder_coverage(self):
        for folder in (self.left, self.right):
            self.write_file(folder, "marker", b"")
            self.write_file(folder, "sub/match", b"abc")
        self.write_file(self.left, "note.txt", b"")
        self.write_file(self.right, "service.conf.lock", b"")
        for roots in ((self.root,), (self.left, self.right)):
            for exact in (False, True):
                with self.subTest(roots=roots, exact=exact), patch(
                    "destroy_duplicate_files.scanner.digest_stream", wraps=digest_stream
                ) as hasher:
                    result = scan(*roots, exact_filename=exact)
                    self.assertEqual([call.args[1] for call in hasher.call_args_list], [3, 3])
                    group, = result.groups
                    self.assertEqual(group.size, 3)
                    self.assertEqual(result.algorithm, "blake3")
                    self.assertEqual(group.digest, "6437b3ac38465133ffb63b75273a8db548c558465d79db03fd359c6cd5bd9d85")
                    self.assertEqual({d.path for d in result.directories}, {self.left / "sub", self.right / "sub"})

    def test_hash_reads_the_entire_file(self):
        contents = b"a" * (1024 * 1024) + b"last byte differs: A"
        self.write_file(self.left, "first", contents)
        self.write_file(self.right, "copy", contents)
        self.write_file(self.right, "different", contents[:-1] + b"B")
        result = scan(self.left, self.right, algorithm="sha256")
        group, = result.groups
        self.assertEqual(group.digest, hashlib.sha256(contents).hexdigest())
        self.assertEqual(len(group.files), 2)

    def test_large_file_samples_only_reject_mismatches_and_full_hash_checks_middle(self):
        size = 2 * 1024 * 1024
        original = b"a" * size
        self.write_file(self.left, "source", original)
        self.write_file(self.right, "renamed", original)
        self.write_file(self.right, "different end", original[:-1] + b"b")
        self.write_file(self.right, "different middle", original[:size//2] + b"c" + original[size//2 + 1:])
        events = []
        result = scan(self.left, self.right, algorithm="sha256", workers=2, progress=events.append)
        self.assertFalse(result.errors)
        group, = result.groups
        self.assertEqual({file.path.name for file in group.files}, {"source", "renamed"})
        self.assertEqual(group.digest, hashlib.sha256(original).hexdigest())
        self.assertEqual(max(e.completed for e in events if e.stage == "Sampling large files"), 4)
        self.assertEqual(max(e.completed for e in events if e.stage == "Hashing files"), 3 * size)

    def test_progress_reports_discovery_and_actual_hash_bytes(self):
        contents = b"a" * (2 * 1024 * 1024)
        self.write_file(self.left, "first", contents)
        self.write_file(self.right, "copy", contents)
        events = []
        scan(self.left, self.right, algorithm="sha256", workers=2, progress=events.append)
        self.assertEqual(events[0].stage, "Reading folders")
        self.assertIsNone(events[0].total)
        self.assertIsNone(events[0].remaining)
        hashing = [event for event in events if event.stage == "Hashing files"]
        self.assertEqual(hashing[0].completed, 0)
        self.assertEqual(hashing[-1].completed, 2 * len(contents))
        self.assertEqual(hashing[-1].total, 2 * len(contents))

    def test_hash_requires_content_length_to_match_reported_size(self):
        with self.assertRaisesRegex(OSError, "beyond its recorded size"):
            digest_stream(io.BytesIO(b"unexpected contents"), 0, hashlib.sha256)
        with self.assertRaisesRegex(OSError, "before its recorded size"):
            digest_stream(io.BytesIO(b"abc"), 4, hashlib.sha256)

    def test_single_directory_and_exact_filename(self):
        files = [self.write_file(self.left, name, b"same") for name in ("one/a", "two/a", "three/b")]
        result = scan(self.left, algorithm="sha256", exact_filename=True)
        self.assertEqual(result.mode, "single-directory")
        group, = result.groups
        self.assertEqual([file.path for file in group.files], files[:2])

    def test_recursion_can_be_disabled_independently_for_each_side(self):
        self.write_file(self.left, "a", b"first")
        self.write_file(self.right, "nested/a", b"first")
        self.write_file(self.left, "nested/b", b"second")
        self.write_file(self.right, "b", b"second")
        self.assertEqual(len(scan(self.left, self.right, algorithm="sha256").groups), 2)
        for side, expected_size in (("left", 5), ("right", 6)):
            with self.subTest(side=side):
                result = scan(self.left, self.right, algorithm="sha256", **{f"recursive_{side}": False})
                group, = result.groups
                self.assertEqual(group.size, expected_size)

    def test_hardlinks_are_paths_to_one_copy(self):
        first = self.write_file(self.left, "first", b"identical")
        alias = self.right / "alias"
        os.link(first, alias)
        self.assertEqual(scan(self.left, self.right, algorithm="sha256").groups, ())

        independent = self.write_file(self.right, "independent", b"identical")
        group, = scan(self.left, self.right, algorithm="sha256").groups
        self.assertEqual(group.independent_copies, 2)
        self.assertEqual([file.path for file in group.files], [first, alias, independent])
        original, link, copy = group.files
        self.assertEqual((original.device, original.inode), (link.device, link.inode))
        self.assertNotEqual((original.device, original.inode), (copy.device, copy.inode))

    def test_folder_pairs_require_the_same_names_layout_and_full_content(self):
        for folder in (self.left, self.right):
            self.write_file(folder, "video.bin", b"video")
            self.write_file(folder, "notes/readme.txt", b"notes content")
            (folder / "empty").mkdir()
        result = scan(self.root, algorithm="sha256")
        candidates = {folder.path: folder for folder in result.directories}
        self.assertEqual(set(candidates), {self.left, self.left / "notes", self.right, self.right / "notes"})
        first, second = candidates[self.left], candidates[self.right]
        self.assertEqual((first.file_count, first.subfolder_count, first.logical_bytes), (2, 2, 18))
        self.assertEqual(first.counterpart, self.right)
        self.assertEqual(first.digest, second.digest)

        (self.right / "empty").rename(self.right / "other empty")
        self.assertEqual({entry.path for entry in scan(self.root).directories},
                         {self.left / "notes", self.right / "notes"})
        (self.right / "other empty").rename(self.right / "empty")
        (self.right / "notes/readme.txt").rename(self.right / "notes/different-name.txt")
        self.assertFalse(scan(self.root).directories)
        (self.right / "notes/different-name.txt").rename(self.right / "notes/readme.txt")
        (self.right / "notes/readme.txt").write_bytes(b"changed bytes")
        self.assertFalse(scan(self.root).directories)

    def test_folder_pairs_reject_different_file_counts(self):
        self.write_file(self.left, "file", b"identical")
        self.write_file(self.left, "extra", b"identical")
        self.write_file(self.right, "file", b"identical")
        result = scan(self.root)
        self.assertEqual(len(result.groups), 1)
        self.assertFalse(result.directories)

    def test_folder_candidates_require_independent_copies_outside_each_tree(self):
        first = self.write_file(self.left, "first", b"same")
        self.write_file(self.left, "second", b"same")
        os.link(first, self.right / "first")
        self.write_file(self.right, "second", b"same")
        result = scan(self.root, algorithm="sha256")
        self.assertFalse(result.directories)

    def test_folder_candidates_skip_empty_and_incomplete_trees(self):
        empty = self.root / "empty"
        empty.mkdir()
        first = self.write_file(self.left, "file", b"a copy")
        self.write_file(self.right, "file", b"a copy")
        (self.left / "symlink").symlink_to(first)
        self.assertFalse(scan(self.root, algorithm="sha256").directories)

    def test_both_selected_roots_in_cross_directory_mode_can_be_candidates(self):
        self.write_file(self.left, "folder/file", b"shared")
        self.write_file(self.right, "folder/file", b"shared")
        result = scan(self.left, self.right, algorithm="sha256")
        self.assertEqual([candidate.path for candidate in result.directories], [
            self.left, self.left / "folder", self.right, self.right / "folder",
        ])
        flat = scan(self.left, self.right, algorithm="sha256", recursive_right=False)
        self.assertFalse(flat.directories)

    def test_hidden_entries_are_skipped_and_explicit_nested_exclusions_block_folder_deletion(self):
        for folder in (self.left, self.right):
            self.write_file(folder, "visible", b"visible content")
            self.write_file(folder, ".hidden.txt", b"dot file")
            self.write_file(folder, ".local/google-browser/cache", b"browser cache")
            self.write_file(folder, "nested/Skip/cache", b"nested cache")
        filters = ScanFilters(excluded_directories=(self.left / "nested/Skip",))
        result = scan(self.left, self.right, filters=filters)
        self.assertEqual([[file.path.name for file in group.files] for group in result.groups], [["visible", "visible"]])
        self.assertEqual(result.filters, filters)
        self.assertFalse(result.directories)

        hidden = scan(self.left, self.right, filters=ScanFilters(include_hidden=True))
        self.assertIn(self.left, {entry.path for entry in hidden.directories})
        self.assertTrue(any(file.path.name == ".hidden.txt" for group in hidden.groups for file in group.files))

    def test_live_exclusions_match_fresh_scan_in_both_modes(self):
        for folder in (self.left / "a", self.left / "b", self.right / "c", self.right / "d"):
            self.write_file(folder, "story", b"story text")
            (folder / "empty").mkdir()
        path = self.write_file(self.left / "links", "original", b"different hardlink content")
        (self.left / "links/alias").hardlink_to(path)
        self.write_file(self.right / "c", "independent", b"different hardlink content")
        for roots in ((self.root,), (self.left, self.right)):
            original = scan(*roots, algorithm="sha256")
            for excluded in ({self.left / "a"}, {self.right / "c", self.right / "d"},
                             {self.right / "c", self.left / "a/empty"}):
                with self.subTest(roots=roots, excluded=excluded):
                    fresh = scan(*roots, algorithm="sha256",
                                 filters=ScanFilters(excluded_directories=tuple(sorted(excluded))))
                    self.assertEqual(original.with_exclusions(excluded), replace(fresh, file_counts=original.file_counts))

    def test_exact_folder_check_counts_matches_and_reports_path_and_content_differences(self):
        for folder in (self.left, self.right):
            self.write_file(folder, ".hidden/zero", b"")
            self.write_file(folder, "nested/file", b"same")
            (folder / "empty").mkdir()
            if os.name != "nt":
                (folder / "link").symlink_to("missing-target")
        result = compare_folders(self.left, self.right)
        self.assertTrue(result.identical)
        self.assertEqual(result.file_counts, (2, 2))
        self.assertEqual((result.shared_file_paths, result.matching_files), (2, 2))

        self.write_file(self.right, "nested/file", b"diff")
        self.write_file(self.right, "added", b"same")
        (self.right / "empty").rmdir()
        if os.name != "nt":
            (self.right / "link").unlink()
            (self.right / "link").symlink_to("other-target")
        result = compare_folders(self.left, self.right)
        self.assertFalse(result.identical)
        self.assertFalse(result.errors)
        self.assertEqual(result.file_counts, (2, 3))
        self.assertEqual((result.shared_file_paths, result.matching_files), (2, 1))
        differences = {
            Path("added"): "Only in second folder",
            Path("empty"): "Only in first folder",
            Path("nested/file"): "Different file contents",
        }
        if os.name != "nt":
            differences[Path("link")] = "Different symlink targets"
        self.assertEqual(dict(result.differences), differences)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "Requires POSIX named pipes")
    def test_exact_folder_check_reports_unsupported_entries_and_can_be_cancelled(self):
        for folder in (self.left, self.right):
            os.mkfifo(folder / "pipe")
        result = compare_folders(self.left, self.right)
        self.assertFalse(result.identical)
        self.assertEqual(len(result.errors), 2)
        self.assertEqual(result.file_counts, (0, 0))
        with self.assertRaises(ScanCancelled):
            compare_folders(self.left, self.right, cancelled=lambda: True)

    def test_scan_can_be_cancelled(self):
        with self.assertRaises(ScanCancelled):
            scan(self.root, algorithm="sha256", cancelled=lambda: True)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "Requires POSIX named pipes and symlinks")
    def test_symlinks_and_special_files_are_skipped(self):
        target = self.write_file(self.right, "actual", b"same")
        (self.left / "file-link").symlink_to(target)
        (self.left / "folder-link").symlink_to(self.right, target_is_directory=True)
        (self.left / "loop").symlink_to(self.left, target_is_directory=True)
        os.mkfifo(self.left / "pipe")
        result = scan(self.left, self.right, algorithm="sha256")
        self.assertEqual(result.groups, ())
        self.assertEqual(result.errors, ())
        with self.assertRaisesRegex(ScanError, "Cannot open scan folder"):
            scan(self.left / "folder-link", algorithm="sha256")

    def test_overlapping_roots_are_rejected(self):
        nested = self.left / "nested"
        nested.mkdir()
        paths = (self.left, nested) if os.name == "nt" else (self.left, nested, nested / "..", "/" + str(nested))
        for other in paths:
            with self.subTest(other=other), self.assertRaisesRegex(ScanError, "overlap"):
                scan(self.left, other, algorithm="sha256")

    def test_nested_scan_roots_compare_only_their_effective_scopes(self):
        docs = self.left / "Documents"
        downloads_file = self.write_file(self.left, "Downloads/report", b"shared")
        docs_file = self.write_file(docs, "report", b"shared")
        self.write_file(self.left, "Other/report", b"shared")
        parent_exclusions = (docs, self.left / "Other")
        for roots, filters, expected in (
            ((self.left, docs), ScanFilters(False, parent_exclusions, ()), [downloads_file, docs_file]),
            ((docs, self.left), ScanFilters(False, (), parent_exclusions), [docs_file, downloads_file]),
        ):
            with self.subTest(roots=roots):
                result = scan(*roots, filters=filters)
                self.assertFalse(result.errors)
                group, = result.groups
                self.assertEqual([file.path for file in group.files], expected)
                self.assertEqual([result.side_of(file.path) for file in group.files], ["left", "right"])
                self.assertEqual({entry.path for entry in result.directories}, {docs, downloads_file.parent})
        self.assertFalse(scan(self.left, docs, recursive_left=False).groups)

    def test_nested_root_live_exclusions_apply_only_to_its_side(self):
        docs = self.left / "Documents"
        first = self.write_file(self.left, "Downloads/report", b"shared")
        second = self.write_file(docs, "Archive/report", b"shared")
        outer = (docs,)
        result = scan(self.left, docs, filters=ScanFilters(False, outer, ()))
        self.assertEqual({file.path for file in result.groups[0].files}, {first, second})
        self.assertEqual(result.with_exclusions(ScanFilters(False, (docs, second.parent), ())).groups, result.groups)
        self.assertFalse(result.with_exclusions(ScanFilters(False, outer, (second.parent,))).groups)

    def test_file_modified_during_hash_is_skipped(self):
        first = self.write_file(self.left, "first", b"contents")
        self.write_file(self.right, "copy", b"contents")
        first_inode = first.stat().st_ino

        def modify_after_read(stream, size, new_hasher, check_cancelled):
            digest = digest_stream(stream, size, new_hasher, check_cancelled)
            if stat_stream(stream).st_ino == first_inode:
                first.write_bytes(b"changed length")
            return digest

        with patch("destroy_duplicate_files.scanner.digest_stream", side_effect=modify_after_read):
            result = scan(self.left, self.right, algorithm="sha256")
        self.assertEqual(result.groups, ())
        error, = result.errors
        self.assertEqual((error.path, error.stage), (first, "hashing"))
        self.assertIn("changed", error.message)

    @unittest.skipIf(getattr(os, "geteuid", lambda: 0)() == 0, "Requires unprivileged POSIX permissions")
    def test_permission_errors_keep_other_results(self):
        self.write_file(self.left, "visible", b"duplicate")
        self.write_file(self.right, "visible", b"duplicate")
        hidden = self.left / "inaccessible"
        hidden.mkdir()
        hidden.chmod(0)
        self.addCleanup(hidden.chmod, 0o700)

        result = scan(self.left, self.right, algorithm="sha256")
        self.assertEqual(len(result.groups), 1)
        error, = result.errors
        self.assertEqual((error.path, error.stage), (hidden, "enumeration"))

    def test_cli_json_and_invalid_input(self):
        self.write_file(self.left, "spaces and ü", b"demo")
        self.write_file(self.right, "copy", b"demo")
        command = [sys.executable, "-m", "destroy_duplicate_files", "--algorithm", "sha256", "--json"]
        finished = subprocess.run(
            command + [self.left, self.right], capture_output=True, text=True, check=True
        )
        payload = json.loads(finished.stdout)
        group, = payload["groups"]
        self.assertEqual(group["files"][0]["path"], str(self.left / "spaces and ü"))
        self.assertEqual(payload["errors"], [])
        self.assertEqual(payload["directories"], [])

        rejected = subprocess.run(command + [self.left, self.left], capture_output=True, text=True)
        self.assertEqual(rejected.returncode, 2)
        self.assertIn("overlap", rejected.stderr)


if __name__ == "__main__":
    unittest.main()
