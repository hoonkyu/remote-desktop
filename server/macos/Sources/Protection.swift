import AppKit
import Carbon
import ScreenCaptureKit

protocol SiteGuard: AnyObject {
    func start() throws
    func check() throws
    func finish()
}

private func onMain<T>(_ seconds: Double, _ work: @escaping () -> T) -> T? {
    if Thread.isMainThread { return work() }
    let lock = NSLock(), done = DispatchSemaphore(value: 0)
    var value: T?
    DispatchQueue.main.async { let made = work(); lock.lock(); value = made; lock.unlock(); done.signal() }
    guard done.wait(timeout: .now() + seconds) == .success else { return nil }
    lock.lock(); defer { lock.unlock() }
    return value
}

func activeDisplays() -> [CGDirectDisplayID] {
    var ids = [CGDirectDisplayID](repeating: 0, count: 16), count: UInt32 = 0
    guard CGGetActiveDisplayList(16, &ids, &count) == .success else { return [] }
    return ids.prefix(Int(count)).filter { CGDisplayMirrorsDisplay($0) == kCGNullDirectDisplay }
}

final class Curtain {
    private var covers: [CGDirectDisplayID: (bounds: CGRect, windows: [NSWindow])] = [:]
    private static let lock = NSLock()
    private static var numbers: Set<CGWindowID> = []
    static var windows: Set<CGWindowID> { lock.lock(); defer { lock.unlock() }; return numbers }
    static let level = NSWindow.Level(rawValue: Int(CGShieldingWindowLevel()))
    static let marks: [(r: Double, g: Double, b: Double)] = [(0.8, 0.1, 0.1), (0.1, 0.7, 0.1), (0.1, 0.2, 0.9), (0.8, 0.8, 0.1)]
    static func mark(_ i: Int, _ size: CGSize) -> CGRect {
        let side = size.width * 0.02
        return CGRect(x: size.width / 2 + (Double(i) - 1.5) * side * 1.5 - side / 2, y: size.height * 0.36, width: side, height: side)
    }

    func cover(_ text: String) -> Bool {
        let ids = activeDisplays(), top = CGDisplayBounds(CGMainDisplayID()).height
        for (id, old) in covers where !ids.contains(id) || CGDisplayBounds(id) != old.bounds { old.windows.forEach { $0.orderOut(nil) }; covers[id] = nil }
        for id in ids {
            let b = CGDisplayBounds(id)
            if covers[id] == nil { covers[id] = (b, [false, true].map { Curtain.window(CGRect(x: b.minX, y: top - b.maxY, width: b.width, height: b.height), $0 ? text : nil) }) }
            covers[id]?.windows.forEach { $0.orderFrontRegardless() }
        }
        Curtain.lock.lock(); Curtain.numbers = Set(covers.values.flatMap(\.windows).filter { $0.windowNumber > 0 }.map { CGWindowID($0.windowNumber) }); Curtain.lock.unlock()
        return ids.allSatisfy { covers[$0]?.windows.allSatisfy(\.isVisible) == true }
    }
    func remove() { covers.values.forEach { $0.windows.forEach { $0.orderOut(nil) } }; covers = [:] }

