"""The screen a window is on, without `QWidget.screen()` (`BUGS.md` R97).

**Never call `QWidget.screen()`.** PySide6 (6.7.3) makes the wrapper of the `QScreen` it returns a
child of the widget's wrapper. The parent is whichever widget asked last. When the garbage
collector later frees that widget's wrapper and reaches the `QScreen` wrapper first, Shiboken
hands the wrapper ownership of the C++ object and Python deletes the application's `QScreen`
(lldb: `gc_collect_main` → `SbkDeallocWrapperCommon` → `QScreen::~QScreen`). Nothing fails at
that moment. The next window to be shown, or menu to be closed, reads the deleted screen and the
process dies with `EXC_BAD_ACCESS` at a small address, on the main thread.

The static functions of `QGuiApplication` return the same wrapper with no parent, so they are
safe.
"""
from PySide6.QtGui import QGuiApplication


def screen_of(window):
    """The `QScreen` showing the middle of `window`, else the one showing the middle of its
    parent window, else the primary screen. None only when there is no screen at all."""
    screen = QGuiApplication.screenAt(window.frameGeometry().center())
    parent = window.parentWidget()
    if screen is None and parent is not None:
        screen = QGuiApplication.screenAt(parent.window().frameGeometry().center())
    return screen or QGuiApplication.primaryScreen()
