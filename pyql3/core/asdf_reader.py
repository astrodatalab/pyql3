"""Read an ASDF file as the list of image HDUs the rest of the application works with.

`FitsReader`, the viewer and every tool read FITS headers, so an ASDF file is presented as
one: a header-only primary HDU holding the file's metadata, then one image extension per
2-D or 3-D numeric array in the tree. Written for Roman WFI products (`roman.data`,
`roman.dq`, `roman.err`, ..., `roman.meta`), whose layout needs no Roman package to read:
the arrays, times and the gwcs are standard ASDF types, and a Roman tag `asdf` does not
recognise comes back as a plain dict. Any other ASDF file with image arrays opens the same
way.

Three things are not a copy of the file:

- **The WCS is a fit.** ASDF stores a gwcs object, which the viewer cannot evaluate. Each 2-D
  extension with the science array's shape gets the TAN-SIP header that
  `gwcs.WCS.to_fits_sip()` fits to it. `SIPMXERR` in that header is the largest difference
  from the gwcs, in pixels.
- **A unit is stated only where the file states one**: `BUNIT` is written for an array
  stored as a quantity, and for no other.
- **float16 arrays are read as float32**, because FITS has no 16-bit float.

No Qt import. `asdf` is imported inside `open_asdf`, and reading the file is what imports
`gwcs` and `lz4`, so a launch that opens only FITS files does not pay for those.
"""
import math
import struct
import warnings

import numpy as np
from astropy.io import fits

from pyql3.core import lazy_image
from pyql3.core.lazy_image import LazyImage, Lz4BlockSource, RawBlockSource, UnsupportedStorage

#: The first bytes of every ASDF file.
_MAGIC = b"#ASDF"

#: Branches of the tree that describe the file, not the observation.
_SKIPPED_BRANCHES = ("asdf_library", "history")

#: Array names opened first when present; otherwise the first array in the file is.
_SCIENCE_NAMES = ("data", "sci")

#: FITS keywords written beside the HIERARCH cards, and where under `meta` each is read
#: from. The first path that holds a value is used.
_STANDARD_KEYWORDS = (
    ("TELESCOP", ("telescope",)),
    ("INSTRUME", ("instrument.name",)),
    ("DETECTOR", ("instrument.detector",)),
    ("FILTER", ("instrument.optical_element",)),
    ("DATE-OBS", ("exposure.start_time",)),
    ("EXPTIME", ("exposure.effective_exposure_time", "exposure.exposure_time")),
)

#: Cards of a `to_fits_sip()` header that describe the array, which the HDU states itself.
_NOT_WCS = ("SIMPLE", "BITPIX", "NAXIS", "EXTEND", "XTENSION", "PCOUNT", "GCOUNT")

#: The accuracy asked of the SIP fit, in pixels. The fit's degree is raised until it is met.
_SIP_MAX_ERROR = 0.01

#: Longest list written as one card. A longer one is left out of the header.
_LIST_LIMIT = 200


def is_asdf_file(path):
    """True if the file at `path` begins with the ASDF magic bytes, whatever its name."""
    try:
        with open(path, "rb") as handle:
            return handle.read(len(_MAGIC)) == _MAGIC
    except OSError:
        return False


class AsdfHDUList(fits.HDUList):
    """The HDUs built from an ASDF file. Holds the file open, because an array is read from
    it when its extension is first shown; `close()` closes it."""

    source_format = "asdf"

    def __init__(self, hdus=(), file=None, asdf_file=None):
        # `file` is astropy's own argument: `HDUList.writeto` builds a second list of this
        # class around the file it writes.
        super().__init__(list(hdus), file=file)
        self._asdf_file = asdf_file

    def close(self, *args, **kwargs):
        # astropy's close looks at every HDU's data, which would read each array not yet
        # read, from a file that is about to be closed.
        for hdu in self:
            if isinstance(hdu, _LazyImageHDU):
                hdu._load = None
                hdu.release_large_image()
        if self._asdf_file is not None:
            self._asdf_file.close()
            self._asdf_file = None
        super().close(*args, **kwargs)


