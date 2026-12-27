#!/bin/bash
# Stage an unsigned, relocatable runtime. The release builder signs the
# executable, native extensions and libraries before signing the outer app.
set -euo pipefail
umask 022
tools="$(cd "$(dirname "$0")" && pwd)"
if [[ $# -ne 1 || -z "$1" || -e "$1" || -L "$1" || "$(uname -sm)" != "Darwin arm64" ]]; then
    echo "Usage: $0 <new runtime directory> on Apple Silicon" >&2
    exit 2
fi
destination="$1"
work="$(mktemp -d "$(dirname "$destination")/.pogo-python.XXXXXXXX")"
trap 'rm -rf "$work"' EXIT
work="$(cd "$work" && pwd -P)"
export TMPDIR="$work" UV_CACHE_DIR="$work/cache" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
unset PYTHONPATH PYTHONHOME VIRTUAL_ENV

fetch() {
    curl -q --fail --silent --show-error --location --proto '=https' --retry 2 --max-time 180 "$1" -o "$2"
    echo "$3  $2" | shasum -a 256 -c - >/dev/null
}

# Use the original archive so libpython keeps its relative install name.
# Installing through "uv python install" rewrites it with the build path.
fetch "https://github.com/astral-sh/python-build-standalone/releases/download/20260211/cpython-3.12.12%2B20260211-aarch64-apple-darwin-pgo%2Blto-full.tar.zst" \
    "$work/python.tar.zst" bf70a8ba4d44eb243af9dc3485656e0ce3757588eefe27e1801b36ff9773805a
tar -xf "$work/python.tar.zst" -C "$work" --exclude site-packages --exclude 'config-3.12-*' \
    --exclude test --exclude tests --exclude ensurepip --exclude idlelib --exclude tkinter \
    --exclude turtledemo --exclude turtle.py --exclude '_tkinter.*' --exclude '_ctypes_test.*' \
    python/licenses python/install/bin/python3.12 python/install/lib/libpython3.12.dylib \
    python/install/lib/python3.12
runtime="$work/python/install"
mv "$work/python/licenses" "$runtime/licenses"
mv "$runtime/bin/python3.12" "$runtime/bin/python3"
site="$runtime/lib/python3.12/site-packages"
uv --no-config pip install --require-hashes --link-mode copy --no-progress \
    --python "$runtime/bin/python3" --target "$site" -r "$tools/runtime-requirements.txt"
# The upstream adb sdist omits its license file.
fetch https://raw.githubusercontent.com/Swind/pure-python-adb/master/LICENSE \
    "$runtime/licenses/LICENSE.pure-python-adb.txt" 0b648cbe8eb8f2f3d39f7c4d66a6d6869a1a2acd2e115ef1176e6f1a02b6c08d

# Appium uses Selenium's remote client, never the desktop browser managers.
rm -rf "$site/bin" "$site/.lock" "$site"/selenium/webdriver/common/{linux*,windows,macos}
find "$runtime" -type d \( -name __pycache__ -o -name tests -o -name _tests \) -prune -exec rm -rf {} +
# This pinned upstream client emits invalid-escape warnings when parsed by
# Python 3.12. Precompile just that package without embedding build paths.
"$runtime/bin/python3" -IB -W 'ignore:invalid escape sequence:SyntaxWarning' \
    -m compileall -q --invalidation-mode checked-hash -d ppadb "$site/ppadb"
find "$runtime" -type f -exec chmod 644 {} +
find "$runtime" -type f \( -name '*.dylib' -o -name '*.so' -o -name python3 \) -exec chmod 755 {} +

"$runtime/bin/python3" -IB - "$runtime" <<'PY'
import io, pathlib, ssl, sys
import aiofiles, yaml
from appium import webdriver
from PIL import Image
from ppadb.client import Client

root = pathlib.Path(sys.argv[1])
assert pathlib.Path(sys.prefix).samefile(root)
assert ssl.create_default_context().cert_store_stats()["x509_ca"]
assert yaml.safe_load("ok: true") == {"ok": True}
sample = io.BytesIO()
Image.new("RGB", (2, 2)).save(sample, "PNG")
assert Image.open(sample).size == (2, 2)
assert all(pathlib.Path(p).is_relative_to(root) for p in sys.path)
PY
mv "$runtime" "$destination"
