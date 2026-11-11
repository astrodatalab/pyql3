"""The Python traceback of a crash is kept in `~/.pyql3/crash.log` (`pyql3.services.crash_log`).

A segfault inside Qt ends the process with no Python traceback, and the bundle opened from Finder
has no terminal to print one on; the macOS crash report shows only native frames (`BUGS.md` R97).
"""
import os
import pathlib
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent

# A crash on Windows can open an error-report dialog, which nothing in the suite closes (M22)
crashes_the_child = pytest.mark.skipif(
    sys.platform == "win32", reason="crashes a child process; Windows can stop on a dialog")


def _run(script, **kwargs):
    return subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                          cwd=REPO, timeout=120, **kwargs)


@crashes_the_child
def test_a_segfault_leaves_its_python_traceback_in_the_log(tmp_path):
    log = tmp_path / "crash.log"
    result = _run(
        "import faulthandler, os\n"
        "from pyql3.services.crash_log import enable_crash_log\n"
        f"enable_crash_log({str(log)!r})\n"
        "print(os.getpid(), flush=True)\n"
        "def export_the_spectrum():\n"
        "    faulthandler._sigsegv()\n"
        "export_the_spectrum()\n")

    assert result.returncode != 0, "the child was meant to crash"
    pid = result.stdout.split()[0]
    text = log.read_text(encoding="utf-8")
    # The launch line carries the process ID a macOS crash report gives as "QuickLook3 [<pid>]"
    assert f"pid {pid}" in text
    assert "Segmentation fault" in text
    assert "export_the_spectrum" in text


def test_a_new_launch_keeps_the_traceback_of_the_last_crash(tmp_path):
    """After a crash the user reopens the app before sending anything, so a launch appends."""
    log = tmp_path / "crash.log"
    log.write_text("Fatal Python error: Segmentation fault\n", encoding="utf-8")
    result = _run(
        "from pyql3.services.crash_log import enable_crash_log\n"
        f"enable_crash_log({str(log)!r})\n")

    assert result.returncode == 0, result.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "Fatal Python error: Segmentation fault"
    assert len(lines) == 2 and "started, pid" in lines[1]


def test_the_application_writes_its_crash_log_in_the_settings_directory(tmp_path):
    """`main()` enables the log in `~/.pyql3`, beside `config.json`. Run in a fresh interpreter,
    with the event loop replaced, as `test_the_splash_is_shown_before_the_slow_imports` does."""
    script = (
        "import importlib.util, sys\n"
        "from PySide6 import QtWidgets\n"
        "class App(QtWidgets.QApplication):\n"
        "    def exec(self):\n"
        "        return 0\n"
        "QtWidgets.QApplication = App\n"
        "spec = importlib.util.spec_from_file_location('pyql3_main_script', 'main.py')\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "sys.argv = ['main.py']\n"
        "try:\n"
        "    module.main()\n"
        "except SystemExit:\n"
        "    pass\n"
    )
    # The window reads and writes ~/.pyql3/config.json; keep it in tmp_path on every platform.
    environment = {**os.environ, "QT_QPA_PLATFORM": "offscreen",
                   "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    result = _run(script, env=environment)

    assert result.returncode == 0, result.stderr
    log = tmp_path / ".pyql3" / "crash.log"
    assert log.is_file(), "main() did not open the crash log"
    assert "started, pid" in log.read_text(encoding="utf-8")