class _LazyImageHDU(fits.ImageHDU):
    """An image extension whose array is read on first use of `.data`.

    A Roman level 2 file holds six 4088 x 4088 arrays, compressed; reading all of them to
    show one made a file slow to open. The header states the array's shape and type from
    the start, so the extension can be listed and matched by shape without reading it.
    Once read, the array is assigned through `ImageHDU`'s own setter and this is an
    ordinary HDU, which `HDUList.writeto` writes like any other.
    """

    def __init__(self, load, shape, dtype, header, name, region_source=None):
        self._load = None
        super().__init__(header=header, name=name)
        self._load = load
        self._region_source = region_source
        self._source = None
        self._large = None
        self._array_dtype = np.dtype(dtype)
        _state_shape(self.header, shape, dtype)

    def large_image(self):
        """A `LazyImage` over this array when it is too large to read whole and is stored so
        that a region can be read (`_region_source`), else None, and `.data` is the way to
        read it. The same object each time; `AsdfHDUList.close` closes its file."""
        if self._large is None and self._region_source is not None:
            make, self._region_source = self._region_source, None
            self._source = make()
            if self._source is not None:
                self._large = LazyImage(self._source, dtype=self._array_dtype)
        return self._large

    def release_large_image(self):
        self._region_source = None
        if self._source is not None:
            self._source.close()
        self._source = self._large = None

    @property
    def data(self):
        load, self._load = self._load, None
        if load is not None:
            try:
                fits.ImageHDU.data.__set__(self, load())
            except BaseException:
                self._load = load       # a failed read can be tried again
                raise
        return self.__dict__.get("data")

    @data.setter
    def data(self, value):
        self._load = None
        fits.ImageHDU.data.__set__(self, value)


def _state_shape(header, shape, dtype):
    """Write `BITPIX` and the `NAXIS` cards of an array that has not been read."""
    header["BITPIX"] = fits.hdu.image.DTYPE2BITPIX[np.dtype(dtype).name]
    header["NAXIS"] = len(shape)
    after = "NAXIS"
    for n, length in enumerate(reversed(shape), start=1):
        header.set(f"NAXIS{n}", int(length), after=after)
        after = f"NAXIS{n}"


def _fits_dtype(dtype):
    """The type `dtype` is read as: itself when FITS can store it, else the nearest that
    holds every value (float16 as float32, bool as uint8)."""
    dtype = np.dtype(dtype)
    if dtype.kind == "b":
        return np.dtype(np.uint8)
    if dtype.kind == "f" and dtype.itemsize < 4:
        return np.dtype(np.float32)
    return dtype.newbyteorder("=")


def _is_unread(node):
    """True for asdf's own array type, which reads its block from the file on the first
    use of anything but `shape` and `dtype`. Asking it for any other attribute, even with
    `hasattr`, reads the array: every probe below that could meet one checks this first.
    Opening a Roman file read all sixteen of its arrays that way."""
    return type(node).__name__ == "NDArrayType"


def _is_image_array(node):
    """True for a 2-D or 3-D numeric array, read or not, with or without a unit."""
    shape = getattr(node, "shape", None)
    dtype = getattr(node, "dtype", None)
    if shape is None or dtype is None or isinstance(node, (str, bytes)):
        return False
    try:
        return len(shape) in (2, 3) and np.dtype(dtype).kind in "fiub"
    except TypeError:
        return False


def _is_gwcs(node):
    module = type(node).__module__ or ""
    return module.split(".")[0] == "gwcs" and hasattr(node, "to_fits_sip")


def _walk(node, path=()):
    """Yield `(path, value)` for every leaf under `node`, in file order. A leaf is anything
    that is not a dict; `path` is the tuple of keys leading to it."""
    for key, value in node.items():
        here = path + (str(key),)
        if not path and key in _SKIPPED_BRANCHES:
            continue
        if isinstance(value, dict):
            yield from _walk(value, here)
        else:
            yield here, value


