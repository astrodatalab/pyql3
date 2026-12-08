# -*- mode: python ; coding: utf-8 -*-
import re

from PyInstaller.utils.hooks import collect_all

import pyql3

# The version macOS shows in a crash report. Without it the report read "Version: 0.0.0 (???)"
# and did not say which release had crashed (BUGS.md R97). CFBundleShortVersionString is meant
# to be numbers only, so it gets the release ("3.1.1") and CFBundleVersion the full
# setuptools_scm version, which tells a development build from a release.
release = re.match(r"\d+(\.\d+){0,2}", pyql3.__version__)
release = release.group(0) if release else "0.0.0"

# The version the bundle itself reports (the About box, ~/.pyql3/crash.log, the files it writes).
# A bundle has no .git, so `pyql3.__version__` there is read from pyql3/_version.py, which
# setuptools_scm writes only when the package is installed: a build on a machine whose last
# `uv sync` was some commits ago shipped that older version. Here, in the checkout,
# `pyql3.__version__` is the version being built, so it is written out before PyInstaller
# collects the module. The file is generated and ignored by git.
if pyql3.__version__ != "unknown":
    with open("pyql3/_version.py", "w", encoding="utf-8") as version_file:
        version_file.write(
            "# Written by QuickLook3.spec for the bundle; setuptools_scm rewrites it on install.\n"
            f"__version__ = version = {pyql3.__version__!r}\n")

datas = [
    ('pyql3/icon.png', 'pyql3'),
    ('pyql3/data', 'pyql3/data'),
]
binaries = []
hiddenimports = []
tmp_ret = collect_all('photutils')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
# ds9 region import/export. `regions` carries six compiled `_geometry` extensions that
# PyInstaller does not find from the imports alone; the build verification greps for them.
tmp_ret = collect_all('regions')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
# ASDF files (Roman). asdf finds its converters and schemas through entry points, so each of
# these needs its metadata (the entry points), its schema files and the modules the entry
# points name, none of which the imports in pyql3 lead to. `lz4` is imported by asdf only
# when a file's arrays are compressed with it, as Roman's are. Their test modules are left
# out. The build verification looks for the schemas and the entry points.
for package in ('asdf', 'asdf_astropy', 'asdf_standard', 'asdf_transform_schemas',
                'asdf_wcs_schemas', 'asdf_coordinates_schemas', 'gwcs', 'lz4'):
    tmp_ret = collect_all(
        package, filter_submodules=lambda name: 'tests' not in name.split('.')
        and '_tests' not in name.split('.'))
    datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    # hook-astropy.py replaces the contributed astropy hook, which stops the build when
    # matplotlib is not installed (see the hook's docstring).
    hookspath=['pyinstaller_hooks'],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='QuickLook3',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    # Deliberately off. argv_emulation intercepts macOS open-document Apple Events before
    # Qt starts and rewrites sys.argv from them; it only covers the launching document and
    # has a history of hanging. pyql3.gui.file_open.FileOpenHandler handles the event
    # inside Qt instead, which also catches files opened while the app is already running.
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['pyql3/icon.png'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='QuickLook3',
)
app = BUNDLE(
    coll,
    name='QuickLook3.app',
    icon='pyql3/icon.png',
    # A real reverse-DNS identifier: with PyInstaller's default of None the Info.plist
    # gets CFBundleIdentifier = 'QuickLook3', which macOS accepts but which makes
    # `open -b`, LaunchServices registration, and per-app settings unreliable.
    bundle_identifier='edu.ucla.astro.pyql3',
    version=release,
    info_plist={
        'CFBundleVersion': pyql3.__version__,
        # Registers QuickLook3 as an opener for FITS files, which is what puts it in
        # Finder's "Open With" menu and allows a double-click to launch it with the file.
        # LaunchServices matches only the final extension component, so `.fits.gz` cannot
        # be claimed here without also claiming every other `.gz`.
        'CFBundleDocumentTypes': [
            {
                'CFBundleTypeName': 'FITS Image',
                'CFBundleTypeRole': 'Viewer',
                'CFBundleTypeExtensions': ['fits', 'fit', 'fts', 'fz'],
                # Alternate, not Owner: astronomers usually have another FITS viewer
                # installed and it should not be displaced without being asked.
                'LSHandlerRank': 'Alternate',
            },
            {
                'CFBundleTypeName': 'ASDF File',
                'CFBundleTypeRole': 'Viewer',
                'CFBundleTypeExtensions': ['asdf'],
                'LSHandlerRank': 'Alternate',
            },
        ],
        'NSHighResolutionCapable': True,
    },
)
