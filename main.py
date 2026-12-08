import sys
import argparse
import os
from PySide6.QtWidgets import QApplication, QSplashScreen
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtCore import Qt
from pyql3 import get_resource_path
from pyql3.gui.accessibility import install_plain_item_views
from pyql3.gui.file_open import FileOpenHandler
from pyql3.gui.window_manager import get_window_manager
from pyql3.services.crash_log import enable_crash_log
from pyql3.services.poller import is_image_path
# MainWindow is imported inside main(), after the splash screen is shown: that import (astropy,
# pyqtgraph and the viewer) is most of the launch time. Keep slow imports out of this list.


def install_cli():
    """Handle `--install-cli`, printing what happened. Returns a process exit code.

    This runs before any `QApplication` exists so that the frozen application can act as
    its own installer: a user who dragged QuickLook3.app out of the .dmg can run
    `/Applications/QuickLook3.app/Contents/MacOS/QuickLook3 --install-cli` and get a
    working `quicklook3` command without a separate installer script.
    """
    from pyql3.services.cli_install import CliInstallError, describe_plan, install, plan

    try:
        proposed = plan()
        path = install(plan_=proposed)
    except CliInstallError as exc:
        print(f"quicklook3: {exc}", file=sys.stderr)
        return 1

    # The flag is the consent here, so this reports rather than asks -- but it prints the
    # same lines the GUI shows beforehand, including how to undo it. The menu action, where
    # nothing was typed deliberately, confirms first.
    print(f"Installed the '{path.name}' command.")
    for line in describe_plan(proposed, done=True):
        print(line)
    return 0


