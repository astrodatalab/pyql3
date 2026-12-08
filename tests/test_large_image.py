"""A large 2-D image, ASDF or FITS, shown from its file a region at a time
(`core/lazy_image.py`, `gui/viewers/large_image_item.py`). The size above which an image
counts as large is lowered so that a 1 MB file is one."""
import warnings

import asdf
import numpy as np
import pytest
from astropy.io import fits
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QApplication

from pyql3.core import lazy_image
from pyql3.core.fits_reader import FitsReader, read_image
from pyql3.core.lazy_image import LazyImage

NY, NX = 400, 600


def tree():
    rng = np.random.default_rng(11)
    return {"roman": {
        "data": rng.normal(1.0, 0.1, (NY, NX)).astype(np.float32),
        "dq": rng.integers(0, 2 ** 31, (NY, NX)).astype(np.uint32),
        "err": rng.normal(0.1, 0.01, (NY, NX)).astype(np.float16),
        "thumbnail": rng.normal(1.0, 0.1, (40, 60)).astype(np.float32),
    }}


@pytest.fixture
def large_threshold(monkeypatch):
    monkeypatch.setattr(lazy_image, "LARGE_IMAGE_BYTES", 100_000)
    monkeypatch.setattr(lazy_image, "OVERVIEW_SIDE", 100)


@pytest.fixture(params=["lz4", "uncompressed"])
def large_asdf(request, tmp_path, large_threshold):
    path = tmp_path / "mosaic_coadd.asdf"
    kwargs = {}
    if request.param == "lz4":
        kwargs = {"all_array_compression": "lz4",
                  "compression_kwargs": {"compression_block_size": 8192}}
    asdf.AsdfFile(tree()).write_to(str(path), **kwargs)
    return str(path)


def write_fits(path, **kwargs):
    """The arrays of `tree()` as a multi-extension FITS file. `err` is written as float32,
    FITS having no float16; its values are the float16 ones."""
    arrays = tree()["roman"]
    hdus = [fits.PrimaryHDU()]
    for name, array in arrays.items():
        if array.dtype == np.float16:
            array = array.astype(np.float32)
        hdus.append(fits.ImageHDU(array, name=name.upper()))
    fits.HDUList(hdus).writeto(str(path), **kwargs)
    return str(path)


@pytest.fixture(params=["lz4", "uncompressed", "fits"])
def large_file(request, tmp_path, large_threshold):
    """The same four arrays in each format a large image is read from."""
    if request.param == "fits":
        return write_fits(tmp_path / "mosaic.fits")
    kwargs = {}
    if request.param == "lz4":
        kwargs = {"all_array_compression": "lz4",
                  "compression_kwargs": {"compression_block_size": 8192}}
    path = tmp_path / "mosaic_coadd.asdf"
    asdf.AsdfFile(tree()).write_to(str(path), **kwargs)
    return str(path)


def ext_of(reader, name):
    return next(idx for idx, ext_name in reader.get_image_extensions() if ext_name == name)


# ------------------------------------------------------------------ the reader


def test_a_large_array_is_given_as_a_lazy_image(large_asdf):
    reader = FitsReader(large_asdf)
    expected = tree()["roman"]
    assert isinstance(reader.data, LazyImage) and reader.data.shape == (NY, NX)
    np.testing.assert_array_equal(reader.data[10:20, 30:50], expected["data"][10:20, 30:50])
    # asdf itself has read nothing.
    assert reader.hdul._asdf_file["roman"]["data"]._array is None

    reader.load(large_asdf, ext=ext_of(reader, "ERR"))
    assert isinstance(reader.data, LazyImage) and reader.data.dtype == np.float32
    np.testing.assert_array_equal(reader.data[::7, ::9],
                                  expected["err"].astype(np.float32)[::7, ::9])

    reader.load(large_asdf, ext=ext_of(reader, "THUMBNAIL"))
    assert isinstance(reader.data, np.ndarray), "a small array is read whole, as before"

    source = reader.hdul[ext_of(reader, "ERR")]._source
    reader.close()
    assert source._file.closed, "closing the reader must release the file (Windows)"


