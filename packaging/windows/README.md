# Build the Windows executables

GitHub Actions builds and tests both executables from `main`.

Run these commands from the project root on Windows x64 with Python 3.12 and Inno Setup installed. Pass the path to your copy of the Inno Setup compiler.

```powershell
python -m pip install ".[desktop]" pyinstaller pillow
pwsh -File packaging/windows/build.ps1 -Compiler 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'
```

The installer and standalone executable are written to `dist/`. The installer registers a per-user Start menu shortcut and uninstall entry.

To rebuild either executable with modified Qt libraries, install compatible replacement PySide6 Essentials and Shiboken wheels in the same Python environment before running the build script. Qt, PySide6, and Shiboken are distributed under LGPLv3. The build collects their license notices and upstream source locations in the archive alongside the executables.
