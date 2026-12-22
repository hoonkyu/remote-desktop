import Foundation

struct Settings: Codable, Equatable {
    var owner = NSUserName()
    var uid = getuid()
    var auth = "pam"
    var addresses: [String] = []
    var port = 24804
    var protection = false
}

struct Status: Codable { var state = "offline"; var peer: String?; var addresses: [String]?; var lastLock: String? }

struct Folders {
    let root: URL
    var staging = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".cache/rd-web")
    var settings: URL { root.appendingPathComponent("settings.json") }
    var policy: URL { root.appendingPathComponent("policy.json") }
    var tls: URL { root.appendingPathComponent("tls") }
    var runtime: URL { root.appendingPathComponent("run") }
    var status: URL { runtime.appendingPathComponent("status.json") }
    var log: URL { root.appendingPathComponent("server.log") }

    func prepare() throws {
        for folder in [root, tls, runtime] {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: folder.path)
        }
        let old = Data(#"{"upload":[],"download":[],"microphone":false}"#.utf8)
        if !FileManager.default.fileExists(atPath: policy.path) || (try? Data(contentsOf: policy)) == old {
            try Data(#"{"microphone":false}"#.utf8).write(to: policy)
        }
    }
    func clearStaging() {
        for item in (try? FileManager.default.contentsOfDirectory(at: staging, includingPropertiesForKeys: nil)) ?? [] where item.lastPathComponent.hasPrefix("session-") {
            try? FileManager.default.removeItem(at: item)
        }
    }
    func erase() throws {
        clearStaging()
        rmdir(staging.path)
        if FileManager.default.fileExists(atPath: root.path) { try FileManager.default.removeItem(at: root) }
    }
    func load() -> Settings {
        var value = (try? JSONDecoder().decode(Settings.self, from: Data(contentsOf: settings))) ?? Settings()
        if value.port == 24800 { value.port = Settings().port }
        return value
    }
    func save(_ value: Settings) throws {
        try JSONEncoder().encode(value).write(to: settings, options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: settings.path)
    }
}

func installed(_ app: String, home: String = NSHomeDirectory()) -> Bool {
    ["/Applications/", home + "/Applications/"].contains { app.hasPrefix($0) }
}

func portInUse(_ port: Int, _ addresses: [String]) -> Bool {
    for address in ["0.0.0.0"] + addresses {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var on: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &on, socklen_t(MemoryLayout<Int32>.size))
        var target = sockaddr_in()
        target.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        target.sin_family = sa_family_t(AF_INET)
        target.sin_port = in_port_t(port).bigEndian
        target.sin_addr.s_addr = inet_addr(address)
        let result = withUnsafePointer(to: &target) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
        }
        if result != 0 && errno == EADDRINUSE { return true }
    }
    return false
}

func localAddresses() -> [String] {
    var list: UnsafeMutablePointer<ifaddrs>?, found: [String] = []
    guard getifaddrs(&list) == 0 else { return [] }
    defer { freeifaddrs(list) }
    for item in sequence(first: list, next: { $0?.pointee.ifa_next }) {
        guard let entry = item?.pointee, let address = entry.ifa_addr, address.pointee.sa_family == UInt8(AF_INET), entry.ifa_flags & UInt32(IFF_UP) != 0 else { continue }
        var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
        if getnameinfo(address, socklen_t(address.pointee.sa_len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 { found.append(String(cString: host)) }
    }
    return found.filter { !$0.hasPrefix("169.254.") }
}

final class WebServer {
    private let python: String, web: URL, folders: Folders, host: String
    private let open: (Bool) throws -> RemoteSession
    private let lock = NSLock()
    private var process: Process?
    private var wanted = false
    private var failures = 0
    var onChange: (() -> Void)?
    private(set) var problem: String?

    init(python: String, web: URL, folders: Folders, host: String, open: @escaping (_ protected: Bool) throws -> RemoteSession) {
        self.python = python; self.web = web; self.folders = folders; self.host = host; self.open = open
    }

    var running: Bool { lock.lock(); defer { lock.unlock() }; return process != nil }

    func start() {
        lock.lock(); defer { lock.unlock() }
        guard !wanted, process == nil else { return }
        wanted = true; failures = 0; problem = nil
        launch()
    }

    func stop(_ done: (() -> Void)? = nil) {
        lock.lock()
        wanted = false
        let current = process
        lock.unlock()
        guard let current else { done?(); return }
        current.terminate()
        DispatchQueue.global().async {
            _ = waitUntil(20) { !self.running }
            done?()
        }
    }

    func disconnect() {
        lock.lock(); defer { lock.unlock() }
        if let process { kill(process.processIdentifier, SIGUSR1) }
    }

    private func launch() {
        let child = Process(), input = Pipe(), output = Pipe()
        child.executableURL = URL(fileURLWithPath: python)
        child.arguments = ["-E", "-s", "-B", web.appendingPathComponent("mac_bridge.py").path]
        child.environment = [
            "HOME": NSHomeDirectory(), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8", "TMPDIR": NSTemporaryDirectory(),
            "RD_WEB_CONFIG": folders.settings.path, "RUNTIME_DIRECTORY": folders.runtime.path,
            "RD_TLS_DIRECTORY": folders.tls.path, "RD_HOST_BINARY": host,
        ]
        child.standardInput = input
        child.standardOutput = output
        if !FileManager.default.fileExists(atPath: folders.log.path) || ((try? FileManager.default.attributesOfItem(atPath: folders.log.path)[.size] as? Int) ?? 0) > 2_000_000 {
            FileManager.default.createFile(atPath: folders.log.path, contents: nil, attributes: [.posixPermissions: 0o600])
        }
        if let log = try? FileHandle(forWritingTo: folders.log) { log.seekToEndOfFile(); child.standardError = log }
        do { try child.run() } catch {
            problem = "Couldn't start the web server: " + error.localizedDescription
            wanted = false
            onChange?()
            return
        }
        process = child
        let began = ProcessInfo.processInfo.systemUptime
        let thread = Thread { [self] in
            let wire = Wire(read: output.fileHandleForReading.fileDescriptor, write: input.fileHandleForWriting.fileDescriptor)
            serveSessions(wire, open: open)
            if child.isRunning { child.terminate() }
            if !waitUntil(10, { !child.isRunning }) { kill(child.processIdentifier, SIGKILL) }
            child.waitUntilExit()
            withExtendedLifetime((input, output)) {}
            lock.lock()
            process = nil
            failures = ProcessInfo.processInfo.systemUptime - began > 60 ? 1 : failures + 1
            let again = wanted && failures < 4
            if wanted && !again { wanted = false; problem = "The web server keeps quitting. Check the log file." }
            lock.unlock()
            onChange?()
            if again {
                sleep(2)
                lock.lock()
                if wanted && process == nil { launch() }
                lock.unlock()
                onChange?()
            }
        }
        thread.qualityOfService = .userInteractive
        thread.name = "rd-web.session"
        thread.start()
    }
}
