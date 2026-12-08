#!/bin/bash
set -euo pipefail

if [[ $(uname -m) != arm64 || $# != 1 || $1 != /*.dmg ]]; then
    echo "On an Apple Silicon Mac, pass an absolute path for the output .dmg." >&2
    exit 2
fi

destination=$1
if [[ -e "$destination" ]]; then
    echo "Choose an output path that does not already exist." >&2
    exit 2
fi

repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
build=$(mktemp -d "${TMPDIR:-/tmp}/filament-budget-build.XXXXXXXX")
trap 'rm -rf -- "$build"' EXIT
mkdir -p "$build/disk" "$build/notices" "$(dirname -- "$destination")"
python=${PYTHON:-python3}

"$python" - "$build/notices" <<'PY'
from importlib.metadata import distribution
from pathlib import Path
import shutil
import sys
import sysconfig

import shapely

notices = Path(sys.argv[1])
for name in ("numpy", "Pillow", "Shapely", "PyInstaller"):
    package = distribution(name)
    for path in package.files or ():
        if ".dist-info" in path.parts[0] and path.parts[1:2] == ("licenses",):
            target = notices / name / Path(*path.parts[2:])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(package.locate_file(path), target)

shutil.copyfile(Path(sysconfig.get_path("stdlib")) / "LICENSE.txt", notices / "Python.txt")
(notices / "GEOS.txt").write_text(
    f"This app uses GEOS {shapely.geos_version_string} through Shapely.\n"
    "GEOS is dynamically linked and distributed under the LGPL 2.1.\n"
    "See the Shapely folder for the GEOS license and the bundled archive for the GEOS source.\n"
)
PY

geos_version=$("$python" -c 'import shapely; print(shapely.geos_version_string)')
tcl_version=$("$python" -c 'import tkinter; print(tkinter.Tcl().eval("info patchlevel"))')
tk_version=${tcl_version//./-}
curl -fsSL --retry 2 "https://download.osgeo.org/geos/geos-$geos_version.tar.bz2" \
    -o "$build/notices/geos-$geos_version.tar.bz2"
curl -fsSL --retry 2 "https://raw.githubusercontent.com/tcltk/tcl/core-$tk_version/license.terms" \
    -o "$build/notices/Tcl.txt"
curl -fsSL --retry 2 "https://raw.githubusercontent.com/tcltk/tk/core-$tk_version/license.terms" \
    -o "$build/notices/Tk.txt"

cd -- "$repo"
"$python" -m PyInstaller --windowed --onedir --target-arch arm64 \
    --name 'Filament Budget' --osx-bundle-identifier com.chosencode25.filamentbudget \
    --distpath "$build/dist" --workpath "$build/work" --specpath "$build" \
    --add-data "$repo/album-cover-strokes.json:." \
    --add-data "$repo/calibrated-optics.json:." \
    --add-data "$repo/calibrated-palette.json:." \
    --add-data "$repo/kobra-s1-profile.3mf:." \
    --add-data "$repo/bambu-p3c-profile.3mf:." \
    --add-data "$build/notices:ThirdParty" \
    filament_budget_standalone.py

mv -- "$build/dist/Filament Budget.app" "$build/disk/"
ln -s /Applications "$build/disk/Applications"
codesign --verify --deep --strict "$build/disk/Filament Budget.app"
hdiutil create -volname 'Filament Budget' -srcfolder "$build/disk" -format UDZO "$destination"
