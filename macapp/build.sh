#!/bin/bash
# Build SiteGrab.app from the sources in this folder.
# Needs Xcode command line tools (swiftc, sips, iconutil, codesign).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
APP="$ROOT/SiteGrab.app"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/sitegrab-app-build.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/sitegrab/__init__.py" | head -1)"
if [ -z "$VERSION" ]; then
  echo "Cannot read the SiteGrab version." >&2
  exit 1
fi

SDK="$(xcrun --sdk macosx --show-sdk-path)"

echo "Building the icon..."
xcrun swiftc -O -sdk "$SDK" "$HERE/make_icon.swift" -o "$TMP/make_icon"
"$TMP/make_icon" "$TMP/AppIcon-1024.png"
mkdir -p "$TMP/AppIcon.iconset"
for spec in "16 icon_16x16" "32 icon_16x16@2x" "32 icon_32x32" "64 icon_32x32@2x" \
            "128 icon_128x128" "256 icon_128x128@2x" "256 icon_256x256" \
            "512 icon_256x256@2x" "512 icon_512x512"; do
  set -- $spec
  sips -z "$1" "$1" "$TMP/AppIcon-1024.png" --out "$TMP/AppIcon.iconset/$2.png" >/dev/null
done
cp "$TMP/AppIcon-1024.png" "$TMP/AppIcon.iconset/icon_512x512@2x.png"
iconutil -c icns "$TMP/AppIcon.iconset" -o "$TMP/AppIcon.icns"

echo "Compiling the app..."
APP_SOURCES=()
for SOURCE in "$HERE"/*.swift; do
  if [ "$(basename "$SOURCE")" != "make_icon.swift" ]; then
    APP_SOURCES+=("$SOURCE")
  fi
done
if [ ${#APP_SOURCES[@]} -eq 0 ]; then
  echo "No app Swift sources found." >&2
  exit 1
fi
for ARCH in arm64 x86_64; do
  xcrun swiftc -O -swift-version 5 -sdk "$SDK" \
    -target "${ARCH}-apple-macos11.0" \
    -framework AppKit -framework WebKit \
    "${APP_SOURCES[@]}" -o "$TMP/SiteGrab-$ARCH" &
done
wait
lipo -create "$TMP/SiteGrab-arm64" "$TMP/SiteGrab-x86_64" -output "$TMP/SiteGrab"

echo "Assembling SiteGrab.app..."
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app/bin"
cp "$TMP/SiteGrab" "$APP/Contents/MacOS/SiteGrab"
chmod 755 "$APP/Contents/MacOS/SiteGrab"
cp "$TMP/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
cp "$ROOT/LICENSE" "$APP/Contents/Resources/LICENSE"

cp "$HERE/Info.plist" "$APP/Contents/Info.plist"
plutil -replace CFBundleShortVersionString -string "$VERSION" "$APP/Contents/Info.plist"
printf 'APPL????' > "$APP/Contents/PkgInfo"

# The app carries its own copy of the Python program and templates.
cp -R "$ROOT/sitegrab" "$APP/Contents/Resources/app/sitegrab"
cp "$ROOT/bin/sitegrab" "$APP/Contents/Resources/app/bin/sitegrab"
chmod 755 "$APP/Contents/Resources/app/bin/sitegrab"
find "$APP/Contents/Resources/app" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$APP/Contents/Resources/app" -name '*.pyc' -delete
find "$APP" -name '.DS_Store' -delete

echo "Signing the app..."
codesign --force --sign - --identifier local.sitegrab.app "$APP" >/dev/null
codesign --verify --deep --strict "$APP"

echo "Built $APP (version $VERSION)"