    static func window(_ frame: CGRect, _ text: String?) -> NSPanel {
        let w = NSPanel(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        w.hidesOnDeactivate = false
        w.isReleasedWhenClosed = false
        w.level = Curtain.level
        w.isOpaque = false
        w.hasShadow = false
        w.alphaValue = 0.99
        w.ignoresMouseEvents = true
        w.animationBehavior = .none
        w.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
        w.contentView = CurtainView(text)
        w.setFrame(frame, display: true)
        return w
    }

    static func shows(_ image: CGImage) -> Bool {
        let w = image.width, h = image.height
        guard w > 0, h > 0, let c = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
        c.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        guard let data = c.data?.assumingMemoryBound(to: UInt8.self) else { return false }
        return shows(w, h) { x, y in let i = (y * w + x) * 4; return (data[i], data[i + 1], data[i + 2]) }
    }

    static func shows(_ buffer: CVPixelBuffer) -> Bool {
        guard CVPixelBufferGetPixelFormatType(buffer) == kCVPixelFormatType_32BGRA, CVPixelBufferLockBaseAddress(buffer, .readOnly) == kCVReturnSuccess else { return false }
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        guard let data = CVPixelBufferGetBaseAddress(buffer)?.assumingMemoryBound(to: UInt8.self) else { return false }
        let row = CVPixelBufferGetBytesPerRow(buffer), step = max(1, CVPixelBufferGetWidth(buffer) / 640)
        return shows(CVPixelBufferGetWidth(buffer) / step, CVPixelBufferGetHeight(buffer) / step) { x, y in
            let i = y * step * row + x * step * 4
            return (data[i + 2], data[i + 1], data[i])
        }
    }

    private static func shows(_ w: Int, _ h: Int, _ pixel: (Int, Int) -> (UInt8, UInt8, UInt8)) -> Bool {
        let look = measure(w, h, pixel)
        return look.bright <= 0.002 && look.marks == marks.count
    }

    private static func measure(_ w: Int, _ h: Int, _ pixel: (Int, Int) -> (UInt8, UInt8, UInt8)) -> (bright: Double, marks: Int) {
        guard w > 0, h > 0 else { return (1, 0) }
        let middle = (x: w * 5 / 32..<w * 27 / 32, y: h * 5 / 18..<h * 13 / 18)
        var bright = 0
        for y in 0..<h { for x in 0..<w where !(middle.y.contains(y) && middle.x.contains(x)) {
            let (r, g, b) = pixel(x, y)
            if max(r, g, b) > 15 { bright += 1 }
        } }
        let found = marks.enumerated().filter { i, color in
            let at = mark(i, CGSize(width: w, height: h)), p = pixel(min(w - 1, Int(at.midX)), max(0, h - 1 - Int(at.midY)))
            return zip([p.0, p.1, p.2], [color.r, color.g, color.b]).allSatisfy { abs(Double($0) / 255 - $1) < 0.3 }
        }
        return (Double(bright) / Double(w * h), found.count)
    }

    static func seen(remote: Bool) throws -> [Bool] {
        let content = try blocking(3, "Display list") { try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false) }
        return try activeDisplays().map { id in
            guard let display = content.displays.first(where: { $0.displayID == id }) else { return false }
            let config = SCStreamConfiguration()
            config.width = 640; config.height = max(1, 640 * display.height / max(1, display.width))
            config.showsCursor = false
            config.colorSpaceName = CGColorSpace.sRGB
            let filter = remote ? try hiding(content, display) : SCContentFilter(display: display, excludingWindows: [])
            return shows(try blocking(3, "Curtain check") { try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config) })
        }
    }

    static func others() -> Set<CGWindowID> {
        let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[CFString: Any]] ?? []
        return Set(list.filter { $0[kCGWindowOwnerPID] as? pid_t == getpid() && ($0[kCGWindowLayer] as? Int ?? .max) < level.rawValue }
            .compactMap { $0[kCGWindowNumber] as? CGWindowID }).subtracting(windows)
    }

    static func hiding(_ content: SCShareableContent, _ display: SCDisplay, showing others: Set<CGWindowID> = Curtain.others()) throws -> SCContentFilter {
        let own = content.applications.filter { $0.processID == getpid() }
        guard !own.isEmpty else { throw HostError("Couldn't remove the curtain from the remote screen.") }
        return SCContentFilter(display: display, excludingApplications: own, exceptingWindows: content.windows.filter { others.contains($0.windowID) })
    }
}

final class CurtainView: NSView {
    private let text: String?
    init(_ text: String?) { self.text = text; super.init(frame: .zero) }
    required init?(coder: NSCoder) { nil }
    override func draw(_ dirtyRect: NSRect) {
        NSColor.black.setFill(); bounds.fill()
        guard let text else { return }
        for (i, c) in Curtain.marks.enumerated() { NSColor(srgbRed: c.r, green: c.g, blue: c.b, alpha: 1).setFill(); Curtain.mark(i, bounds.size).fill() }
        let style = NSMutableParagraphStyle(); style.alignment = .center
        (text as NSString).draw(in: bounds.insetBy(dx: bounds.width * 0.2, dy: 0).offsetBy(dx: 0, dy: -bounds.height * 0.38), withAttributes: [
            .font: NSFont.systemFont(ofSize: max(16, bounds.width * 0.016)), .foregroundColor: NSColor(white: 0.75, alpha: 1), .paragraphStyle: style])
    }
}

