#!/bin/bash
# Exit on error
set -e

echo "Ensuring pyinstaller and pillow are installed..."
uv add --dev pyinstaller pillow

echo "Building QuickLook3 with PyInstaller..."
uv run pyinstaller --noconfirm QuickLook3.spec

echo "Verifying bundled assets in dist..."
uv run python -c "
import pathlib, sys
dist_dir = pathlib.Path('dist')
found_lines = list(dist_dir.glob('**/*lines.txt'))
if not found_lines:
    print('ERROR: No line list text files found in dist build artifact!')
    sys.exit(1)
# Colormap tables read in place of matplotlib (BUGS.md R96); without them the Colormap menu
# shows viridis for most of its entries. Every table in the source tree must be bundled.
required_cmaps = {p.name for p in pathlib.Path('pyql3/data/colormaps').glob('*.txt')}
bundled_cmaps = {p.name for p in dist_dir.glob('**/pyql3/data/colormaps/*.txt')}
if not required_cmaps or required_cmaps - bundled_cmaps:
    print('ERROR: colormap tables missing from dist build artifact:',
          sorted(required_cmaps - bundled_cmaps) or 'none found in pyql3/data/colormaps')
    sys.exit(1)
# ds9 region support: six compiled extensions PyInstaller only picks up via collect_all.
# Match the extension suffix, not just the directory -- a bare '_geometry/*' glob is
# satisfied by the __init__.py and tests/ collected beside them, so it would pass on a
# build with no compiled extension in it at all.
import importlib.machinery
found_regions = [p for p in dist_dir.glob('**/regions/_geometry/*')
                 if p.suffix in importlib.machinery.EXTENSION_SUFFIXES]
if not found_regions:
    print('ERROR: No compiled regions/_geometry extensions found in dist build artifact!')
    sys.exit(1)
# ASDF (Roman) support. asdf finds its converters and schemas through entry points, so a
# build without a package's metadata opens the file and silently leaves out the WCS (gwcs,
# asdf_astropy) or fails on every file (asdf). lz4 is the compression Roman arrays use.
def bundled(pattern):
    return list(dist_dir.glob('**/' + pattern))
missing_asdf = [name for name, pattern in (
    ('asdf entry points', 'asdf-*.dist-info/entry_points.txt'),
    ('asdf_astropy entry points', 'asdf_astropy-*.dist-info/entry_points.txt'),
    ('gwcs entry points', 'gwcs-*.dist-info/entry_points.txt'),
    ('asdf_standard schemas', 'asdf_standard/resources/**/*.yaml'),
    ('asdf_wcs_schemas schemas', 'asdf_wcs_schemas/resources/**/*.yaml'),
    ('asdf_transform_schemas schemas', 'asdf_transform_schemas/resources/**/*.yaml'),
) if not bundled(pattern)]
if not [p for p in bundled('lz4/block/*') if p.suffix in importlib.machinery.EXTENSION_SUFFIXES]:
    missing_asdf.append('compiled lz4.block extension')
if missing_asdf:
    print('ERROR: ASDF support missing from dist build artifact:', missing_asdf)
    sys.exit(1)
print('ALL PACKAGED ASSETS VERIFIED SUCCESSFULLY!')
"

VERSION=$(git describe --tags --abbrev=0 2>/dev/null || echo "vUnknown")
OS_TYPE=$(uname -s)

if [ "$OS_TYPE" = "Darwin" ]; then
    echo "Creating macOS DMG package for release..."
    ARCH=$(uname -m)
    if [ "$ARCH" = "arm64" ]; then
        MAC_LABEL="macOS-AppleSilicon"
    elif [ "$ARCH" = "x86_64" ]; then
        MAC_LABEL="macOS-Intel"
    else
        MAC_LABEL="macOS-${ARCH}"
    fi
    DMG_NAME="QuickLook3-${VERSION}-${MAC_LABEL}.dmg"
    hdiutil create -volname "QuickLook3" -srcfolder dist/QuickLook3.app -ov -format UDZO dist/${DMG_NAME}
    echo "Release package created at dist/${DMG_NAME}"

elif [ "$OS_TYPE" = "Linux" ]; then
    echo "Creating Linux tar.gz package for release..."
    TAR_NAME="QuickLook3-${VERSION}-Linux.tar.gz"
    tar -czvf dist/${TAR_NAME} -C dist QuickLook3
    echo "Release package created at dist/${TAR_NAME}"

else
    echo "Build completed successfully for system: ${OS_TYPE}."
fi
