# Destroy Duplicate Files — Codex specification

## Architecture and packaging
- Build a native Ubuntu desktop application using Python 3 and PySide6, compatible with GNOME, Wayland and X11.
- Provide an installable .deb, application icon and desktop launcher. Include dependencies and reproducible build instructions.
- No web server, browser UI, Docker or background service required.
- Separate UI, scanning, hashing, comparison, deletion, caching and platform-specific functionality to permit future Windows support.

## Directory selection and scanning
- Select one root folder to find duplicates within it, or select a left and right folder to compare them. Support editable paths and optional recursive scanning per folder.
- Skip dot-prefixed files and directories by default. Let users uncheck immediate subfolders from the scan controls or add deeper exclusions by path.
- In two-folder mode report only groups present in both roots. Group files by their selected side and their containing folder.
- Accept any accessible filesystem path, including local disks, external disks and existing mounted network shares. Use ordinary filesystem APIs. Do not implement NFS or SMB protocols, connection managers, credentials, automatic mounting or unmounting.
- Reject identical scan folders and overlapping scan scopes after exclusions. Detect filesystem aliases where possible.
- Process regular files only. Do not follow symbolic links by default; avoid loops and special files.

## Duplicate detection
- Skip zero-byte files when finding duplicates. Group nonempty files by size and hash only candidates with matching sizes.
- Support BLAKE3 (default) and SHA-256, using full 256-bit content hashes. Optional partial hashing may eliminate candidates but must never confirm duplicates.
- Match contents regardless of filename, extension, timestamps or relative directory path. Offer an optional additional exact-filename requirement.
- Use streaming reads, bounded memory and configurable concurrency. Avoid excessive parallel I/O on mechanical disks or mounted shares.
- Detect hardlinks and distinguish them from independent copies; do not treat the same underlying filesystem object as an independent preserved copy.
- Display confirmed duplicate groups for checksum scans. Offer a read-only filename scan with optional size matching and no content reads. Label these results as filename matches. File deletion and whole-folder duplicate detection require confirmed checksum matches. Do not display unmatched files or provide unique-file tabs.

## Graphical interface
- Show matching files directly in aligned rows across panes headed by containing-folder paths. Show each file path once per group. Selecting a copy highlights its entire row and shows the content hash used to confirm the match.
- Tabs: All locations, Duplicate folders, Errors, Operation log. Filter results by containing folder from the All locations tab. Show full paths in file and folder tooltips.
- The Duplicate folders tab shows two recursively scanned trees side by side only when their relative file paths, subfolders, and full file hashes match, and every corresponding file is an independent copy. Omit trees with unscanned or unsupported entries. Allow browsing both trees and separately choosing which folder to remove.
- Show full paths, filenames, sizes, modification timestamps and hashes; sortable/resizable columns, search and filtering.
- Provide folder browsing, manual path entry, open file and open containing directory actions.
- Provide scan, pause, resume and cancel controls; individual and bulk selection.
- Provide a Select all button for each side of a two-folder comparison and for the current view of a single-folder scan. Preserve an independent copy for every selected file. Honor the current results filter.
- Display the number of duplicate groups, files and logical bytes. Show logical bytes separately from estimated space recovered.
- Use efficient Qt model/view components and paged or lazy loading for large result sets.

## Protection and deletion
- Protect all files by default. Explicitly choose files or one directory candidate to review for deletion and identify preserved copies outside that selection.
- Disable deletion for protected copies. Prevent selection/deletion of every independent copy in any group.
- Before confirmation, show a preflight summary: exact deletion paths (scrollable), protected location, count, logical size, estimated recoverable space, errors and permanent deletion warning. Offer dry-run validation.
- Immediately before deleting each candidate, confirm an independent preserved copy still exists outside the deletion selection and recompute full content hashes of both files. Never rely on cached hashes for destructive verification. Skip if either file changes, disappears, cannot be read or fails verification.
- Check identity and metadata before and after hashing and immediately before deletion. Use file descriptors and directory-relative operations where supported to minimize path substitution and race conditions. If independent identity or safe deletion cannot be established, skip and report.
- Use direct filesystem deletion via os.unlink() (or equivalent directory-relative unlink). No Trash, recycle bin, copying/downloading files to local temporary storage, or moving files. Remove empty directories only when the user explicitly confirms a whole-folder deletion and only within the verified tree.
- Direct hashing reads file contents across the filesystem; it must not create local copies. Server-side recycle bins, snapshots and other storage policies may still apply.
- Require explicit confirmation. Never silently escalate privileges or retry destructive operations with elevated permissions.
- Stop destructive operations if the protected filesystem becomes unavailable. Prevent concurrent destructive operations against overlapping directories.
- Cancellation prevents new deletion operations from starting; report already completed and in-flight operations accurately.
- Report success only when unlink succeeds; distinguish successful, failed, skipped, cancelled and uncertain outcomes. Refresh results after deletion and invalidate affected cache entries.
- Maintain a persistent deletion journal with individual results, flushed regularly. After interruption/crash require fresh scan or complete revalidation; never automatically resume deletion.
- Show logical bytes deleted separately from estimated physical space recovered. Account for hardlinks, sparse files, compression, deduplication and snapshots where detectable; do not guarantee physical space recovery or undo.

