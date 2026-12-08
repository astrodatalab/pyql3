"""ASDF files, read as the HDUs the viewer works with (`pyql3/core/asdf_reader.py`).

The files written here have the layout of a Roman WFI product (`roman.meta`, `roman.data`,
`roman.dq`, ...) as plain dicts, which is how `asdf` reads a real one when no Roman package
is installed.
"""
import os
import subprocess
import sys

import asdf
import astropy.units as u
import numpy as np
import pytest
from astropy.coordinates import ICRS
from astropy.io import fits
from astropy.modeling import models
from astropy.time import Time
from gwcs import WCS, coordinate_frames

from pyql3.core.asdf_reader import is_asdf_file, open_asdf
from pyql3.core.file_types import is_asdf_path
from pyql3.core.fits_reader import FitsReader, NoImageData, read_image
from pyql3.core.header_info import build_wcs, data_keywords, data_unit, total_dn_multiplier
from pyql3.services.poller import is_fits_path, is_image_path

NY, NX = 60, 80
PIXEL_DEG = 0.11 / 3600


def distorted_gwcs(ny=NY, nx=NX):
    """A detector-to-sky gwcs with quadratic distortion of about 3 px at the corners."""
    x = models.Polynomial2D(2, c1_0=PIXEL_DEG, c2_0=4e-8, c1_1=-2e-8)
    y = models.Polynomial2D(2, c0_1=PIXEL_DEG, c0_2=-3e-8, c1_1=2e-8)
    transform = (models.Shift(-(nx - 1) / 2) & models.Shift(-(ny - 1) / 2)
                 | models.Mapping((0, 1, 0, 1)) | x & y
                 | models.Pix2Sky_TAN() | models.RotateNative2Celestial(270.0, -29.0, 150.0))
    detector = coordinate_frames.Frame2D(name="detector", axes_order=(0, 1),
                                         unit=(u.pix, u.pix))
    sky = coordinate_frames.CelestialFrame(reference_frame=ICRS(), name="icrs",
                                           unit=(u.deg, u.deg))
    return WCS([(detector, transform), (sky, None)])


def roman_tree(wcs=None):
    rng = np.random.default_rng(7)
    meta = {
        "telescope": "ROMAN",
        "instrument": {"name": "WFI", "detector": "WFI07", "optical_element": "F158"},
        "exposure": {"start_time": Time("2027-03-01T10:00:00.000"),
                     "effective_exposure_time": 139.8, "read_pattern": [[1], [2, 3]]},
        "wcsinfo": {"s_region": "POLYGON ICRS " + " ".join(["270.123456789"] * 8)},
    }
    if wcs is not None:
        meta["wcs"] = wcs
    return {"roman": {
        "meta": meta,
        "data": rng.normal(1.0, 0.1, (NY, NX)).astype(np.float32),
        "dq": rng.integers(0, 2**31, (NY, NX)).astype(np.uint32),
        "err": rng.normal(0.1, 0.01, (NY, NX)).astype(np.float16),
        "amp33": rng.integers(0, 60000, (4, NY, 16)).astype(np.uint16),
    }}


def write_asdf(path, tree, **kwargs):
    """Write `tree`. asdf writes a plain dict's keys in alphabetical order, so the arrays
    of `roman_tree` are stored as amp33, data, dq, err."""
    asdf.AsdfFile(tree).write_to(str(path), **kwargs)
    return str(path)


def ext_of(reader, name):
    return next(idx for idx, ext_name in reader.get_image_extensions() if ext_name == name)


@pytest.fixture
def roman_asdf(tmp_path):
    return write_asdf(tmp_path / "r0000101001001001001_0001_wfi07_f158_cal.asdf",
                      roman_tree(distorted_gwcs()), all_array_compression="lz4")


# ------------------------------------------------------------------ recognising a file


def test_asdf_is_recognised_by_content_and_by_name(roman_asdf, sample_2d_fits, tmp_path):
    renamed = tmp_path / "no_suffix"
    os.replace(roman_asdf, renamed)
    assert is_asdf_file(str(renamed))
    assert not is_asdf_file(sample_2d_fits)
    assert not is_asdf_file(str(tmp_path / "missing.asdf"))

    assert is_asdf_path("/data/r001_cal.ASDF")
    assert not is_asdf_path("/data/.hidden.asdf")
    assert is_image_path("/data/r001_cal.asdf") and is_image_path("/data/a.fits.gz")
    assert not is_fits_path("/data/r001_cal.asdf"), "Save As must not take .asdf for FITS"


