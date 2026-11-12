"""Plain accessibility interfaces for lists, trees and tables on macOS (`BUGS.md` R98).

Qt 6.7's macOS accessibility code (`QMacAccessibilityElement`) frees table cells that something
still points at. When a program reads a list, tree or table through the macOS accessibility
interface (VoiceOver, some window managers, automation tools), Qt makes an element for each row,
and one for each cell of a row that is read. A cell is retained only by its row's array, but once
it is read it is also entered in Qt's element cache, which does not retain it. Two things follow:

- the cell's interface is deleted (the model changed) and the cache releases the cell, which
  frees it while the row still holds it: a segmentation fault when the row is freed, in
  `-[__NSArrayM dealloc]` from an autorelease pool;
- the row is freed first (the table has a new number of rows) and frees the cell, which the cache
  still lists: an abort in `QAccessibleCache::removeCocoaElement` when the view is deleted.

Both were reported from Qt's own save dialog, whose file lists change as files are written
(QTBUG-134784, fixed in Qt 6.8.4 and 6.9.1, in no 6.7 release).

`install_plain_item_views()` gives every `QAbstractItemView` a `QAccessibleWidget`, which has no
table interface, so Qt makes no rows and no cells. The cost: a program reading the screen sees
each list, tree or table as one element, without its contents. Remove this when PySide6 is
upgraded past the fix and the crash has been checked against a program that reads the screen.
"""
import sys

import shiboken6
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import (QAbstractItemView, QAccessibleWidget, QHeaderView, QTableView,
                               QTreeView)

# Python owns an interface it makes and would delete it with the last reference, while Qt's
# cache still used it. Each is held here until Qt has deleted it, with its view.
_interfaces = []


def plain_item_view_interface(class_name, obj):
    """A `QAccessibleWidget` for a list, tree or table view, None for anything else, which
    leaves it to Qt. The signature is the one `QAccessible.installFactory` calls.

    A header is an item view too, and is left to Qt, which already gives it a plain interface."""
    global _interfaces
    if not isinstance(obj, QAbstractItemView) or isinstance(obj, QHeaderView):
        return None
    if isinstance(obj, QTreeView):
        role = QAccessible.Role.Tree
    elif isinstance(obj, QTableView):
        role = QAccessible.Role.Table
    else:
        role = QAccessible.Role.List
    interface = QAccessibleWidget(obj, role)
    _interfaces = [kept for kept in _interfaces if shiboken6.isValid(kept)]
    _interfaces.append(interface)
    return interface


def install_plain_item_views():
    """On macOS, make every list, tree and table view built from now on use
    `plain_item_view_interface`. Call it once, after the `QApplication` exists and before any
    window does. It does nothing on other platforms, whose accessibility code is not affected."""
    if sys.platform == "darwin":
        QAccessible.installFactory(plain_item_view_interface)
