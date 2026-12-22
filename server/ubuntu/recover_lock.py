import os
import subprocess
import sys
import time
from pathlib import Path

def pending():
    runtime = os.environ.get("RUNTIME_DIRECTORY")
    return Path(runtime) / "pending-lock" if runtime else None

def arm(sid):
    path = pending()
    if path and isinstance(sid, str) and sid.isalnum():
        tmp = path.with_suffix(".tmp")
        tmp.write_text(sid)
        tmp.replace(path)

def disarm():
    path = pending()
    if path:
        path.unlink(missing_ok=True)

def recover():
    path = pending()
    if not path or not path.exists():
        return True
    sid = path.read_text()

    def prop(key):
        return subprocess.check_output(
            ["loginctl", "show-session", sid, "-p", key, "--value"],
            text=True,
            timeout=2,
        ).strip()

    if (
        not sid.isalnum()
        or prop("User") != str(os.getuid())
        or prop("Remote") != "no"
        or prop("Type") not in ("wayland", "x11")
        or prop("Active") != "yes"
    ):
        print("Lock recovery skipped: session changed", file=sys.stderr)
        disarm()
        return False
    subprocess.run(["loginctl", "lock-session", sid], timeout=2, check=True)
    for _ in range(20):
        if prop("LockedHint") == "yes":
            disarm()
            print("Lock recovery confirmed by logind", file=sys.stderr)
            return True
        time.sleep(0.1)
    print("Lock recovery unconfirmed", file=sys.stderr)
    return False

if __name__ == "__main__":
    sys.exit(0 if recover() else 1)
