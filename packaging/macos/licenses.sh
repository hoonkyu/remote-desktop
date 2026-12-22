#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
v="$root/dist/vendor"
{
    echo "RD Web includes the open source software below, used without source modifications."
    one() { printf '\n\n======== %s\nSource: %s\n\n' "$1" "$2"; cat "$3"; }
    d="$v/libdatachannel"
    one "libdatachannel (MPL 2.0)" "https://github.com/paullouisageneau/libdatachannel/tree/$(git -C "$d" rev-parse HEAD)" "$d/LICENSE"
    for name in libjuice libsrtp plog usrsctp; do
        one "$name" "$(git -C "$d/deps/$name" remote get-url origin) $(git -C "$d/deps/$name" rev-parse HEAD)" "$(ls "$d/deps/$name"/LICENSE* | head -1)"
    done
    ssl=$(cd "$(brew --prefix openssl@3)" && pwd -P)
    one "OpenSSL $(basename "$ssl")" "https://www.openssl.org/source/" "$ssl/LICENSE.txt"
    one "Python 3.13.18" "https://github.com/astral-sh/python-build-standalone/releases/tag/20261215" "$v/python/runtime/lib/python3.13/LICENSE.txt"
    find "$v/python/runtime/lib/python3.13/site-packages" -path '*.dist-info/*' -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' \) | sort | while read -r file; do
        package=$(echo "$file" | sed -E 's/.*\/([^/]+)\.dist-info\/.*/\1/')
        one "$package · $(basename "$file")" "https://pypi.org/project/${package%%-*}/" "$file"
    done
} > "$1"
