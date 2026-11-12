"""pyqtgraph's Export window for a plot or image, deleted with it (`BUGS.md` R97).

pyqtgraph's Export window (`ExportDialog`) and the save dialog each of its exporters opens have no
Qt parent, so Python owns them, and pyqtgraph holds them only in Python attributes: the window as
the scene's `exportDialog`, a save dialog as its exporter's `fileDialog`. Nothing deleted them.
They stayed alive, hidden or still on screen, until the plot's dialog had been deleted and the
garbage collector freed the reference cycles they were left in; the collector then ran their C++
destructors. That is the kind of collection that crashed in `BUGS.md` M31 and R89, and an Export
window still on screen is closed by its destructor from inside the collection.

`ExportWindow` keeps the save dialogs its exporters open. `release_export_window()` deletes the
window and those dialogs, open or already used, so the collector never destroys either. A tool calls
`BaseToolDialog.attach_export_window()`, whose `tear_down()` releases it; Display Peak Fit and the
image viewer call these functions themselves.
"""
import shiboken6
from PySide6.QtWidgets import QMessageBox
from pyqtgraph.exporters import CSVExporter
from pyqtgraph.graphicsItems.PlotItem import PlotItem
from pyqtgraph.GraphicsScene.exportDialog import ExportDialog

from pyql3.gui.screens import screen_of


class ExportWindow(ExportDialog):
    """pyqtgraph's Export window, keeping the save dialogs its exporters open. It closes once a
    file has been saved, where pyqtgraph's stays open."""

    def __init__(self, scene):
        super().__init__(scene)
        self.save_dialogs = []

    def show(self, item=None):
        """Show the window, in the middle of the screen the first time.

        pyqtgraph's `show` does the same with `self.screen()`, which lets the garbage collector
        delete the application's `QScreen` (`pyql3.gui.screens`). Setting `shown` first makes
        pyqtgraph skip that.
        """
        first = not self.shown
        self.shown = True
        super().show(item)
        screen = screen_of(self) if first else None
        if screen is not None:
            frame = self.frameGeometry()
            frame.moveCenter(screen.availableGeometry().center())
            self.move(frame.topLeft())

    def updateFormatList(self):
        """List the formats, without pyqtgraph's "Matplotlib Window": matplotlib is not
        installed (`BUGS.md` R96), so choosing it raised `ModuleNotFoundError` and did nothing."""
        super().updateFormatList()
        formats = self.ui.formatList
        for row in reversed(range(formats.count())):
            if formats.item(row).expClass.__name__ == "MatplotlibExporter":
                formats.takeItem(row)

    def exportClicked(self):
        """Open the save dialog for the chosen format, and write the file through `_write`."""
        exporter = self.currentExporter
        if isinstance(exporter, CSVExporter) and not isinstance(exporter.item, PlotItem):
            # pyqtgraph raises "Must have a PlotItem selected for CSV export." here
            if any(isinstance(item, PlotItem) for item in self.scene.items()):
                message = ('CSV export saves the data of a plot. Under "Item to export", '
                           'select "Plot".')
            else:
                message = ("CSV export saves the data of a plot, and there is no plot here. "
                           "Choose an image format instead.")
            QMessageBox.warning(self, "Export", message)
            return
        try:
            super().exportClicked()
        except Exception as exc:
            # pyqtgraph raises from this slot, which prints a traceback the user never sees
            QMessageBox.warning(self, "Export", f"Could not export: {exc}")
            return
        dialog = getattr(exporter, 'fileDialog', None)
        if dialog is None or any(dialog is kept for kept in self.save_dialogs):
            return
        # Saved or cancelled, the dialog is not shown again (the next export opens a new one),
        # but it is kept, hidden, until `release()`. Deleting it here destroyed its file lists
        # in the middle of a session, which Qt 6.7 on macOS does not survive once a program
        # reading the screen has looked at them (`BUGS.md` R98).
        # pyqtgraph writes the file from the dialog's `fileSelected`; `_write` does it instead,
        # so that it knows whether the file was written
        dialog.fileSelected.disconnect(exporter.fileSaveFinished)
        dialog.fileSelected.connect(lambda name: self._write(exporter, name))
        self.save_dialogs.append(dialog)

    def _write(self, exporter, name):
        """Write the file the user chose. Close this window when that worked: left open, it
        looked as if nothing had happened. Say why when it did not, and stay open."""
        try:
            exporter.fileSaveFinished(name)
        except Exception as exc:
            QMessageBox.warning(self, "Export", f"Could not export to {name}:\n{exc}")
            return
        self.close()

    def release(self):
        """Delete every save dialog, open or already used, then this window."""
        for dialog in self.save_dialogs:
            if shiboken6.isValid(dialog):
                shiboken6.delete(dialog)
        self.save_dialogs = []
        if shiboken6.isValid(self):
            self.close()        # pyqtgraph's close also hides the outline it drew on the plot
            shiboken6.delete(self)


def attach_export_window(view):
    """Give the scene of `view`, a pyqtgraph `GraphicsView` such as a `PlotWidget`, an
    `ExportWindow` before pyqtgraph makes one of its own.

    Every pyqtgraph view has pyqtgraph's Export... in its right-click menu, which builds a plain
    `ExportDialog` only when the scene has none (`GraphicsScene.showExportDialog`). Made here,
    with the view, the window is the one both that entry and an Export... button show. It takes
    0.4 ms to build.
    """
    window = ExportWindow(view.scene())
    view.scene().exportDialog = window
    return window


def release_export_window(view):
    """Delete the Export window of `view` and its save dialogs. Call it when the window
    showing the view is torn down."""
    scene = view.scene()
    window = getattr(scene, 'exportDialog', None)
    scene.exportDialog = None
    if isinstance(window, ExportWindow):
        window.release()
    elif window is not None and shiboken6.isValid(window):
        window.close()
        shiboken6.delete(window)
