#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
out=$1; shift
"$root/packaging/macos/webrtc.sh"
lib="$root/dist/vendor/webrtc"
peer="$root/server/macos/Sources/Peer"
sdk=$(env -u SDKROOT xcrun --sdk macosx --show-sdk-path)
target="$(uname -m)-apple-macosx14.0"
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
env -u SDKROOT xcrun clang++ -isysroot "$sdk" -target "$target" -std=c++17 -O2 -Wall -DRTC_ENABLE_MEDIA=1 -DRTC_STATIC ${CXX_EXTRA:-} \
    -I "$lib/include" -c "$peer/peer.cpp" -o "$tmp/peer.o"
env -u SDKROOT xcrun swiftc -sdk "$sdk" -swift-version 5 -parse-as-library -O -target "$target" -I "$peer" "$@" "$tmp/peer.o" \
    "$lib"/lib/{libdatachannel,libjuice,libsrtp2,libusrsctp,libssl,libcrypto}.a -lc++ -Xlinker -w -o "$out"
