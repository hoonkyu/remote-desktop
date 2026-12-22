import AppKit
import ServiceManagement
import SwiftUI

func openLicenses() { NSWorkspace.shared.open(Bundle.main.resourceURL!.appendingPathComponent("licenses.txt")) }

extension Model.Phase {
    var title: String {
        switch self {
        case .setup: return "Setup required"
        case .off: return "Remote access is off"
        case .starting: return "Turning on remote access…"
        case .unreachable: return "Not connected to the selected network"
        case .ready: return "Ready to connect"
        case .connecting: return "A device is connecting"
        case .connected: return "In use remotely"
        case .unlocked: return "Make sure the screen is locked"
        }
    }
    var symbol: String {
        switch self {
        case .setup: return "checklist"
        case .off: return "power"
        case .starting, .connecting: return "ellipsis"
        case .unreachable: return "wifi.slash"
        case .ready: return "checkmark"
        case .connected: return "eye.fill"
        case .unlocked: return "exclamationmark.triangle.fill"
        }
    }
    var color: Color {
        switch self {
        case .off: return .secondary
        case .setup, .starting, .connecting: return .accentColor
        case .ready: return .green
        case .connected: return .indigo
        case .unreachable, .unlocked: return .orange
        }
    }
    var menuSymbol: String {
        switch self {
        case .connected, .connecting: return "eye.fill"
        case .unlocked: return "exclamationmark.triangle.fill"
        default: return "display"
        }
    }
}

enum Page: String, CaseIterable, Identifiable {
    case home = "Home", addresses = "Access Addresses", guarding = "On-site Protection", permissions = "Permissions", general = "General"
    var id: Self { self }
    var symbol: String {
        switch self {
        case .home: return "house"
        case .addresses: return "network"
        case .guarding: return "eye.slash"
        case .permissions: return "hand.raised"
        case .general: return "gearshape"
        }
    }
}

struct MainView: View {
    @ObservedObject var model: Model
    @State var page: Page? = .home
    var body: some View {
        NavigationSplitView {
            List(Page.allCases, selection: $page) { item in
                Label(item.rawValue, systemImage: item.symbol)
                    .badge(item == .permissions && !model.allowed ? Text("Required") : nil)
            }
            .navigationSplitViewColumnWidth(min: 160, ideal: 180, max: 220)
        } detail: {
            DetailView(model: model, page: page ?? .home) { page = $0 }
                .navigationTitle((page ?? .home).rawValue)
        }
        .frame(minWidth: 720, minHeight: 520)
    }
}

struct DetailView: View {
    @ObservedObject var model: Model
    let page: Page
    let go: (Page) -> Void
    var body: some View {
        Group {
            switch page {
            case .home: HomePage(model: model, go: go)
            case .addresses: AddressPage(model: model)
            case .guarding: GuardPage(model: model)
            case .permissions: PermissionPage(model: model)
            case .general: GeneralPage(model: model)
            }
        }
    }
}

struct ProblemNote: View {
    @ObservedObject var model: Model
    var body: some View {
        if let problem = model.problem {
            Section {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange).accessibilityLabel("Problem")
                    Text(problem).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    Spacer()
                    Button(action: model.dismissProblem) { Image(systemName: "xmark") }.buttonStyle(.borderless).accessibilityLabel("Dismiss")
                }
                .listRowBackground(Color.orange.opacity(0.14))
            }
        }
    }
}

struct LockedNote: View {
    @ObservedObject var model: Model
    var body: some View {
        if model.connected { Section { Label("Can't be changed while in use remotely. Disconnect first.", systemImage: "lock").foregroundStyle(.secondary) } }
    }
}

struct HomePage: View {
    @ObservedObject var model: Model
    let go: (Page) -> Void
    var body: some View {
        Form {
            ProblemNote(model: model)
            Section { StatusCard(model: model) }
            if model.phase == .setup { SetupSection(model: model, go: go) }
            else {
                Section {
                    if external.isEmpty {
                        HStack {
                            Label("No address has been chosen for other devices to connect to.", systemImage: "exclamationmark.circle")
                            Spacer()
                            Button("Choose Address") { go(.addresses) }
                        }
                    }
                    ForEach(external.isEmpty ? shown : external, id: \.self) { AddressRow(model: model, address: $0) }
                } header: { Text("Access Address") } footer: {
                    Text(model.running ? "Enter this address in a browser on another device." : "Once remote access is on, devices can connect at this address.").footnote()
                }
                Section {
                    LabeledContent("User name") { Text(model.settings.owner).textSelection(.enabled) }
                    LabeledContent("Password", value: "This Mac's login password")
                } header: { Text("Login") }
                Section {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("On-site protection")
                            Text(model.settings.protection ? "Covers this Mac's screen and blocks input while in use remotely." : "This Mac's screen stays visible while in use remotely.").footnote()
                        }
                        Spacer()
                        Text(model.settings.protection ? "On" : "Off").foregroundStyle(.secondary)
                        Button("Settings") { go(.guarding) }
                    }
                    if FileManager.default.fileExists(atPath: certificate.path) {
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Remove the browser security warning")
                                Text("Copy ca.crt to the device you'll connect from and mark it as trusted. Don't copy ca.key from the same folder.").footnote()
                            }
                            Spacer()
                            Button("Show in Finder") { NSWorkspace.shared.activateFileViewerSelecting([certificate]) }
                        }
                    }
                }
            }
        }
        .formStyle(.grouped)
    }
    private var certificate: URL { model.folders.tls.appendingPathComponent("ca.crt") }
    private var shown: [String] { model.sorted(model.running ? model.status.addresses ?? [] : model.settings.addresses) }
    private var external: [String] { shown.filter { !Model.isLocal($0) } }
}

