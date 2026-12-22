#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
src="$root/dist/vendor/libdatachannel"
out="$root/dist/vendor/webrtc"
commit=af4d275e6a61ba3da7ed83dec8d2edb63f51a2bc
ssl=${OPENSSL_ROOT:-$(brew --prefix openssl@3)}
[ -f "$out/$commit" ] && exit 0
if [ ! -d "$src/.git" ]; then
    git -c advice.detachedHead=false clone -q --depth 1 --branch v0.25.0 https://github.com/paullouisageneau/libdatachannel.git "$src"
fi
cd "$src"
[ "$(git rev-parse HEAD)" = "$commit" ] || { echo "The libdatachannel version doesn't match." >&2; exit 1; }
git submodule update -q --init --depth 1 deps/libjuice deps/libsrtp deps/plog deps/usrsctp
sdk=$(env -u SDKROOT xcrun --sdk macosx --show-sdk-path)
env -u SDKROOT cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_OSX_SYSROOT="$sdk" -DCMAKE_OSX_DEPLOYMENT_TARGET=14.0 \
    -DBUILD_SHARED_LIBS=OFF -DNO_WEBSOCKET=ON -DNO_EXAMPLES=ON -DNO_TESTS=ON \
    -DOPENSSL_ROOT_DIR="$ssl" -DOPENSSL_USE_STATIC_LIBS=ON -DOPENSSL_INCLUDE_DIR="$ssl/include" \
    -DOPENSSL_CRYPTO_LIBRARY="$ssl/lib/libcrypto.a" -DOPENSSL_SSL_LIBRARY="$ssl/lib/libssl.a" >/dev/null
cmake --build build --target datachannel -j 6 >/dev/null
rm -rf "$out"; mkdir -p "$out/lib" "$out/include"
find build -name '*.a' -exec cp {} "$out/lib/" \;
cp "$ssl/lib/libssl.a" "$ssl/lib/libcrypto.a" "$out/lib/"
cp -R include/rtc "$out/include/"
touch "$out/$commit"
