"""Start the source checkout from Ubuntu's app menu."""

import fcntl
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import venv
from pathlib import Path


PROJECT = Path(__file__).resolve().parent
ENVIRONMENT = PROJECT / ".venv"
PYTHON = ENVIRONMENT / "bin/python"
APPLICATION = ENVIRONMENT / "bin/destroy-duplicate-files"


def _run_setup(*arguments: str | Path, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        [PYTHON, *arguments],
        cwd=PROJECT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=check,
    )


def _ensure_pip() -> None:
    if _run_setup("-m", "pip", "--version", check=False).returncode == 0:
        return
    if _run_setup("-m", "ensurepip", "--default-pip", check=False).returncode == 0:
        return

    # Ubuntu can create a venv even when its separately packaged ensurepip is absent.
    with tempfile.TemporaryDirectory() as directory:
        bootstrap = Path(directory) / "get-pip.py"
        url = "https://bootstrap.pypa.io/get-pip.py"
        with urllib.request.urlopen(url, timeout=30) as source, bootstrap.open("wb") as target:
            shutil.copyfileobj(source, target)
        _run_setup(bootstrap, "--no-input", "--disable-pip-version-check")


def _prepare(zenity: str | None) -> None:
    fingerprint = hashlib.sha256((PROJECT / "pyproject.toml").read_bytes()).hexdigest()
    stamp = ENVIRONMENT / "desktop-project.sha256"
    ENVIRONMENT.mkdir(exist_ok=True)
    with (ENVIRONMENT / "desktop-setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if APPLICATION.is_file() and stamp.is_file() and stamp.read_text() == fingerprint:
            return

        progress = None
        if zenity:
            progress = subprocess.Popen([
                zenity, "--progress", "--pulsate", "--no-cancel",
                "--title=Destroy Duplicate Files", "--text=Preparing the desktop app…",
            ], stdin=subprocess.PIPE)
        try:
            if not PYTHON.is_file():
                venv.EnvBuilder(with_pip=False, symlinks=True).create(ENVIRONMENT)
            _ensure_pip()
            _run_setup(
                "-m", "pip", "install", "--no-input", "--disable-pip-version-check", "-e", ".[desktop]"
            )
            stamp.write_text(fingerprint)
        finally:
            if progress is not None:
                progress.terminate()
                progress.communicate()


def main() -> int:
    zenity = shutil.which("zenity") if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") else None
    try:
        _prepare(zenity)
        os.chdir(PROJECT)
        folders = sys.argv[1:] or [str(Path.home())]
        os.execv(APPLICATION, [APPLICATION, "--", *folders])
    except (OSError, subprocess.SubprocessError) as exc:
        details = exc.output if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        message = f"Could not start Destroy Duplicate Files.\n\n{details[-2000:].strip()}"
        if zenity:
            subprocess.run([zenity, "--error", "--no-markup", f"--text={message}"], check=False)
        else:
            print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