final class LocalInput {
    enum Verdict { case pass, block, release }
    private let lock = NSLock()
    private var tap: CFMachPort?, loop: CFRunLoop?
    private var counts: [String: Int] = [:]
    var onRelease: () -> Void = {}
    var home: () -> CGPoint? = { nil }

    static func judge(_ type: CGEventType, _ event: CGEvent) -> Verdict {
        if event.getIntegerValueField(.eventSourceUserData) == Input.mark { return .pass }
        if type == .keyDown, event.getIntegerValueField(.keyboardEventKeycode) == 111 { return .release }
        if type.rawValue == 14, let e = NSEvent(cgEvent: event), e.subtype.rawValue == 8, e.data1 >> 16 == 0, (e.data1 >> 8) & 0xFF == 0x0A { return .release }
        return .block
    }

    func start() throws {
        let ready = DispatchSemaphore(value: 0)
        let thread = Thread { [self] in
            let port = CGEvent.tapCreate(tap: .cghidEventTap, place: .headInsertEventTap, options: .defaultTap, eventsOfInterest: .max, callback: { _, type, event, info in
                Unmanaged<LocalInput>.fromOpaque(info!).takeUnretainedValue().handle(type, event) ? Unmanaged.passUnretained(event) : nil
            }, userInfo: Unmanaged.passUnretained(self).toOpaque())
            lock.lock(); tap = port; loop = CFRunLoopGetCurrent(); lock.unlock()
            guard let port else { ready.signal(); return }
            CFRunLoopAddSource(CFRunLoopGetCurrent(), CFMachPortCreateRunLoopSource(nil, port, 0), .commonModes)
            ready.signal()
            CFRunLoopRun()
            CFMachPortInvalidate(port)
        }
        thread.qualityOfService = .userInteractive
        thread.name = "rd-web.local-input"
        thread.start()
        guard ready.wait(timeout: .now() + 2) == .success, active else { stop(); throw HostError("Couldn't block on-site input. Check the Accessibility permission.") }
    }

    private func handle(_ type: CGEventType, _ event: CGEvent) -> Bool {
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            lock.lock(); defer { lock.unlock() }
            guard let tap else { return true }
            counts[type == .tapDisabledByTimeout ? "interrupted-timeout" : "interrupted-other", default: 0] += 1
            CGEvent.tapEnable(tap: tap, enable: true)
            return true
        }
        let verdict = LocalInput.judge(type, event)
        let kind = verdict == .pass ? "remote" : verdict == .release ? "f12" : LocalInput.name(type)
        lock.lock(); counts[kind, default: 0] += 1; lock.unlock()
        if verdict == .release { onRelease() }
        if verdict == .block, kind == "move", let at = home(), let now = CGEvent(source: nil)?.location, hypot(at.x - now.x, at.y - now.y) > 1 {
            CGWarpMouseCursorPosition(at)
            lock.lock(); counts["moved-back", default: 0] += 1; lock.unlock()
        }
        return verdict == .pass
    }
    private static func name(_ type: CGEventType) -> String {
        switch type {
        case .keyDown, .keyUp, .flagsChanged: return "key"
        case .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged: return "move"
        case .leftMouseDown, .leftMouseUp, .rightMouseDown, .rightMouseUp, .otherMouseDown, .otherMouseUp: return "click"
        case .scrollWheel: return "scroll"
        default: return "type\(type.rawValue)"
        }
    }

    var summary: [String: Int] { lock.lock(); defer { lock.unlock() }; return counts }
    var active: Bool { lock.lock(); defer { lock.unlock() }; return tap.map { CGEvent.tapIsEnabled(tap: $0) } ?? false }
    func ping(_ done: @escaping () -> Void) {
        lock.lock(); let target = loop; lock.unlock()
        guard let target else { return }
        CFRunLoopPerformBlock(target, CFRunLoopMode.commonModes.rawValue, done)
        CFRunLoopWakeUp(target)
    }
    func stop() {
        lock.lock(); let port = tap, target = loop; tap = nil; loop = nil; lock.unlock()
        if let port { CGEvent.tapEnable(tap: port, enable: false) }
        if let target { CFRunLoopStop(target) }
    }
}

