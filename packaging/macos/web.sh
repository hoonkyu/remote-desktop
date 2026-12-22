#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p "$1"
cp server/ubuntu/web/{bridge,access_policy}.py server/ubuntu/{transfers,timing}.py packaging/ubuntu/certificates.py "$1/"
cp client/web/{index.html,app.js,style.css,mic.js,scene.js,stream.js,icon.svg,icon.png} "$1/"
cp -R server/macos/web/. "$1/"
rm -rf "$1"/__pycache__ "$1"/gi/__pycache__ "$1"/gi/repository/__pycache__
echo "mac-0.1" > "$1/version"
