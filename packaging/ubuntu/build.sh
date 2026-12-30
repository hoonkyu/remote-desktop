#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
p=packaging/ubuntu
out=$PWD/dist
mkdir -p "$out"
t=$(mktemp -d)
trap 'rm -r "$t"' EXIT
r=$t/root
app=$r/usr/lib/rd-web
doc=$r/usr/share/doc/rd-web
mkdir -p "$app/extensions/curtain@rd.local" "$doc" "$r/DEBIAN" "$r/usr/sbin" "$r/usr/lib/systemd/user"
install -m644 "$p/control" "$r/DEBIAN/"
sed -n 's/^Version: //p' "$p/control" > "$app/version"
install -Dm644 "$p/pam.conf" "$r/etc/pam.d/rd-web"
echo /etc/pam.d/rd-web >"$r/DEBIAN/conffiles"
install -m755 "$p"/{prerm,postinst,preinst} "$r/DEBIAN/"
install -m755 "$p/rd-web" "$r/usr/sbin/"
install -m644 "$p"/rd-web*.service "$r/usr/lib/systemd/user/"
install -m644 client/web/{index.html,app.js,style.css,mic.js,scene.js,stream.js,icon.svg,icon.png} "$app/"
install -m644 server/ubuntu/web/{bridge.py,access_policy.py,authenticate.py,audio_stream.py,start-web.sh} "$app/"
install -m644 server/ubuntu/{host,display,wire,timing,transfers,text_input,web_session,recover_lock,curtain,portal,modes,rtc,x_capture,x_output,x_cursor,x_input,mutter,boot_lock}.py "$app/"
install -m644 server/ubuntu/gnome/console_gate.py "$app/gate.py"
install -Dm644 "$p/system/rd-web-renew.service" "$r/usr/lib/systemd/system/rd-web-renew.service"
install -Dm644 "$p/system/rd-web-renew.timer" "$r/usr/lib/systemd/system/rd-web-renew.timer"
mkdir -p "$r/usr/lib/systemd/system/timers.target.wants"
ln -s ../rd-web-renew.timer "$r/usr/lib/systemd/system/timers.target.wants/rd-web-renew.timer"
install -m644 "$p/certificates.py" "$app/"
install -m644 "$p/user_setup.py" "$app/"
install -m644 "$p/auto_login.py" "$app/"
install -m644 "$p/setup.py" "$app/"
mkdir -p "$app/tray/icons"
install -m644 "$p"/tray/*.py "$app/tray/"
install -m644 "$p"/tray/icons/*.svg "$app/tray/icons/"
install -Dm644 client/web/icon.svg "$r/usr/share/icons/hicolor/scalable/apps/rd-web.svg"
install -Dm644 "$p/rd-web-setup.desktop" "$r/usr/share/applications/rd-web-setup.desktop"
mkdir -p "$r/usr/lib/systemd/user/graphical-session.target.wants"
ln -s ../rd-web-setup.service "$r/usr/lib/systemd/user/graphical-session.target.wants/rd-web-setup.service"
install -m644 server/ubuntu/gnome/curtain@rd.local/{extension.js,metadata.json} "$app/extensions/curtain@rd.local/"
file=allowlockedremotedesktop@kamens.us
if [[ -f server/ubuntu/.vm/locked.zip ]]; then
    cp server/ubuntu/.vm/locked.zip "$t/locked.zip"
else
    curl -fsSL --proto '=https' "https://extensions.gnome.org/download-extension/$file.shell-extension.zip?version_tag=77295" -o "$t/locked.zip"
fi
echo "29f8e97f387990f5a25e69a4977a29e9f1694ef78827339a9dd9e623cd9190cf  $t/locked.zip" | sha256sum -c -
unzip -q "$t/locked.zip" -d "$app/extensions/$file"
cp "$app/extensions/$file/COPYING" "$doc/copyright"
uv pip install --python-version 3.12 --python-platform x86_64-unknown-linux-gnu --only-binary :all: --link-mode copy --require-hashes --target "$app/deps" -r "$p/requirements.lock"
rm "$app/deps/.lock"
find "$app/deps" -name uv_cache.json -delete
chmod -R u=rwX,go=rX "$r"
(cd "$r"; find usr etc -type f -print0 | sort -z | xargs -0 md5sum >DEBIAN/md5sums)
export SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-$(git log -1 --format=%ct 2>/dev/null || echo 1735689600)}
find "$r" -exec touch -hd "@$SOURCE_DATE_EPOCH" {} +
dpkg-deb --root-owner-group -Zxz --build "$r" "$out/"
version=$(sed -n 's/^Version: //p' "$p/control")
(cd "$out"; sha256sum "rd-web_${version}_amd64.deb" >SHA256SUMS)
