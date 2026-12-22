import AppKit
import Carbon
import CoreGraphics
import IOKit.pwr_mgt
import OpenDirectory

struct HostError: LocalizedError {
    let text: String
    init(_ text: String) { self.text = text }
    var errorDescription: String? { text }
}

func waitUntil(_ seconds: Double, _ condition: () -> Bool) -> Bool {
    let end = ProcessInfo.processInfo.systemUptime + seconds
    while ProcessInfo.processInfo.systemUptime < end {
        if condition() { return true }
        usleep(40_000)
    }
    return condition()
}

protocol LoginSession: AnyObject {
    func check() throws
    var locked: Bool { get }
    func arm() throws
    func lock() -> Bool
}

final class Console: LoginSession {
    static func info() -> [String: Any] { CGSessionCopyCurrentDictionary() as? [String: Any] ?? [:] }
    static func identifier() -> String? { info()["CGSSessionUniqueSessionUUID"] as? String }

    let id: String
    let marker: URL

    init(runtime: URL) throws {
        guard let id = Console.identifier() else { throw HostError("No user is logged in.") }
        self.id = id
        marker = runtime.appendingPathComponent("pending-lock")
        try check()
    }

    func check() throws {
        let info = Console.info()
        guard info["CGSSessionUniqueSessionUUID"] as? String == id,
              (info[kCGSessionUserIDKey as String] as? NSNumber)?.uint32Value == getuid(),
              (info[kCGSessionOnConsoleKey as String] as? NSNumber)?.boolValue == true
        else { throw HostError("The logged-in user changed.") }
    }

    static var screenLocked: Bool { (info()["CGSSessionScreenIsLocked"] as? NSNumber)?.boolValue ?? false }
    var locked: Bool { Console.screenLocked }

    func arm() throws { try Data(id.utf8).write(to: marker, options: .atomic) }

    func lock() -> Bool {
        do { try check() } catch { return false }
        if !locked {
            guard let lib = dlopen("/System/Library/PrivateFrameworks/login.framework/Versions/Current/login", RTLD_NOW),
                  let symbol = dlsym(lib, "SACLockScreenImmediate") else { return false }
            _ = unsafeBitCast(symbol, to: (@convention(c) () -> Int32).self)()
            guard waitUntil(4, { locked }) else { return false }
        }
        try? FileManager.default.removeItem(at: marker)
        return true
    }

    static func recover(_ path: String) -> Int32 {
        let marker = URL(fileURLWithPath: path)
        Speaker(marker.deletingLastPathComponent()).restore()
        guard let saved = try? String(contentsOf: marker, encoding: .utf8) else { return 0 }
        guard let console = try? Console(runtime: marker.deletingLastPathComponent()), console.id == saved else {
            try? FileManager.default.removeItem(at: marker)
            return 2
        }
        return console.lock() ? 0 : 1
    }
}

func verifyPassword(_ data: Data) -> Bool {
    guard !data.isEmpty, data.count <= 512, !data.contains(0), let password = String(data: data, encoding: .utf8),
          let node = try? ODNode(session: ODSession.default(), type: ODNodeType(kODNodeTypeAuthentication)),
          let record = try? node.record(withRecordType: kODRecordTypeUsers, name: NSUserName(), attributes: nil)
    else { return false }
    return (try? record.verifyPassword(password)) != nil
}

final class Awake {
    private var assertion = IOPMAssertionID(0)
    init() {
        var activity = IOPMAssertionID(0)
        IOPMAssertionDeclareUserActivity("RD Web remote access" as CFString, kIOPMUserActiveRemote, &activity)
        IOPMAssertionCreateWithName(kIOPMAssertionTypePreventUserIdleDisplaySleep as CFString, IOPMAssertionLevel(kIOPMAssertionLevelOn),
                                    "RD Web connected" as CFString, &assertion)
        _ = waitUntil(3) { CGDisplayIsAsleep(CGMainDisplayID()) == 0 }
    }
    deinit { IOPMAssertionRelease(assertion) }
}

final class KeyboardLayout {
    private var original: TISInputSource?
    init() {
        onMain {
            let current = TISCopyCurrentKeyboardInputSource()?.takeRetainedValue()
            guard let ascii = TISCopyCurrentASCIICapableKeyboardInputSource()?.takeRetainedValue(), let current, !CFEqual(ascii, current) else { return }
            if TISSelectInputSource(ascii) == noErr { self.original = current }
        }
    }
    func restore() {
        onMain { if let original = self.original { TISSelectInputSource(original) }; self.original = nil }
    }
    private func onMain(_ work: @escaping () -> Void) {
        let done = DispatchSemaphore(value: 0)
        DispatchQueue.main.async { work(); done.signal() }
        _ = done.wait(timeout: .now() + 1)
    }
}
