#!/bin/bash
set -euo pipefail
name="RD Web Local Signing"
keychain="$HOME/Library/Keychains/login.keychain-db"
if security find-certificate -c "$name" "$keychain" >/dev/null 2>&1; then
    echo "Already exists: $name"
    exit 0
fi
umask 077
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
cat > "$tmp/cert.cnf" <<END
[req]
distinguished_name=dn
x509_extensions=ext
prompt=no
[dn]
CN=$name
[ext]
basicConstraints=critical,CA:false
keyUsage=critical,digitalSignature
extendedKeyUsage=critical,codeSigning
END
/usr/bin/openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -config "$tmp/cert.cnf" \
    -keyout "$tmp/key.pem" -out "$tmp/cert.pem" 2>/dev/null
/usr/bin/openssl rand -hex 24 > "$tmp/pass"
/usr/bin/openssl pkcs12 -export -inkey "$tmp/key.pem" -in "$tmp/cert.pem" -name "$name" \
    -out "$tmp/id.p12" -passout "file:$tmp/pass"
security import "$tmp/id.p12" -k "$keychain" -P "$(cat "$tmp/pass")" -x -T /usr/bin/codesign
echo "Created: $name"
echo "On the first build, when codesign asks to use the key, enter your Mac password and click 'Always Allow'."