struct StatusCard: View {
    @ObservedObject var model: Model
    var body: some View {
        HStack(spacing: 16) {
            Image(systemName: model.phase.symbol).font(.system(size: 22, weight: .semibold)).foregroundStyle(model.phase.color)
                .frame(width: 52, height: 52).background(model.phase.color.opacity(0.15), in: Circle()).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                Text(model.phase.title).font(.title2.weight(.semibold))
                detail.foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 12)
            action.controlSize(.large)
        }
        .padding(.vertical, 8)
    }
    @ViewBuilder private var detail: some View {
        switch model.phase {
        case .setup: Text("Complete the steps below to use this Mac from a browser on another device.")
        case .off: Text("Other devices can't connect to this Mac.")
        case .starting: Text("Please wait.")
        case .unreachable: Text("Connect to a network or choose another access address.")
        case .ready where model.localOnly: Text("Right now, only this Mac can connect.")
        case .ready: Text(model.status.lastLock == nil ? "This Mac locks automatically when the connection ends." : "The screen was locked after the last session ended.")
        case .connecting: Text(model.status.peer ?? "")
        case .connected:
            HStack(spacing: 4) {
                Text(model.status.peer ?? "")
                if let since = model.connectedSince { Text("·"); Text(since, style: .timer).monospacedDigit() }
                Text(model.status.state == "protected" ? "· On-site protection active" : "· Screen visible on-site")
            }
        case .unlocked: Text("Couldn't confirm the screen locked after the last session ended. Lock it manually.")
        }
    }
    @ViewBuilder private var action: some View {
        switch model.phase {
        case .setup, .starting: if model.phase == .starting { ProgressView().controlSize(.small) }
        case .off: Button("Turn On Remote Access") { model.start() }.buttonStyle(.borderedProminent)
        case .connecting, .connected: Button("Disconnect and Lock", role: .destructive) { model.server.disconnect() }
        case .ready, .unreachable, .unlocked: Button("Turn Off Remote Access") { model.stop() }
        }
    }
}

struct AddressRow: View {
    @ObservedObject var model: Model
    let address: String
    @State private var copied = false
    var body: some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: model.url(address)).font(.body.monospacedDigit()).textSelection(.enabled)
                Text(model.name(address)).footnote()
            }
            Spacer()
            Button {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(model.url(address), forType: .string)
                copied = true
                Task { try? await Task.sleep(for: .seconds(2)); copied = false }
            } label: { Label(copied ? "Copied" : "Copy", systemImage: copied ? "checkmark" : "doc.on.doc") }
                .accessibilityLabel("Copy address for \(model.name(address))")
        }
        .foregroundStyle(model.running ? .primary : .secondary)
    }
}

struct SetupSection: View {
    @ObservedObject var model: Model
    let go: (Page) -> Void
    var body: some View {
        Section {
            SetupRow(number: 1, done: model.screenAllowed, title: "Allow Screen Recording", hint: "Shows this Mac's screen on the connected device. Reopen the app after turning it on.") {
                Button("Reopen App") { model.relaunch() }
                Button("Allow") { Permission.screen.ask() }
            }
            SetupRow(number: 2, done: model.inputAllowed, title: "Allow Accessibility", hint: "Lets the connected device's keyboard and mouse control this Mac.") {
                Button("Allow") { Permission.input.ask() }
            }
            SetupRow(number: 3, done: !model.settings.addresses.isEmpty, title: "Choose an access address", hint: "Choose which networks' devices can connect.") {
                Button("Choose") { go(.addresses) }
            }
        } header: { Text("Get Started") } footer: { Text("When all steps are done, you can turn on remote access here.").footnote() }
    }
}