def main():
    parser = argparse.ArgumentParser(description="QuickLook 3")
    parser.add_argument("filenames", nargs="*", metavar="filename",
                        help="Optional FITS or ASDF file(s) to load on startup; each opens in its own window")
    parser.add_argument("--collapsed", action="store_true", help="Start the app with collapsed view activated (defaults to full cube)")
    parser.add_argument("--collapse-range", nargs=2, type=int, metavar=('ZMIN', 'ZMAX'), help="Start collapsed over the specified range of channels (implies --collapsed)")
    parser.add_argument("--poll-dir", help="Directory to poll for new FITS or ASDF files (initializes with the most recent one)")
    parser.add_argument("--catalog", help="Catalog file (.csv, .txt, .dat, or a FITS table) to load into the Plot Catalog tool on startup")
    parser.add_argument("--catalog-hdu", help="Table extension of a FITS catalog, as an index or EXTNAME (default: the first table extension)")
    parser.add_argument("--regions", help="Region file to draw on startup (.yml QuickLook 3 regions, or a ds9 .reg); the format is detected from the contents")
    parser.add_argument("--install-cli", action="store_true", help="Install a 'quicklook3' launcher on PATH so QuickLook 3 can be started from a shell, then exit")
    args = parser.parse_args()

    if args.install_cli:
        sys.exit(install_cli())

    # A crash inside Qt leaves no Python traceback, and the bundle has no terminal (BUGS.md R97)
    enable_crash_log()

    app = QApplication(sys.argv)
    app.setApplicationName("QuickLook3")
    app.setApplicationDisplayName("QuickLook3")

    # Before any window exists: Qt 6.7's macOS accessibility code crashes on the rows and cells
    # of a list, tree or table once another program has read them (BUGS.md R98)
    install_plain_item_views()

    # Catch Finder "open with" requests, which arrive as events rather than argv. Installed
    # before the window exists because a cold launch delivers the event first; the handler
    # queues until set_loader() below.
    file_open_handler = FileOpenHandler(app)
    app.installEventFilter(file_open_handler)


    # Set the dock/application icon (especially important for macOS)
    icon_path = get_resource_path("pyql3/icon.png")
    app.setWindowIcon(QIcon(icon_path))
    
    # Show splash screen immediately
    splash = None
    if os.path.exists(icon_path):
        pixmap = QPixmap(icon_path).scaled(300, 300, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        splash = QSplashScreen(pixmap, Qt.WindowType.WindowStaysOnTopHint)
        splash.showMessage("Loading QuickLook 3...", Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignCenter, Qt.GlobalColor.white)
        splash.show()
        app.processEvents()

    # Only now, with the splash on screen (see the note at the top of this file).
    from pyql3.gui.main_window import MainWindow

    manager = get_window_manager()
    window = MainWindow()
    window.show()

    if args.poll_dir:
        poll_dir = os.path.expanduser(args.poll_dir)
        if os.path.isdir(poll_dir):
            try:
                names = os.listdir(poll_dir)
            except OSError as exc:
                # The launch goes on, without the watch: the window is still useful, and
                # the reason is on the terminal and in the status bar.
                warning = f"cannot read {poll_dir} ({exc.strerror or exc}); not watching it"
                print(f"pyql3: {warning}", file=sys.stderr)
                window.statusBar().showMessage(f"pyql3: {warning}")
            else:
                window.poller.start_polling(poll_dir)
                if not args.filenames:
                    # The poller's own test, so the frames it would announce are the ones
                    # considered here: .fts and the compressed forms, in any case (BUGS.md R59).
                    files = [os.path.join(poll_dir, name) for name in names
                             if is_image_path(name) and os.path.isfile(os.path.join(poll_dir, name))]
                    if files:
                        args.filenames = [max(files, key=os.path.getmtime)]
        else:
            print(f"pyql3: no directory at {poll_dir}", file=sys.stderr)

    def apply_startup_view(win):
        """Apply the collapse options, which only mean anything for a loaded 3D cube."""
        if win.image_viewer.transposed_data is None or win.image_viewer.transposed_data.ndim != 3:
            return
        if args.collapsed or args.collapse_range:
            if args.collapse_range:
                win.image_viewer.txt_zmin.setText(str(args.collapse_range[0]))
                win.image_viewer.txt_zmax.setText(str(args.collapse_range[1]))
            # This will trigger z_mode_changed which applies the range and updates the view
            win.image_viewer.radio_range.setChecked(True)

    if args.filenames:
        window.load_fits(args.filenames[0])
        apply_startup_view(window)

        # Several cubes side by side: one window each, cascaded, every one independent
        # with its own tools. The display options above are applied to all of them.
        for extra in args.filenames[1:]:
            extra_window = manager.new_window()
            extra_window.load_fits(extra)
            apply_startup_view(extra_window)

    # `~` is expanded for every path taken from the command line; --catalog used to be the one
    # that was not, so `--catalog ~/cat.csv` was silently ignored (BUGS.md M6).
    if args.catalog:
        catalog = os.path.expanduser(args.catalog)
        if os.path.isfile(catalog):
            hdu = args.catalog_hdu
            if hdu is not None and hdu.lstrip('-').isdigit():
                hdu = int(hdu)
            window.open_plot_catalog()
            window._plot_catalog_dialog.load_catalog_file(catalog, hdu=hdu)
        else:
            print(f"pyql3: no catalog file at {catalog}", file=sys.stderr)

    if args.regions:
        regions_path = os.path.expanduser(args.regions)
        # Reports to stderr rather than a dialog: a flag was typed, so there is a terminal to
        # read, and a modal dialog on startup would block an automated launch.
        window.load_regions_from(regions_path, announce=False)


    # Anything Finder asked for outranks a file named on the command line, so this runs
    # last: a queued open-document request is applied on top of args.filenames.
    #
    # The loader is the window manager's, not one window's `load_fits`. Binding to a
    # single window meant that closing it left the handler calling a method on a deleted
    # C++ object; routing sends the file to the window in use, or opens one if the user
    # has closed them all.
    file_open_handler.set_loader(manager.open_path)

    if splash:
        splash.finish(window)
        
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
