#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
MYFUND_SCRATCH_DIR=${MYFUND_SCRATCH_DIR:-${TMPDIR:-/tmp}/myfund-macos-swiftpm-release}
MYFUND_APP_DIR=${MYFUND_APP_DIR:-$PROJECT_DIR/.artifacts/MyFund.app}

if [ -d /Applications/Xcode.app/Contents/Developer ]; then
    DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
    export DEVELOPER_DIR
fi

CLANG_MODULE_CACHE_PATH=$MYFUND_SCRATCH_DIR/module-cache
SWIFTPM_MODULECACHE_OVERRIDE=$MYFUND_SCRATCH_DIR/module-cache
export CLANG_MODULE_CACHE_PATH SWIFTPM_MODULECACHE_OVERRIDE

swift build -c release --disable-sandbox --scratch-path "$MYFUND_SCRATCH_DIR"
MYFUND_BIN_DIR=$(swift build -c release --disable-sandbox --scratch-path "$MYFUND_SCRATCH_DIR" --show-bin-path)

mkdir -p "$MYFUND_APP_DIR/Contents/MacOS"
mkdir -p "$MYFUND_APP_DIR/Contents/Resources"
install -m 755 "$MYFUND_BIN_DIR/MyFundMac" "$MYFUND_APP_DIR/Contents/MacOS/MyFundMac"
install -m 644 "$PROJECT_DIR/Resources/Info.plist" "$MYFUND_APP_DIR/Contents/Info.plist"

MYFUND_ICONSET_DIR=$MYFUND_SCRATCH_DIR/AppIcon.iconset
MYFUND_ICON_TIFF_DIR=$MYFUND_SCRATCH_DIR/AppIcon.tiffset
MYFUND_ICON_TIFF=$MYFUND_SCRATCH_DIR/AppIcon.tiff
MYFUND_ICON_PATH=$MYFUND_SCRATCH_DIR/AppIcon.icns
rm -rf "$MYFUND_ICONSET_DIR"
rm -rf "$MYFUND_ICON_TIFF_DIR"
mkdir -p "$MYFUND_ICON_TIFF_DIR"
xcrun swift "$PROJECT_DIR/scripts/generate-app-icon.swift" "$MYFUND_ICONSET_DIR"
sips -s format tiff "$MYFUND_ICONSET_DIR/icon_16x16.png" --out "$MYFUND_ICON_TIFF_DIR/16.tiff" >/dev/null
sips -s format tiff "$MYFUND_ICONSET_DIR/icon_32x32.png" --out "$MYFUND_ICON_TIFF_DIR/32.tiff" >/dev/null
sips -s format tiff "$MYFUND_ICONSET_DIR/icon_128x128.png" --out "$MYFUND_ICON_TIFF_DIR/128.tiff" >/dev/null
sips -s format tiff "$MYFUND_ICONSET_DIR/icon_256x256.png" --out "$MYFUND_ICON_TIFF_DIR/256.tiff" >/dev/null
sips -s format tiff "$MYFUND_ICONSET_DIR/icon_512x512.png" --out "$MYFUND_ICON_TIFF_DIR/512.tiff" >/dev/null
sips -s format tiff "$MYFUND_ICONSET_DIR/icon_512x512@2x.png" --out "$MYFUND_ICON_TIFF_DIR/1024.tiff" >/dev/null
tiffutil -catnosizecheck \
    "$MYFUND_ICON_TIFF_DIR/16.tiff" \
    "$MYFUND_ICON_TIFF_DIR/32.tiff" \
    "$MYFUND_ICON_TIFF_DIR/128.tiff" \
    "$MYFUND_ICON_TIFF_DIR/256.tiff" \
    "$MYFUND_ICON_TIFF_DIR/512.tiff" \
    "$MYFUND_ICON_TIFF_DIR/1024.tiff" \
    -out "$MYFUND_ICON_TIFF" >/dev/null
tiff2icns "$MYFUND_ICON_TIFF" "$MYFUND_ICON_PATH"
install -m 644 "$MYFUND_ICON_PATH" "$MYFUND_APP_DIR/Contents/Resources/AppIcon.icns"

codesign --force --sign - "$MYFUND_APP_DIR"
echo "$MYFUND_APP_DIR"
