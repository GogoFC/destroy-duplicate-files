import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from destroy_duplicate_files.deletion import DeletionError, estimate_reclaimable_bytes, plan_deletion, run_deletion
from destroy_duplicate_files.hashing import digest_stream
from destroy_duplicate_files.scanner import scan


class DeletionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "scan"
        self.state = Path(temporary.name) / "state"
        environment = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state)})
        environment.start()
        self.addCleanup(environment.stop)

    def file(self, relative, contents=b"identical content"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        return path

    def test_filename_matches_cannot_be_used_to_plan_deletion(self):
        target = self.file("copies/report.txt", b"alpha")
        preserved = self.file("originals/report.txt", b"bravo")
        result = scan(self.root, checksum=False, exact_filename=True, match_size=True)
        self.assertEqual(len(result.groups), 1)
        with self.assertRaisesRegex(DeletionError, "full-checksum matching"):
            plan_deletion(result, {target})
        self.assertTrue(target.exists())
        self.assertTrue(preserved.exists())

    def test_whole_folder_deletion_refuses_a_filesystem_root(self):
        self.file("copies/report.txt")
        self.file("originals/report.txt")
        result = scan(self.root)
        with self.assertRaisesRegex(DeletionError, "filesystem root"):
            plan_deletion(result, set(), folder=Path(self.root.anchor))

    def test_verification_is_read_only_and_confirmed_deletion_rehashes_both_files(self):
        target = self.file("copies/duplicate")
        preserved = self.file("originals/original")
        unmatched = self.file("copies/unique", b"only exists once")
        result = scan(self.root, algorithm="sha256")
        with self.assertRaises(DeletionError):
            plan_deletion(result, {target, preserved})
        with self.assertRaises(DeletionError):
            plan_deletion(result, {target, unmatched})
        plan = plan_deletion(result, {target})
        review = run_deletion(plan)
        self.assertEqual(review.outcomes[0].status, "verified")
        self.assertEqual(review.outcomes[0].keeper, preserved)
        self.assertTrue(target.exists())
        self.assertFalse(self.state.exists())
        with patch("destroy_duplicate_files.deletion.digest_stream", wraps=digest_stream) as hashes:
            outcome = run_deletion(plan, approved=review).outcomes[0]
        self.assertEqual(hashes.call_count, 2)
        self.assertEqual(outcome.status, "deleted")
        self.assertFalse(target.exists())
        self.assertEqual(preserved.read_bytes(), b"identical content")
        self.assertTrue(unmatched.exists())
        directory = "Destroy Duplicate Files" if os.name == "nt" else "duplicate-finder"
        journal = (self.state / directory / "deletions.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(line)["status"] for line in journal], ["pending", "deleted"])

    def test_changed_preserved_file_after_review_leaves_target_in_place(self):
        target = self.file("copies/duplicate")
        preserved = self.file("originals/original")
        plan = plan_deletion(scan(self.root), {target})
        review = run_deletion(plan)
        preserved.write_bytes(b"no longer the same")
        actual = run_deletion(plan, approved=review)
        self.assertEqual(actual.outcomes[0].status, "skipped")
        self.assertTrue(target.exists())

    @unittest.skipIf(os.name == "nt", "Windows symlinks require special privileges")
    def test_replaced_target_symlink_is_skipped(self):
        target = self.file("copies/duplicate")
        preserved = self.file("originals/original")
        plan = plan_deletion(scan(self.root), {target})
        review = run_deletion(plan)
        target.unlink()
        target.symlink_to(preserved)
        actual = run_deletion(plan, approved=review)
        self.assertEqual(actual.outcomes[0].status, "skipped")
        self.assertTrue(target.is_symlink())
        self.assertTrue(preserved.exists())

    def test_whole_folder_removes_checked_tree_with_hardlinks_and_keeps_other_tree(self):
        target = self.file("Copies/first")
        alias = target.with_name("hardlink")
        os.link(target, alias)
        nested = self.file("Copies/nested/file", b"second content")
        empty = target.parent / "empty"
        empty.mkdir()
        preserved = self.file("Original/first")
        os.link(preserved, preserved.with_name("hardlink"))
        second = self.file("Original/nested/file", b"second content")
        (preserved.parent / "empty").mkdir()
        result = scan(self.root)
        allocated = sum(file.allocated_bytes for group in result.groups for file in group.files
                        if file.path in (target, nested))
        plan = plan_deletion(result, set(), folder=target.parent)
        review = run_deletion(plan)
        self.assertEqual({entry.path for entry in review.folders}, {target.parent, empty, nested.parent})
        self.assertTrue(all(item.status == "verified" for item in review.outcomes))
        actual = run_deletion(plan, approved=review)
        self.assertTrue(all(item.status == "deleted" for item in actual.outcomes), actual)
        if os.name != "nt":
            self.assertEqual(sum(item.estimated_freed_bytes for item in actual.outcomes), allocated)
        self.assertFalse(target.parent.exists())
        self.assertTrue(preserved.exists())
        self.assertTrue(second.exists())

    @unittest.skipIf(os.name == "nt", "Windows requires an explicit sparse-file attribute")
    def test_space_estimates_use_allocated_blocks_and_count_only_the_last_hardlink(self):
        target = self.file("Copies/sparse", b"")
        size = 1024 * 1024
        os.truncate(target, size)
        alias = target.with_name("alias")
        os.link(target, alias)
        self.file("Keep/dense", b"\0" * size)
        group, = scan(self.root).groups
        selected = [file for file in group.files if file.path in {target, alias}]
        self.assertEqual(estimate_reclaimable_bytes(selected[:1]), 0)
        self.assertEqual(estimate_reclaimable_bytes(selected), target.stat().st_blocks * 512)
        self.assertLess(estimate_reclaimable_bytes(selected), size)

    def test_new_entry_in_a_folder_after_review_prevents_any_deletion(self):
        target = self.file("Copies/duplicate")
        preserved = self.file("Original/duplicate")
        plan = plan_deletion(scan(self.root), set(), folder=target.parent)
        review = run_deletion(plan)
        new = self.file("Copies/after-scan", b"new content")
        with self.assertRaisesRegex(DeletionError, "Unexpected entry"):
            run_deletion(plan, approved=review)
        self.assertTrue(target.exists())
        self.assertTrue(new.exists())
        self.assertTrue(preserved.exists())

    def test_cancelled_work_preserves_files(self):
        target = self.file("copies/duplicate")
        self.file("originals/original")
        plan = plan_deletion(scan(self.root), {target})
        review = run_deletion(plan)
        actual = run_deletion(plan, approved=review, cancelled=lambda: True)
        self.assertEqual(actual.outcomes[0].status, "cancelled")
        self.assertTrue(target.exists())

    def test_change_to_preserved_tree_structure_after_review_blocks_folder_removal(self):
        target = self.file("Copies/duplicate")
        counterpart = self.file("Original/duplicate")
        plan = plan_deletion(scan(self.root), set(), folder=target.parent)
        review = run_deletion(plan)
        (counterpart.parent / "new empty folder").mkdir()
        with self.assertRaisesRegex(DeletionError, "directory structure changed"):
            run_deletion(plan, approved=review)
        self.assertTrue(target.exists())
        self.assertTrue(counterpart.exists())
