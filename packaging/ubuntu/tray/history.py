import ipaddress
import json
import os
import subprocess
import time

EVENTS = {
    "accepted": "Signed in",
    "denied": "Sign-in denied",
    "limited": "Sign-in attempts limited",
    "unavailable": "Authentication service error",
    "protected": "Protected connection",
    "normal": "Normal connection",
    "disconnected": "Disconnected",
    "time-limit": "Time limit reached",
    "local-end": "Ended on-site",
    "client-end": "Ended by user",
    "timeout": "Timed out",
}
LOCKS = {
    "confirmed": "Lock confirmed",
    "unconfirmed": "Lock not confirmed",
    "recovered": "Lock recovered",
}

def describe(line):
    try:
        entry = json.loads(line)
        prefix, event, addr, lock = entry["MESSAGE"].split()
        if prefix != "RD-AUDIT":
            return
        moment = time.localtime(int(entry["__REALTIME_TIMESTAMP"]) / 1e6)
        text = time.strftime("%m-%d %H:%M:%S", moment)
        return "   ".join(
            [text, str(ipaddress.IPv4Address(addr)), EVENTS[event], LOCKS.get(lock, "")]
        ).strip()
    except (KeyError, TypeError, AttributeError, OverflowError, ValueError, OSError):
        return

def export(path, records):
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf8"
    ) as output:
        output.write(records + "\n")

def recent():
    try:
        lines = subprocess.check_output(
            [
                "journalctl",
                "--user",
                "-u",
                "rd-web.service",
                "--since=30 days ago",
                "-r",
                "--grep=^RD-AUDIT ",
                "-n",
                "100",
                "--no-pager",
                "-o",
                "json",
                "--output-fields=MESSAGE",
            ],
            timeout=3,
            text=True,
        )
    except (subprocess.SubprocessError, OSError):
        return "Could not read the user service log."
    return (
        "\n".join(text for line in lines.splitlines() if (text := describe(line)))
        or "No recent connections."
    )

def warnings():
    result = []
    for file, label in [("ca", "CA"), ("server", "Server")]:
        try:
            check = subprocess.run(
                [
                    "openssl",
                    "x509",
                    "-in",
                    f"/etc/rd-web/{file}.crt",
                    "-noout",
                    "-checkend",
                    "2592000",
                ],
                timeout=2,
                capture_output=True,
            )
            if check.returncode:
                result.append(label + " certificate expires soon or is invalid")
        except (OSError, subprocess.SubprocessError):
            result.append(label + " certificate needs checking")
    try:
        policy = subprocess.check_output(
            ["apt-cache", "policy", "rd-web"],
            text=True,
            timeout=3,
            env=dict(os.environ, LC_ALL="C"),
        )
        fields = dict(
            line.strip().split(": ", 1) for line in policy.splitlines() if ": " in line
        )
        candidate = fields.get("Candidate", "(none)")
        installed = fields.get("Installed", "(none)")
        if (
            "(none)" not in (candidate, installed)
            and not subprocess.run(
                ["dpkg", "--compare-versions", candidate, "gt", installed]
            ).returncode
        ):
            result.append("Update available  " + candidate)
    except (OSError, subprocess.SubprocessError):
        pass
    return result
