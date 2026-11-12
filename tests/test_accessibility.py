"""Plain accessibility interfaces for lists, trees and tables on macOS (`pyql3.gui.accessibility`).

`BUGS.md` R98: Qt 6.7's macOS accessibility code frees the elements of a table's cells while a
row or the element cache still points at them, and the application dies when a program that reads
the screen (VoiceOver, a window manager, an automation tool) has looked at a list of files.
"""
import os
import pathlib
import subprocess
import sys

import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import (QAccessibleWidget, QHeaderView, QListWidget, QPushButton,
                               QTableWidget, QTreeView)

from pyql3.gui import accessibility

REPO = pathlib.Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("view_class, role", [
    (QTreeView, QAccessible.Role.Tree),
    (QTableWidget, QAccessible.Role.Table),
    (QListWidget, QAccessible.Role.List),
])
def test_a_list_tree_or_table_gets_a_plain_interface(qapp, view_class, role):
    """A plain interface has no rows or cells, so Qt builds none of the elements it frees twice."""
    view = view_class()
    try:
        interface = accessibility.plain_item_view_interface(view_class.__name__, view)

        assert isinstance(interface, QAccessibleWidget)
        assert interface.role() == role
    finally:
        shiboken6.delete(view)


@pytest.mark.parametrize("widget_class", [QPushButton, QHeaderView])
def test_other_widgets_keep_the_interface_qt_gives_them(qapp, widget_class):
    """A header is an item view, and Qt already gives it an interface with no rows or cells."""
    widget = (QHeaderView(Qt.Orientation.Horizontal) if widget_class is QHeaderView
              else widget_class())
    try:
        assert accessibility.plain_item_view_interface(widget_class.__name__, widget) is None
    finally:
        shiboken6.delete(widget)


def test_an_interface_is_kept_until_qt_deletes_it(qapp):
    """Python made the interface, so Python would delete it while Qt still used it; the module
    holds it until Qt has deleted it with its view."""
    import gc

    view = QTreeView()
    interface = accessibility.plain_item_view_interface("QTreeView", view)
    assert any(kept is interface for kept in accessibility._interfaces)
    del interface
    gc.collect()
    assert all(shiboken6.isValid(kept) for kept in accessibility._interfaces)

    shiboken6.delete(view)
    other = QTreeView()
    try:
        accessibility.plain_item_view_interface("QTreeView", other)
        assert all(shiboken6.isValid(kept) for kept in accessibility._interfaces)
    finally:
        shiboken6.delete(other)


def _run(script, tmp_path):
    environment = {**os.environ, "QT_QPA_PLATFORM": "offscreen",
                   "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                            env=environment, cwd=REPO, timeout=120)
    assert result.returncode == 0, result.stderr[-800:]
    return result.stdout.strip().splitlines()[-1]


QUERY = (
    "from PySide6.QtGui import QAccessible\n"
    "from PySide6.QtWidgets import QFileDialog, QAbstractItemView\n"
    "def interfaces_of_a_save_dialog():\n"
    "    dialog = QFileDialog()\n"
    "    dialog.setOption(QFileDialog.Option.DontUseNativeDialog)\n"
    "    return sorted({type(QAccessible.queryAccessibleInterface(view)).__name__\n"
    "                   for view in dialog.findChildren(QAbstractItemView)})\n"
)


def test_installing_changes_every_list_in_a_save_dialog_on_macos_only(tmp_path):
    """Run in a fresh interpreter: an installed factory stays for the life of the process."""
    script = (
        "from PySide6.QtWidgets import QApplication\n"
        "app = QApplication([])\n"
        + QUERY +
        "from pyql3.gui import accessibility\n"
        "before = interfaces_of_a_save_dialog()\n"
        "accessibility.install_plain_item_views()\n"
        "print(before, interfaces_of_a_save_dialog())\n"
    )
    # the header of the file list has a plain interface from Qt itself
    qt_own = "['QAccessibleObject', 'QAccessibleWidget']"
    after = "['QAccessibleWidget']" if sys.platform == "darwin" else qt_own

    assert _run(script, tmp_path) == f"{qt_own} {after}"


@pytest.mark.skipif(sys.platform != "darwin", reason="the interfaces are replaced on macOS only")
def test_the_application_installs_it_at_startup(tmp_path):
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
        + QUERY +
        "print(interfaces_of_a_save_dialog())\n"
    )

    assert _run(script, tmp_path) == "['QAccessibleWidget']"