def test_a_large_array_asdf_cannot_seek_in_is_read_whole(tmp_path, large_threshold):
    """zlib can only be decompressed from the start of the block."""
    path = str(tmp_path / "zlib.asdf")
    asdf.AsdfFile(tree()).write_to(path, all_array_compression="zlib")
    reader = FitsReader(path)
    assert isinstance(reader.data, np.ndarray)
    np.testing.assert_array_equal(reader.data, tree()["roman"]["data"])
    reader.close()


# ------------------------------------------------------------------ FITS


def scaled_fits(path, array, bscale=1, bzero=0, blank=None):
    """Write `array` and then state a scaling for it, so the file stores `array` itself."""
    fits.PrimaryHDU(array).writeto(str(path))
    with fits.open(str(path), mode="update", do_not_scale_image_data=True) as hdul:
        if (bscale, bzero) != (1, 0):
            hdul[0].header["BSCALE"] = bscale
            hdul[0].header["BZERO"] = bzero
        if blank is not None:
            hdul[0].header["BLANK"] = blank
    return str(path)


FITS_CASES = {
    "float32": lambda v: (v.astype(np.float32), {}),
    "float64": lambda v: (v, {}),
    "int16": lambda v: (v.astype(np.int16), {}),
    "uint16": lambda v: ((v + 30000).astype(np.uint16), {}),
    "uint32": lambda v: ((v + 3e9).astype(np.uint32), {}),
    "int64": lambda v: (v.astype(np.int64), {}),
    "uint8": lambda v: ((v % 255).astype(np.uint8), {}),
    "scaled int16 with BLANK": lambda v: (v.astype(np.int16),
                                          dict(bscale=1e-2, bzero=2000.0, blank=-32768)),
    "scaled int32 with BLANK": lambda v: (v.astype(np.int32),
                                          dict(bscale=0.5, bzero=-7.0, blank=5)),
    "BLANK alone": lambda v: (v.astype(np.int16), dict(blank=7)),
    "scaled float32": lambda v: (v.astype(np.float32), dict(bscale=2.0, bzero=1.0)),
}


@pytest.mark.parametrize("case", list(FITS_CASES))
def test_a_large_fits_image_reads_what_astropy_reads(case, tmp_path, large_threshold):
    """Every pixel type and scaling: the region read must equal the same slice of
    `fits.getdata`, type included, which is what the viewer shows for a small file."""
    values = np.random.default_rng(2).normal(0, 100, (331, 407))
    array, scaling = FITS_CASES[case](values)
    if "blank" in scaling:
        array[::17, ::13] = scaling["blank"]
    if scaling:
        path = scaled_fits(tmp_path / "image.fits", array, **scaling)
    else:
        path = str(tmp_path / "image.fits")
        fits.PrimaryHDU(array).writeto(path)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        truth = fits.getdata(path)

    reader = FitsReader(path)
    lazy = reader.data
    assert isinstance(lazy, LazyImage)
    assert lazy.dtype == truth.dtype.newbyteorder("=")
    assert "data" not in reader.hdul[0].__dict__, "astropy read the whole array"
    for key in ((slice(None), slice(None)), (slice(5, 190, 7), slice(3, 300, 11)),
                (slice(None, None, -3), slice(10, 20))):
        np.testing.assert_array_equal(lazy[key], truth[key])
    assert np.isnan(truth).any() == ("blank" in scaling)
    reader.close()
    assert lazy.source._file.closed