def test_gwcs_is_not_imported_until_an_asdf_file_is_opened():
    """A launch that opens only FITS files does not pay for gwcs or lz4, and `main.py`
    reaches the name test through the poller before the splash screen is shown. `asdf`
    is not in the list: `astropy.table` imports it whenever asdf-astropy is installed."""
    code = ("import sys; import pyql3.services.poller, pyql3.core.fits_reader; "
            "print(sorted(m for m in ('gwcs', 'lz4') if m in sys.modules))")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            env=env, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"

    code = ("import sys; import pyql3.core.file_types; "
            "print(sorted(m for m in ('numpy', 'astropy') if m in sys.modules))")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            env=env, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]", "file_types must stay cheap to import"


# ------------------------------------------------------------------ the HDUs


def test_roman_arrays_become_image_extensions(roman_asdf):
    reader = FitsReader(roman_asdf)
    assert reader.is_asdf
    assert reader.get_image_extensions() == [(1, "DATA"), (2, "AMP33"), (3, "DQ"), (4, "ERR")]
    assert reader.current_ext == 1, "the science array opens first, wherever it is stored"
    expected = roman_tree()["roman"]
    np.testing.assert_array_equal(reader.data, expected["data"])
    assert reader.header["ASDFPATH"] == "data"
    assert "BUNIT" not in reader.header, "no unit is stated for a plain array"

    reader.load(roman_asdf, ext=ext_of(reader, "DQ"))
    assert reader.data.dtype == np.uint32
    np.testing.assert_array_equal(reader.data, expected["dq"])

    reader.load(roman_asdf, ext=ext_of(reader, "ERR"))
    assert reader.data.dtype == np.float32, "FITS has no float16"
    np.testing.assert_array_equal(reader.data, expected["err"].astype(np.float32))

    reader.load(roman_asdf, ext=ext_of(reader, "AMP33"))
    assert reader.data.shape == (4, NY, 16)
    reader.close()


def test_an_array_is_read_only_when_its_extension_is_shown(roman_asdf):
    hdul = open_asdf(roman_asdf)
    try:
        assert all(hdu.__dict__.get("data") is None for hdu in hdul)
        assert hdul["DQ"].header["NAXIS1"] == NX and hdul["DQ"].header["NAXIS2"] == NY
        assert hdul["DQ"].header["BITPIX"] == 32
        # Not only unread by the HDU: asdf has not read the block from the file either.
        tree = hdul._asdf_file["roman"]
        assert all(tree[name]._array is None for name in ("data", "dq", "err", "amp33"))
        assert hdul["DATA"].data.shape == (NY, NX)
        assert hdul["DQ"].__dict__.get("data") is None
        assert tree["data"]._array is not None
        assert all(tree[name]._array is None for name in ("dq", "err", "amp33"))
    finally:
        hdul.close()


def test_metadata_is_in_the_primary_header(roman_asdf):
    reader = FitsReader(roman_asdf)
    primary = reader.get_header(ext=0)
    assert primary["TELESCOP"] == "ROMAN"
    assert primary["INSTRUME"] == "WFI"
    assert primary["DETECTOR"] == "WFI07"
    assert primary["FILTER"] == "F158"
    assert primary["DATE-OBS"] == "2027-03-01T10:00:00.000"
    assert primary["EXPTIME"] == 139.8
    assert primary["meta.instrument.optical_element"] == "F158"
    assert primary["meta.exposure.read_pattern"] == "[[1], [2, 3]]"
    assert primary["meta.wcsinfo.s_region"].count("270.123456789") == 8
    assert not any("asdf_library" in key for key in primary)
    # The integration time is borrowed from the primary, as for an OSIRIS extension.
    assert reader.reference_header() is primary
    reader.close()


def test_placeholder_exposure_time_is_not_an_exptime(tmp_path):
    tree = roman_tree()
    tree["roman"]["meta"]["exposure"]["effective_exposure_time"] = -999999.0
    reader = FitsReader(write_asdf(tmp_path / "fake.asdf", tree))
    assert "EXPTIME" not in reader.get_header(ext=0)
    assert reader.get_header(ext=0)["meta.exposure.effective_exposure_time"] == -999999.0
    reader.close()


def test_a_value_too_long_for_a_card_is_kept_as_a_comment(tmp_path):
    tree = roman_tree()
    key = "a_rather_long_branch_name.another_long_branch_name.and_a_long_leaf_name"
    node = tree["roman"]["meta"]
    for part in key.split(".")[:-1]:
        node = node.setdefault(part, {})
    node[key.split(".")[-1]] = "a value long enough to run past the end of the card"
    tree["roman"]["meta"]["observer"] = "Café"
    path = write_asdf(tmp_path / "long.asdf", tree)

    reader = FitsReader(path)
    primary = reader.get_header(ext=0)
    comments = "".join(str(line) for line in primary["COMMENT"])
    assert f"meta.{key} = a value long enough" in comments
    assert primary["meta.observer"] == "Caf?"
    out = tmp_path / "long.fits"
    reader.save(str(out))
    assert fits.getheader(out)["meta.observer"] == "Caf?", "the header must be writable"
    reader.close()


