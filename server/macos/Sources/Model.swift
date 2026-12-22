import AppKit
import ServiceManagement
import SwiftUI
import SystemConfiguration

@MainActor final class Model: ObservableObject {
    @Published var screenAllowed = false
    @Published var inputAllowed = false
    @Published var pasteAllowed = false
    @Published var status = Status()
    @Published var running = false
    @Published var problem: String?
    @Published var settings: Settings
    @Published var addresses: [String] = []
    @Published var networkNames: [String: String] = [:]
    @Published var applying = false
    @Published var connectedSince: Date?
    private var dismissed: String?
    let folders: Folders
    let server: WebServer

    init(root: URL = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("RD Web"), live: Bool = true) {
        let folders = Folders(root: root)
        self.folders = folders
        settings = folders.load()
        server = WebServer(python: Bundle.main.resourceURL!.appendingPathComponent("python/bin/python3").path,
                           web: Bundle.main.resourceURL!.appendingPathComponent("web"), folders: folders, host: Bundle.main.executablePath!) { protected in
            guard CGPreflightScreenCaptureAccess(), CGPreflightPostEventAccess() else { throw HostError("Turn on Screen Recording and Accessibility for RD Web on this Mac.") }
            let input = Input(), login = try Console(runtime: folders.runtime)
            return try RemoteSession(screen: DisplayCapture(), input: input, login: login, clipboard: Clipboard(input: input, login: login),
                                     sound: SystemSound(), speaker: Speaker(folders.runtime), protected: protected) {
                LocalGuard(login: login, input: input, host: Bundle.main.executablePath!, marker: login.marker)
            }
        }
        guard live else { return }
        Speaker(folders.runtime).restore()
        refresh()
        Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in Task { @MainActor in self?.refresh() } }
        if UserDefaults.standard.bool(forKey: "serve"), phase == .off { start() }
    }

    var allowed: Bool { screenAllowed && inputAllowed }
    var connected: Bool { running && ["normal", "protected"].contains(status.state) }

    nonisolated private static let build: String = {
        var size = 0
        sysctlbyname("kern.osversion", nil, &size, nil, 0)
        var text = [CChar](repeating: 0, count: max(size, 1))
        sysctlbyname("kern.osversion", &text, &size, nil, 0)
        return String(cString: text)
    }()
    nonisolated static func passed(_ saved: String?, build: String) -> Bool { !build.isEmpty && saved?.contains(build) == true }
    @Published var guardTested = Model.passed(UserDefaults.standard.string(forKey: "guardTested"), build: Model.build)
    @Published var testing = false
    @Published var guardReport: String?

    func testGuard(enable: Bool = false) {
        testing = true; guardReport = nil
        let folders = folders
        Thread.detachNewThread {
            try? folders.prepare()
            let result = GuardTest.run(Bundle.main.executablePath!, folders.runtime)
            try? result.report.write(to: folders.root.appendingPathComponent("guard-test.txt"), atomically: true, encoding: .utf8)
            Task { @MainActor in
                self.testing = false
                self.guardReport = result.report
                self.guardTested = result.passed
                UserDefaults.standard.set(result.passed ? Model.build : nil, forKey: "guardTested")
                if !result.passed { self.update { $0.protection = false } } else if enable { self.update { $0.protection = true } }
            }
        }
    }

    func refresh() {
        screenAllowed = CGPreflightScreenCaptureAccess()
        inputAllowed = CGPreflightPostEventAccess()
        pasteAllowed = Clipboard.allowed
        let found = localAddresses()
        if found != addresses || networkNames.isEmpty { addresses = found; networkNames = localNetworkNames() }
        loginItem = SMAppService.mainApp.status
        running = server.running
        if let text = server.problem, text != dismissed { problem = text }
        status = running ? (try? JSONDecoder().decode(Status.self, from: Data(contentsOf: folders.status))) ?? Status() : Status()
        if !connected { connectedSince = nil } else if connectedSince == nil { connectedSince = Date() }
    }

    func dismissProblem() { dismissed = problem; problem = nil }

    func start() {
        problem = nil; dismissed = nil
        do {
            guard !portInUse(settings.port, settings.addresses) else { throw HostError("Remote access wasn't turned on because another program is using port \(settings.port). Quit that program and try again.") }
            try folders.prepare()
            if !server.running { folders.clearStaging() }
            try? FileManager.default.removeItem(at: folders.status)
            if settings.protection && !guardTested {
                settings.protection = false
                problem = "On-site protection was turned off because macOS changed. Test it again in On-site Protection, then turn it on."
            }
            try folders.save(settings)
            server.start()
            UserDefaults.standard.set(true, forKey: "serve")
        } catch { problem = error.localizedDescription }
        refresh()
    }

    func stop() {
        UserDefaults.standard.set(false, forKey: "serve")
        server.stop()
    }

    var installedHere = installed(Bundle.main.bundlePath)
    @Published var loginItem = SMAppService.mainApp.status

    func setLoginItem(_ on: Bool) {
        do { if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() } }
        catch { problem = "Couldn't change automatic startup: " + error.localizedDescription }
        loginItem = SMAppService.mainApp.status
    }

    func uninstall() {
        UserDefaults.standard.set(false, forKey: "serve")
        let folders = folders, id = Bundle.main.bundleIdentifier!
        server.stop {
            Task { @MainActor in
                guard !self.server.running else { self.problem = "Removal stopped because the server didn't shut down. Try again in a moment."; return }
                if SMAppService.mainApp.status != .notRegistered { try? await SMAppService.mainApp.unregister() }
                do { try folders.erase() } catch { self.problem = "Couldn't delete data: " + error.localizedDescription; return }
                UserDefaults.standard.removePersistentDomain(forName: id)
                NSWorkspace.shared.activateFileViewerSelecting([Bundle.main.bundleURL])
                let reset = Process()
                reset.executableURL = URL(fileURLWithPath: "/usr/bin/tccutil")
                reset.arguments = ["reset", "All", id]
                if (try? reset.run()) != nil { reset.waitUntilExit() }
                NSApp.terminate(nil)
            }
        }
    }

    func update(_ change: (inout Settings) -> Void) {
        guard !connected else { return }
        var next = settings
        change(&next)
        guard next != settings else { return }
        settings = next
        do { try folders.prepare(); try folders.save(next) } catch { problem = "Couldn't save settings: " + error.localizedDescription }
        guard running, !applying else { return }
        if next.addresses.isEmpty { stop(); return }
        applying = true
        server.stop {
            Task { @MainActor in
                self.applying = false
                if self.server.running { self.problem = "Couldn't apply the changed settings. Turn remote access off and on again." }
                else if !self.settings.addresses.isEmpty { self.start() }
            }
        }
    }

    func setAddress(_ address: String, _ on: Bool) {
        update { value in
            value.addresses.removeAll { $0 == address }
            if on { value.addresses.append(address) }
        }
    }

    func relaunch() {
        let options = NSWorkspace.OpenConfiguration()
        options.createsNewApplicationInstance = true
        NSWorkspace.shared.openApplication(at: Bundle.main.bundleURL, configuration: options) { app, _ in
            if app != nil { DispatchQueue.main.async { NSApp.terminate(nil) } }
        }
    }

    enum Phase { case setup, off, starting, unreachable, ready, connecting, connected, unlocked }
    var phase: Phase {
        if applying { return .starting }
        guard running else { return allowed && !settings.addresses.isEmpty ? .off : .setup }
        switch status.state {
        case "ready": return .ready
        case "connecting": return .connecting
        case "protected", "normal": return .connected
        case "lock-warning": return .unlocked
        default: return Set(settings.addresses).isDisjoint(with: addresses) ? .unreachable : .starting
        }
    }
    var localOnly: Bool { settings.addresses.allSatisfy(Model.isLocal) }
    static func isLocal(_ address: String) -> Bool { address.hasPrefix("127.") }
    func name(_ address: String) -> String { Model.isLocal(address) ? "This Mac" : networkNames[address] ?? "Not connected" }
    func sorted(_ list: [String]) -> [String] { list.sorted { (Model.isLocal($0) ? 1 : 0, $0) < (Model.isLocal($1) ? 1 : 0, $1) } }
    func url(_ address: String) -> String { "https://\(address):\(settings.port)/" }
}

func localNetworkNames() -> [String: String] {
    var titles: [String: String] = [:]
    for item in (SCNetworkInterfaceCopyAll() as? [SCNetworkInterface]) ?? [] {
        if let bsd = SCNetworkInterfaceGetBSDName(item) as String?, let title = SCNetworkInterfaceGetLocalizedDisplayName(item) as String? { titles[bsd] = title }
    }
    var list: UnsafeMutablePointer<ifaddrs>?, names: [String: String] = [:]
    guard getifaddrs(&list) == 0 else { return [:] }
    defer { freeifaddrs(list) }
    for item in sequence(first: list, next: { $0?.pointee.ifa_next }) {
        guard let entry = item?.pointee, let address = entry.ifa_addr, address.pointee.sa_family == UInt8(AF_INET) else { continue }
        var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
        guard getnameinfo(address, socklen_t(address.pointee.sa_len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 else { continue }
        let bsd = String(cString: entry.ifa_name)
        names[String(cString: host)] = titles[bsd] ?? (bsd.hasPrefix("utun") ? "VPN" : bsd)
    }
    return names
}

func openPrivacy(_ page: String) {
    NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_" + page)!)
}
