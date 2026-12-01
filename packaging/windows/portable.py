"""Add licensing information and zip the native PyInstaller bundle."""

import sys
from importlib.metadata import distribution
from pathlib import Path
from shutil import copy2, make_archive
from urllib.request import urlretrieve

from PySide6.QtCore import qVersion

bundle = Path("dist/DestroyDuplicateFiles")
copy2("LICENSE", bundle / "LICENSE.txt")
licenses = bundle / "licenses"
licenses.mkdir(exist_ok=True)
for license_name in ("lgpl-3.0", "gpl-3.0"):
    urlretrieve(f"https://www.gnu.org/licenses/{license_name}.txt", licenses / f"{license_name}.txt")
copy2(Path(sys.base_prefix) / "LICENSE.txt", licenses / "Python.txt")

blake3 = distribution("blake3")
for path in blake3.files:
    if path.name.startswith("LICENSE"):
        copy2(path.locate(), licenses / f"blake3-{path.name}")

qt_version = qVersion()
qt_series = qt_version.rsplit(".", 1)[0]
pyside_version = distribution("PySide6-Essentials").version
(bundle / "THIRD-PARTY-NOTICES.txt").write_text(
    f"""Destroy Duplicate Files uses Qt {qt_version}, PySide6 and Shiboken {pyside_version}
under the GNU Lesser General Public License, version 3. See the licenses folder.

The Qt and Qt for Python libraries are dynamically linked and can be replaced
with compatible builds in the _internal directory. You may modify and debug
those libraries, including by reverse engineering as permitted by the LGPL.

Corresponding source locations
Qt: https://download.qt.io/official_releases/qt/{qt_series}/{qt_version}/
Qt for Python: https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v{pyside_version}

BLAKE3 Python bindings {blake3.version}: https://github.com/oconnor663/blake3-py
Python: https://www.python.org/downloads/source/
""",
    encoding="utf-8",
)
make_archive("dist/destroy-duplicate-files-windows-x64", "zip", bundle.parent, bundle.name)