## Permissions and optional elevated access
- Run the GUI as the current desktop user, never as root.
- Provide optional explicitly authorized privilege escalation for local scanning and deletion through PolicyKit (pkexec) and a narrowly scoped privileged helper; package the policy and helper in the .deb.
- The helper must be root-owned, validate all requests independently, enforce protected-directory and file-identity checks, and avoid arbitrary shell commands or unrestricted recursive deletion. Do not trust paths, cached hashes or deletion claims from the unprivileged GUI blindly.
- No passwordless sudo, sudoers modifications, automatic chmod/chown or ACL changes.
- Report permission-denied errors and offer authorized retry, skip or cancel where applicable.
- Check parent directory permissions, sticky-bit restrictions, read-only filesystems and immutable attributes where supported. Do not assume file write permission determines deletion permission.
- Explain that elevated local privileges may not overcome filesystem/server restrictions (including remote permissions and root squashing). Preserve current user's authentication context; do not assume a privileged helper can access user-session mounts.

## Filesystem reliability
- Record filesystem/mount identity at scan start using Linux mount information and revalidate before destructive operations. Check relevant nested mounts as well as selected roots; abort affected operations if a mount disappears, changes, or is replaced by the underlying directory.
- Handle inaccessible, disconnected, stale and slow filesystems, read-only mounts, permission failures and I/O errors. Do not implement protocol-specific network functionality.
- Keep blocking filesystem work off the GUI thread; isolate operations where useful and use bounded timeouts where supported. Some kernel-blocked operations cannot be interrupted immediately; report that limitation rather than promising cancellation.
- Revalidate after system suspend or filesystem reconnection. Never silently continue destructive operations following mount failure.
- Handle bind mounts, aliases, hardlinks, symlink loops and path substitutions conservatively. Support spaces, Unicode, special characters, long paths, and case-sensitive or case-insensitive filesystem behavior. Use filesystem APIs instead of shell command construction.
- Skip unstable files being written or changed during verification. Acknowledge that concurrent external modifications cannot be made completely race-free across all filesystems.

## Progress and responsiveness
- Show separate live stages for enumeration, candidate filtering, hashing, preflight verification, final verification and deletion.
- Display current operation and file, processed/total files and bytes (when known), speed, elapsed time, estimated remaining time, percentage (when calculable), errors, deleted/skipped counts and estimated recovered space.
- Use indeterminate progress when totals cannot yet be known; avoid misleading percentages or ETAs.
- Keep GUI responsive throughout. Support pause/resume for scanning and cancellation for scanning, verification and deletion. Make in-flight operation limitations clear.

## Optional SQLite caching and scalability
- Support optional persistent SQLite hash caching with file path, size, high-resolution modification timestamp, filesystem/file identity and change timestamp where available, algorithm, hash and last scan timestamp.
- Invalidate on relevant metadata or identity changes. Provide disable, clear cache and force complete rescan actions. Cached hashes are an optimization, not proof of current contents for deletion.
- Support millions of files using incremental enumeration, bounded memory, indexed scan records where appropriate, and efficient result models. Use configurable worker counts and I/O concurrency limits.
- Avoid redundant hashing where safe, without weakening final preserved-copy verification.

## Additional features
- Minimum/maximum file size, extension filters, excluded directories and hidden-file scanning options.
- Export duplicate results to CSV and JSON.
- Persistent settings and previously selected folders; light and dark themes.
- Store settings, cache and logs in appropriate XDG directories. Preserve settings during upgrades; never create root-owned user configuration files.
- Provide clear error diagnostics and operation logs.

## Testing and delivery
- Separate scanning, hashing, comparison, deletion, caching, platform integration and GUI modules.
- Automated tests: identical content with different names, different contents with equal sizes, unmatched files ignored and never deleted, nested folders, multiple copies on either side, single-directory preservation, hardlinks, symlinks, aliases, overlapping roots, Unicode/special characters, modified/missing/replaced files, permission-denied scanning and deletion, accepted/rejected privilege escalation, read-only filesystems, disconnected or replaced mounts, I/O interruption during verification, cache invalidation, large datasets and bounded memory, bulk protection, cancellation, crashes and journal recovery.
- Perform destructive tests only in disposable test directories or controlled test environments. Never test deletion against real user files or live production storage.
- Provide README, dependencies, installation and usage instructions, build instructions, reproducible .deb packaging and standard Debian uninstall support.
- Prioritize data integrity and safe deletion over speed. If safe deletion cannot be established, skip and explain why.
