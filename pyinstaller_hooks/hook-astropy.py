"""PyInstaller hook for astropy, used in place of the one in pyinstaller-hooks-contrib.

That hook collects every astropy submodule, which means importing each one. One of them,
`astropy.visualization.wcsaxes`, calls `pytest.importorskip("matplotlib")` whenever pytest is
importable, as it is in the build environment (the dev group). With matplotlib not installed
(BUGS.md R96) that raises pytest's `Skipped`, a `BaseException`, which `collect_submodules` does
not catch, so the build stops. `wcsaxes` draws WCS axes with matplotlib and is useless without
it, so it is left out; everything else is collected as the contributed hook collects it.

A hook in the spec's `hookspath` takes precedence over the contributed hook for the same module.
"""
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

_WCSAXES = "astropy.visualization.wcsaxes"

# Data files astropy reads at runtime, and the parser tables for units and coordinates, which
# are loaded as files rather than imported.
datas = collect_data_files("astropy")
datas += [(path, target) for path, target in collect_data_files("astropy", include_py_files=True)
          if path.endswith(("_parsetab.py", "_lextab.py"))]
# astropy reads its own version, and numpy's, from package metadata.
datas += copy_metadata("astropy") + copy_metadata("numpy")

# astropy imports many of its submodules in ways the analysis does not follow.
hiddenimports = collect_submodules(
    "astropy", filter=lambda name: name != _WCSAXES and not name.startswith(_WCSAXES + "."))
# Imported from astropy's compiled code.
hiddenimports += ["numpy.lib.recfunctions"]