def test_fits_that_cannot_be_read_by_region_is_read_whole(tmp_path, large_threshold):
    """gzip can only be decompressed from the start, a tile-compressed image is not one
    block, and a cube is not covered."""
    values = np.random.default_rng(4).normal(0, 1, (120, 160)).astype(np.float32)
    gz = str(tmp_path / "image.fits.gz")
    fits.PrimaryHDU(values).writeto(gz)
    tiled = str(tmp_path / "image.fits.fz")
    fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(values)]).writeto(tiled)
    cube = str(tmp_path / "cube.fits")
    fits.PrimaryHDU(np.stack([values] * 3)).writeto(cube)
    for path in (gz, tiled, cube):
        reader = FitsReader(path)
        assert isinstance(reader.data, np.ndarray), path
        reader.close()


def test_a_truncated_large_fits_leaves_the_reader_on_its_file(tmp_path, sample_2d_fits,
                                                              large_threshold):
    """A frame still being written. No pixel of a large image is read by `load()`, so the
    file's length is what refuses it, before the reader lets go of the file it holds."""
    whole = write_fits(tmp_path / "whole.fits")
    partial = tmp_path / "partial.fits"
    with open(whole, "rb") as source:
        partial.write_bytes(source.read()[:400_000])
    reader = FitsReader(sample_2d_fits)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(OSError):
            reader.load(str(partial), require_data=True)
    assert reader.filepath == sample_2d_fits and isinstance(reader.data, np.ndarray)
    reader.close()


def test_a_large_fits_extension_and_its_small_neighbour(tmp_path, large_threshold):
    path = write_fits(tmp_path / "mosaic.fits")
    expected = tree()["roman"]
    reader = FitsReader(path)
    assert not reader.is_asdf and isinstance(reader.data, LazyImage)
    reader.load(path, ext=ext_of(reader, "DQ"))
    assert reader.data.dtype == np.uint32
    np.testing.assert_array_equal(reader.data[3:40:5, 7:90:3], expected["dq"][3:40:5, 7:90:3])
    first = reader.data
    reader.load(path, ext=ext_of(reader, "DQ"))
    assert reader.data is first, "an unchanged file must reuse the reader it opened"
    reader.load(path, ext=ext_of(reader, "THUMBNAIL"))
    assert isinstance(reader.data, np.ndarray)
    reader.close()
    assert first.source._file.closed


def test_a_large_image_is_not_converted_or_read_whole(large_file, tmp_path):
    large_asdf = large_file
    reader = FitsReader(large_asdf)
    out = tmp_path / "copy.fits"
    with pytest.raises(ValueError, match="too large"):
        reader.save(str(out))
    assert not out.exists() and isinstance(reader.data, LazyImage)
    reader.close()
    with pytest.raises(ValueError, match="too large"):
        read_image(large_asdf)


# ------------------------------------------------------------------ the window


@pytest.fixture
def large_window(qapp, large_file):
    large_asdf = large_file
    from pyql3.gui.main_window import MainWindow

    win = MainWindow()
    win.resize(900, 700)
    win.show()
    QApplication.processEvents()
    assert win.load_fits(large_asdf, show_errors=False), win._last_load_error
    win.refused = []
    win.tool_unavailable_for_large_image = lambda: win.refused.append(True)
    yield win
    win.close()


def show(viewer, x0, y0, width, height):
    """Put a window of the image in view and read the tile for it now, not after the delay."""
    viewer.imv.getView().setRange(QRectF(x0, y0, width, height), padding=0)
    viewer.update_detail()
    return viewer.imv.getImageItem().detail_window


def test_the_overview_covers_the_full_image(large_window):
    viewer = large_window.image_viewer
    item = viewer.imv.getImageItem()
    assert viewer.large_image
    # The viewer's plane is (x, y): the transpose of the stored array.
    assert viewer.display_data.shape == (NX, NY)
    assert (item.width(), item.height()) == (NX, NY)
    assert item.boundingRect() == QRectF(0, 0, NX, NY)
    np.testing.assert_array_equal(item.image, tree()["roman"]["data"].T[::6, ::6])
    # Fit shows the whole image, so regions and the readout are in full-resolution pixels.
    viewer.main_zoom_fit()
    shown = viewer.imv.getView().viewRect()
    assert shown.contains(QRectF(0, 0, NX, NY))


