"""The Python traceback of a crash, appended to `~/.pyql3/crash.log` (`BUGS.md` R97).

A segfault inside Qt ends the process with no Python traceback, and the bundle opened from Finder
has no terminal to print one on. The crash report macOS writes shows only native frames;
`faulthandler` adds the Python ones, which say what QuickLook 3 was doing. Each launch first
writes a line with its time, version and process ID, the ID a macOS crash report gives as
"Process: QuickLook3 [<pid>]", so a traceback can be matched with its report.
"""
import datetime
import faulthandler
import os

DEFAULT_PATH = "~/.pyql3/crash.log"

_log = None     # held open for faulthandler, which writes to its file descriptor


def enable_crash_log(path=DEFAULT_PATH):
    """Have `faulthandler` append the traceback of a crash to `path`.

    Returns the path, or None when it cannot be opened, and the launch goes on without a log.
    """
    global _log
    import pyql3

    path = os.path.expanduser(path)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        log = open(path, "a", encoding="utf-8")
    except OSError:
        return None
    started = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    log.write(f"{started} QuickLook 3 {pyql3.__version__} started, pid {os.getpid()}\n")
    log.flush()     # faulthandler writes past Python's buffer
    faulthandler.enable(file=log, all_threads=True)
    _log = log
    return path
