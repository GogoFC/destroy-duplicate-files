"""Collect notices for the Windows setup and standalone downloads."""

import os
import sys
from importlib.metadata import distribution
from pathlib import Path
from shutil import copy2, make_archive

from PySide6.QtCore import qVersion

notices = Path("build/windows-notices")
licenses = notices / "licenses"
licenses.mkdir(parents=True, exist_ok=True)
copy2("LICENSE", notices / "LICENSE.txt")
# Verbatim texts from https://www.gnu.org/licenses/.
bundled_licenses = Path(__file__).with_name("licenses")
for filename in ("lgpl-3.0.txt", "gpl-3.0.txt"):
    copy2(bundled_licenses / filename, licenses / filename)
copy2(Path(sys.base_prefix) / "LICENSE.txt", licenses / "Python.txt")

blake3 = distribution("blake3")
for path in blake3.files:
    if path.name.startswith("LICENSE"):
        copy2(path.locate(), licenses / f"blake3-{path.name}")

qt_version = qVersion()
qt_series = qt_version.rsplit(".", 1)[0]
pyside_version = distribution("PySide6-Essentials").version
source_revision = os.environ.get("GITHUB_SHA", "windows-port")
(notices / "THIRD-PARTY-NOTICES.txt").write_text(
    f"""Destroy Duplicate Files uses Qt {qt_version}, PySide6 and Shiboken {pyside_version}
under the GNU Lesser General Public License, version 3. See the licenses folder.

The installed edition loads Qt and Qt for Python DLLs from the _internal
directory, where they can be replaced with compatible builds. To rebuild the
standalone edition with modified libraries, see packaging/windows/README.md
in the corresponding source. You may modify and debug these libraries,
including by reverse engineering as permitted by the LGPL.

Corresponding source locations
Qt: https://download.qt.io/official_releases/qt/{qt_series}/{qt_version}/
Qt for Python: https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v{pyside_version}

BLAKE3 Python bindings {blake3.version}: https://github.com/oconnor663/blake3-py
Python: https://www.python.org/downloads/source/
Application: https://github.com/GogoFC/destroy-duplicate-files/tree/{source_revision}
""",
    encoding="utf-8",
)
make_archive("dist/destroy-duplicate-files-windows-notices", "zip", notices)
