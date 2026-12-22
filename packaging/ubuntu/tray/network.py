import ipaddress
import json
import subprocess

NETWORKS = tuple(
    map(
        ipaddress.ip_network,
        ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"),
    )
)

def available():
    result = {"127.0.0.1": "This PC only"}
    rows = json.loads(
        subprocess.check_output(
            ["/usr/sbin/ip", "-j", "-4", "addr", "show", "up"], timeout=4
        )
    )
    for row in rows:
        for info in row["addr_info"]:
            ip = ipaddress.IPv4Address(info["local"])
            if any(ip in net for net in NETWORKS):
                result[str(ip)] = row["ifname"]
    return result

def choices(box, selected):
    from gi.repository import Gtk

    options = {}
    addrs = available()
    for ip in dict.fromkeys([*addrs, *selected]):
        interface = addrs.get(ip, "Disconnected")
        if ip not in selected and interface.startswith(("br-", "docker", "veth")):
            continue
        check = Gtk.CheckButton(label=f"{ip}   ·   {interface}")
        check.set_active(ip in selected)
        box.add(check)
        options[ip] = check
    return options

def arguments(options):
    return [
        arg
        for ip, check in options.items()
        if check.get_active()
        for arg in ("--address", ip)
    ]
