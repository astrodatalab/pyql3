# Developer & Architecture Guide

This document outlines key technical details, architectural decisions, and testing procedures for developers and automated coding agents working on `pyql3`.

---

## 🏗️ Core Architecture

```
pyql3/
├── core/
│   ├── fits_reader.py        # FITS loading, WCS extraction, and multi-HDU management
│   ├── asdf_reader.py        # An ASDF file presented as an HDUList (Roman WFI products)
│   ├── coords.py             # orig <-> display mapping, and the pixel conventions
│   ├── sky.py                # CelestialMap: the 2 celestial axes of any WCS
│   ├── regions_model.py      # Circle/Box/Arrow/Text dataclasses + RegionList (no Qt)
│   ├── regions_io.py         # YAML load/save, format sniffing, sky anchors
│   └── ds9_regions.py        # ds9 .reg import/export, with a Report of what was lost
├── analysis/
│   └── strehl.py             # Pupil mask / diffraction-limited PSF / Strehl computation
├── data/                     # Bundled spectral line lists (*.txt), see Packaging
│   └── colormaps/            # RGB tables for the Colormap menu, with their licences (NOTICE.txt)
├── gui/
│   ├── main_window.py        # Main PySide6 application window & menu dispatch
│   ├── window_manager.py     # The open windows, and where a new file opens
│   ├── region_toolbar.py     # Optional vertical shape toolbar (icons painted, not files)
│   ├── file_open.py          # Finder open-document events
│   ├── scene_items.py        # Deleting graphics items taken off the image
│   ├── colormaps.py          # The Colormap menu's maps, read from data/colormaps, not matplotlib
│   ├── viewers/
│   │   ├── image_viewer.py   # 2D/3D image display, WCS, scaling, & colormaps
│   │   └── region_layer.py   # Drawing, hit-testing and rendering of regions
│   ├── tools/
│   │   ├── base_tool.py      # Base class for modeless tool dialogs
│   │   ├── depth_plot.py     # Spectral extraction & line list overlays
│   │   ├── cuts.py           # Spatial profile cuts
│   │   ├── fitting.py        # 2D Gaussian/Lorentzian/Moffat fitting
│   │   ├── photometry.py     # Aperture photometry
│   │   ├── statistics.py     # Region statistics
│   │   ├── strehl.py         # Strehl dialog (numerics live in analysis/strehl.py)
│   │   ├── arithmetic.py     # Image arithmetic between cubes/constants
│   │   ├── advanced_plots.py # contour overlay
│   │   ├── plot_catalog.py   # Source catalog overlay
│   │   ├── region_list.py    # Table of the current regions
│   │   └── rotate.py         # View rotation controls
│   └── dialogs/
│       ├── header_editor.py  # FITS header card editor
│       ├── region_properties.py  # Per-region editor (colour, width, angle, z-range)
│       └── polling.py        # Directory polling setup dialog
└── services/
    ├── poller.py             # Directory scanning for new FITS files (NFS-safe)
    ├── cli_install.py        # The `quicklook3` launcher: plan / describe / install
    └── config.py             # ~/.pyql3/config.json, recent-files list
```

Tool dialogs embed their own `pyqtgraph.PlotWidget` rather than sharing a plot viewer class.

### One window per cube

`MainWindow` is not a singleton. Every window owns its own `FitsReader`, `ImageViewer`, tool
dialogs and `DirectoryPoller`, so two cubes can be compared side by side with an independent
Depth Plot, scaling and colormap in each. Only the settings file, the window list and directory
watches are shared across the process.

