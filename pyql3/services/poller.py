"""Watch a directory for new FITS and ASDF files and announce them once they are complete.

Why this polls instead of using filesystem notifications
--------------------------------------------------------
`watchdog.observers.Observer` resolves to a *kernel* backend — FSEvents on macOS,
inotify on Linux. Both only report changes made through the local kernel. When the
OSIRIS DRP writes from another host onto an NFS share, the watching client's kernel
never learns anything happened and no event is ever delivered. We therefore use
`PollingObserver`, which diffs directory snapshots and so sees remote writes.

Why a file is not announced the moment it appears
-------------------------------------------------
A file is created before it is written. Loading at first sight yields a truncated
FITS, which astropy rejects (`memmap=False` makes it fail loudly rather than serving
padded garbage). We therefore wait for `(st_size, st_mtime_ns)` to hold steady across
`SETTLE_CHECKS` consecutive samples before announcing.

Note that on NFS this is necessary but *not sufficient*: clients cache file attributes
(`acregmin`/`acregmax`, typically 3-30 s), so a file still growing on the server can
look settled here. Stability decides *when to try*, never *whether the file is good* —
the caller must treat a failed parse as "retry later", not "corrupt". `MainWindow`
does exactly that.

Why only one poller may watch a directory
-----------------------------------------
Each window owns a poller, and several windows are open at once. Two of them watching
the same directory scan it twice and load every new frame twice, so `start_polling`
takes the watch over from whoever holds it (`watcher_of`) instead of adding a second
observer. Auto-loaded frames therefore land in exactly one window: the one that owns
the watch.
"""

import os

from watchdog.events import FileSystemEventHandler
from watchdog.observers.polling import PollingObserver
from PySide6.QtCore import QObject, QTimer, Signal

from pyql3.core.file_types import is_asdf_path

#: Seconds between directory scans and between settle checks.
DEFAULT_POLL_INTERVAL = 2.0

#: Consecutive unchanged (size, mtime) samples before a file counts as settled.
SETTLE_CHECKS = 2

#: While a batch is still arriving we hold back rather than displaying frames that
#: would be replaced moments later. This caps how long that hold can last, so a
#: directory under continuous write still shows something.
MAX_HOLD_TICKS = 8

FITS_SUFFIXES = (".fits", ".fit", ".fts", ".fits.gz", ".fit.gz", ".fts.gz")

#: Canonical directory path -> the one `DirectoryPoller` watching it. See `watcher_of`.
_watches = {}


def _watch_key(path):
    """Canonical form of a directory path, so two spellings of one directory collide.

    `normcase` is what makes this hold on Windows, where the filesystem is case-insensitive
    and the separator can be written either way: `C:/Data/OSIRIS` and `c:\\data\\osiris` are
    one directory, and without folding them together each would get its own poller over it --
    exactly the double-scan-and-double-load this key exists to prevent. It is a no-op on
    POSIX, where the two spellings really are different directories.
    """
    return os.path.normcase(
        os.path.realpath(os.path.abspath(os.path.expanduser(path))))


def watcher_of(path):
    """The poller already watching `path`, or None. Compares canonical paths.

    A directory is watched by at most one poller per process, and this is how a caller
    finds out who holds a watch before taking it over. Two windows watching one
    directory would each run a `PollingObserver` over it, doubling the scan traffic on
    a share whose scan cost already grows with the number of files in the directory,
    and would then *both* load every new frame -- the same cube read twice, displayed
    twice, and two "could not be read" dialogs when a frame is still arriving.
    """
    return _watches.get(_watch_key(path))


def is_fits_path(path):
    """True for FITS filenames, including the compressed forms.

    `os.path.splitext` is deliberately not used: it returns ``.gz`` for
    ``frame.fits.gz`` and would drop compressed cubes on the floor.

    Hidden files are excluded. `FitsReader.save()` writes a temp file named
    `.pyql3_save_*.fits` (or `.pyql3_save_*.fits.gz` for a gzip target) into the same
    directory as the file being saved, so saving into a watched directory
    would otherwise offer our own half-written temp file to the poller as if it were
    a new frame. No legitimate instrument product is a dotfile.
    """
    name = os.path.basename(path)
    if name.startswith('.'):
        return False
    return name.lower().endswith(FITS_SUFFIXES)


