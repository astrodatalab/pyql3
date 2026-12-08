"""A 2-D image too large to hold in memory, read from its file a region at a time.

Roman images can be 1 to 100 GB. `LazyImage` stands where the viewer otherwise holds an
array (`raw_data`, `transposed_data`, `display_data`): it has a shape and a dtype, can be
transposed, flipped and rotated without reading anything, and reads from the file only the
pixels a slice asks for, at the stride it asks for. The viewer shows a strided overview of
the whole image and reads full resolution only for the region in view.

Region reads come from a *source*, which knows how one array is stored:

- `RawBlockSource`: an uncompressed ASDF block, or the data of an uncompressed FITS image
  HDU. Rows are read with seek and read. Not a
  memory map: a map of a file that is rewritten or shrinks under it returns undefined data
  or stops the process, which is why the FITS reader does not use one either.
- `Lz4BlockSource`: an lz4-compressed ASDF block, the default for Roman products. asdf
  writes it as independent chunks of 4 MiB of pixels, each with its length in front, so the
  chunks holding a region can be found and decompressed without the rest. asdf itself has
  no call for this; it decompresses the whole block.

No Qt import, and nothing here imports asdf: a source is given a path and the place of the
block in it (`asdf_reader` finds that).
"""
import os
import struct
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import numpy as np

#: A 2-D array of more bytes than this is shown through a `LazyImage`. Below it, reading
#: the whole array is quick and every tool works on it. `PYQL3_LARGE_IMAGE_MB` overrides it.
LARGE_IMAGE_BYTES = int(float(os.environ.get("PYQL3_LARGE_IMAGE_MB", 512)) * 2 ** 20)

#: The longest side of the overview, in samples. The overview's stride is the smallest
#: that fits the image's longer side into this.
OVERVIEW_SIDE = 2048

#: Decompressed chunks kept for reads of a few pixels, such as the value under the cursor.
_CACHED_CHUNKS = 8

_pool = None


def _executor():
    """The threads that decompress chunks. lz4 releases the interpreter lock while it works,
    so a region spanning hundreds of chunks is read several times faster than one by one."""
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 1),
                                   thread_name_prefix="pyql3-lz4")
    return _pool


class ImageTooLarge(ValueError):
    """Something asked for the whole of a `LazyImage` as one array."""


class UnsupportedStorage(ValueError):
    """The block is not stored in a way a region can be read from."""


class RawBlockSource:
    """Region reads from an uncompressed block of `shape` and `dtype` whose first byte is at
    `offset` in the file at `path`."""

    def __init__(self, path, offset, shape, dtype):
        self.shape = tuple(int(n) for n in shape)
        self.dtype = np.dtype(dtype)
        self._offset = int(offset)
        self._file = open(path, "rb", buffering=0)
        self._lock = threading.Lock()
        # Nothing is read until the image is drawn, so a file still being written is found
        # out here, where the caller can still refuse the load.
        needed = self._offset + self.shape[0] * self.shape[1] * self.dtype.itemsize
        if os.fstat(self._file.fileno()).st_size < needed:
            self._file.close()
            raise OSError("the file ends before the image does")

    def read(self, rows, cols):
        """The pixels at `rows` x `cols`, two ascending `range`s, as a new array."""
        out = np.empty((len(rows), len(cols)), self.dtype)
        if not out.size:
            return out
        width, itemsize = self.shape[1], self.dtype.itemsize
        segment = np.empty(cols[-1] - cols.start + 1, self.dtype)
        buffer = memoryview(segment).cast("B")
        with self._lock:
            for i, row in enumerate(rows):
                self._file.seek(self._offset + (row * width + cols.start) * itemsize)
                got = 0
                while got < len(buffer):
                    n = self._file.readinto(buffer[got:])
                    if not n:
                        raise OSError("the file ends before the image does")
                    got += n
                out[i] = segment[::cols.step]
        return out

    def close(self):
        self._file.close()