def test_a_quantity_states_its_unit(tmp_path):
    tree = roman_tree()
    tree["roman"]["data"] = tree["roman"]["data"] * (u.DN / u.s)
    reader = FitsReader(write_asdf(tmp_path / "quantity.asdf", tree))
    assert reader.header["BUNIT"] == "DN / s"
    # With the exposure time in the primary header, that is enough for Total DN.
    keywords = data_keywords(reader.header, reader.reference_header(), reader.data.dtype)
    unit = data_unit(keywords)
    assert unit.is_rate and unit.reason == ""
    assert total_dn_multiplier(keywords) == 139.8
    assert isinstance(reader.data, np.ndarray) and not hasattr(reader.data, "unit")
    np.testing.assert_array_equal(reader.data, roman_tree()["roman"]["data"])
    reader.close()


def test_the_array_named_data_opens_first(tmp_path):
    tree = {"weights": np.ones((5, 6), np.float32), "spectrum": np.arange(9.0),
            "science": {"data": np.full((5, 6), 3.0, np.float32)},
            "zeros": {"data": np.zeros((2, 2))}}
    reader = FitsReader(write_asdf(tmp_path / "generic.asdf", tree))
    assert reader.get_image_extensions() == [
        (1, "SCIENCE.DATA"), (2, "ZEROS.DATA"), (3, "WEIGHTS")]
    assert float(reader.data[0, 0]) == 3.0
    reader.close()


def test_asdf_without_an_image_has_no_data(tmp_path):
    path = write_asdf(tmp_path / "table.asdf", {"spectrum": np.arange(9.0), "note": "x"})
    with pytest.raises(NoImageData):
        FitsReader().load(path, require_data=True)
    with pytest.raises(NoImageData):
        read_image(path)


