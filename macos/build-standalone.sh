#!/bin/bash
# Signed, relocatable Apple Silicon disk image. Notarization is optional and explicit.
set -euo pipefail
umask 022
cd "$(dirname "$0")/.."
out="${1:-$PWD/dist/PoGO Fleet.dmg}"
[[ "$out" == /* ]] || out="$PWD/$out"
if [[ "$out" != *.dmg || -e "$out" || -L "$out" || "$(uname -sm)" != "Darwin arm64" ]]; then
    echo "Choose a new .dmg output path on an Apple Silicon Mac." >&2
    exit 2
fi
identity="${POGO_SIGNING_IDENTITY:-}"
if [[ -z "$identity" ]]; then
    identity="$(security find-identity -v -p codesigning | awk '/Developer ID Application:/ && !id {id=$2} END {print id}')"
fi
if [[ -z "$identity" || "$identity" == "-" ]]; then
    echo "A Developer ID Application identity is required." >&2
    exit 1
fi
mkdir -p "$(dirname "$out")"
work="$(mktemp -d "$(dirname "$out")/.fleet-dmg.XXXXXXXX")"
trap 'rm -rf "$work"' EXIT
export TMPDIR="$work" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 POGO_AI_BACKEND=off
unset PYTHONPATH PYTHONHOME VIRTUAL_ENV
image="$work/PoGO Fleet.dmg"
folder="$work/installer"
app="$folder/PoGO Fleet.app"
resources="$app/Contents/Resources"
runtime="$resources/Python"
helpers="$app/Contents/Helpers"
mkdir "$folder"
POGO_SIGNING_IDENTITY=- ./macos/build-app.sh "$app"
plutil -replace CFBundleVersion -string 3 "$app/Contents/Info.plist"
mkdir "$helpers"
python="${POGO_BUILD_PYTHON:-$PWD/.venv/bin/python}"
"$python" -B macos/tools/stage-workflows.py "$resources/Workflows"
./macos/tools/stage-runtime.sh "$runtime"

# Generate the two Vision executables from the exact worker sources in the payload.
"$runtime/bin/python3" -IB - "$resources/Workflows" "$work" <<'PY'
import pathlib, sys
sys.path.insert(0, sys.argv[1])
from sources import vision_ocr, gbl_vision
out = pathlib.Path(sys.argv[2])
(out / 'vision-ocr.swift').write_text(vision_ocr._SWIFT_SOURCE)
(out / 'gbl-vision-ocr.swift').write_text(gbl_vision.SWIFT_SOURCE)
PY
for helper in vision-ocr gbl-vision-ocr; do
    xcrun swiftc -target arm64-apple-macosx14.0 -O "$work/$helper.swift" -o "$helpers/$helper"
    codesign --force --options runtime --timestamp --sign "$identity" "$helpers/$helper"
done
find "$runtime" -type f \( -name '*.so' -o -name '*.dylib' -o -name python3 \) -print0 |
    xargs -0 -n 1 -P 3 codesign --force --options runtime --timestamp --sign "$identity"
codesign --force --options runtime --timestamp --sign "$identity" "$app"
codesign --verify --deep --strict "$app"
codesign -dv --verbose=4 "$app" 2>&1 | grep '^Authority=Developer ID Application:' >/dev/null
(
    cd "$resources/Workflows"
    export POGO_CONFIG_DIR="$work/config" POGO_STATE_DIR="$work/state"
    "$runtime/bin/python3" -B - "$helpers" <<'PY'
from pathlib import Path
from PIL import Image
import sys
from sources import host_bridge, bridge_client, vision_ocr, gbl_vision
from appium import webdriver
from ppadb.client import Client
for binary in [vision_ocr.ensure_helper(), gbl_vision.ensure_ocr_binary()]:
    if binary.parent != Path(sys.argv[1]):
        raise SystemExit("OCR did not resolve the bundled helper")
image = Image.new('RGB', (480, 220), 'white')
vision_ocr.ocr(image)
gbl_vision.recognize(image)
PY
)
codesign --verify --deep --strict "$app"
ln -s /Applications "$folder/Applications"
hdiutil create -quiet -ov -format UDZO -fs HFS+ -volname "PoGO Fleet" -srcfolder "$folder" "$image"
codesign --force --timestamp --sign "$identity" "$image"
codesign --verify --strict "$image"
hdiutil verify -quiet "$image"
# Publish without overwriting a file that may have appeared during the build.
ln "$image" "$out"
echo "Signed disk image at $out"
if [[ -n "${POGO_NOTARY_PROFILE:-}" ]]; then
    xcrun notarytool submit "$out" --keychain-profile "$POGO_NOTARY_PROFILE" --wait
    xcrun stapler staple "$out"
    xcrun stapler validate "$out"
else
    echo "No POGO_NOTARY_PROFILE supplied. The signed disk image has not been notarized."
fi