def test_zooming_in_reads_a_full_resolution_tile(large_window):
    viewer = large_window.image_viewer
    item = viewer.imv.getImageItem()
    truth = tree()["roman"]["data"].T
    view = viewer.imv.getView()
    # Eight image pixels per screen pixel: the overview, every sixth pixel, is enough.
    assert show(viewer, 0, 0, view.width() * 8, view.height() * 8) is None
    assert not item.detail.isVisible()

    x0, y0, x1, y1, step = show(viewer, 200, 100, 90, 70)
    assert step == 1 and x0 <= 200 and y0 <= 100 and x1 >= 290 and y1 >= 170
    np.testing.assert_array_equal(item.detail.image, truth[x0:x1, y0:y1])
    assert item.detail.isVisible()
    # Placed on its own pixels: the tile's corner maps to (x0, y0) of the ImageItem.
    corner = item.detail.mapToParent(0.0, 0.0)
    assert (corner.x(), corner.y()) == (x0, y0)

    # A short pan stays inside the tile; a long one reads another.
    assert show(viewer, 205, 104, 90, 70) == (x0, y0, x1, y1, step)
    moved = show(viewer, 450, 300, 90, 70)
    assert moved != (x0, y0, x1, y1, step)
    np.testing.assert_array_equal(item.detail.image, truth[moved[0]:moved[2], moved[1]:moved[3]])


def test_the_tile_is_strided_when_a_screen_pixel_covers_several(large_window):
    viewer = large_window.image_viewer
    item = viewer.imv.getImageItem()
    view = viewer.imv.getView()
    truth = tree()["roman"]["data"].T
    # Three image pixels per screen pixel: coarser than full resolution, finer than the
    # overview's six.
    x0, y0, x1, y1, step = show(viewer, 0, 0, view.width() * 3, view.height() * 3)
    assert step == 3 and x0 % 3 == 0 and y0 % 3 == 0
    np.testing.assert_array_equal(item.detail.image, truth[x0:x1:3, y0:y1:3])


def test_the_tile_follows_scaling_levels_and_orientation(large_window):
    viewer = large_window.image_viewer
    item = viewer.imv.getImageItem()
    truth = tree()["roman"]["data"].T

    show(viewer, 200, 100, 90, 70)
    item.setLevels((0.9, 1.1))
    assert tuple(item.detail.levels) == (0.9, 1.1)

    viewer.combo_scale.setCurrentText("Negative")
    viewer.apply_contrast()
    assert item.detail_window is None, "a tile rendered for the old scaling was left up"
    x0, y0, x1, y1, _ = show(viewer, 200, 100, 90, 70)
    np.testing.assert_array_equal(item.detail.image, -truth[x0:x1, y0:y1])
    assert tuple(item.detail.levels) == tuple(item.levels)

    viewer.combo_scale.setCurrentText("Linear")
    viewer.flip = True
    viewer.rot_angle = 90
    viewer.refresh_display()
    turned = np.rot90(np.flip(truth, axis=0), k=1)
    assert viewer.display_data.shape == turned.shape == (NY, NX)
    assert (item.width(), item.height()) == (NY, NX)
    np.testing.assert_array_equal(item.image, turned[::6, ::6])
    x0, y0, x1, y1, _ = show(viewer, 100, 200, 90, 70)
    np.testing.assert_array_equal(item.detail.image, turned[x0:x1, y0:y1])
    assert viewer.display_data[123, 45] == turned[123, 45]
    # orig <-> display still uses the full image's size
    assert viewer.orig_to_display(*viewer.display_to_orig(123, 45)) == (123, 45)


