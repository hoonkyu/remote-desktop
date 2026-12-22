import os
import subprocess
import sys
from pathlib import Path

def pending():
    runtime = os.environ.get("RUNTIME_DIRECTORY")
    return Path(runtime) / "pending-lock" if runtime else None

def recover():
    path = pending()
    if not path or not path.exists():
        return True
    code = subprocess.run(
        [os.environ["RD_HOST_BINARY"], "--recover-lock", str(path)],
        timeout=8,
        check=False,
    ).returncode
    if code == 2:
        print("Lock recovery skipped: session changed", file=sys.stderr)
        return False
    if code:
        raise RuntimeError("Lock not confirmed")
    print("Lock recovery confirmed", file=sys.stderr)
    return True
