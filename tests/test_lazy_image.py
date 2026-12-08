"""`LazyImage` and its sources (`pyql3/core/lazy_image.py`): every read is checked against
the same indexing of the array in memory."""
import asdf
import numpy as np
import pytest

from pyql3.core import lazy_image
from pyql3.core.lazy_image import (ImageTooLarge, LazyImage, Lz4BlockSource, RawBlockSource,
                                   UnsupportedStorage)


class ArraySource:
    """A source over an array in memory, counting the pixels it is asked for."""

    def __init__(self, array):
        self.array, self.shape, self.dtype, self.pixels_read = array, array.shape, array.dtype, 0

    def read(self, rows, cols):
        out = self.array[rows.start:rows.stop:rows.step, cols.start:cols.stop:cols.step].copy()
        self.pixels_read += out.size
        return out


def block_of(path):
    """`(offset, used_size, compression)` of the first block in an ASDF file."""
    with asdf.open(str(path), lazy_load=True) as af:
        block = af._blocks.blocks[0]
        header = block.header               # reading it is what fills in data_offset
        return block.data_offset, header["used_size"], header["compression"].rstrip(b"\0")


@pytest.fixture(scope="module")
def image():
    rng = np.random.default_rng(3)
    # 301 x 517: neither side a multiple of any stride used below
    return rng.normal(0, 1, (301, 517)).astype(np.float32)


@pytest.fixture(params=["memory", "raw", "lz4", "lz4 big-endian"])
def source(request, image, tmp_path):
    if request.param == "memory":
        yield ArraySource(image)
        return
    stored = image.astype(">f4") if "big" in request.param else image
    path = tmp_path / "image.asdf"
    kwargs = {"all_array_compression": "lz4"} if "lz4" in request.param else {}
    if "lz4" in request.param:
        # Chunks of 4096 bytes, so the 622 kB image spans about 150 of them and a row of
        # 2068 bytes crosses a chunk boundary nearly every time.
        kwargs["compression_kwargs"] = {"compression_block_size": 4096}
    asdf.AsdfFile({"data": stored}).write_to(str(path), **kwargs)
    offset, used, compression = block_of(path)
    if "lz4" in request.param:
        assert compression == b"lz4"
        made = Lz4BlockSource(str(path), offset, used, image.shape, stored.dtype)
        assert len(made._payloads) > 100
    else:
        assert compression == b""
        made = RawBlockSource(str(path), offset, image.shape, stored.dtype)
    yield made
    made.close()


SLICES = [
    (slice(None), slice(None)),
    (slice(10, 40), slice(100, 300)),
    (slice(None, None, 7), slice(None, None, 7)),
    (slice(3, 290, 11), slice(5, 512, 13)),
    (slice(300, 301), slice(516, 517)),
    (slice(None, None, -1), slice(None)),
    (slice(250, 20, -9), slice(400, 3, -5)),
    (slice(40, 10), slice(None)),
    (17, slice(None)),
    (slice(None), 400),
    (-1, -1),
    (0, 0),
]


@pytest.mark.parametrize("key", SLICES)
def test_a_slice_reads_what_numpy_reads(source, image, key):
    lazy = LazyImage(source)
    np.testing.assert_array_equal(lazy[key], image[key])


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("k", [0, 1, 2, 3])
def test_orientation_matches_numpy(source, image, flip, k):
    """The viewer's display orientation: transpose, flip X, then 90-degree turns."""
    lazy, expected = LazyImage(source).T, image.T
    if flip:
        lazy, expected = lazy.flipped(0), np.flip(expected, axis=0)
    lazy, expected = lazy.rot90(k), np.rot90(expected, k=k)
    assert lazy.shape == expected.shape
    for key in ((slice(None), slice(None)), (slice(7, 200, 3), slice(11, 250, 4)),
                (slice(None, None, 5), slice(None, None, 5))):
        np.testing.assert_array_equal(lazy[key], expected[key])
    assert lazy[13, 29] == expected[13, 29]


def test_scale_and_dtype(image):
    lazy = LazyImage(ArraySource(image.astype(np.float16)), dtype=np.float32)
    assert lazy.dtype == np.float32 and lazy[:5, :5].dtype == np.float32
    scaled = lazy * 139.8
    np.testing.assert_allclose(scaled[:5, :5], image[:5, :5].astype(np.float16).astype(np.float32) * 139.8,
                               rtol=1e-6)
    assert LazyImage(ArraySource(np.ones((4, 4), np.uint16))).__mul__(2.5).dtype == np.float64
    assert lazy.copy() is lazy and lazy.transpose().shape == (517, 301)


def test_overview_reads_only_its_samples(image):
    source = ArraySource(image)
    overview, step = LazyImage(source).overview(side=100)
    assert step == 6
    np.testing.assert_array_equal(overview, image[::6, ::6])
    assert source.pixels_read == overview.size


def test_the_whole_image_cannot_be_taken_as_an_array(image, monkeypatch):
    lazy = LazyImage(ArraySource(image))
    np.testing.assert_array_equal(np.asarray(lazy), image)
    monkeypatch.setattr(lazy_image, "LARGE_IMAGE_BYTES", 1000)
    with pytest.raises(ImageTooLarge):
        np.asarray(lazy)


def test_lz4_reads_only_the_chunks_a_region_touches(image, tmp_path, monkeypatch):
    path = tmp_path / "image.asdf"
    asdf.AsdfFile({"data": image}).write_to(
        str(path), all_array_compression="lz4",
        compression_kwargs={"compression_block_size": 4096})
    offset, used, _ = block_of(path)
    source = Lz4BlockSource(str(path), offset, used, image.shape, image.dtype)
    read = []
    chunk = source._chunk
    monkeypatch.setattr(source, "_chunk", lambda index, cache: read.append(index)
                        or chunk(index, cache))
    np.testing.assert_array_equal(LazyImage(source)[100:104, 200:210], image[100:104, 200:210])
    assert 0 < len(read) <= 5 and len(source._payloads) > 100
    # The value under the cursor comes from a kept chunk the second time.
    read.clear()
    assert LazyImage(source)[150, 250] == image[150, 250]
    assert LazyImage(source)[150, 251] == image[150, 251]
    assert len(source._cache) == 1
    source.close()


def test_a_block_that_is_not_lz4_chunks_is_refused(image, tmp_path):
    path = tmp_path / "image.asdf"
    asdf.AsdfFile({"data": image}).write_to(str(path), all_array_compression="zlib")
    offset, used, _ = block_of(path)
    with pytest.raises(UnsupportedStorage):
        Lz4BlockSource(str(path), offset, used, image.shape, image.dtype)


def test_a_truncated_file_is_refused_when_its_source_is_built(image, tmp_path):
    """No pixel is read when an image is loaded, so the file's length is checked then: a
    file still being written must be refused by the load, not found out when it is drawn."""
    path = tmp_path / "image.asdf"
    asdf.AsdfFile({"data": image}).write_to(str(path))
    offset, _, _ = block_of(path)
    with open(path, "rb") as whole:
        cut = whole.read()[:offset + image.nbytes // 2]
    path.write_bytes(cut)
    with pytest.raises(OSError):
        RawBlockSource(str(path), offset, image.shape, image.dtype)