def test_integer_data_and_other_scalings_render(large_window):
    win = large_window
    viewer = win.image_viewer
    combo = viewer.combo_ext
    combo.setCurrentIndex(next(i for i in range(combo.count())
                               if combo.itemText(i).endswith("DQ")))
    win.on_extension_changed(combo.currentIndex())
    assert viewer.large_image and viewer.display_data.dtype == np.uint32
    for scale in ("Logarithmic", "Sqrt", "AsinH", "HistEq"):
        viewer.combo_scale.setCurrentText(scale)
        viewer.apply_contrast()
        assert show(viewer, 200, 100, 90, 70) is not None
        tile = viewer.imv.getImageItem().detail.image
        assert np.issubdtype(tile.dtype, np.floating) and np.isfinite(tile).all()


def test_a_small_extension_goes_back_to_an_ordinary_image(large_window):
    win = large_window
    viewer = win.image_viewer
    item = viewer.imv.getImageItem()
    show(viewer, 200, 100, 90, 70)
    combo = viewer.combo_ext
    combo.setCurrentIndex(next(i for i in range(combo.count())
                               if combo.itemText(i).endswith("THUMBNAIL")))
    win.on_extension_changed(combo.currentIndex())
    assert not viewer.large_image and isinstance(viewer.raw_data, np.ndarray)
    assert (item.width(), item.height()) == (60, 40)
    assert item.detail_window is None and not item.detail.isVisible()
    viewer.update_detail()
    assert item.detail_window is None


def test_array_tools_are_refused_and_geometry_tools_open(large_window):
    win = large_window
    assert win.open_statistics() is None and win.open_photometry() is None
    assert win.open_arithmetic_tool() is None
    assert len(win.refused) == 3, "each refusal must say why"
    assert win.open_region_list() is not None
    assert len(win.refused) == 3


def test_loading_a_large_image_closes_the_array_tools(qapp, large_file, sample_2d_fits):
    large_asdf = large_file
    """An open Statistics tool recomputes on every new plane, and a large image is not an
    array it can compute on."""
    from pyql3.gui.main_window import MainWindow

    win = MainWindow()
    assert win.load_fits(sample_2d_fits, show_errors=False)
    statistics = win.open_statistics()
    regions = win.open_region_list()
    assert statistics.isVisible() and regions.isVisible()
    assert win.load_fits(large_asdf, show_errors=False), win._last_load_error
    assert not statistics.isVisible(), "an array tool was left open on a large image"
    assert regions.isVisible()
    win.close()


def test_save_as_says_why_a_large_image_is_not_written(large_window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    win = large_window
    out = tmp_path / "copy.fits"
    shown = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (str(out), "")))
    monkeypatch.setattr(QMessageBox, "critical",
                        staticmethod(lambda *args, **k: shown.append(args[2])))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    win.save_file_as()
    assert not out.exists() and len(shown) == 1 and "too large" in shown[0]
    assert win.image_viewer.large_image, "the refused save left the image on screen"


def test_closing_the_window_releases_the_file(large_window):
    win = large_window
    viewer = win.image_viewer
    source = viewer.raw_data.source
    show(viewer, 200, 100, 90, 70)
    win.close()
    assert source._file.closed
    assert viewer.raw_data is None and viewer._overview is None
    assert not viewer.imv.getImageItem().detail.isVisible()


def test_an_ordinary_fits_image_is_unchanged(qapp, sample_2d_fits):
    """The viewer's own ImageItem behaves as the stock one for everything else."""
    from pyql3.gui.main_window import MainWindow

    win = MainWindow()
    assert win.load_fits(sample_2d_fits, show_errors=False)
    viewer = win.image_viewer
    item = viewer.imv.getImageItem()
    data = fits.getdata(sample_2d_fits)
    assert not viewer.large_image
    assert (item.width(), item.height()) == data.T.shape
    np.testing.assert_array_equal(item.image, data.T)
    viewer.update_detail()
    assert item.detail_window is None and not item.detail.isVisible()
    win.close()
