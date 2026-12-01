import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from destroy_duplicate_files.deletion import plan_deletion, run_deletion
from destroy_duplicate_files.scanner import ScanError, scan


@unittest.skipUnless(os.name == "nt", "Requires Windows NTFS")
class WindowsFilesystemTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "scan"
        self.root.mkdir()
        state = patch.dict(os.environ, {"XDG_STATE_HOME": str(Path(temporary.name) / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.target = self.root / "first"
        self.keeper = self.root / "second"
        for path in (self.target, self.keeper):
            path.write_bytes(b"identical content")

    def test_junction_is_not_followed(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        (outside / "first").write_bytes(self.target.read_bytes())
        junction = self.root / "junction"
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
                       capture_output=True, check=True)
        group, = scan(self.root).groups
        self.assertEqual({file.path for file in group.files}, {self.target, self.keeper})
        with self.assertRaisesRegex(ScanError, "Cannot open scan folder"):
            scan(junction)

    def test_target_with_an_alternate_data_stream_is_kept(self):
        stream = Path(f"{self.target}:notes")
        stream.write_bytes(b"extra content")
        plan = plan_deletion(scan(self.root), {self.target})
        outcome, = run_deletion(plan).outcomes
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("alternate NTFS data stream", outcome.detail)
        self.assertEqual(stream.read_bytes(), b"extra content")

    def test_preserved_copy_open_for_writing_blocks_deletion(self):
        plan = plan_deletion(scan(self.root), {self.target})
        approved = run_deletion(plan)
        self.assertEqual(approved.outcomes[0].status, "verified")
        with self.keeper.open("r+b"):
            outcome, = run_deletion(plan, approved=approved).outcomes
        self.assertEqual(outcome.status, "skipped")
        self.assertTrue(self.target.exists())
        self.assertTrue(self.keeper.exists())
