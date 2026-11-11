"""The Export window (`pyql3.gui.plot_export`) and the screen a window is on (`pyql3.gui.screens`).

`BUGS.md` R97: `QWidget.screen()` makes the wrapper of the application's `QScreen` a child of the
widget's wrapper, and the garbage collector, freeing that widget, can then delete the `QScreen`.
"""
import pathlib
import subprocess
import sys

import pyqtgraph as pg
import pytest
import shiboken6
from PySide6.QtGui import QGuiApplication

from pyql3.gui.plot_export import attach_export_window, release_export_window

REPO = pathlib.Path(__file__).resolve().parent.parent


def _owner_of_the_screen_wrapper():
    """The wrapper that PySide6 has made the parent of the primary screen's wrapper, as
    `shiboken6.dump` names it, or None. A parent is what lets the collector delete the screen."""
    for line in shiboken6.dump(QGuiApplication.primaryScreen()).splitlines():
        if line.startswith("parent"):
            return line
    return None


@pytest.fixture
def plot(qapp):
    widget = pg.PlotWidget()
    widget.plot([1.0, 2.0, 3.0])
    attach_export_window(widget)
    widget.show()
    yield widget
    release_export_window(widget)
    widget.close()
    shiboken6.delete(widget)


def test_showing_the_export_window_does_not_take_the_screen(plot):
    """pyqtgraph centres its Export window with `self.screen()`."""
    window = plot.scene().exportDialog
    window.show(plot.plotItem)

    assert window.isVisible()
    assert _owner_of_the_screen_wrapper() is None


def test_the_export_window_opens_in_the_middle_of_the_screen(plot):
    window = plot.scene().exportDialog
    window.show(plot.plotItem)

    middle = QGuiApplication.primaryScreen().availableGeometry().center()
    shown_at = window.frameGeometry().center()
    assert abs(shown_at.x() - middle.x()) <= 2 and abs(shown_at.y() - middle.y()) <= 2


def test_the_export_window_does_not_offer_matplotlib(plot):
    """matplotlib is not installed (`BUGS.md` R96), so that entry could only fail."""
    window = plot.scene().exportDialog
    window.show(plot.plotItem)

    formats = [window.ui.formatList.item(row).text()
               for row in range(window.ui.formatList.count())]
    assert formats and not any("Matplotlib" in name for name in formats), formats
    assert any("CSV" in name for name in formats), formats


def test_showing_a_tool_does_not_take_the_screen(loaded_viewer):
    """Every tool is placed on screen at its first show (`keep_on_screen`)."""
    from pyql3.gui.tools.statistics import StatisticsDialog

    dialog = StatisticsDialog(None, loaded_viewer)
    dialog.show()
    try:
        assert _owner_of_the_screen_wrapper() is None
    finally:
        dialog.close()


@pytest.mark.skipif(sys.platform == "win32",
                    reason="crashes a child process when it fails; Windows can stop on a dialog")
def test_the_screen_survives_the_collector_freeing_an_export_window():
    """The crash itself: a plot's window is deleted, the collector frees its Export window, and
    the next thing to ask for the screen reads a deleted `QScreen`. Here nothing releases the
    Export window, so that the collector is what frees it."""
    script = (
        "import gc, shiboken6\n"
        "from PySide6.QtCore import QPoint\n"
        "from PySide6.QtGui import QGuiApplication\n"
        "from PySide6.QtWidgets import QApplication, QDialog, QMenu, QVBoxLayout\n"
        "app = QApplication([])\n"
        "import pyqtgraph as pg\n"
        "from pyql3.gui.plot_export import attach_export_window\n"
        "host = QDialog(); layout = QVBoxLayout(host); plot = pg.PlotWidget()\n"
        "layout.addWidget(plot); plot.plot([1, 2, 3]); host.show(); app.processEvents()\n"
        "window = attach_export_window(plot)\n"
        "window.show(plot.plotItem); app.processEvents()\n"
        "window.close(); host.close(); app.processEvents()\n"
        "shiboken6.delete(host); app.processEvents()\n"
        "del window, plot, host, layout\n"
        "gc.collect(); app.processEvents()\n"
        "QGuiApplication.screenAt(QPoint(10, 10))\n"
        "menu = QMenu(); menu.show(); app.processEvents(); menu.close()\n"
        "print('the screen is still there')\n"
    )
    import os
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                            cwd=REPO, timeout=120,
                            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    assert result.returncode == 0, result.stderr[-600:]
    assert "the screen is still there" in result.stdout
