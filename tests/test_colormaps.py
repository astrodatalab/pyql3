"""The Colormap menu, and the matplotlib font cache that startup must never build (BUGS.md R96)."""
import ast
import os
import pathlib
import subprocess
import sys

import numpy as np
import pytest

from pyql3.gui.main_window import MainWindow

# First, middle (index 128) and last colour of each menu entry, as 8-bit RGB, recorded from
# the viewer with matplotlib 3.11.1 and cmcrameri 1.9 installed, before the tables were moved
# into pyql3/data/colormaps. Removing matplotlib must not change what any entry shows.
SHOWN_BEFORE = {
    "viridis": ((68, 1, 84), (33, 145, 140), (253, 231, 37)),
    "plasma": ((13, 8, 135), (204, 71, 120), (240, 249, 33)),
    "inferno": ((0, 0, 4), (188, 55, 84), (252, 255, 164)),
    "magma": ((0, 0, 4), (183, 55, 121), (252, 253, 191)),
    "cividis": ((0, 32, 77), (125, 124, 120), (255, 234, 70)),
    "gray": ((0, 0, 0), (128, 128, 128), (255, 255, 255)),
    "Blues": ((247, 251, 255), (106, 173, 213), (8, 48, 107)),
    "YlOrBr": ((255, 255, 229), (253, 152, 40), (102, 37, 6)),
    "hot": ((11, 0, 0), (254, 91, 0), (255, 255, 255)),
    "cmc.oslo": ((1, 1, 1), (80, 123, 188), (255, 255, 255)),
    "cmc.grayC": ((0, 0, 0), (119, 119, 119), (255, 255, 255)),
    "cmc.devon": ((44, 26, 76), (126, 143, 221), (255, 255, 255)),
    "cmc.lapaz": ((26, 12, 100), (92, 140, 163), (254, 242, 243)),
    "cmc.vik": ((0, 18, 97), (236, 229, 224), (89, 0, 8)),
    "cmc.roma": ((126, 23, 0), (192, 234, 195), (3, 49, 152)),
    "RdBu": ((103, 0, 31), (246, 246, 246), (5, 48, 97)),
    "coolwarm": ((59, 76, 192), (221, 220, 220), (180, 4, 38)),
    "bwr": ((0, 0, 255), (255, 254, 254), (255, 0, 0)),
    "seismic": ((0, 0, 77), (255, 253, 253), (128, 0, 0)),
    "Spectral": ((158, 1, 66), (254, 254, 190), (94, 79, 162)),
}


def _shown(viewer):
    """The 256-entry 8-bit lookup table the viewer's histogram is applying."""
    return viewer.imv.getHistogramWidget().gradient.getLookupTable(256, alpha=False)


def _assert_colours(name, actual, expected):
    assert np.abs(np.asarray(actual, int) - np.asarray(expected, int)).max() <= 1, (
        f"{name}: shows {tuple(int(c) for c in actual)}, expected {expected}")


def test_every_menu_colormap_shows_its_own_colours(qapp):
    """A name the viewer cannot resolve falls back to viridis without a word, so a missing
    table shows up only as the wrong colours. Every entry is checked, not just one."""
    win = MainWindow()
    assert set(win.cmap_actions) == set(SHOWN_BEFORE), "the Colormap menu changed; record its new entries"
    for name, action in win.cmap_actions.items():
        action.trigger()
        lut = _shown(win.image_viewer)
        first, middle, last = SHOWN_BEFORE[name]
        _assert_colours(name, lut[0], first)
        _assert_colours(name, lut[128], middle)
        _assert_colours(name, lut[-1], last)


def test_invert_reverses_every_menu_colormap(qapp):
    """Invert Colormap stays on while the user picks other maps, and each is shown reversed."""
    win = MainWindow()
    win.image_viewer.set_colormap(invert=True)
    for name, action in win.cmap_actions.items():
        action.trigger()
        lut = _shown(win.image_viewer)
        first, _middle, last = SHOWN_BEFORE[name]
        _assert_colours(f"{name} inverted", lut[0], last)
        _assert_colours(f"{name} inverted", lut[-1], first)


def test_the_default_colormap_is_oslo(qapp):
    win = MainWindow()
    _assert_colours("default", _shown(win.image_viewer)[128], SHOWN_BEFORE["cmc.oslo"][1])
    assert win.cmap_actions["cmc.oslo"].isChecked()


def test_startup_and_colormaps_never_load_the_matplotlib_font_manager(tmp_path):
    """Loading `matplotlib.font_manager` without a font cache scans every system font; on
    macOS that runs `system_profiler SPFontsDataType`, 10.6 s on a machine with 1077 fonts.
    PyInstaller's matplotlib hook gives the bundle a new, empty cache directory at every
    launch, so the bundle took 13 s to open (BUGS.md R96). pyqtgraph imports
    `matplotlib.pyplot` (and with it the font manager) whenever matplotlib is installed,
    so this also fails if a dependency brings matplotlib back.

    Run in a fresh interpreter: the suite's own process may have imported anything.
    """
    script = (
        "import sys\n"
        "from PySide6.QtWidgets import QApplication\n"
        "app = QApplication([])\n"
        "from pyql3.gui.main_window import MainWindow\n"
        "window = MainWindow()\n"
        "for action in window.cmap_actions.values():\n"
        "    action.trigger()\n"
        "    window.image_viewer.set_colormap(invert=True)\n"
        "    window.image_viewer.set_colormap(invert=False)\n"
        "print(sorted(m for m in sys.modules if m.startswith('matplotlib') and sys.modules[m]))\n"
    )
    # The window reads and writes ~/.pyql3/config.json; keep it in tmp_path on every platform.
    environment = {**os.environ, "QT_QPA_PLATFORM": "offscreen",
                   "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                         env=environment, cwd=pathlib.Path(__file__).resolve().parent.parent,
                         timeout=120)
    assert out.returncode == 0, out.stderr
    loaded = ast.literal_eval(out.stdout.strip().splitlines()[-1])
    assert "matplotlib.font_manager" not in loaded, loaded
    assert "matplotlib.pyplot" not in loaded, loaded
