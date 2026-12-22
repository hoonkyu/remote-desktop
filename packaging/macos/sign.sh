#!/bin/bash
set -euo pipefail
app=$1
identity=${SIGN_IDENTITY:-}
if [ -z "$identity" ]; then
    identity=$(security find-certificate -c "RD Web Local Signing" -Z "$HOME/Library/Keychains/login.keychain-db" 2>/dev/null | awk '/^SHA-1/ {print $3; exit}') || true
fi
if [ -z "$identity" ]; then
    echo "Using ad-hoc signing. Permissions reset on every rebuild. Run packaging/macos/signing.sh once." >&2
    identity=-
fi
inner=(--force --sign "$identity")
case "$identity" in "Developer ID"*) inner+=(--options runtime --timestamp) ;; esac
find "$app/Contents/Resources/python" -type f \( -name '*.so' -o -name '*.dylib' \) -print0 | xargs -0 codesign "${inner[@]}" 2>/dev/null
codesign "${inner[@]}" --identifier local.rd-web.python "$app/Contents/Resources/python/bin/python3.13" 2>/dev/null
codesign --force --options runtime --sign "$identity" "$app"
codesign --verify --deep --strict "$app"