def test_a_truncated_asdf_leaves_the_reader_on_its_file(sample_2d_fits, tmp_path):
    """A frame still being copied, cut inside the array that would be shown: the load raises
    and the reader keeps what it held. (Cut after that array, the file opens, as a FITS
    file cut after its first HDU does, and a later array fails when it is selected.)"""
    whole = write_asdf(tmp_path / "whole.asdf", {"roman": {"data": roman_tree()["roman"]["data"]}})
    partial = tmp_path / "partial.asdf"
    with open(whole, "rb") as source:
        partial.write_bytes(source.read()[:os.path.getsize(whole) // 2])
    reader = FitsReader(sample_2d_fits)
    # asdf raises a different error for each place a file is cut, none of them its own.
    with pytest.raises(Exception):  # noqa: B017
        reader.load(str(partial), require_data=True)
    assert reader.filepath == sample_2d_fits and reader.data is not None
    reader.close()


# ------------------------------------------------------------------ the WCS


def test_the_fitted_wcs_follows_the_gwcs(roman_asdf):
    gwcs = distorted_gwcs()
    reader = FitsReader(roman_asdf)
    header = reader.header
    assert header["CTYPE1"] == "RA---TAN-SIP" and header["RADESYS"] == "ICRS"
    assert header["SIPMXERR"] < 0.01
    wcs, problem = build_wcs(header)
    assert problem == "" and wcs.sip is not None

    xs, ys = np.meshgrid(np.linspace(0, NX - 1, 9), np.linspace(0, NY - 1, 7))
    ra, dec = gwcs(xs, ys)
    fitted_ra, fitted_dec = wcs.pixel_to_world_values(xs, ys)
    offset = np.hypot((ra - fitted_ra) * np.cos(np.radians(dec)), dec - fitted_dec)
    assert offset.max() / PIXEL_DEG < 0.01

    # The distortion is in the fit: the linear terms alone are pixels away at a corner.
    linear = wcs.wcs_pix2world([[0.0, 0.0]], 0)[0]
    corner_ra, corner_dec = gwcs(0.0, 0.0)
    assert np.hypot((linear[0] - corner_ra) * np.cos(np.radians(corner_dec)),
                    linear[1] - corner_dec) / PIXEL_DEG > 1.0

    back_x, back_y = wcs.world_to_pixel_values(ra, dec)
    assert np.hypot(back_x - xs, back_y - ys).max() < 0.02
    reader.close()


def test_the_wcs_is_given_to_arrays_of_the_science_shape_only(roman_asdf):
    reader = FitsReader(roman_asdf)
    for name in ("DQ", "ERR"):
        assert "CRVAL1" in reader.get_header(ext=ext_of(reader, name))
    assert "CRVAL1" not in reader.get_header(ext=ext_of(reader, "AMP33"))
    assert "CRVAL1" not in reader.get_header(ext=0)
    reader.close()


def test_a_cube_with_a_gwcs_opens_without_a_wcs_and_says_why(tmp_path):
    tree = roman_tree(distorted_gwcs())
    tree["roman"]["data"] = np.zeros((3, NY, NX), np.uint16)
    reader = FitsReader(write_asdf(tmp_path / "uncal.asdf", tree))
    assert reader.data.shape == (3, NY, NX)
    assert "CRVAL1" not in reader.header
    assert "No WCS is shown" in " ".join(str(c) for c in reader.get_header(ext=0)["COMMENT"])
    reader.close()


# ------------------------------------------------------------------ saving


def test_saving_writes_a_fits_copy_and_never_the_asdf(roman_asdf, tmp_path):
    before = open(roman_asdf, "rb").read()
    reader = FitsReader(roman_asdf)
    for target in (None, roman_asdf, str(tmp_path / "other.asdf")):
        with pytest.raises(ValueError, match="does not write"):
            reader.save(target)
    assert open(roman_asdf, "rb").read() == before
    assert reader.data is not None, "a refused save left the reader as it was"

    out = tmp_path / "copy.fits"
    reader.save(str(out))
    expected = roman_tree()["roman"]
    with fits.open(out) as copy:
        assert [hdu.name for hdu in copy] == ["PRIMARY", "DATA", "AMP33", "DQ", "ERR"]
        np.testing.assert_array_equal(copy["DATA"].data, expected["data"])
        np.testing.assert_array_equal(copy["DQ"].data, expected["dq"])
        np.testing.assert_array_equal(copy["AMP33"].data, expected["amp33"])
        assert copy[0].header["FILTER"] == "F158"
        assert copy["DATA"].header["CTYPE1"] == "RA---TAN-SIP"
    # The reader is back on the ASDF file, open.
    assert reader.is_asdf and reader.filepath == roman_asdf
    np.testing.assert_array_equal(reader.data, expected["data"])
    reader.close()


# ------------------------------------------------------------------ in the window


def test_main_window_shows_an_asdf_file(qapp, roman_asdf):
    from pyql3.gui.main_window import MainWindow

    win = MainWindow()
    assert win.load_fits(roman_asdf, show_errors=False), win._last_load_error
    viewer = win.image_viewer
    assert viewer.raw_data.shape == (NY, NX)
    assert win.windowTitle().endswith("_cal.asdf")
    combo = viewer.combo_ext
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "1: DATA", "2: AMP33", "3: DQ", "4: ERR"]
    assert viewer.value_unit_label() == "Unknown"
    assert not viewer.total_dn_available

    ra, dec = distorted_gwcs()(10.0, 20.0)
    shown_ra, shown_dec = viewer.wcs.pixel_to_world_values(10.0, 20.0)
    assert abs(shown_ra - ra) * 3600 < 0.01 and abs(shown_dec - dec) * 3600 < 0.01

    combo.setCurrentIndex(combo.findText("3: DQ"))
    win.on_extension_changed(combo.currentIndex())
    assert viewer.raw_data.dtype == np.uint32
    assert viewer.wcs is not None and viewer.wcs.wcs.lng == 0
    win.close()


def test_header_editor_offers_save_as_for_an_asdf_file(qapp, roman_asdf, tmp_path, monkeypatch):
    """There is no ASDF file to save a header into, so Save Header goes to Save FITS As."""
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from pyql3.gui.dialogs.header_editor import HeaderEditorDialog
    from pyql3.gui.main_window import MainWindow

    win = MainWindow()
    assert win.load_fits(roman_asdf, show_errors=False)
    out = tmp_path / "edited.fits"
    asked = []
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: asked.append(a) or
                                     QMessageBox.StandardButton.No))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (str(out), "")))
    before = open(roman_asdf, "rb").read()
    editor = HeaderEditorDialog(win.fits_reader, parent=win)
    editor.save_header()
    assert asked == [], "an in-place save was offered for a file that is not written"
    assert out.exists() and fits.getheader(out, "DATA")["ASDFPATH"] == "data"
    assert open(roman_asdf, "rb").read() == before
    editor.close()
    win.close()


def test_arithmetic_reads_an_asdf_operand(qapp, roman_asdf):
    from pyql3.gui.tools.arithmetic import ArithmeticDialog

    dialog = ArithmeticDialog()
    dialog.txt1_file.setText(roman_asdf)
    data, header, name = dialog.get_operand_data(1, dialog.txt1_file, dialog.spin1)
    np.testing.assert_array_equal(data, roman_tree()["roman"]["data"].astype(float))
    assert header["ASDFPATH"] == "data" and name.endswith("_cal.asdf")
    dialog.close()


def test_poller_announces_an_asdf_file(qapp, roman_asdf, tmp_path):
    from pyql3.services.poller import DirectoryPoller

    poller = DirectoryPoller()
    poller._add_candidate(roman_asdf)
    poller._add_candidate(str(tmp_path / "notes.txt"))
    assert list(poller._pending) == [roman_asdf]
