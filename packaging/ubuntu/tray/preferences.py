from network import choices
import subprocess
import json
import access_policy
import auto_login
import history
from model import CONFIG

import dbus
from actions import confirm, error, service
from gi.repository import GLib, Gtk
from model import STATES, settings, snapshot

def label(text, style=None):
    widget = Gtk.Label(label=text, xalign=0)
    widget.set_line_wrap(True)
    widget.set_max_width_chars(46)
    if style:
        widget.get_style_context().add_class(style)
    return widget

def row(text, widget):
    line = Gtk.Box(spacing=18)
    line.pack_start(label(text), True, True, 0)
    line.pack_end(widget, False, False, 0)
    return line

class Preferences:
    def __init__(self, bus):
        self.bus = bus
        self.dialog = Gtk.Dialog(title="RD Web Settings")
        self.dialog.set_default_size(490, 410)
        self.dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.apply_button = self.dialog.add_button("Apply", Gtk.ResponseType.APPLY)
        ok = self.dialog.add_button("OK", Gtk.ResponseType.OK)
        ok.get_style_context().add_class("suggested-action")
        box = self.dialog.get_content_area()
        box.set_border_width(20)
        box.set_spacing(14)
        self.state = label("")
        self.state.get_style_context().add_class("title")
        box.add(self.state)
        self.address = Gtk.Entry(editable=False)
        box.add(self.address)
        notebook = Gtk.Notebook()
        box.pack_start(notebook, True, True, 0)

        def tab(title):
            pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            pane.set_border_width(18)
            notebook.append_page(pane, Gtk.Label(label=title))
            return pane

        main = tab("Server")
        self.toggle = Gtk.Button()
        self.toggle.connect("clicked", self.toggle_service)
        main.add(row("Remote access server", self.toggle))
        self.auto = Gtk.Switch()
        self.saved_auto = None
        main.add(row("Start server at login", self.auto))
        cfg = settings()
        self.boot = Gtk.Switch()
        self.saved_boot = self.boot_login(cfg)
        self.boot.set_active(self.saved_boot)
        self.boot.set_sensitive(self.saved_boot or bool(cfg.get("locked_desktop")))
        main.add(row("Connect after a restart without logging in here", self.boot))
        main.add(
            label(
                "Needs lock screen sharing. Ubuntu logs this account in at boot, then RD Web locks the screen. The desktop can be seen and used on site for a few seconds before it locks.",
                "dim-label",
            )
        )
        logs = Gtk.Button(label="Recent connections…")
        logs.connect("clicked", self.show_history)
        main.add(logs)
        main.add(Gtk.Separator())
        self.saved_port = cfg["port"]
        self.saved_addresses = set(cfg["addresses"])
        self.port = Gtk.Entry(width_chars=7, input_purpose=Gtk.InputPurpose.DIGITS)
        self.port.set_text(str(self.saved_port))
        main.add(row("HTTPS port", self.port))
        main.add(
            label("Changing the port, addresses or automatic login requires administrator authentication.", "dim-label")
        )
        access = tab("Sign-in & Network")
        access.add(label("Ubuntu account  ·  " + cfg["owner"]))
        access.add(
            label(
                "Any device that can reach the selected addresses can sign in with this account's password. The Ubuntu lock screen is unlocked separately.",
                "dim-label",
            )
        )
        self.options = choices(access, cfg["addresses"])
        cert = tab("Certificates")
        cert.add(
            label(
                "On the Mac, download it by adding rd-web-ca.cer to the end of the address. Only if it matches the fingerprint below, set SSL to Always Trust in the login keychain."
            )
        )
        try:
            details = subprocess.check_output(
                [
                    "openssl",
                    "x509",
                    "-in",
                    "/etc/rd-web/ca.crt",
                    "-noout",
                    "-enddate",
                    "-fingerprint",
                    "-sha256",
                ],
                text=True,
                timeout=3,
            )
        except (OSError, subprocess.SubprocessError):
            details = "Certificate needs checking"
        fingerprint = label(
            details.replace("notAfter=", "Expires   ").replace(
                "sha256 Fingerprint=", "SHA-256\n"
            )
        )
        fingerprint.set_selectable(True)
        fingerprint.set_line_wrap_mode(2)
        cert.add(fingerprint)
        cert.add(label("This PC's certificate authority (CA)   /etc/rd-web/ca.crt", "dim-label"))
        renew = Gtk.Button(label="Reissue Server Certificate…")
        renew.connect(
            "clicked",
            lambda _: self.renew(),
        )
        cert.add(label("The server certificate renews automatically starting 30 days before it expires."))
        cert.add(renew)
        info = tab("On-site Protection")
        for title, key, ext in [
            ("Protected mode", "protection", "curtain@rd.local"),
            ("Lock screen sharing", "locked_desktop", "allowlockedremotedesktop@kamens.us"),
        ]:
            try:
                shell = bus.get_object(
                    "org.gnome.Shell", "/org/gnome/Shell", introspect=False
                )
                details = shell.GetExtensionInfo(
                    ext, dbus_interface="org.gnome.Shell.Extensions", timeout=1
                )
                status = "Installed" if details else "Log in again"
            except dbus.DBusException:
                status = "Needs checking"
            if cfg.get(key) is False:
                status = "Off"
            info.add(row(title, label(status)))
        info.add(Gtk.Separator())
        info.add(
            label(
                "In protected mode, press F12 on the on-site keyboard to release protection. When the remote connection ends, this PC is asked to lock the screen.",
                "dim-label",
            )
        )
        self.make_policy(tab("Policy"), cfg)
        self.feedback = label("", "dim-label")
        box.add(self.feedback)
        self.refresh()
        self.auto.connect("notify::active", self.changed)
        self.boot.connect("notify::active", self.changed)
        self.port.connect("changed", self.changed)
        for check in self.options.values():
            check.connect("toggled", self.changed)
        self.changed()

    def boot_login(self, cfg):
        try:
            return auto_login.current(auto_login.load()) == cfg["owner"]
        except OSError:
            return False

    def show_history(self, _):
        dialog = Gtk.Dialog(
            title="Connections in the last 30 days · up to 100",
            transient_for=self.dialog,
            modal=True,
        )
        dialog.add_button("Save History…", Gtk.ResponseType.APPLY)
        dialog.add_button("Close", Gtk.ResponseType.CLOSE)
        view = Gtk.TextView(
            editable=False, cursor_visible=False, left_margin=14, top_margin=14
        )
        records = history.recent()
        view.get_buffer().set_text(records)
        scroll = Gtk.ScrolledWindow()
        scroll.add(view)
        dialog.get_content_area().pack_start(scroll, True, True, 0)
        dialog.set_default_size(560, 360)
        dialog.show_all()
        if dialog.run() == Gtk.ResponseType.APPLY:
            save = Gtk.FileChooserDialog(
                title="Save History (Includes Addresses)",
                transient_for=dialog,
                action=Gtk.FileChooserAction.SAVE,
            )
            save.add_button("Cancel", Gtk.ResponseType.CANCEL)
            save.add_button("Save", Gtk.ResponseType.OK)
            save.set_current_name("rd-web-history.txt")
            try:
                if save.run() == Gtk.ResponseType.OK:
                    history.export(save.get_filename(), records)
            except OSError:
                error("Choose a new file name and check write permissions.", dialog)
            finally:
                save.destroy()
        dialog.destroy()

    def make_policy(self, pane, cfg):
        self.saved_policy = access_policy.load(CONFIG.with_name("policy.json"))
        self.fields = {}
        for key, title in [
            ("clientCertificate", "Also require a device certificate"),
            ("protectedOnly", "Allow protected mode only"),
            ("microphone", "Allow microphone"),
        ]:
            field = Gtk.Switch()
            field.set_active(self.saved_policy[key])
            if (
                key == "clientCertificate"
                and not self.saved_policy[key]
                and not CONFIG.with_name("client-ca.crt").exists()
            ):
                field.set_sensitive(False)
                field.set_tooltip_text("An administrator must install client-ca.crt.")
            if key == "protectedOnly":
                field.set_sensitive(cfg.get("protection") is not False)
            self.fields[key] = field
            pane.add(row(title, field))
        for key, title in [
            ("upload", "Send to this PC"),
            ("download", "Receive from this PC"),
        ]:
            group = Gtk.Box(spacing=8)
            self.fields[key] = {}
            for kind, caption in zip(access_policy.KINDS, ("Text", "Images", "Files")):
                field = Gtk.CheckButton(label=caption)
                field.set_active(kind in self.saved_policy[key])
                self.fields[key][kind] = field
                group.add(field)
            pane.add(row(title, group))
        for key, title in [
            ("idleMinutes", "End after inactivity (minutes)"),
            ("maxMinutes", "Maximum connection time (minutes)"),
        ]:
            field = Gtk.SpinButton.new_with_range(0, 525600, 1)
            field.set_value(self.saved_policy[key])
            self.fields[key] = field
            pane.add(row(title, field))
        pane.add(
            label(
                "A time of 0 means no limit. Enter allowed networks as comma-separated IPv4 ranges. Leave empty to allow any source.",
                "dim-label",
            )
        )
        field = Gtk.Entry()
        field.set_placeholder_text("e.g.  192.168.11.0/24, 100.64.0.50/32")
        field.set_text(", ".join(self.saved_policy["networks"]))
        self.fields["networks"] = field
        pane.add(field)
        pane.add(label("Blocked device certificate fingerprints · when device certificates are required", "dim-label"))
        field = Gtk.Entry()
        field.set_placeholder_text("Comma-separated SHA-256 fingerprints")
        field.set_text(", ".join(self.saved_policy["blockedCertificates"]))
        self.fields["blockedCertificates"] = field
        pane.add(field)
        for widget in self.fields.values():
            if isinstance(widget, dict):
                for button in widget.values():
                    button.connect("toggled", self.changed)
            elif isinstance(widget, Gtk.Switch):
                widget.connect("notify::active", self.changed)
            else:
                widget.connect("changed", self.changed)

    def rules(self):
        result = self.saved_policy.copy()
        for key, field in self.fields.items():
            if isinstance(field, dict):
                selected = [k for k, v in field.items() if v.get_active()]
                old = self.saved_policy[key]
                result[key] = old if set(old) == set(selected) else selected
            elif isinstance(field, Gtk.Switch):
                result[key] = field.get_active()
            elif key == "blockedCertificates":
                text = field.get_text().strip()
                result[key] = (
                    [s.strip().replace(":", "").lower() for s in text.split(",")]
                    if text else []
                )
            elif key == "networks":
                text = field.get_text().strip()
                result[key] = [s.strip() for s in text.split(",")] if text else []
            else:
                text = field.get_text()
                result[key] = (
                    int(text)
                    if text.isascii() and text.isdigit() and len(text) <= 6
                    else -1
                )
        return result

    def refresh(self):
        try:
            state, enabled, data = snapshot(self.bus)
            config = settings()
            peer = data.get("peer")
            self.state.set_text(
                "RD Web   ·   " + STATES[state] + ("   " + peer if peer else "")
            )
            self.running = state not in ("off", "warning")
            self.toggle.set_label("Stop…" if self.running else "Start")
            self.toggle.set_sensitive(state != "stopping")
            if self.saved_auto is None or self.auto.get_active() == self.saved_auto:
                self.saved_auto = enabled
                self.auto.set_active(enabled)
            self.auto.set_sensitive(True)
            address = ", ".join(data.get("addresses", []))
            url = (
                "   ".join(
                    f"https://{ip}:{config['port']}/" for ip in data["addresses"]
                )
                if address
                else "Addresses appear when the server is ready."
            )
            if self.address.get_text() != url:
                self.address.set_text(url)
        except (OSError, ValueError, dbus.DBusException):
            self.state.set_text("Check server status")
            self.toggle.set_sensitive(False)
            self.auto.set_sensitive(False)
        return True

    def toggle_service(self, _):
        service("stop" if self.running else "start", self.dialog)
        self.refresh()

    def selected(self):
        return {ip for ip, check in self.options.items() if check.get_active()}

    def changed(self, *_):
        dirty = (
            self.port.get_text().strip() != str(self.saved_port)
            or self.selected() != self.saved_addresses
            or self.rules() != self.saved_policy
            or self.boot.get_active() != self.saved_boot
            or (
                self.saved_auto is not None
                and self.auto.get_active() != self.saved_auto
            )
        )
        self.apply_button.set_sensitive(dirty)
        self.feedback.set_text("You have unsaved changes." if dirty else "")

    def manage(self, args):
        try:
            result = subprocess.run(
                ["/usr/bin/pkexec", "/usr/sbin/rd-web", *args], check=False
            )
            if not result.returncode:
                return True
            if result.returncode == 126:
                return False
        except OSError:
            pass
        error(
            "Could not apply changes. Check administrator authentication, the port or addresses, and whether another user already logs in automatically.",
            self.dialog,
        )
        return False

    def renew(self):
        if confirm(
            "Renew the server certificate?",
            "Existing connections and CA trust are kept.",
            "Reissue",
            self.dialog,
        ):
            if self.manage(["https"]):
                self.feedback.set_text("Server certificate reissued.")

    def apply(self):
        text = self.port.get_text().strip()
        if (
            not text.isascii()
            or not text.isdigit()
            or len(text) > 5
            or not 1024 <= int(text) <= 65535
        ):
            error("Enter an HTTPS port number between 1024 and 65535.", self.dialog)
            return False
        port = int(text)
        addresses = self.selected()
        if not addresses:
            error("Select at least one address.", self.dialog)
            return False
        auto = self.auto.get_active()
        args = ["configure"]
        summary = []
        if port != self.saved_port:
            args.extend(["--port", str(port)])
            summary.append(f"HTTPS port  ·  {port}")
        if addresses != self.saved_addresses:
            for ip in self.options:
                if ip in addresses:
                    args.extend(["--address", ip])
            summary.append("Addresses  ·  " + ", ".join(sorted(addresses)))
        try:
            rules = access_policy.validate(self.rules())
        except ValueError:
            error(
                "Times must be 0–525600 minutes, and allowed networks must be IPv4 networks such as 192.168.11.0/24. Device fingerprints are 64-digit SHA-256 hex values.",
                self.dialog,
            )
            return False
        if rules != self.saved_policy:
            args.extend(["--policy-json", json.dumps(rules)])
            summary.append("Apply server policy changes to all devices")
            if (
                rules["clientCertificate"]
                and not self.saved_policy["clientCertificate"]
            ):
                summary.append("Devices without a certificate will not even see the sign-in page.")
        restart = len(args) > 1
        boot = self.boot.get_active()
        if boot != self.saved_boot:
            args.extend(["--auto-login", "on" if boot else "off"])
            summary.append("Automatic login at boot  ·  " + ("On" if boot else "Off"))
            if boot:
                summary.append(
                    "The desktop can be seen and used on site for a few seconds after each restart, until RD Web locks it. Apps may ask for the keyring password."
                )
        if len(args) > 1:
            if self.saved_auto is not None and auto != self.saved_auto:
                summary.append("Start at login  ·  " + ("On" if auto else "Off"))
            if restart:
                summary.append(
                    "\nThe running server will restart. When the connection ends, this PC will be locked."
                )
            if not confirm(
                "Apply these changes?", "\n".join(summary), "Apply", self.dialog
            ):
                return False
            if not self.manage(args):
                return False
            self.saved_policy = rules
            self.saved_port = port
            self.saved_addresses = addresses
            self.saved_boot = boot
        self.port.set_text(str(port))
        if self.saved_auto is not None and auto != self.saved_auto:
            if not service("enable" if auto else "disable", self.dialog):
                self.changed()
                self.feedback.set_text(
                    "Could not save the start-at-login setting. Apply again."
                )
                return False
            self.saved_auto = auto
        self.refresh()
        self.changed()
        self.feedback.set_text("Changes saved.")
        return True

    def run(self):
        self.dialog.show_all()
        timer = GLib.timeout_add_seconds(2, self.refresh)
        try:
            while True:
                response = self.dialog.run()
                if response not in (Gtk.ResponseType.APPLY, Gtk.ResponseType.OK):
                    break
                if not self.apply_button.get_sensitive() or self.apply():
                    if response == Gtk.ResponseType.OK:
                        break
        finally:
            GLib.source_remove(timer)
            self.dialog.destroy()