final class Watchdog {
    static let limit = 5.0
    private let process = Process(), pipe = Pipe()
    init(_ host: String, _ marker: URL) throws {
        process.executableURL = URL(fileURLWithPath: host)
        process.arguments = ["--watch", String(getpid()), marker.path]
        process.standardInput = pipe
        try process.run()
        try? pipe.fileHandleForReading.close()
    }
    var alive: Bool { process.isRunning }
    private func send(_ byte: UInt8) { var byte = byte; _ = Darwin.write(pipe.fileHandleForWriting.fileDescriptor, &byte, 1) }
    func beat() { send(1) }
    func stop() { send(UInt8(ascii: "q")); try? pipe.fileHandleForWriting.close() }

    static func run(_ parent: pid_t, limit: Double = limit, _ lock: () -> Void) -> Int32 {
        signal(SIGPIPE, SIG_IGN)
        var item = pollfd(fd: 0, events: Int16(POLLIN), revents: 0)
        func quiet(_ seconds: Double) -> Bool {
            var n: Int32
            repeat { n = poll(&item, 1, Int32(seconds * 1000)) } while n < 0 && errno == EINTR
            return n == 0
        }
        while true {
            if quiet(limit) && quiet(1) {
                lock()
                if getppid() == parent { kill(parent, SIGKILL) }
                return 2
            }
            var data = [UInt8](repeating: 0, count: 256)
            let n = read(0, &data, 256)
            if n < 0 && errno == EINTR { continue }
            if n > 0 && data.prefix(n).contains(UInt8(ascii: "q")) { return 0 }
            if n <= 0 { lock(); return 1 }
        }
    }
}

final class LocalGuard: SiteGuard {
    static let text = "In use remotely\nTo use this Mac here, press F12. The screen locks and the remote connection ends."
    static let pressed = "F12 was pressed on-site to turn off protection."
    private let login: LoginSession, host: String, marker: URL, text: String
    private let curtain = Curtain()
    let local = LocalInput()
    private let lock = NSLock()
    private var reason: String?, finished = false, healthy = 0.0
    private var watchdog: Watchdog?, activity: NSObjectProtocol?, screens: NSObjectProtocol?

    init(login: LoginSession, input: Input, host: String, marker: URL, text: String = LocalGuard.text) {
        self.login = login; self.host = host; self.marker = marker; self.text = text
        local.home = { [weak input] in input?.position }
        local.onRelease = { [weak self] in self?.lose(LocalGuard.pressed) }
    }
    deinit { finish() }

    private func locked<T>(_ work: () -> T) -> T { lock.lock(); defer { lock.unlock() }; return work() }
    private var now: Double { ProcessInfo.processInfo.systemUptime }
    var ended: Bool { locked { reason != nil || finished } }

