"""The image viewer's colormaps, without matplotlib.

Each entry of Display > Colormap is either one of pyqtgraph's own maps or a 256-row RGB table in
`pyql3/data/colormaps` (Crameri, ColorBrewer and matplotlib maps, written once from cmcrameri 1.9
and matplotlib 3.11.1; provenance and licences in that directory's NOTICE.txt). matplotlib is
deliberately not a dependency: loading it without a font cache took 12 s, at every launch of the
bundled application (BUGS.md R96, and the matplotlib rule in AGENTS.md under Packaging).
"""
import functools
import os

import numpy as np
import pyqtgraph as pg

from pyql3 import get_resource_path

MENU_GROUPS = (
    ("Perceptually Uniform", ("viridis", "plasma", "inferno", "magma", "cividis")),
    ("Sequential", ("gray", "Blues", "YlOrBr", "hot")),
    ("Scientific", ("cmc.oslo", "cmc.grayC", "cmc.devon", "cmc.lapaz", "cmc.vik", "cmc.roma")),
    ("Diverging", ("RdBu", "coolwarm", "bwr", "seismic", "Spectral")),
)
DEFAULT = "cmc.oslo"
FALLBACK = "viridis"


@functools.cache
def _stops(name):
    """`(positions, 8-bit RGBA colours)` of the map called `name`, or None if there is none."""
    path = get_resource_path(os.path.join("pyql3", "data", "colormaps", f"{name}.txt"))
    if os.path.isfile(path):
        rgb = np.loadtxt(path, ndmin=2)
        rgba = np.column_stack([np.rint(255 * rgb), np.full(len(rgb), 255)]).astype(np.uint8)
        return np.linspace(0.0, 1.0, len(rgb)), rgba
    # pyqtgraph's own maps, listed from the files it ships. pg.colormap.get(name) returns the
    # instance pyqtgraph caches, so only its stops are taken from it, never the object.
    if name in pg.colormap.listMaps():
        return pg.colormap.get(name).getStops(mode=pg.ColorMap.BYTE)
    return None


def get(name, reverse=False):
    """A new `pg.ColorMap` for `name`, reversed if asked, or None when there is no such map."""
    stops = _stops(name)
    if stops is None:
        return None
    pos, colour = stops
    if reverse:
        pos, colour = 1.0 - pos[::-1], colour[::-1]
    return pg.ColorMap(pos=pos, color=colour, name=name)
