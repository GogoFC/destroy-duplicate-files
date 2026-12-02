# Destroy Duplicate Files

Vibe coded using Codex.

Find, compare, and remove duplicate files and folders.

## Install on Ubuntu 26.04 LTS

[Download the .deb](https://github.com/GogoFC/destroy-duplicate-files/releases/download/v0.1.6/destroy-duplicate-files_0.1.6-1_all.deb)

```sh
sudo apt install ./destroy-duplicate-files_0.1.6-1_all.deb
```

## Windows x64

[Download the installer](https://github.com/GogoFC/destroy-duplicate-files/releases/download/v0.1.6/DestroyDuplicateFilesSetup-x64.exe) or [download the standalone .exe](https://github.com/GogoFC/destroy-duplicate-files/releases/download/v0.1.6/DestroyDuplicateFiles-Standalone-x64.exe).

[All versions](https://github.com/GogoFC/destroy-duplicate-files/releases/latest#versions)

## Features

- Duplicate files appear side by side in left and right panes. In a two-folder comparison, each folder gets its own pane.
- The Ubuntu app includes a [Web UI](#web-ui-on-ubuntu) for scanning and reviewing duplicates in a browser.

![Scan results showing duplicate files side by side](docs/images/duplicate-results.png)

## Desktop app

Choose a folder and click **Scan**. Enable **Compare two folders** to compare locations. **Choose subfolders** narrows the scan.

Use **Select all** above a pane to mark its copies, then **Delete selected** to review them before confirming. The **Duplicate folders** tab shows matching folder trees.

## Web UI on Ubuntu

Version 0.1.6 requires two extra Ubuntu packages for the Web UI.

```sh
sudo apt install python3-flask python3-waitress
destroy-duplicate-files --web
```

You can also use **Web UI → Enable Web UI** in the desktop app. Open `http://127.0.0.1:8765/` and enter the displayed credentials.

For a server with the Ubuntu package installed, run this from your computer and use the same browser address.

```sh
ssh -tt -L 127.0.0.1:8765:127.0.0.1:8765 user@server destroy-duplicate-files --web
```

Close the app or terminal session to stop the Web UI.

## Run from the checkout

```sh
sudo apt install python3 python3-venv
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[desktop]'
.venv/bin/destroy-duplicate-files
```

Use `'.[desktop,web]'` for both interfaces or `'.[web]'` for browser-only use with `--web`.

## Terminal scanner

The terminal scanner runs without a desktop session. It lists duplicate groups with file paths and checksums, leaving all files in place. By default it scans subfolders, skips hidden and empty files, and matches file contents using BLAKE3.

```sh
# Scan a single folder
destroy-duplicate-files-scan /path/to/folder

# Find duplicates shared by two folders
destroy-duplicate-files-scan /path/to/first /path/to/second
```

Run `destroy-duplicate-files-scan --help` for options such as folder exclusions, SHA-256, and JSON output.

## Build and test

Both platforms build from `main`. [Windows build instructions](packaging/windows/README.md)

```sh
sudo apt install build-essential debhelper dh-python pybuild-plugin-pyproject \
  python3-all python3-setuptools python3-blake3 python3-pyside6.qttest
dpkg-buildpackage -us -uc -b
.venv/bin/python -m unittest discover -s tests -v
```

The `.deb` is written one directory above the checkout.

[Project specification](destroy-duplicate-files-spec.md) · [ISC license](LICENSE)