    func start() throws {
        activity = ProcessInfo.processInfo.beginActivity(options: [.userInitiatedAllowingIdleSystemSleep, .latencyCritical], reason: "RD Web on-site protection")
        do {
            watchdog = try Watchdog(host, marker)
            screens = NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in
                if let self, !ended { _ = curtain.cover(text) }
            }
            guard onMain(3, { [self] in curtain.cover(text) }) == true else { throw HostError("Couldn't cover the on-site screen.") }
            try local.start()
            locked { healthy = now }
            guard login.locked || waitUntil(3, { shown() }) else { throw HostError("Couldn't confirm that the on-site screen is covered.") }
        } catch { finish(); throw error }
        for (name, work) in [("health", watchHealth), ("curtain", watchCurtain)] {
            let thread = Thread(block: work)
            thread.name = "rd-web.guard." + name
            thread.qualityOfService = .userInteractive
            thread.start()
        }
        try check()
    }

    private func shown() -> Bool { login.locked || (try? Curtain.seen(remote: false).allSatisfy { $0 }) == true }

    private func watchHealth() {
        while !ended {
            let answered = DispatchSemaphore(value: 0)
            local.ping { answered.signal() }
            let covered = onMain(1, { [self] in ended || curtain.cover(text) })
            if covered == true, answered.wait(timeout: .now() + 1) == .success {
                watchdog?.beat()
                locked { healthy = now }
            }
            if !local.active && !ended { lose("On-site input blocking stopped.") }
            if watchdog?.alive == false && !ended { lose("The watchdog process exited.") }
            usleep(250_000)
        }
    }

    private func watchCurtain() {
        var next = now + 5, bad: Double?
        while !ended {
            usleep(200_000)
            if login.locked { next = 0; bad = nil; continue }
            guard now >= next else { continue }
            if shown() { bad = nil; next = now + 5; continue }
            let since = bad ?? now
            bad = since; next = 0
            if now - since > 2 { lose("The on-site screen isn't covered.") }
        }
    }

    func check() throws {
        let (reason, healthy, finished) = locked { (self.reason, self.healthy, self.finished) }
        if let reason { throw HostError(reason) }
        if finished || now - healthy > 3 { throw HostError("On-site protection isn't responding.") }
    }

    private func lose(_ why: String) {
        guard locked({ () -> Bool in if reason != nil || finished { return false }; reason = why; return true }) else { return }
        Thread.detachNewThread { [self] in
            local.stop()
            _ = login.lock()
            finish()
        }
    }

    func finish() {
        guard locked({ () -> Bool in if finished { return false }; finished = true; return true }) else { return }
        local.stop()
        if let screens { NotificationCenter.default.removeObserver(screens) }
        DispatchQueue.main.async { [curtain] in curtain.remove() }
        watchdog?.stop()
        if let activity { ProcessInfo.processInfo.endActivity(activity) }
    }
}

enum GuardTest {
    private final class NoLock: LoginSession {
        let locked = false
        func check() throws {}
        func arm() throws {}
        func lock() -> Bool { true }
    }
    static let seconds = 20.0

    static func run(_ host: String, _ folder: URL) -> (passed: Bool, report: String) {
        var lines = [ISO8601DateFormatter().string(from: Date()), "macOS " + ProcessInfo.processInfo.operatingSystemVersionString], passed = true
        func note(_ ok: Bool, _ text: String) { lines.append((ok ? "Pass " : "Fail ") + text); if !ok { passed = false } }
        let input = Input()
        let shield = LocalGuard(login: NoLock(), input: input, host: host, marker: folder.appendingPathComponent("no-lock-in-test"),
                                text: "Testing on-site protection\nType on the keyboard, move the mouse, scroll, and click.\nThen press F12 (or Volume Up) to finish. Otherwise the test ends in \(Int(seconds)) seconds.")
        defer { shield.finish() }
        do { try shield.start() } catch { return (false, (lines + ["Fail Start: " + error.localizedDescription]).joined(separator: "\n")) }
        note(true, "All displays covered (\(activeDisplays().count))")
        note((try? Curtain.seen(remote: true).allSatisfy { !$0 }) == true, "No curtain on the remote screen")

        func post(_ count: String, _ send: () -> Void) -> Bool {
            let before = shield.local.summary[count] ?? 0
            send()
            return waitUntil(0.5) { (shield.local.summary[count] ?? 0) > before }
        }
        func stray() { for down in [true, false] { CGEvent(keyboardEventSource: nil, virtualKey: 90, keyDown: down)?.post(tap: .cghidEventTap) } }
        note(post("key", stray), "On-site keys blocked")
        note(post("remote") { input.nudge() }, "Remote input passes through")
        EnableSecureEventInput()
        lines.append("Note: On-site keys blocked while a password field is active: " + (post("key", stray) ? "yes" : "no"))
        DisableSecureEventInput()

        let pressed = waitUntil(seconds) { shield.ended }
        var why = ""
        do { try shield.check() } catch { why = error.localizedDescription }
        note(pressed && why == LocalGuard.pressed, "Released with F12" + (pressed && why != LocalGuard.pressed ? " (\(why))" : ""))
        lines.append("Note: Blocked input: " + shield.local.summary.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: " "))
        return (passed, lines.joined(separator: "\n"))
    }
}