def _card_value(value):
    """`value` as something a header card can hold, or None to leave it out."""
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(value) else str(value)
    if _is_unread(value) or isinstance(value, np.ndarray):
        return None
    if isinstance(value, str):
        text = value
    elif hasattr(value, "isot") or hasattr(value, "to_string") or hasattr(value, "isoformat"):
        # An astropy Time, a unit or quantity scalar, a datetime: their own text.
        text = str(getattr(value, "isot", value))
    elif isinstance(value, (list, tuple)):
        text = str(list(value))
        if len(text) > _LIST_LIMIT or any(isinstance(item, dict) for item in value):
            return None
    else:
        return None
    # A header holds printable ASCII only.
    return "".join(c if " " <= c <= "~" else "?" for c in text)


def _add_card(header, key, value):
    """Append `HIERARCH key = value`. A pair too long for a card astropy can write is added
    as COMMENT text instead, which wraps."""
    try:
        card = fits.Card(f"HIERARCH {key}", value)
        image = str(card)
        if len(image) % 80 or fits.Card.fromstring(image[:80]).keyword != key:
            raise ValueError("not a writable card")
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            card.verify("exception")
    except Exception:
        header["COMMENT"] = f"{key} = {value}"
        return
    header.append(card, end=True)


def _display_path(path):
    """The dotted path shown for a tree node. The `roman` root is left off, so a key reads
    as the attribute a Roman datamodel gives it (`meta.exposure.start_time`)."""
    if len(path) > 1 and path[0] == "roman":
        path = path[1:]
    return ".".join(path)


def _metadata_header(leaves, notes):
    """The primary header: the standard keywords the metadata supports, then one HIERARCH
    card per scalar value in the tree."""
    header = fits.Header()
    values = {_display_path(path): value for path, value in leaves}
    for keyword, sources in _STANDARD_KEYWORDS:
        for source in sources:
            value = _card_value(values.get(f"meta.{source}"))
            if keyword == "EXPTIME" and not (isinstance(value, float)
                                             and math.isfinite(value) and value > 0):
                continue
            if value is not None and value != "":
                header[keyword] = (value, f"from meta.{source}")
                break
    header["COMMENT"] = ("Read from an ASDF file by QuickLook 3. Each HIERARCH card is one "
                         "value of the file's metadata, named by its place in the file.")
    for note in notes:
        header["COMMENT"] = note
    for key, value in values.items():
        value = _card_value(value)
        if value is not None:
            _add_card(header, key, value)
    return header


def _sip_header(wcs, shape):
    """`(header, problem)`: the TAN-SIP cards fitted to `wcs` over a 2-D array of `shape`,
    or None and the reason it cannot be written as a FITS WCS."""
    ny, nx = shape
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fitted = wcs.to_fits_sip(
                bounding_box=((-0.5, nx - 0.5), (-0.5, ny - 0.5)),
                max_pix_error=_SIP_MAX_ERROR, max_inv_pix_error=_SIP_MAX_ERROR)
    except Exception as exc:
        return None, str(exc) or type(exc).__name__
    cards = fits.Header()
    for card in fitted.cards:
        if not card.keyword or card.keyword.startswith(_NOT_WCS):
            continue
        cards.append(card, end=True)
    return cards, ""


def _unit_text(unit):
    try:
        return unit.to_string("fits")
    except Exception:
        return str(unit)


def _loader(node, dtype):
    """A function reading `node`'s values as a contiguous array of `dtype`."""
    def load():
        # A Quantity's numbers; asdf's own array has no unit and must not be asked.
        values = node if _is_unread(node) else getattr(node, "value", node)
        return np.ascontiguousarray(np.asarray(values), dtype=dtype)
    return load


def _block_layout(path, offset):
    """`(data offset, compression, stored bytes, array bytes)` of the ASDF block whose
    header begins at `offset` in the file, which is just past the block's magic bytes: a
    2-byte header length, then flags, compression, allocated, used and data sizes."""
    with open(path, "rb") as handle:
        handle.seek(offset)
        header_size, = struct.unpack(">H", handle.read(2))
        _flags, compression, _allocated, used, size = struct.unpack(">I4sQQQ", handle.read(32))
    return offset + 2 + header_size, compression.rstrip(b"\0"), used, size


