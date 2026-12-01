# Destroy Duplicate Files

- Read `destroy-duplicate-files-spec.md` for product and delivery requirements.
- Keep the scanning, hashing, deletion, filesystem integration, and eventual PySide6 interface separate. Keep the scanner runnable without a desktop session.
- Run the scanner tests with `python -m unittest discover -s tests -v` from the repository root. Use disposable temporary directories for tests that modify or delete files.
- Preserve the spec's file identity and preserved-copy checks when adding destructive operations. Cached hashes may only optimize scanning.