def is_image_path(path):
    """True for a file the viewer opens by name: a FITS file (`is_fits_path`) or an ASDF
    file. This is the test for what a watched directory announces; `is_fits_path` stays the
    test for a name FITS can be saved under."""
    return is_fits_path(path) or is_asdf_path(path)


class FITSFileHandler(FileSystemEventHandler):
    """Feeds candidate paths to the poller. Runs on the observer's thread."""

    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def _consider(self, path, is_directory):
        if not is_directory and is_image_path(path):
            self.callback(path)

    def on_created(self, event):
        self._consider(event.src_path, event.is_directory)

    def on_modified(self, event):
        # Required for the slow-write case: the file is created empty and only
        # becomes loadable later. Without this, a file that is still being written
        # when it is first seen would never be revisited.
        self._consider(event.src_path, event.is_directory)

    def on_moved(self, event):
        self._consider(event.dest_path, event.is_directory)


class DirectoryPoller(QObject):
    """Emits :attr:`file_detected` with the newest FITS file once writing has stopped."""

    #: Path of a settled FITS file that the application should display.
    file_detected = Signal(str)
    #: (number of files suppressed, path actually emitted) for a coalesced batch.
    batch_coalesced = Signal(int, str)
    #: A running watch has stopped, including when `start_polling` moves this poller to
    #: another directory or another poller takes the directory over. Files announced
    #: before this belong to the old watch. Restarting the same directory (an `interval`
    #: change) does not emit it.
    polling_stopped = Signal()

    # Internal: marshals a candidate from the observer thread onto the GUI thread.
    _candidate_seen = Signal(str)

    def __init__(self, parent=None, interval=DEFAULT_POLL_INTERVAL):
        super().__init__(parent)
        self.observer = None
        self.watch_path = None
        #: Canonical path this poller holds in `_watches`, or None when not watching.
        self._watch_key = None
        self._interval = float(interval)

        # path -> [last_signature, consecutive_stable_count]
        self._pending = {}
        # Newest file that has settled while we wait for a batch to finish arriving.
        self._held_path = None
        self._held_count = 0
        self._hold_ticks = 0

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._check_pending)
        self._candidate_seen.connect(self._add_candidate)

    # ------------------------------------------------------------------ config

    @property
    def interval(self):
        """Seconds between directory scans. Setting it restarts a running watch at once."""
        return self._interval

    @interval.setter
    def interval(self, seconds):
        self._interval = max(0.1, float(seconds))
        if self.observer is not None:
            # Restart so the observer picks up the new scan period. A restart on the same
            # directory keeps the files not yet announced; see `start_polling`.
            self.start_polling(self.watch_path)

    def is_polling(self):
        return self.observer is not None

    # ----------------------------------------------------------------- control

    def start_polling(self, path):
        """Watch `path`, taking the watch over from another poller if one holds it.

        Claiming the directory is done here rather than left to the caller so the
        one-watch-per-directory rule holds however polling is started -- the menu, the
        `--poll-dir` flag, or a test. The GUI asks the user before taking a watch away
        from another window; see `MainWindow.confirm_watch_takeover`.

        Files seen but not yet announced survive a restart. The new observer's first
        scan counts every file already in the directory as pre-existing, so a file
        dropped from `_pending` here would never be offered again (R43). Restarting the
        directory this poller already watches -- what an `interval` change does -- keeps
        them and does not emit `polling_stopped`, since the watch has not ended. A
        takeover moves them to the new owner, and the previous owner's watch does end.
        """
        restarting = (self.observer is not None and bool(path) and os.path.isdir(path)
                      and _watch_key(path) == self._watch_key)
        if restarting:
            self._stop_observer()
        else:
            self.stop_polling()
            if not path or not os.path.isdir(path):
                return False
            previous = watcher_of(path)
            if previous is not None and previous is not self:
                self._take_unsettled_from(previous)
                previous.stop_polling()

        self.watch_path = path
        self._watch_key = _watch_key(path)
        _watches[self._watch_key] = self
        handler = FITSFileHandler(self._candidate_seen.emit)
        self.observer = PollingObserver(timeout=self._interval)
        self.observer.schedule(handler, path, recursive=False)
        self.observer.start()
        self._timer.start(int(self._interval * 1000))
        return True

    def stop_polling(self):
        if self._watch_key is not None:
            # Only drop the registry entry if it is still ours: a poller that was
            # already taken over must not unregister its successor.
            if _watches.get(self._watch_key) is self:
                del _watches[self._watch_key]
            self._watch_key = None

        self._pending.clear()
        self._held_path = None
        self._held_count = 0
        self._hold_ticks = 0
        if self._stop_observer():
            self.polling_stopped.emit()

    def _stop_observer(self):
        """Stop the scan thread and the settle timer. True if an observer was running."""
        self._timer.stop()
        if not self.observer:
            return False
        self.observer.stop()
        self.observer.join(timeout=5)
        self.observer = None
        return True

    def _take_unsettled_from(self, previous):
        """Move the files `previous` has seen but not yet announced to this poller."""
        self._pending, previous._pending = previous._pending, {}
        self._held_path = previous._held_path
        self._held_count = previous._held_count
        self._hold_ticks = previous._hold_ticks

    # ------------------------------------------------------------------ innards

    def _add_candidate(self, path):
        """Register a path to watch for stability. GUI thread only.

        The filter is repeated here rather than trusted from the event handler, so
        that "the poller never touches a non-FITS file or one of our own temp files"
        holds at the single point where candidates enter, whatever calls it.
        """
        if not is_image_path(path):
            return
        self._pending.setdefault(path, [None, 0])

    @staticmethod
    def _signature(path):
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_size, st.st_mtime_ns)

    @staticmethod
    def _mtime(path):
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return -1

    def _check_pending(self):
        """One settle tick: promote stable files, then decide whether to announce."""
        settled = []
        for path, state in list(self._pending.items()):
            signature = self._signature(path)
            if signature is None:  # deleted or replaced while we watched it
                del self._pending[path]
                continue

            if signature == state[0] and signature[0] > 0:
                state[1] += 1
            else:
                state[0] = signature
                state[1] = 0

            if state[1] >= SETTLE_CHECKS:
                del self._pending[path]
                settled.append(path)

        if settled:
            # Keep only the newest: during a bulk copy the earlier frames would be
            # on screen for a fraction of a second before the next one replaced them.
            candidates = settled + ([self._held_path] if self._held_path else [])
            self._held_count += len(settled)
            # Ties broken by name, so the choice is deterministic rather than
            # whichever-we-happened-to-see-first. Timestamps really do collide here: NTFS
            # resolves to 100 ns, an NFS share can report whole seconds, and a DRP writing
            # a burst of frames lands several inside one tick. Frame numbers are
            # zero-padded and increase, so the later frame also sorts later.
            self._held_path = max(candidates, key=lambda p: (self._mtime(p), p))

        if self._held_path is None:
            self._hold_ticks = 0
            return

        # Still files arriving: hold, so a batch produces one load instead of N.
        # The cap keeps a continuously-written directory from never displaying.
        if self._pending and self._hold_ticks < MAX_HOLD_TICKS:
            self._hold_ticks += 1
            return

        path, suppressed = self._held_path, self._held_count - 1
        self._held_path = None
        self._held_count = 0
        self._hold_ticks = 0

        if suppressed > 0:
            self.batch_coalesced.emit(suppressed, path)
        self.file_detected.emit(path)