def _region_source(asdf_file, path, node):
    """A function that opens a region reader for `node` (`lazy_image`), or None when the
    array is read whole: it is not 2-D, not above `LARGE_IMAGE_BYTES`, or not stored as one
    plain block that is uncompressed or lz4-compressed. zlib and bzip2 blocks can only be
    decompressed from their start.

    This reads asdf's private bookkeeping for where the block is. Anything unexpected there
    means the array is read whole, as before.
    """
    try:
        shape = tuple(int(n) for n in node.shape)
        dtype = np.dtype(node._dtype)
        nbytes = shape[0] * shape[1] * dtype.itemsize if len(shape) == 2 else 0
        if (not _is_unread(node) or len(shape) != 2 or nbytes <= lazy_image.LARGE_IMAGE_BYTES
                or not isinstance(node._source, int) or node._strides is not None
                or node._offset or node._mask is not None or node._order == "F"
                or dtype.kind not in "fiu"):
            return None
        offset = asdf_file._blocks.blocks[node._source].offset
        data_offset, compression, used, size = _block_layout(path, offset)
        if size != nbytes or compression not in (b"", b"lz4"):
            return None
    except Exception:
        return None

    def make():
        try:
            if compression == b"lz4":
                return Lz4BlockSource(path, data_offset, used, shape, dtype)
            return RawBlockSource(path, data_offset, shape, dtype)
        except (UnsupportedStorage, OSError):
            return None
    return make


def _extension_names(paths):
    """An `EXTNAME` per array: its own name in capitals, or its whole path where two arrays
    share a name."""
    last = [path[-1].upper() for path in paths]
    return [name if last.count(name) == 1 else _display_path(path).upper()
            for name, path in zip(last, paths, strict=True)]


def open_asdf(path):
    """Open the ASDF file at `path` as an `AsdfHDUList`. Raises whatever `asdf` raises for a
    file it cannot read, which a file still being written is.

    HDU 0 is header-only and holds the metadata. The arrays follow in file order, except
    that one named `data` or `sci` comes first, so it is the one opened by default.
    """
    import asdf

    with warnings.catch_warnings():
        # An unrecognised tag (a Roman datamodel, with no Roman package installed) is read
        # as a plain dict, which is all this needs; asdf warns once per tag.
        warnings.simplefilter("ignore")
        asdf_file = asdf.open(path, mode="r", lazy_load=True, memmap=False)
    try:
        leaves = list(_walk(asdf_file.tree))
        arrays = [(p, node) for p, node in leaves if _is_image_array(node)]
        arrays.sort(key=lambda item: item[0][-1].lower() not in _SCIENCE_NAMES)
        wcs_path, wcs = next(((p, node) for p, node in leaves if _is_gwcs(node)), (None, None))

        sip, notes = None, []
        science_shape = tuple(arrays[0][1].shape) if arrays else None
        if wcs is not None and science_shape is not None:
            where = _display_path(wcs_path)
            if len(science_shape) != 2:
                problem = "the image it describes is not 2-D"
            else:
                sip, problem = _sip_header(wcs, science_shape)
            if sip is None:
                notes.append(f"No WCS is shown: the gwcs at {where} could not be written "
                             f"as a FITS WCS ({problem}).")

        hdus = [fits.PrimaryHDU(header=_metadata_header(leaves, notes))]
        names = _extension_names([p for p, _ in arrays])
        for (array_path, node), name in zip(arrays, names, strict=True):
            header = fits.Header()
            header["ASDFPATH"] = (_display_path(array_path), "this array's place in the file")
            unit = None if _is_unread(node) else getattr(node, "unit", None)
            if unit is not None:
                header["BUNIT"] = _unit_text(unit)
            shape = tuple(int(n) for n in node.shape)
            if sip is not None and shape == science_shape:
                header.extend(sip, end=True)
                header["COMMENT"] = (f"The WCS is a TAN-SIP fit by QuickLook 3 to the gwcs at "
                                     f"{_display_path(wcs_path)}. SIPMXERR is its largest "
                                     "difference from the gwcs, in pixels.")
            dtype = _fits_dtype(node.dtype)
            hdus.append(_LazyImageHDU(_loader(node, dtype), shape, dtype, header, name,
                                      region_source=_region_source(asdf_file, path, node)))
        return AsdfHDUList(hdus, asdf_file=asdf_file)
    except BaseException:
        asdf_file.close()
        raise
