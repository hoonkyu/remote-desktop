#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
app="${1:-$root/dist}/RD Web.app"
res="$app/Contents/Resources"
if pgrep -qf "$app/Contents/MacOS/"; then
    echo "RD Web is running. Quit it from the menu bar, then build again." >&2
    exit 1
fi
packaging/macos/python.sh
rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$res"
packaging/macos/web.sh "$res/web"
cp -R dist/vendor/python/runtime "$res/python"
cp packaging/macos/Info.plist "$app/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion $(date +%Y%m%d.%H%M%S)" "$app/Contents/Info.plist"
packaging/macos/compile.sh "$app/Contents/MacOS/RD Web" server/macos/Sources/*.swift
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
env -u SDKROOT xcrun --sdk macosx swift packaging/macos/icon.swift client/web/icon.svg "$tmp/AppIcon.iconset"
iconutil -c icns -o "$res/AppIcon.icns" "$tmp/AppIcon.iconset"
packaging/macos/licenses.sh "$res/licenses.txt"
packaging/macos/sign.sh "$app"
echo "$app"