class Lz4BlockSource:
    """Region reads from an lz4-compressed ASDF block.

    The block is a run of chunks. Each is a 4-byte big-endian length, then that many bytes
    of lz4 data, which begin with the chunk's decompressed size (4 bytes, little-endian):
    `asdf._compression.Lz4Compressor` writes them so. Building the index reads those eight
    bytes of every chunk and nothing else. Raises `UnsupportedStorage` when the chunks do
    not add up to the array, which is how a block written some other way is told apart.
    """

    def __init__(self, path, offset, used_size, shape, dtype):
        self.shape = tuple(int(n) for n in shape)
        self.dtype = np.dtype(dtype)
        self._file = open(path, "rb", buffering=0)
        self._lock = threading.Lock()
        self._cache = OrderedDict()
        try:
            self._index(int(offset), int(used_size))
        except BaseException:
            self._file.close()
            raise

    def _index(self, offset, used_size):
        itemsize = self.dtype.itemsize
        payloads, sizes, starts = [], [], [0]
        position, end = offset, offset + used_size
        while position < end:
            self._file.seek(position)
            head = self._file.read(8)
            if len(head) < 8:
                raise UnsupportedStorage("the compressed block ends inside a chunk header")
            compressed, = struct.unpack("!I", head[:4])
            decompressed, = struct.unpack("<I", head[4:])
            if decompressed % itemsize or not decompressed or position + 4 + compressed > end:
                raise UnsupportedStorage("the compressed block is not in asdf's lz4 chunks")
            payloads.append(position + 4)
            sizes.append(compressed)
            starts.append(starts[-1] + decompressed // itemsize)
            position += 4 + compressed
        if starts[-1] != self.shape[0] * self.shape[1]:
            raise UnsupportedStorage("the lz4 chunks do not add up to the array's size")
        self._payloads, self._sizes = payloads, sizes
        #: The flat index of each chunk's first pixel, and one past the last chunk's last.
        self._starts = np.asarray(starts, dtype=np.int64)

    def _chunk(self, index, cache):
        if cache:
            with self._lock:
                if index in self._cache:
                    self._cache.move_to_end(index)
                    return self._cache[index]
        import lz4.block

        with self._lock:
            self._file.seek(self._payloads[index])
            raw = self._file.read(self._sizes[index])
        if len(raw) < self._sizes[index]:
            raise OSError("the file ends before the image does")
        chunk = np.frombuffer(lz4.block.decompress(raw), self.dtype)
        if cache:
            with self._lock:
                self._cache[index] = chunk
                while len(self._cache) > _CACHED_CHUNKS:
                    self._cache.popitem(last=False)
        return chunk

    def read(self, rows, cols):
        """The pixels at `rows` x `cols`, two ascending `range`s, as a new array."""
        out = np.empty((len(rows), len(cols)), self.dtype)
        if not out.size:
            return out
        width = self.shape[1]
        row_starts = np.asarray(rows, dtype=np.int64) * width
        first = np.searchsorted(self._starts, row_starts + cols.start, side="right") - 1
        last = np.searchsorted(self._starts, row_starts + cols[-1], side="right") - 1
        rows_of = {}
        for i, (lo, hi) in enumerate(zip(first.tolist(), last.tolist(), strict=True)):
            for chunk in range(lo, hi + 1):
                rows_of.setdefault(chunk, []).append(i)
        cache = len(rows_of) <= 2

        def pieces(chunk):
            """What `chunk` holds of each row that crosses it: `(row, first column index, one
            past the last, values)`."""
            data = self._chunk(chunk, cache)
            start, stop = int(self._starts[chunk]), int(self._starts[chunk + 1])
            found = []
            for i in rows_of[chunk]:
                base = int(row_starts[i]) + cols.start
                # Column indices j whose pixel, base + j * step, lies in [start, stop)
                j0 = max(0, -(-(start - base) // cols.step))
                j1 = min(len(cols), -(-(stop - base) // cols.step))
                if j1 > j0:
                    a = base + j0 * cols.step - start
                    found.append((i, j0, j1, data[a:a + (j1 - j0 - 1) * cols.step + 1:cols.step]))
            return found

        chunks = sorted(rows_of)
        results = map(pieces, chunks) if len(chunks) < 4 else _executor().map(pieces, chunks)
        for found in results:
            for i, j0, j1, values in found:
                out[i, j0:j1] = values
        return out

    def close(self):
        self._file.close()
        self._cache.clear()


def _ascending(r):
    """`r` as an ascending range over the same indices, and whether that reversed it."""
    if r.step > 0 or not len(r):
        return (r if r.step > 0 else range(0)), False
    return range(r[-1], r.start + 1, -r.step), True


class LazyImage:
    """A view of a source's 2-D array: transposed, flipped and scaled as asked, read on
    indexing. Views are cheap and share the source; none of them owns it.

    `axes[i]` is the source axis that view axis `i` runs along, `flips[i]` whether it runs
    backwards, `scale` a factor on the values (the Total DN multiplier) and `dtype` the type
    the values are returned as, when that is not the stored one (float16 as float32).
    `decode` turns the stored values of a region into the values they stand for, before
    `dtype` and `scale` are applied: FITS scaling (`BSCALE`, `BZERO`, `BLANK`).
    """

    ndim = 2

    def __init__(self, source, dtype=None, axes=(0, 1), flips=(False, False), scale=1.0,
                 decode=None):
        self.source = source
        self._base_dtype = np.dtype(dtype if dtype is not None else source.dtype)
        self._axes = tuple(axes)
        self._flips = tuple(bool(f) for f in flips)
        self._scale = float(scale)
        self._decode = decode

    def _view(self, **changes):
        state = dict(dtype=self._base_dtype, axes=self._axes, flips=self._flips,
                     scale=self._scale, decode=self._decode)
        state.update(changes)
        return LazyImage(self.source, **state)

    @property
    def shape(self):
        return tuple(self.source.shape[axis] for axis in self._axes)

    @property
    def dtype(self):
        if self._scale == 1.0:
            return self._base_dtype
        return (np.zeros(1, self._base_dtype) * self._scale).dtype

    @property
    def size(self):
        return self.shape[0] * self.shape[1]

    @property
    def nbytes(self):
        return self.size * self.dtype.itemsize

    def __len__(self):
        return self.shape[0]

    @property
    def T(self):
        return self._view(axes=self._axes[::-1], flips=self._flips[::-1])

    def transpose(self):
        return self.T

    def copy(self):
        """Itself: a view cannot be written to, so there is nothing to protect."""
        return self

    def flipped(self, axis):
        """`np.flip(self, axis)`."""
        flips = list(self._flips)
        flips[axis] = not flips[axis]
        return self._view(flips=tuple(flips))

    def rot90(self, k=1):
        """`np.rot90(self, k)`."""
        k %= 4
        if k == 1:
            return self.flipped(1).T
        if k == 2:
            return self.flipped(0).flipped(1)
        if k == 3:
            return self.T.flipped(1)
        return self

    def __mul__(self, factor):
        if not isinstance(factor, (int, float, np.integer, np.floating)):
            return NotImplemented
        return self._view(scale=self._scale * float(factor))

    __rmul__ = __mul__

    def read(self, first, second):
        """The pixels at `first` x `second`, a `range` along each axis of this view."""
        wanted = [first, second]
        along = [None, None]            # per source axis: (ascending range, reversed?)
        for i, r in enumerate(wanted):
            r, backwards = _ascending(r)
            if self._flips[i] and len(r):
                n = self.shape[i]
                r, backwards = range(n - 1 - r[-1], n - r.start, r.step), not backwards
            along[self._axes[i]] = (r, backwards, i)
        (rows, rows_back, _), (cols, cols_back, _) = along
        data = self.source.read(rows, cols)
        if rows_back:
            data = data[::-1]
        if cols_back:
            data = data[:, ::-1]
        if self._axes == (1, 0):
            data = data.T
        if self._decode is not None:
            data = self._decode(data)
        data = np.ascontiguousarray(data, dtype=self._base_dtype)
        return data if self._scale == 1.0 else data * self._scale

    def __getitem__(self, key):
        if not isinstance(key, tuple):
            key = (key, slice(None))
        if len(key) != 2:
            raise IndexError("a LazyImage is indexed along its two axes")
        ranges, single = [], []
        for item, n in zip(key, self.shape, strict=True):
            if isinstance(item, slice):
                ranges.append(range(*item.indices(n)))
                single.append(False)
            else:
                index = int(item)
                if not -n <= index < n:
                    raise IndexError(f"index {index} is out of bounds for an axis of {n}")
                index %= n
                ranges.append(range(index, index + 1))
                single.append(True)
        data = self.read(*ranges)
        if all(single):
            return data[0, 0]
        if single[0]:
            return data[0]
        if single[1]:
            return data[:, 0]
        return data

    def overview(self, side=None):
        """`(array, step)`: every `step`-th pixel of the whole image along both axes, with
        `step` the smallest that brings the longer side within `side` samples."""
        side = side or OVERVIEW_SIDE
        step = max(1, -(-max(self.shape) // side))
        return self[::step, ::step], step

    def __array__(self, dtype=None, copy=None):
        if self.nbytes > LARGE_IMAGE_BYTES:
            raise ImageTooLarge(
                f"this image is {self.nbytes / 2 ** 30:.1f} GB and is read from its file a "
                "region at a time; it cannot be used as one array")
        data = self[:, :]
        return data if dtype is None else data.astype(dtype)
