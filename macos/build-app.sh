#!/bin/bash
set -euo pipefail

source_dir="$(cd "$(dirname "$0")/.." && pwd)"
destination="${1:-$source_dir/dist/PoGO Fleet.app}"
default_checkout="${2:-}"
[[ "$destination" = /* ]] || destination="$PWD/$destination"

validate_destination() {
    if [[ "$destination" != *.app || -L "$destination" ]]; then
        echo "Choose an application bundle path ending in .app without a symlink." >&2
        exit 1
    fi
    if [[ -e "$destination" ]]; then
        current_id="$(plutil -extract CFBundleIdentifier raw -o - "$destination/Contents/Info.plist" 2>/dev/null || true)"
        if [[ "$current_id" != "org.pogoautomation.fleet" ]]; then
            echo "Refusing to replace an unrelated file or application at $destination" >&2
            exit 1
        fi
    fi
}
validate_destination

if [[ -n "$default_checkout" ]]; then
    default_checkout="$(cd "$default_checkout" && pwd)"
    if [[ ! -f "$default_checkout/sources/host_bridge.py" ]]; then
        echo "Choose a checkout containing sources/host_bridge.py." >&2
        exit 1
    fi
fi

identity="${POGO_SIGNING_IDENTITY:-}"
if [[ -z "$identity" ]]; then
    identities="$(security find-identity -v -p codesigning 2>/dev/null || true)"
    # Prefer Apple Development (consistent across personal Macs) or single available identity.
    dev_hash="$(awk '/Apple Development:/ && $1 ~ /^[0-9]+\)$/ && length($2) == 40 { print $2; exit }' <<< "$identities")"
    if [[ -n "$dev_hash" ]]; then
        identity="$dev_hash"
    else
        first_hash="$(awk '$1 ~ /^[0-9]+\)$/ && length($2) == 40 { print $2; exit }' <<< "$identities")"
        identity="${first_hash:--}"
    fi
fi

mkdir -p "$(dirname "$destination")"
staging="$(mktemp -d "$(dirname "$destination")/.pogo-fleet-build.XXXXXXXX")"
cleanup_build() {
    if [[ -e "$staging/previous.app" && ! -e "$destination" ]]; then
        mv "$staging/previous.app" "$destination" || return 1
    fi
    rm -rf "$staging"
}
trap cleanup_build EXIT

app="$staging/PoGO Fleet.app"
contents="$app/Contents"
resources="$contents/Resources"
mkdir -p "$contents/MacOS" "$resources"

cp "$source_dir/macos/Info.plist" "$contents/Info.plist"
plutil -lint "$contents/Info.plist" >/dev/null

if [[ -n "$default_checkout" ]]; then
    printf '%s\n' "$default_checkout" > "$resources/default-checkout.txt"
fi

# Generate procedural macOS squircle icon (.icns).
icon_png="$staging/PoGOFleetIcon.png"
iconset="$staging/PoGOFleetIcon.iconset"
xcrun swift "$source_dir/macos/tools/RenderAppIcon.swift" "$icon_png"
mkdir -p "$iconset"
for size in 16 32 128 256 512; do
    sips -z "$size" "$size" "$icon_png" --out "$iconset/icon_${size}x${size}.png" >/dev/null
    sips -z "$((size * 2))" "$((size * 2))" "$icon_png" --out "$iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$iconset" -o "$resources/PoGOFleetIcon.icns"

# Compile for the build Mac's architecture, targeting macOS 14 or later.
sdk="$(xcrun --sdk macosx --show-sdk-path)"
arch="$(uname -m)"
target_arch="arm64"
[[ "$arch" == "x86_64" ]] && target_arch="x86_64"

xcrun swiftc \
    -sdk "$sdk" \
    -target "${target_arch}-apple-macosx14.0" \
    -swift-version 5 \
    -parse-as-library \
    -O -whole-module-optimization \
    "$source_dir"/macos/*.swift \
    -o "$contents/MacOS/PoGOFleet"

if ! codesign --force --sign "$identity" "$app"; then
    if [[ -n "${POGO_SIGNING_IDENTITY:-}" || "$identity" == "-" ]]; then
        exit 1
    fi
    echo "Keychain signing unavailable (locked session?); falling back to ad-hoc signing." >&2
    codesign --force --sign - "$app"
fi
codesign --verify --deep --strict "$app"

validate_destination
if [[ -e "$destination" ]]; then mv "$destination" "$staging/previous.app"; fi
mv "$app" "$destination"
printf '%s\n' "$destination"
