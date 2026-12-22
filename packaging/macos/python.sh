#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
store="$root/dist/vendor/python"
out="$store/runtime"
lock="$root/packaging/macos/requirements.lock"
release=20261215
archive="cpython-3.13.18+$release-aarch64-apple-darwin-install_only_stripped.tar.gz"
sum=d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8
[ "$(uname -m)" = arm64 ] || { echo "This can only be built on Apple Silicon." >&2; exit 1; }
stamp=$(cat "$0" "$lock" | shasum -a 256 | cut -d' ' -f1)
[ -f "$store/$stamp" ] && exit 0
mkdir -p "$store/wheels"
[ -f "$store/$archive" ] || curl -fsSL -o "$store/$archive" "https://github.com/astral-sh/python-build-standalone/releases/download/$release/${archive/+/%2B}"
echo "$sum  $store/$archive" | shasum -a 256 -c - >/dev/null || { echo "The Python archive checksum doesn't match." >&2; exit 1; }
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
tar xzf "$store/$archive" -C "$tmp"
python="$tmp/python/bin/python3.13"
site="$tmp/python/lib/python3.13/site-packages"
pip=("$python" -I -B -m pip --disable-pip-version-check --quiet)
"${pip[@]}" download --require-hashes --only-binary :all: --platform macosx_14_0_arm64 --python-version 3.13 --find-links "$store/wheels" -r "$lock" -d "$store/wheels"
"${pip[@]}" install --require-hashes --no-index --no-deps --no-compile --platform macosx_14_0_arm64 --python-version 3.13 --only-binary :all: --find-links "$store/wheels" -r "$lock" --target "$tmp/packages"
rm -rf "$site" "$tmp"/packages/bin; mv "$tmp/packages" "$site"
cd "$tmp/python"
rm -rf include share lib/pkgconfig lib/{tcl,tk,itcl,thread,libtcl,libtk}* lib/python3.13/{idlelib,tkinter,turtledemo,ensurepip,pydoc_data,test,turtle.py,lib-dynload/_tkinter*}
rm -rf lib/python3.13/config-3.13-darwin lib/libpython3.13.*
find bin -mindepth 1 ! -name python3.13 -delete
ln -s python3.13 bin/python3
find . -name __pycache__ -prune -exec rm -rf {} +
bin/python3 -I -m compileall -q --invalidation-mode unchecked-hash lib/python3.13
cd "$root"
rm -rf "$out"; mv "$tmp/python" "$out"
find "$store" -maxdepth 1 -type f ! -name '*.tar.gz' -delete
touch "$store/$stamp"
