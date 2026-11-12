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


@pytest.fixture
def qt_save_dialogs():
    """Qt's own save dialog on every platform, as on macOS: pyqtgraph opens it with `show()`,
    and a native one is a real window nothing in the suite can close (`BUGS.md` M22)."""
    from PySide6.QtCore import QCoreApplication, Qt

    attribute = Qt.ApplicationAttribute.AA_DontUseNativeDialogs
    before = QCoreApplication.testAttribute(attribute)
    QCoreApplication.setAttribute(attribute, True)
    yield
    QCoreApplication.setAttribute(attribute, before)


def _press_export(window, format_name):
    """Choose `format_name` and press Export. Returns the save dialog."""
    formats = window.ui.formatList
    formats.setCurrentRow(next(row for row in range(formats.count())
                               if format_name in formats.item(row).text()))
    window.ui.exportBtn.click()
    return window.currentExporter.fileDialog


def test_the_save_dialog_is_the_systems_own(plot, qt_save_dialogs):
    """pyqtgraph turns the macOS save panel off and shows Qt's own dialog there, the only file
    dialog in the application that was not the system's (`BUGS.md` R98). The fixture still gives
    the suite Qt's dialog, through the application attribute."""
    from PySide6.QtWidgets import QFileDialog

    window = plot.scene().exportDialog
    window.show(plot.plotItem)
    save_dialog = _press_export(window, "CSV")

    assert save_dialog.isVisible()
    assert not save_dialog.testOption(QFileDialog.Option.DontUseNativeDialog)
    assert save_dialog.acceptMode() == QFileDialog.AcceptMode.AcceptSave
    assert save_dialog.nameFilters() == ["*.csv", "*.tsv"]


def test_the_next_save_dialog_opens_in_the_folder_of_the_last_export(plot, qt_save_dialogs,
                                                                     tmp_path):
    window = plot.scene().exportDialog
    window.show(plot.plotItem)
    save_dialog = _press_export(window, "CSV")
    save_dialog.selectFile(str(tmp_path / "first.csv"))
    save_dialog.accept()
    assert (tmp_path / "first.csv").exists()

    window.show(plot.plotItem)
    second = _press_export(window, "CSV")

    assert second is not save_dialog
    assert pathlib.Path(second.directory().absolutePath()).resolve() == tmp_path.resolve()


def test_the_export_window_closes_once_the_file_is_saved(plot, qt_save_dialogs, tmp_path):
    """Left open after a save, it looked as if nothing had happened."""
    window = plot.scene().exportDialog
    window.show(plot.plotItem)
    save_dialog = _press_export(window, "CSV")
    target = tmp_path / "curve.csv"
    save_dialog.selectFile(str(target))
    save_dialog.accept()

    assert target.exists()
    assert not window.isVisible()
    # and it opens again for the next export
    window.show(plot.plotItem)
    assert window.isVisible()


def test_the_export_window_stays_open_when_the_save_is_cancelled(plot, qt_save_dialogs):
    window = plot.scene().exportDialog
    window.show(plot.plotItem)
    save_dialog = _press_export(window, "CSV")
    save_dialog.reject()

    assert window.isVisible()


@pytest.fixture
def warnings_shown(monkeypatch):
    """The text of each warning box, which is modal and would block the suite (`BUGS.md` M22)."""
    from PySide6.QtWidgets import QMessageBox

    shown = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda parent, title, text, *rest: shown.append(text)))
    return shown


def test_a_file_that_cannot_be_written_is_reported_and_the_window_stays(
        plot, qt_save_dialogs, warnings_shown, monkeypatch, tmp_path):
    """pyqtgraph raises from a Qt slot, which prints a traceback the user never sees."""
    window = plot.scene().exportDialog
    window.show(plot.plotItem)
    save_dialog = _press_export(window, "CSV")
    target = tmp_path / "curve.csv"
    writes = []

    def export(self, fileName=None, **options):
        writes.append(fileName)
        raise PermissionError(13, "Permission denied", fileName)

    monkeypatch.setattr(type(window.currentExporter), "export", export)
    save_dialog.selectFile(str(target))
    save_dialog.accept()

    assert writes == [str(target)], "the file is written once, by this window"
    assert len(warnings_shown) == 1
    assert str(target) in warnings_shown[0] and "Permission denied" in warnings_shown[0]
    assert window.isVisible(), "the window closed as if the export had worked"


def test_an_export_that_cannot_start_is_reported(plot, qt_save_dialogs, warnings_shown):
    """CSV needs a plot: with Entire Scene selected pyqtgraph raises `TypeError`."""
    window = plot.scene().exportDialog
    window.show(plot.plotItem)
    window.ui.itemTree.setCurrentItem(window.ui.itemTree.topLevelItem(0))    # Entire Scene
    formats = window.ui.formatList
    formats.setCurrentRow(next(row for row in range(formats.count())
                               if "CSV" in formats.item(row).text()))
    window.ui.exportBtn.click()

    assert warnings_shown == ['CSV export saves the data of a plot. Under "Item to export", '
                              'select "Plot".']
    assert window.isVisible()


def test_csv_of_something_with_no_plot_says_to_use_another_format(qapp, qt_save_dialogs,
                                                                  warnings_shown):
    """The main image is a ViewBox with no plot around it, so there is no "Plot" to select."""
    view = pg.GraphicsView()
    box = pg.ViewBox()
    view.setCentralItem(box)
    window = attach_export_window(view)
    view.show()
    try:
        window.show(box)
        formats = window.ui.formatList
        formats.setCurrentRow(next(row for row in range(formats.count())
                                   if "CSV" in formats.item(row).text()))
        window.ui.exportBtn.click()

        assert warnings_shown == ["CSV export saves the data of a plot, and there is no plot "
                                  "here. Choose an image format instead."]
    finally:
        release_export_window(view)
        view.close()
        shiboken6.delete(view)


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
