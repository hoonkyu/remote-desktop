#!/bin/bash
set -eu
marker="$XDG_RUNTIME_DIR/rd-boot-lock/ready"
while :; do
    until [[ -f "$marker" ]]; do sleep 0.25; done
    sid=$(loginctl show-user "$(id -u)" -p Display --value || :)
    if [[ -n "$sid" && "$sid" == "$(cat "$marker")" ]]; then
        export RD_DESKTOP_SESSION="$sid"
        break
    fi
    RUNTIME_DIRECTORY="$(dirname "$marker")" /usr/bin/python3 -B boot_lock.py
    sleep 2
done
kind=$(loginctl show-session "$sid" -p Type --value || :)
for _ in {1..40}; do
    while IFS='=' read -r key value; do
        case "$key" in
            DISPLAY|XAUTHORITY|XDG_SESSION_TYPE) export "$key=$value" ;;
        esac
    done < <(systemctl --user show-environment)
    [[ "$kind" != x11 || -n "${DISPLAY:-}" ]] && break
    sleep 0.25
done
if [[ -n "$kind" ]]; then
    export XDG_SESSION_TYPE="$kind"
fi
echo "Desktop session ${XDG_SESSION_TYPE:-unknown} display ${DISPLAY:-none}"
if timeout 2 gnome-extensions list --enabled | grep -Fxq curtain@rd.local; then
    flock -n "$XDG_RUNTIME_DIR/rd-session.lock" timeout 3 gnome-extensions disable curtain@rd.local ||
        echo "Could not deactivate idle curtain extension" >&2
fi
exec /usr/bin/python3 -B bridge.py