struct SetupRow<Actions: View>: View {
    let number: Int, done: Bool, title: String, hint: String
    @ViewBuilder let actions: Actions
    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: done ? "checkmark.circle.fill" : "\(number).circle").font(.title2)
                .foregroundStyle(done ? Color.green : Color.accentColor).accessibilityLabel(done ? "Done" : "Step \(number)")
            VStack(alignment: .leading, spacing: 2) { Text(title); if !done { Text(hint).footnote() } }
            Spacer()
            if !done { actions }
        }
        .padding(.vertical, 2)
    }
}

struct AddressPage: View {
    @ObservedObject var model: Model
    var body: some View {
        Form {
            ProblemNote(model: model)
            LockedNote(model: model)
            Section {
                ForEach(all.filter { !Model.isLocal($0) }, id: \.self, content: row)
                if all.allSatisfy(Model.isLocal) { Text("No connected networks.").foregroundStyle(.secondary) }
            } header: { Text("Access from Other Devices") } footer: {
                Text("Devices on the networks you turn on can open the login page. Don't turn on public Wi-Fi, such as at a café.").footnote()
            }
            Section { ForEach(all.filter(Model.isLocal), id: \.self, content: row) } header: { Text("Access from This Mac") } footer: {
                Text("Only needed for testing in a browser on this Mac.").footnote()
            }
        }
        .formStyle(.grouped)
    }
    private var all: [String] { model.sorted(Array(Set(model.addresses + model.settings.addresses))) }
    private func row(_ address: String) -> some View {
        Toggle(isOn: Binding(get: { model.settings.addresses.contains(address) }, set: { model.setAddress(address, $0) })) {
            Text(model.name(address))
            Text(verbatim: address).monospacedDigit()
        }
        .disabled(model.connected || model.applying)
    }
}

struct GuardPage: View {
    @ObservedObject var model: Model
    @State private var asking = false
    @State private var enable = false
    var body: some View {
        Form {
            ProblemNote(model: model)
            LockedNote(model: model)
            Section {
                Toggle(isOn: Binding(get: { model.settings.protection }, set: { on in
                    if on && !model.guardTested { enable = true; asking = true } else { model.update { $0.protection = on } }
                })) {
                    Text("On-site protection while in use remotely")
                    Text("Covers every display on this Mac in black and blocks the keyboard and mouse.")
                }
                .disabled(model.connected || model.applying || model.testing || !model.allowed)
            } footer: {
                Text("Pressing F12 at the Mac turns off protection, locks the screen, then ends the connection. Due to a macOS limitation, the on-site keyboard can't be blocked while a password field is active.").footnote()
            }
            Section {
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Test on this Mac")
                        Text(model.testing ? "Testing. Press F12 to finish." : model.guardTested ? "Passed. Test again after updating macOS." : "Pass the test to turn on on-site protection.").footnote()
                    }
                    Spacer()
                    if model.testing { ProgressView().controlSize(.small) }
                    else { Button(model.guardTested ? "Test Again" : "Test") { enable = false; asking = true }.disabled(model.connected || model.applying || !model.allowed) }
                }
                if let report = model.guardReport {
                    ForEach(Array(report.split(separator: "\n").enumerated()), id: \.offset) { _, line in
                        if line.hasPrefix("Pass ") { Label { Text(line.dropFirst(5)) } icon: { Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityLabel("Passed") } }
                        else if line.hasPrefix("Fail ") { Label { Text(line.dropFirst(5)) } icon: { Image(systemName: "xmark.circle.fill").foregroundStyle(.red).accessibilityLabel("Failed") } }
                        else { Text(line).footnote() }
                    }
                }
            } header: { Text("Test") }
        }
        .formStyle(.grouped)
        .alert("Test on-site protection?", isPresented: $asking) {
            Button("Start Test") { model.testGuard(enable: enable) }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("All displays turn black and the keyboard and mouse are blocked for up to \(Int(GuardTest.seconds)) seconds. Try the keyboard and mouse, then press F12 to finish. The screen won't lock.")
        }
    }
}

enum Permission {
    case screen, input, paste
    var title: String { switch self { case .screen: return "Screen Recording"; case .input: return "Accessibility"; case .paste: return "Clipboard Access" } }
    var why: String {
        switch self {
        case .screen: return "Shows this Mac's screen on the connected device. Reopen the app after turning it on."
        case .input: return "Lets the connected device's keyboard and mouse control this Mac."
        case .paste: return "Sends what you copy on this Mac to the connected device. If not allowed, this Mac asks for permission each time."
        }
    }
    var page: String { switch self { case .screen: return "ScreenCapture"; case .input: return "Accessibility"; case .paste: return "Pasteboard" } }
    func ask() {
        switch self {
        case .screen: _ = CGRequestScreenCaptureAccess()
        case .input: _ = CGRequestPostEventAccess()
        case .paste: Clipboard.ask()
        }
        openPrivacy(page)
    }
}

