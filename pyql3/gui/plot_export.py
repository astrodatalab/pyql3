"""pyqtgraph's Export window for a plot or image, deleted with it (`BUGS.md` R97).

pyqtgraph's Export window (`ExportDialog`) and the save dialog each of its exporters opens have no
Qt parent, so Python owns them, and pyqtgraph holds them only in Python attributes: the window as
the scene's `exportDialog`, a save dialog as its exporter's `fileDialog`. Nothing deleted them.
They stayed alive, hidden or still on screen, until the plot's dialog had been deleted and the
garbage collector freed the reference cycles they were left in; the collector then ran their C++
destructors. That is the kind of collection that crashed in `BUGS.md` M31 and R89, and an Export
window still on screen is closed by its destructor from inside the collection.

`ExportWindow` keeps the save dialogs its exporters open and lets each delete itself once the
user has saved or cancelled. `release_export_window()` deletes the window and any save dialog
still open, so the collector never destroys either. A tool calls
`BaseToolDialog.attach_export_window()`, whose `tear_down()` releases it; Display Peak Fit and the
image viewer call these functions themselves.
"""
import shiboken6
from pyqtgraph.GraphicsScene.exportDialog import ExportDialog

from pyql3.gui.screens import screen_of


class ExportWindow(ExportDialog):
    """pyqtgraph's Export window, keeping the save dialogs its exporters open."""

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
        super().exportClicked()
        dialog = getattr(self.currentExporter, 'fileDialog', None)
        if dialog is None or any(dialog is kept for kept in self.save_dialogs):
            return
        # Saved or cancelled, it is not shown again: the next export opens a new one
        dialog.finished.connect(dialog.deleteLater)
        self.save_dialogs = [kept for kept in self.save_dialogs if shiboken6.isValid(kept)]
        self.save_dialogs.append(dialog)

    def release(self):
        """Delete every save dialog still open, then this window."""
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
    """Delete the Export window of `view` and its open save dialogs. Call it when the window
    showing the view is torn down."""
    scene = view.scene()
    window = getattr(scene, 'exportDialog', None)
    scene.exportDialog = None
    if isinstance(window, ExportWindow):
        window.release()
    elif window is not None and shiboken6.isValid(window):
        window.close()
        shiboken6.delete(window)
