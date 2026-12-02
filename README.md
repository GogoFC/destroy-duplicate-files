# Destroy Duplicate Files

Vibe coded using Codex.

Destroy Duplicate Files finds duplicate files and whole-folder candidates. Scan in the terminal or review and remove duplicates in the desktop app. The project requirements are in [destroy-duplicate-files-spec.md](destroy-duplicate-files-spec.md).

![Scan results showing duplicate files side by side](docs/images/duplicate-results.png)

## Install on Ubuntu 26.04 LTS

Download the `.deb` from [GitHub Releases](https://github.com/GogoFC/destroy-duplicate-files/releases/latest) or [build it below](#build-the-deb). From the folder containing the package, run:

```sh
sudo apt install ./destroy-duplicate-files_0.1.6-1_all.deb
```

Use the downloaded filename. APT installs Python, BLAKE3 and PySide6 as needed from Ubuntu's package archive. Enable Ubuntu's Universe repository for BLAKE3 and PySide6. Open **Destroy Duplicate Files** from the app menu or run `destroy-duplicate-files` from a terminal. The read-only `destroy-duplicate-files-scan "$HOME"` command works on a machine without a display session.

To upgrade, close the app and run the same install command with the newer file. APT replaces the earlier `duplicate-finder` package if it is installed. To uninstall, run `sudo apt remove destroy-duplicate-files`. Use `dpkg-deb -c FILE.deb` to see what the package contains or `dpkg -L destroy-duplicate-files` to list installed files.

## Install on Windows x64

Download either executable from [Versions and downloads](https://github.com/GogoFC/destroy-duplicate-files/releases/latest#versions).

- **DestroyDuplicateFiles-Standalone-x64.exe** opens the app directly.
- **DestroyDuplicateFilesSetup-x64.exe** installs the app for your Windows account and adds **Destroy Duplicate Files** to the Start menu and Installed Apps.

The Windows app scans local NTFS drives and supports verified permanent deletion. It skips reparse points, such as junctions, and keeps files with alternate NTFS data streams. The deletion journal is in `%LOCALAPPDATA%\Destroy Duplicate Files\deletions.jsonl`.

## Run from the checkout

Open a terminal in the project directory on Linux. On Ubuntu, install Python and venv support once:

```sh
sudo apt install python3 python3-venv
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[desktop]'
.venv/bin/destroy-duplicate-files
```

Keep a separate `.venv` on each machine. Rerun the editable install after updating an older checkout to create the renamed commands. For later updates, rerun it when dependencies change.

## Optional browser interface on Ubuntu

From the checkout, install the browser dependencies and run the Web UI in the foreground.

```sh
.venv/bin/python -m pip install -e '.[web]'
.venv/bin/destroy-duplicate-files --web
```

In the desktop app, choose **Web UI → Enable Web UI**. For a build from source with both interfaces, install `'.[desktop,web]'`. With the Ubuntu package, install the browser dependencies alongside it.

```sh
sudo apt install ./destroy-duplicate-files_0.1.6-1_all.deb python3-flask python3-waitress
```

Open `http://127.0.0.1:8765/` and enter the username and password shown by the app. The browser interface scans one or two folders on the machine that runs the app.

For a remote checkout, start the foreground process in an SSH session with a terminal and a local port forward.

```sh
ssh -tt -L 127.0.0.1:8765:127.0.0.1:8765 user@server \
  'cd /path/to/checkout && exec .venv/bin/destroy-duplicate-files --web'
```

Use the same browser address on your computer. Press Ctrl+C or close the SSH terminal to stop it. When started from the desktop menu, disable the toggle or close the app to stop it.

## Terminal scanner

For terminal-only use from the checkout, use `.venv/bin/python -m pip install -e .` after creating the virtual environment. Scan one folder, such as your home directory:

```sh
.venv/bin/destroy-duplicate-files-scan "$HOME"
```

The scanner skips zero-byte files and groups nonempty files by size. For candidates of 1 MiB or larger, it compares 32 KiB at each end first. Only a full file hash can confirm a match. Results distinguish individual paths from independent copies when hardlinks are present. The terminal also accepts a second folder for matching only across the two inputs.

- BLAKE3 is the default. Pass `--algorithm sha256` to use SHA-256. SHA-256 can also run directly from the checkout with `python3 -m destroy_duplicate_files --algorithm sha256 PATH` without installing the project.
- Scans recurse by default. Use `--no-recursive` or `--no-recursive-left` for the first folder and `--no-recursive-right` for the second.
- Files and folders beginning with a dot are skipped by default. Use `--include-hidden` to include them. Pass `--exclude "$HOME/Downloads"` to skip a directory and its contents. Repeat `--exclude` for more paths.
- Use `--exact-filename` to require matching names, `--workers N` to parallelize hashing, and `--json` for machine-readable output.
- Exit status `0` means the scan completed. Status `1` means some paths had errors and results may be incomplete. Status `2` indicates a scan could not run to completion. Ctrl+C returns `130`.

The scanner skips symlinks and nonregular entries. Select roots using paths that contain no symlink components. It streams file contents and holds the file index in memory. Results reflect when files were read, and files can change after the scan.

## Desktop review

Choose **Appearance → Light**, **Dark**, or **System**. The app remembers your choice. **System** follows your desktop's light or dark setting.

Choose a folder and click **Scan** to find duplicates within it. To compare two folders, check **Compare two folders**, choose both roots, and click **Scan**. Each root has its own **Include subfolders** checkbox. Two-folder scans report matches present in both roots.

You can compare a parent folder with a subfolder if you exclude that subfolder from the parent scan. Each side has its own exclusions. In the terminal, use `--exclude-left` or `--exclude-right` for a side-specific exclusion.

For a read-only check of two complete trees, open **Duplicate folders → Check identical folders**. It compares relative paths, empty folders and full SHA-256 file checksums, including hidden entries and zero-byte files. On Linux it also checks symlink targets. The summary shows file counts for both folders, shared relative file paths and how many of those have matching contents.

Click **Rescan** or press **F5** to scan the current folders again. **Clear scan** clears results, folder paths and subfolder exclusions so you can choose a new folder.

Click **Choose subfolders** beside either scan root to open its checklist. Use **Select all** or **Deselect all** above the list, or uncheck individual folders to skip their contents. **Deselect all** still includes files directly in the scan root. Changes apply immediately. Click **Done** to close the window. After a scan, unchecking a folder immediately updates file matches and folder pairs. Rechecking it restores matches from that scan. Click **Rescan** to include a folder that was skipped during the scan. Use **Exclude nested folder** to add a deeper path to the same checklist. Enable **Include hidden files and folders** to scan dot-prefixed entries such as `.config` and `.local`.

Open **Match criteria…** to change the next scan. **File contents** enables checksum matching and lets you choose BLAKE3 (the default) or SHA-256. **Filename and size** lets you require the same filename, including case and extension. Turn checksum matching off to scan by filename, with an optional same-size requirement. Filename scans skip reading file contents and let you browse and open results. Deletion and duplicate folder detection require a checksum scan. The main window shows the next scan mode, and the dialog shows the mode used for the displayed results.

**All locations** uses one column per selected folder in two-folder mode. Extra copies appear below each other within their own side of the match. Each side has a results filter for its own folders and subfolders. If both filters are set, a group must match both. In a single-folder scan, all copies appear in adjacent columns and you can scroll right for more. Largest groups appear first. Use **Any copy count** to choose an exact number or show groups with three or more independent copies. Hover over a file for its full path. Select a file to highlight all its copies and show the full-content hash in the status bar.

Double-click the copy you want to inspect or select it and click **Open file**. The file’s right-click menu also opens its containing folder. The checkbox marks a file for deletion review.

- Each group shows the size per file. **Sort by** can order groups by file size or estimated space savings. The footer shows potential savings in the displayed groups and the estimate for your checked files.
- **Duplicates by folder** ranks scan folders and their subfolders by duplicate-file count or total file data. The bars show each folder’s share of the current view. Click a triangle to expand its subfolders in place, or use **Show matching files** to review the duplicates for that folder.
- In a two-folder scan, click **Select all** above the side you want to clean up. In a single-folder scan, select the first or second result column directly, or use **Select extra copies** across the current view. All bulk actions respect the folder and copy-count filters. Each group keeps an independent copy. Click **Delete selected** to review the marked files. **Operation log** reports the file data removed and estimates space freed from allocated blocks when the last hardlink is removed.
- **Duplicate folders** shows two identical trees side by side. Each cell shows the differing path components above the full path to that folder. Hover over a long path to read it in full. Double-click a pair or click **Open folders** to browse the matched directories. To remove a whole tree, select its path and click **Delete selected folder** above the table. The review shows the folder to delete and the folder to keep, followed by the files inside the folder being deleted.
- The app verifies the planned operation before showing the confirmation. Cancelling the review leaves the files in place. Confirming rechecks each file and its preserved copy before permanently deleting the selected path. The app then rescans and shows the results in **Operation log**. The persistent journal is in `duplicate-finder/deletions.jsonl` under `$XDG_STATE_HOME` or `~/.local/state`.
- Scan progress shows discovered files during folder reading. Large-file sampling shows how many files it has checked. Full hashing shows the bytes read and an estimate for that stage once it has run for five seconds.

A folder pair must have the same relative filenames, the same subfolders including empty ones, and matching full file hashes. The folder names at the top of the two trees can differ. Trees containing a skipped entry, including a zero-byte file, are omitted from whole-folder deletion candidates. In a one-folder scan, select the common parent to compare a whole folder against a copy next to it.

## Build the deb

Both platforms build from `main`. See the [Windows build instructions](packaging/windows/README.md) for the installer and standalone executable.

Build the `.deb` on Ubuntu 26.04 LTS with Universe enabled.

```sh
sudo apt install build-essential debhelper dh-python pybuild-plugin-pyproject \
  python3-all python3-setuptools python3-blake3 python3-pyside6.qttest
dpkg-buildpackage -us -uc -b
```

The binary build runs the tests and writes the `.deb` one directory above the checkout. The package uses Ubuntu's Python and Qt components and is tested on amd64. For a new release, add an entry with a higher version to `debian/changelog` and attach the resulting `.deb` to the tagged GitHub release.

## Test

```sh
.venv/bin/python -m unittest discover -s tests -v
```

The tests create their files in temporary directories. Desktop tests run with Qt's offscreen platform when the desktop extra is installed.

## License

[ISC](LICENSE).