struct PermissionPage: View {
    @ObservedObject var model: Model
    var body: some View {
        Form {
            ProblemNote(model: model)
            Section {
                row(.screen, model.screenAllowed)
                row(.input, model.inputAllowed)
            } header: { Text("Required Permissions") } footer: {
                if !model.allowed { Text("Click Allow to open System Settings, then turn on RD Web in the list. If nothing changes after that, reopen the app.").footnote() }
            }
            Section { row(.paste, model.pasteAllowed) } header: { Text("Optional") }
            if !model.screenAllowed { Section { HStack { Text("Apply permission changes"); Spacer(); Button("Reopen App") { model.relaunch() } } } }
        }
        .formStyle(.grouped)
    }
    private func row(_ item: Permission, _ on: Bool) -> some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) { Text(item.title); Text(item.why).footnote() }
            Spacer()
            if on { Label("Allowed", systemImage: "checkmark.circle.fill").foregroundStyle(.green) }
            else { Button("Allow") { item.ask() } }
        }
        .padding(.vertical, 2)
    }
}

struct GeneralPage: View {
    @ObservedObject var model: Model
    @State private var removing = false
    var body: some View {
        Form {
            ProblemNote(model: model)
            Section {
                Toggle(isOn: Binding(get: { [.enabled, .requiresApproval].contains(model.loginItem) }, set: { model.setLoginItem($0) })) {
                    Text("Open RD Web at login")
                    Text(model.installedHere ? "Turns remote access back on if it was on. After the Mac restarts, someone must log in once at the Mac." : "Move the app to the Applications folder to turn this on.")
                }
                .disabled(!model.installedHere && model.loginItem == .notRegistered)
                if model.loginItem == .requiresApproval {
                    HStack {
                        Label("Needs approval in System Settings.", systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                        Spacer()
                        Button("Open Settings") { SMAppService.openSystemSettingsLoginItems() }
                    }
                }
            } header: { Text("Startup") }
            Section {
                HStack {
                    VStack(alignment: .leading, spacing: 2) { Text("Log"); Text("Used to find the cause when something goes wrong. Passwords and typed text are never recorded.").footnote() }
                    Spacer()
                    Button("View Log") { NSWorkspace.shared.open(model.folders.log) }.disabled(!FileManager.default.fileExists(atPath: model.folders.log.path))
                }
                LabeledContent("Version", value: "\(info("CFBundleShortVersionString")) (\(info("CFBundleVersion")))")
                HStack { Text("Open source software"); Spacer(); Button("View Licenses", action: openLicenses) }
            } header: { Text("About") }
            Section {
                HStack {
                    VStack(alignment: .leading, spacing: 2) { Text("Remove RD Web"); Text("Deletes settings, certificates, logs, and permissions granted to this app.").footnote() }
                    Spacer()
                    Button("Remove…", role: .destructive) { removing = true }
                }
            }
        }
        .formStyle(.grouped)
        .alert("Remove RD Web?", isPresented: $removing) {
            Button("Remove", role: .destructive) { model.uninstall() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Deletes settings, certificates, logs, automatic startup, and permissions granted to this app, then quits. This can't be undone. If the Mac is in use remotely, the connection ends and the screen locks.\n\nThen move the app shown in Finder to the Trash.")
        }
    }
    private func info(_ key: String) -> String { Bundle.main.object(forInfoDictionaryKey: key) as? String ?? "-" }
}

extension Text {
    func footnote() -> some View { font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true) }
}

struct MenuContent: View {
    @ObservedObject var model: Model
    @Environment(\.openWindow) private var openWindow
    var body: some View {
        Text(model.phase.title)
        if model.phase == .connected, let peer = model.status.peer { Text(verbatim: peer) }
        Divider()
        switch model.phase {
        case .connecting, .connected: Button("Disconnect and Lock") { model.server.disconnect() }
        case .off: Button("Turn On Remote Access") { model.start() }
        case .ready, .unreachable, .unlocked: Button("Turn Off Remote Access") { model.stop() }
        case .setup, .starting: EmptyView()
        }
        if model.running {
            ForEach(model.sorted(model.status.addresses ?? []).filter { !Model.isLocal($0) }, id: \.self) { address in
                Button("Copy Address for \(model.name(address))") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(model.url(address), forType: .string)
                }
            }
        }
        Divider()
        Button("Open RD Web") { openWindow(id: "main"); NSApp.activate(ignoringOtherApps: true) }
        Button("Quit RD Web") { NSApp.terminate(nil) }
    }
}