!!! info "Canonical statement lives in `AGENTS.md`"
    What is per-window, what is process-wide, where a file opened from Finder or a shell lands,
    and what `closeEvent` has to release are written down once, in the "Multiple windows"
    section of
    [`AGENTS.md`](https://github.com/astrodatalab/pyql3/blob/main/AGENTS.md).

### The region layer

`RegionLayer` owns every region on one viewer. The model in `pyql3/core/` is pure Python — it
imports neither Qt nor pyqtgraph — so region geometry, YAML round-trips and ds9 interop are
testable without a display, and `region_layer.py` is only the drawing of it.

The layer has two rendering modes. Below `INTERACTIVE_LIMIT` regions each one is a real
`pyqtgraph` ROI that can be dragged, resized and right-clicked; above it the whole set becomes a
handful of aggregate items and individual interaction goes away, which is what makes a
20,000-region catalogue load at all.

!!! info "Canonical statement lives in `AGENTS.md`"
    The coordinate space geometry is stored in, what the two render modes guarantee, and the four
    Qt traps that this layer walks into are in the "Regions" section of
    [`AGENTS.md`](https://github.com/astrodatalab/pyql3/blob/main/AGENTS.md).

---

## ⚡ FITS Data Cubes and WCS Rules (CRITICAL)

!!! info "Canonical statement lives in `AGENTS.md`"
    The axis-order and data-state invariants are written down once, in
    [`AGENTS.md`](https://github.com/astrodatalab/pyql3/blob/main/AGENTS.md) — the file
    coding agents load automatically. They are summarised below for orientation only. **If
    the two ever disagree, `AGENTS.md` is authoritative** and this page needs updating.

### OSIRIS Datacube Axis Order
OSIRIS spectral datacubes map FITS Axis 1 to Wavelength (`WAVE` or `AWAV`), Axis 2 to
Declination (`DEC--TAN`), and Axis 3 to Right Ascension (`RA---TAN`). `astropy` reverses
that ordering into C-contiguous NumPy order, so `data.shape` is `(RA, DEC, WAVE)` —
wavelength is FITS axis 1 but the **last** NumPy axis.

### Instrument-Agnostic WCS Rule
Do **not** hardcode axis checks (such as assuming Axis 3 is wavelength). Datacubes from other instruments (e.g. JWST NIRSpec, Gemini NIFS) map wavelength to different axes. Find axes through the WCS with the helpers in `pyql3/core/header_info.py` (`spectral_axis`, `spectral_unit`, `default_axes`), not by matching a `CTYPE` string: `AWAV` and IRAF-style `LINEAR` axes do not contain `WAVE`.

### Reloading a File (live observing)

`FitsReader.load()` reopens the `HDUList` whenever the bytes on disk differ from the ones it
holds open — **including when the path is unchanged**. Staleness is keyed on
`(st_mtime_ns, st_size, st_ino)`, so an instrument or DRP that rewrites a path in place is
picked up, while a byte-identical reload reuses the handle. That reuse is load-bearing:
switching extensions goes through `load()`, and reopening every time would silently discard
Header Editor edits that have not been saved yet. Pass `force=True` for a guaranteed re-read
(**Display → Redisplay image** does).

A load is all or nothing. If opening the file or reading the chosen extension raises, or
`require_data=True` finds no 2-D or 3-D image (`NoImageData`), the reader still holds the file
it held before, open. `MainWindow.load_fits()` passes `require_data=True`, so after a failed
auto-load of a frame still arriving the window goes on acting on the file it displays (R12 in
`BUGS.md`).

!!! warning "`memmap=False` is deliberate"
    Files are opened with `memmap=False`. Reading through a mapping of a file the DRP is
    rewriting under us returns undefined data and can `SIGBUS` if the file shrinks, and
    `writeto()` back to the same path can fail while a mapping is open. The consequence for
    new code: **never probe `hdu.data` to inspect an extension** — that reads it into
    memory. Test the header instead, as `FitsReader._is_displayable()` does.

### ASDF Files

`fits_reader.open_hdul()` reads a file's first bytes and, for an ASDF file, returns
`asdf_reader.open_asdf(path)` in place of `fits.open()`: an `AsdfHDUList` with a header-only
primary HDU holding the metadata and one image extension per 2-D or 3-D numeric array in the
tree. Everything downstream of `FitsReader` therefore sees FITS headers and needs no ASDF
case. What differs from a FITS file:

- **Never ask an unread asdf array for anything but `shape` and `dtype`.** asdf's
  `NDArrayType` forwards every other attribute to the array, reading its block first, and
  `hasattr` counts: probing each node for `.unit` read all sixteen arrays of a Roman file
  when it was opened. `asdf_reader._is_unread()` is the guard.
- **Arrays are read on first use.** Each extension is a `_LazyImageHDU` whose header states
  `NAXISn` and `BITPIX` from the array's description, so listing the extensions and matching
  them by shape reads no data. The list holds the ASDF file open until `close()`.
- **The WCS is a fit.** `gwcs.WCS.to_fits_sip()` is fitted once, at open, over the science
  array (`data`, else the first array), and its cards are written into every 2-D extension of
  that shape. `SIPMXERR` and `SIPIVERR` state the residuals. A gwcs that is not a 2-D celestial
  WCS gives no WCS and a COMMENT in the primary header saying why.
- **`BUNIT` is written only for an array stored as a quantity**, so nothing is inferred.
  `EXPTIME` comes from `meta.exposure.effective_exposure_time` and is in the primary header,
  from which an extension borrows it as an OSIRIS extension does.
- **Roman tags are not resolved.** No Roman package is installed, so `asdf` returns a Roman
  node as a plain dict (and warns, which `open_asdf` silences). That is all the reader uses,
  and it keeps the reader independent of the datamodel version a file was written with.
- **ASDF is never written.** `FitsReader.save()` refuses the ASDF file's own path and any
  `.asdf` name; to another name it writes FITS. `FitsReader.is_asdf` is what the Header Editor
  checks to offer Save FITS As in place of an in-place save.
- `gwcs` and `lz4` are imported only when an ASDF file is opened (`asdf` inside
  `open_asdf`, which brings in the rest), and `core/file_types.py` holds the name test the
  poller needs, so `main.py` imports none of them before the splash screen. `asdf` itself
  is imported earlier, by `astropy.table`, which does so whenever asdf-astropy is installed.

### Large Images

A 2-D image of more than `lazy_image.LARGE_IMAGE_BYTES` (512 MiB; the
`PYQL3_LARGE_IMAGE_MB` environment variable overrides it) is never read whole, in an ASDF
file or in a plain FITS one. Roman images
run from 1 to 100 GB, and the ordinary display path costs about three times the array in
memory.

- **`core/lazy_image.py`** (no Qt). `LazyImage` stands where the viewer otherwise holds an
  array: it has `shape`, `dtype`, `T`, `flipped()`, `rot90()` and `* factor`, none of which
  read anything, and slicing it reads only the pixels asked for, at the stride asked for.
  Reads come from a source: `Lz4BlockSource` for an lz4-compressed block, which is what
  `roman_datamodels` writes by default, and `RawBlockSource` for an uncompressed one. asdf
  writes lz4 as independent chunks of 4 MiB of pixels, each with its length in front, so the
  chunks holding a region are found and decompressed on their own (in parallel when there are
  several). asdf has no call for that, so the chunk index is ours, and
  `asdf_reader._region_source()` finds the block through asdf's private block list. Anything
  unexpected there, and any other storage (zlib, bzip2, a strided or masked array), means the
  array is read whole as before. Uncompressed blocks are read with seek and read, not a memory
  map, for the reason FITS files are opened with `memmap=False`.
- **The reader.** `fits_reader._large_image_at(hdul, index)` returns the `LazyImage` for an
  HDU, and `FitsReader.load()` hands that to the viewer in place of `hdu.data`
  (`_data_of`). An ASDF extension makes its own (`_LazyImageHDU.large_image()`). `save()`
  and `read_image()` refuse such a file: both would read every array whole. For a FITS file
  that includes Save Header, which rewrites the file.
- **FITS.** `fits_reader._fits_large_image()` covers an image HDU that is not
  tile-compressed, in a file that is not gzip- or bzip2-compressed: its pixels are one block
  at `hdu.fileinfo()['datLoc']`, read by `RawBlockSource`. Each region is scaled by astropy's
  own `hdu._scale_data`, the function behind `hdu.data` and `hdu.section`, so `BSCALE`,
  `BZERO` (unsigned integers included) and `BLANK` give the values and the type `hdu.data`
  would; `tests/test_large_image.py` checks that for each pixel type. The `LazyImage`s are
  kept on the HDU list and closed by `_close_hdul()`, which is what every close of an HDU
  list in `fits_reader.py` must go through. A gzipped file, a tile-compressed image and a
  cube are read whole, as before.
- **A file still being written.** `load()` reads no pixel of a large image, so nothing in it
  would fail on a half-written file. `RawBlockSource` therefore compares the file's length
  with the image's when it is built, and the lz4 index must add up to the array, so the load
  is refused before the reader lets go of the file it holds (R12).
- **The viewer.** `raw_data`, `transposed_data` and `display_data` are then `LazyImage`s
  (`ImageViewer.large_image` is True). `update_image_display()` reads an overview, every n-th
  pixel with the longer side within `OVERVIEW_SIDE` (2048) samples, works out the levels and
  the scaling from it, and gives it to the ImageItem. The overview is read again only when the
  data, the orientation or the Total DN factor changes. `DETAIL_DELAY_MS` after the view last
  moved, `update_detail()` reads a tile for the region in view, at one sample per screen
  pixel or full resolution, whichever is coarser, and shows it over the overview. The tile is
  rendered by `_to_rendered`, the function the overview was rendered with.
- **The ImageItem's coordinates stay full-resolution display pixels**
  (`gui/viewers/large_image_item.py`). Regions, catalog markers and the view rotation are in
  the ImageItem's coordinates and inherit its transform, so the overview is stretched inside
  `paint`, never by a transform on the item, and `width()` / `height()` report the full
  image. The tile is a child ImageItem with its own transform.
- **Tools.** A tool that computes on the image as an array cannot run.
  `MainWindow.LARGE_IMAGE_TOOLS` names the ones that need only geometry (regions, Plot
  Catalog, Rotate); `_open_tool()` refuses the rest with a message, and `load_fits()` closes
  any that are open before a large image is announced. `np.asarray()` of a `LazyImage`
  raises `ImageTooLarge`, so a tool that slips through fails at once and does not read
  100 GB. To make a tool work, have it slice the region it needs from `display_data`.
- **Not done:** the reads run on the GUI thread (a tile takes 10 to 100 ms on a local disk;
  the first overview of a very large file is the slow one), and cubes, gzipped FITS and
  tile-compressed FITS are not covered.

Packaging: asdf finds its converters and schemas through entry points, so `QuickLook3.spec`
runs `collect_all` on `asdf`, `asdf_astropy`, `gwcs`, the four schema packages and `lz4`
(the compression Roman files use).

**A save writes integer images back as the integers the file stores.** astropy reads an integer
image as floats when its integers are scaled (`BSCALE`/`BZERO` other than 1/0) or when it has a
`BLANK` (whose pixels become NaN). For a scaled image it removes `BSCALE`, `BZERO` and `BLANK` from
`hdu.header` and would write `BITPIX = -32` (R71 in `BUGS.md`); for one with `BLANK` and no scaling
it keeps the integer `BITPIX` and would write the float32 bytes under it, which destroys every
value. So `load()` records both kinds, with the three cards and their positions, before any data is
read (`_integer_scaling_of`). `save()` reads those HDUs' integers from the file again with
`do_not_scale_image_data=True` (`_stored_integers`) and writes them with the cards put back
(`_encoded_for_writing`), so the stored integers are unchanged; rebuilding them from astropy's
float32 is not exact for a fine `BSCALE`. A tile-compressed HDU is read the same way and rebuilt
with its own compression type, tiling and quantisation settings. When the file on disk has changed
since it was read, its integers cannot be read back, so such a save raises `ValueError` (the file
changed on disk; reopen it) and writes nothing; the Header Editor then puts back the cards it had
applied and keeps the edits, unsaved. The viewer's arrays are never modified. While
an HDU is recorded, its `BSCALE`, `BZERO` and `BLANK` cannot be edited (`_keeps_keyword`). Every
other HDU — float data, identity scaling without `BLANK`, and unsigned integers (`BZERO` = 2**15,
2**31, 2**63), which astropy reads as `uint` arrays — is written by astropy as it is. Do not open
with `scale_back=True` instead: it writes unsigned HDUs without `BZERO` (a JWST DQ flag 2151153665
read back as 3670017), removes `BSCALE = 1`/`BZERO = 0` from OSIRIS cubes, and rescales the HDU's
own array in place, which is the viewer's `raw_data`.

!!! danger "Windows: an open file cannot be unlinked or replaced"
    Windows opens files without `FILE_SHARE_DELETE`, so while we hold a FITS file open **no
    one** — not us, not another process — can delete or rename over that path. Writing
    *into* the existing file is fine. Two consequences:

    * **Never write over an open path with `writeto(..., overwrite=True)`.** astropy
      implements overwrite as `os.remove()` + create, which is refused. `FitsReader.save()`
      therefore materialises every HDU, closes the handle, writes a sibling temp file and
      swaps it in with `os.replace()`. Materialising *before* closing is required — lazy
      HDUs cannot be read once the handle is gone.
    * **In tests, never simulate an external rewrite with `writeto(overwrite=True)`** while
      anything holds the file open. Use the `rewrite_fits_in_place` fixture from
      `tests/conftest.py`; it writes with `r+b` and bumps the mtime explicitly, because the
      Windows clock ticks roughly every 15 ms and two writes inside one tick can share an
      mtime and defeat the staleness check.

    This asymmetry is only tested on Windows CI, so a change here can pass locally on macOS
    or Linux and fail the release build. See **B18** and **B19** in `BUGS.md`.

`_is_displayable(hdu)` (`is_image` **and** `NAXIS` of 2 or 3) is the single definition of an
extension the viewer can show, used both by `load()` and by `get_image_extensions()`, which
populates the Extension combo. A 1-D or 4-D image is therefore neither offered nor opened by
default: a file whose primary is 4-D opens its 3-D `SCI` extension. `get_all_extensions()` is a different question and still lists
tables. A `BINTABLE` has `data is not None`, so that is never the right test.

### Internal Data State vs. Display Data State (CRITICAL)

`ImageViewer` keeps **three** arrays, not two — `raw_data`, `transposed_data`, and
`display_data`. Confusing them corrupts output files. The definitions are stated once, in
[`AGENTS.md`](https://github.com/astrodatalab/pyql3/blob/main/AGENTS.md#data-state-raw_data-vs-transposed_data-vs-display_data-critical).

!!! danger "Data State Safety Rule"
    All analytical calculations, data exports, and FITS header writes **must** operate on
    `raw_data`. Using `transposed_data` or `display_data` instead outputs cubes with
    permanently swapped physical axes and broken WCS headers!

### The Current Z Slice

`ImageViewer.slider_slice` is the single source of truth for which plane of a cube is on
screen. The two directions are kept in sync automatically: `on_slider_changed` drives
`imv.setCurrentIndex`, and `on_imv_time_changed` mirrors a user drag of the pyqtgraph
timeline back onto the slider. Both are wrapped in the `_syncing_slice` guard, because
`imv.setImage()` emits a spurious `sigTimeChanged(0)` that would otherwise reset the
slider on every redisplay.

To redraw after a flip, a rotation, a unit change or a new axis mapping, call
`refresh_display()`. It goes through `show_current_plane()`, which dispatches on the z mode:
`apply_z_range()` in Z Range mode, and `apply_z_slice()` otherwise, which covers both a single
slice and Boxcar. Before a collapsed plane is drawn, the full cube is loaded into the
ImageView, so its timeline has the new cube's frame count. `update_image_display()` on its own
redraws `display_data` as it stands, which is right only for a change of levels or scale
(`apply_contrast()`).

In Z Range mode the ImageView still holds the full cube under the collapsed plane.
`on_imv_time_changed` redraws the collapse when the ImageView changes frame (for example
during playback), and `eventFilter` ignores presses of the ImageView's frame keys (arrows,
Home, End, Space), because Home at frame 0 repaints channel 0 without changing frame. Key
releases still reach pyqtgraph, so a key pressed before the switch is not left marked as held.
Because Space cannot pause playback in this mode, `z_mode_changed` stops playback on entering it.

In Boxcar mode the ImageView holds the full cube too, and `apply_z_slice` keeps its frame at the
slider's value. The stepping keys (Left, Right, Home, End, PageUp, PageDown) are turned into
moves of the Z Slice slider, which draws the median for the new centre. Space, Up and Down still
start pyqtgraph's playback; each frame it steps reaches `on_imv_time_changed`, and
`_after_playback_tick` stops playback at either end of the cube, where pyqtgraph would otherwise
keep repainting the raw end channel.

!!! warning "Use `current_z()`, not `imv.currentIndex`"
    Tools that need the displayed z index must call `self.image_viewer.current_z()`. The
    ImageView's own `currentIndex` follows the slider in slice and Boxcar mode, but not in
    collapse-range mode, which renders through `bypass_imv=True` and leaves it wherever it
    was. `current_z()` returns the slider value in slice/boxcar mode and the middle of the
    range in collapse mode, clamped to the cube.

### Analysing the Displayed Plane

In **Boxcar** or **Z Range** mode the screen shows a *collapsed* plane that exists in no
single channel of the cube, so no `cube[z]` is the right data. Two accessors cover this:

- **`current_plane()`** — the 2-D plane on screen, oriented like `display_data` but
  **without** the DN multiplier. Use it when the caller multiplies by `data_multiplier`
  itself (as the Depth Plot does at plot time); using `display_data` there would apply the
  multiplier twice. In Z Range and Boxcar mode it returns the plane the viewer last drew
  rather than collapsing the cube again, as long as the data, the range and the collapse
  method are those it was drawn from (`ImageViewer.data_generation` changes with the data),
  so any number of open tools cost one collapse per change. Treat the plane as read-only.
- **`display_data`** — the same plane *with* the multiplier already folded in. Tools that
  plot it directly want this, and because it is 2-D whenever a collapse is displayed, the
  common `if img.ndim == 3: img = img[...]` idiom is already correct.

The z-collapse arithmetic and range handling live in one place each, and new code should
reuse them rather than re-deriving the range:

| helper | purpose |
|---|---|
| `clamp_z_range(zmin, zmax, write_back=False)` | clamp **both** ends to the cube and order them |
| `z_range_from_fields(write_back=False)` | the Z Min / Z Max boxes, parsed and clamped; `None` if unparsable |
| `z_range_in_effect(write_back=False)` | the range a Z Range collapse covers: the boxes, or the whole cube while either does not parse (R84); use this to draw or read the collapse |
| `boxcar_width()` / `boxcar_range(z)` | the Boxcar setting and the window it averages |
| `collapse_plane(zmin, zmax, method=None)` | Median / Mean / Sum collapse over an inclusive range; always computes, so read the plane on screen through `current_plane()` |
| `apply_spatial_transforms(arr)` | the flip/rotation half of `apply_transforms`, as a pure function on a 2-D plane or 3-D cube |

!!! note "Empty and dead planes"
    Clamping both ends matters: a reversed range slices an empty subcube and the
    nan-reductions then return an all-NaN plane. `update_image_display` detects a plane with
    no finite pixels, renders an empty frame with fixed `(0, 1)` levels instead of letting
    pyqtgraph raise `Cannot set range [nan, nan]`, and `update_slice_info` appends
    *"no valid data"* to the slice label so a dead channel is not mistaken for a display bug.

---

## 🧪 Running Unit Tests

QuickLook 3 uses `pytest` for regression testing. Run the test suite using `uv`:

```bash
uv run pytest -v                            # ~60 s
uv run pytest -q -n auto --dist loadfile    # ~15 s on four cores; what CI runs
```

The suite parallelises because each `pytest-xdist` worker is a separate process with its own
`QApplication`, window manager, poller watch table and `ConfigManager`, so the process-wide
singletons stay singletons per worker. `--dist loadfile` keeps every test in a file on one
worker, which is why it is preferred over the finer-grained default. Debug serially — xdist
swallows `print` and does not support `--pdb`.

Every test touches Qt, so on a headless machine prefix with `QT_QPA_PLATFORM=offscreen`.

### Test Organization (`tests/`)
- `tests/test_lazy_image.py`: every `LazyImage` read (slices, strides, flips, rotations, big-endian data) against the same indexing in numpy, for lz4 and uncompressed blocks; that a region reads only the chunks it touches.
- `tests/test_large_image.py`: a large image, ASDF and FITS, in the window: the overview's extent, the tile at several zooms and orientations, scaling and levels, the refused tools and the refused save.
- `tests/test_asdf.py`: ASDF files with a Roman layout: the extensions, the metadata header, the accuracy of the fitted WCS, the refusal to write ASDF, and the window, Header Editor, Arithmetic tool and poller on such a file.
- `tests/test_fits_reader.py`: FITS loading, WCS extraction, multi-extension headers, in-place reload/staleness, and OSIRIS axis mapping.
- `tests/test_header_info.py`: The Qt-free integration-time rules in `pyql3/core/header_info.py` behind the Total DN multiplier — `TRUITIME` over a millisecond `ITIME`, `EXPTIME` as the last fallback, zero and missing keywords, and `COADDS` — and `data_unit()`, which reads `BUNIT` to decide the unit label and whether Total DN applies.
- `tests/test_image_viewer.py`: `raw_data` / `transposed_data` / `display_data` separation, view rotations, display scaling, colormaps, and z-slice plane accessors.
- `tests/test_depth_plot.py`: Spectrum extraction, background subtraction (both the sky annulus and the independent region), line list parsing, LaTeX label formatting, and Y-auto scaling.
- `tests/test_spectral_photometry.py`: The Qt-free per-channel aperture photometry behind the Depth Plot's circular extraction — flux recovery over a known sky, the `(x, y)` vs `(y, x)` axis convention, NaN and edge handling, and agreement with the Aperture Photometry tool plane by plane.
- `tests/test_analysis_tools.py`: Smoke coverage that each analysis dialog opens and computes — cuts, fitting, statistics, photometry, Strehl, arithmetic, contours.
- `tests/test_cuts.py`: Diagonal/linear cut ROI ↔ spinbox round-tripping, cut width, and extraction on cubes.
- `tests/test_plot_catalog.py`: Catalog marker and text-label lifecycle — removal on close, no accumulation across open/close, idempotent and teardown-safe close — plus FITS-table ingest: extension enumeration and selection, vector-column and masked-coordinate handling, and WCS round-tripping of RA/Dec columns; markers and labels following a flip, a new image and a view rotation, and the time a marker-control change takes on a 20,000-row RA/Dec catalog.
- `tests/test_label_policy.py`: The shared overlay-label policy in `pyql3/gui/label_policy.py` — the cull margin and the `LabelDensityGuard` ceiling — run without a display.
- `tests/test_menu_actions.py`: The `QAction.triggered` bool-vs-coordinate slot hazard and `as_center()` coercion (see the Qt slot gotcha in `AGENTS.md`).
- `tests/test_main_window_and_poller.py`: `MainWindow` tool lifecycle, 2D guards, `DirectoryPoller` service, the interaction of the header editor and Save FITS As with auto-load, and `main.py`'s launch: `--poll-dir`, and the splash screen shown before the slow imports.
- `tests/test_poller.py`: Settle detection for files still being written, burst coalescing, the auto-load retry/backoff path, and the cancelling of stale retries.
- `tests/test_packaging_assets.py`: Bundled line lists are present, and `QuickLook3.spec` registers every asset, the bundle identifier, and the FITS document types.
- `tests/test_colormaps.py`: Every entry of the Colormap menu shows its own colours, plain and inverted, from the tables in `pyql3/data/colormaps`, and building a window never loads matplotlib's font manager (see `BUGS.md` R96).
- `tests/test_cli_install.py`: The `quicklook3` launcher — side-effect-free planning, argument forwarding and quoting, venv interpreter preservation, quarantine guard, disk-image and foreign-file refusals, install directory choice.
- `tests/test_file_open.py`: Finder open-document routing (queueing before the window exists, real `QFileOpenEvent` delivery) and the Install Command Line Tool menu action, including that declining the confirmation writes nothing.
- `tests/test_multi_window.py`: Several main windows at once — what each window owns, what stays process-wide (the window list and most-recently-used order, the shared `ConfigManager`, one poller per directory), and what a closing window must release.
- `tests/test_config.py`: `ConfigManager` robustness, including that a damaged `~/.pyql3/config.json` does not block startup.
- `tests/test_data_integrity.py`: The executable form of the `raw_data` / `transposed_data` / `display_data` rule in `AGENTS.md` — that analysis, exports and header writes read the untouched FITS array.
- `tests/test_coords.py`: The display ↔ orig coordinate mapping in `pyql3/core/coords.py`, including angle mapping under flips and 90° steps.
- `tests/test_position_angle.py`: The N/E compass vectors and the *North Up* button, under every flip and rotation combination (`BUGS.md` B20).

Region support is tested in five files, one per layer, so a failure says which layer broke:

- `tests/test_regions_model.py`: The Qt-free region model and its native YAML format — geometry, the `style:` block, and the sky anchor.
- `tests/test_ds9_regions.py`: ds9 `.reg` import and export — the seven sky frame names, sexagesimal hours versus degrees, length units, hand-parsed arrows, the `physical` frame, and the `Report` of anything a conversion could not carry.
- `tests/test_region_layer.py`: The drawn items on the viewer — placement under flips and rotations, the aggregate render mode above `INTERACTIVE_LIMIT`, label culling, and item lifetime.
- `tests/test_region_properties.py`: The per-region properties dialog and the region's context menu on the image.
- `tests/test_region_toolbar.py`: The optional vertical region toolbar.
- `tests/test_region_ui.py`: The Region menu, the Region List dialog, format dispatch on load, and the `--regions` command-line path.

### Tests that need real instrument data

A few tests exercise a genuine OSIRIS cube, because the synthetic fixtures are built to the
same axis convention the code assumes and so cannot catch an axis regression. They **skip**
unless `PYQL3_TEST_CUBE` points at one:

```bash
export PYQL3_TEST_CUBE="$HOME/path/to/s150531_a025002_Kn5_035.fits"
uv run pytest -v
```

They always skip in CI, where no such cube exists. A path that is set but unreadable warns
rather than skipping silently, so a typo cannot masquerade as "not configured".

---

## 🔇 Console messages that are not ours

Launching from a terminal on Linux prints things QuickLook 3 did not emit. Two are known and
harmless; the point of this section is that you do not spend an afternoon on them again.

### `qt.svg.draw: The requested buffer size is too big, ignoring`

Usually in bursts of four or more, each time the **Open...** dialog appears:

```
qt.svg.draw: The requested buffer size is too big, ignoring
qt.svg.draw: The requested filter is too big, ignoring
```

Both strings live in Qt's own `QtSvg`, which since the 6.7.x hardening refuses to allocate an
oversized offscreen buffer for an SVG element. `QFileDialog` on Linux is Qt's own dialog — the
PySide6 wheel ships no `platformthemes` plugin, so there is no GTK dialog to hand off to — and
it asks `QFileIconProvider` for a dozen icons at once. Those resolve through `QIcon::fromTheme`
to the desktop's **SVG** icon theme (Yaru, Adwaita) and render via the bundled `libqsvgicon`
engine. `ignoring` means Qt skips that element and carries on; the dialog works.

Nothing in QuickLook 3 is involved. We ship no SVG, we do not pass `DontUseNativeDialog`, and
the only SVGs in the dependency tree are pyqtgraph's — all of which render clean at every size
the app asks for. This is Qt's size heuristic disagreeing with a distribution's icon theme.

To silence exactly those two messages and nothing else:

```bash
QT_LOGGING_RULES="qt.svg.draw=false" uv run python main.py
```

That is deliberately **not** set in `main.py`: it would suppress the category for every user on
every platform, including a case where the refused SVG is one that matters.

### `All-NaN slice encountered`

From `pyqtgraph/graphicsItems/ImageItem.py`, building the histogram of a plane with no finite
pixels — a dead channel. Cosmetic; the plane really is empty.

### Diagnosing a message that is *not* listed here

Neither numpy nor Qt names the caller: numpy reports where it *noticed* a bad value, and QtSvg
never logs which file it is rendering. Run the app behind a `warnings` hook and a Qt message
handler that print the Python stack, which is the only thing that places either one:

```python
# warn_trace.py — run instead of main.py, then reproduce the noise
import os, runpy, sys, traceback, warnings
os.environ["QT_LOGGING_RULES"] = "qt.svg*=true"      # before PySide6 is imported
from PySide6 import QtCore

def _trace(header):
    print(f"\n=== {header}", file=sys.stderr)
    traceback.print_stack()

warnings.showwarning = lambda msg, cat, fn, ln, *a: _trace(f"{cat.__name__}: {msg} ({fn}:{ln})")
warnings.simplefilter("always")
QtCore.qInstallMessageHandler(lambda mode, ctx, msg: _trace(f"Qt {ctx.category}: {msg}"))

sys.argv = ["main.py"] + sys.argv[1:]
runpy.run_path("main.py", run_name="__main__")
```

A Qt message whose stack ends at `app.exec()` came from a pure-C++ paint — a dialog, a themed
icon — and is not something our code chose. Add a de-duplicating `set` of `(message, stack)` if
the output is too fast to read; a repaint can emit the same warning hundreds of times per
second, and `warnings`' own once-per-location rule does not hold here (every
`warnings.catch_warnings()` block clears the registry that implements it, and there are eight
of them in the codebase).

---

## 📦 Building Application Packages

Build standalone application bundles for macOS (`.app` / `.dmg`) or Windows (`.exe`):

```bash
# macOS Build (.app and .dmg)
./build_app.sh

# Windows Build (.exe)
build_app.bat
```
