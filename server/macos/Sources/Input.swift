import AppKit
import CoreGraphics

let macKeys: [Int: CGKeyCode] = {
    var map: [Int: CGKeyCode] = [:]
    func row(_ start: Int, _ keys: [CGKeyCode]) { for (i, key) in keys.enumerated() { map[start + i + 8] = key } }
    row(1, [53, 18, 19, 20, 21, 23, 22, 26, 28, 25, 29, 27, 24, 51, 48])
    row(16, [12, 13, 14, 15, 17, 16, 32, 34, 31, 35, 33, 30, 36, 59])
    row(30, [0, 1, 2, 3, 5, 4, 38, 40, 37, 41, 39, 50, 56, 42])
    row(44, [6, 7, 8, 9, 11, 45, 46, 43, 47, 44, 60, 67, 58, 49, 57])
    row(59, [122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 71, 107])
    row(71, [89, 91, 92, 78, 86, 87, 88, 69, 83, 84, 85, 82, 65])
    row(86, [10, 103, 111])
    row(96, [76, 62, 75, 105, 61])
    row(102, [115, 126, 116, 123, 124, 119, 125, 121, 114, 117])
    row(125, [55, 54, 110])
    map[97] = 94; map[132] = 93; map[130] = 104; map[131] = 102
    return map
}()

private let modifiers: [CGKeyCode: CGEventFlags] = [
    59: .maskControl, 62: .maskControl, 56: .maskShift, 60: .maskShift,
    58: .maskAlternate, 61: .maskAlternate, 55: .maskCommand, 54: .maskCommand,
]
private let modifierMask: CGEventFlags = [.maskControl, .maskShift, .maskAlternate, .maskCommand]

struct Geometry: Equatable {
    var name = ""
    var bounds = CGRect.zero
    var width = 0
    var height = 0

    static func fit(_ width: Int, _ height: Int) -> (width: Int, height: Int) {
        let limit = 6_000_000.0, pixels = Double(width * height)
        guard pixels > limit else { return (width, height) }
        let scale = (limit / pixels).squareRoot()
        return (Int(Double(width) * scale) / 2 * 2, Int(Double(height) * scale) / 2 * 2)
    }
}

final class Input {
    private let post: (CGEvent) -> Void
    private let lock = NSRecursiveLock()
    private var keys: [CGKeyCode] = []
    private var buttons: Set<Int> = []
    private var pointer: CGPoint?
    private var lastClick: (button: Int, time: Double, at: CGPoint, count: Int64)?
    private var repeater: DispatchSourceTimer?
    private var closed = false

    init(post: @escaping (CGEvent) -> Void = { $0.post(tap: .cghidEventTap) }) { self.post = post }

    static let mark = Int64.random(in: 1...Int64.max)
    var position: CGPoint? { lock.lock(); defer { lock.unlock() }; return pointer }
    func nudge() { send(CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: CGEvent(source: nil)?.location ?? .zero, mouseButton: .left)) }

    private var flags: CGEventFlags { keys.reduce(into: []) { if let flag = modifiers[$1] { $0.insert(flag) } } }

    private func send(_ event: CGEvent?) {
        guard let event else { return }
        event.setIntegerValueField(.eventSourceUserData, value: Input.mark)
        event.flags = event.flags.subtracting(modifierMask).union(flags)
        post(event)
    }

    func apply(_ events: [[Any]], _ screen: Geometry) throws {
        guard events.count <= 256 else { throw HostError("Too many input events.") }
        let parsed = try events.map { item -> (String, Int, Int) in
            guard item.count == 3, let kind = item[0] as? String, let a = Input.integer(item[1]), let b = Input.integer(item[2]) else { throw HostError("Invalid input") }
            switch kind {
            case "release": break
            case "move": guard (0..<screen.width).contains(a), (0..<screen.height).contains(b) else { throw HostError("Coordinates outside the screen") }
            case "key": guard (8...255).contains(a), (0...1).contains(b) else { throw HostError("Invalid key") }
            case "button": guard (1...7).contains(a), (0...1).contains(b) else { throw HostError("Invalid button") }
            default: throw HostError("Unknown input")
            }
            return (kind, a, b)
        }
        lock.lock(); defer { lock.unlock() }
        for (kind, a, b) in parsed {
            switch kind {
            case "release": release()
            case "move": move(a, b, screen)
            case "key": if let key = macKeys[a] { press(key, b == 1) }
            default: click(a, b == 1)
            }
        }
    }

    private static func integer(_ value: Any) -> Int? {
        guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(), !CFNumberIsFloatType(number) else { return nil }
        return number.intValue
    }

    private func move(_ x: Int, _ y: Int, _ screen: Geometry) {
        let point = CGPoint(x: screen.bounds.minX + (Double(x) + 0.5) * screen.bounds.width / Double(screen.width),
                            y: screen.bounds.minY + (Double(y) + 0.5) * screen.bounds.height / Double(screen.height))
        pointer = point
        let type: CGEventType = buttons.contains(1) ? .leftMouseDragged : buttons.contains(3) ? .rightMouseDragged : buttons.contains(2) ? .otherMouseDragged : .mouseMoved
        send(CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: point, mouseButton: buttons.contains(1) ? .left : buttons.contains(3) ? .right : buttons.contains(2) ? .center : .left))
    }

    private func click(_ button: Int, _ down: Bool) {
        if button >= 4 {
            guard down else { return }
            let step: Int32 = button == 4 || button == 6 ? 48 : -48
            send(CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2, wheel1: button < 6 ? step : 0, wheel2: button < 6 ? 0 : step, wheel3: 0))
            return
        }
        guard down != buttons.contains(button) else { return }
        let at = pointer ?? CGEvent(source: nil)?.location ?? .zero
        if down {
            let now = ProcessInfo.processInfo.systemUptime
            var count: Int64 = 1
            if let last = lastClick, last.button == button, now - last.time < NSEvent.doubleClickInterval, hypot(last.at.x - at.x, last.at.y - at.y) < 5 { count = last.count + 1 }
            lastClick = (button, now, at, count)
            buttons.insert(button)
        } else { buttons.remove(button) }
        let types: [(CGEventType, CGEventType, CGMouseButton)] = [(.leftMouseDown, .leftMouseUp, .left), (.otherMouseDown, .otherMouseUp, .center), (.rightMouseDown, .rightMouseUp, .right)]
        let (press, lift, which) = types[button - 1]
        let event = CGEvent(mouseEventSource: nil, mouseType: down ? press : lift, mouseCursorPosition: at, mouseButton: which)
        event?.setIntegerValueField(.mouseEventClickState, value: lastClick?.count ?? 1)
        send(event)
    }

    private func press(_ key: CGKeyCode, _ down: Bool) {
        repeater?.cancel(); repeater = nil
        if down {
            if !keys.contains(key) { keys.append(key) }
        } else {
            guard let index = keys.firstIndex(of: key) else { return }
            keys.remove(at: index)
        }
        send(CGEvent(keyboardEventSource: nil, virtualKey: key, keyDown: down))
        if down, modifiers[key] == nil, key != 57 { startRepeating(key) }
    }

    private func startRepeating(_ key: CGKeyCode) {
        let timer = DispatchSource.makeTimerSource(queue: .global(qos: .userInteractive))
        timer.schedule(deadline: .now() + max(0.2, NSEvent.keyRepeatDelay), repeating: max(0.02, NSEvent.keyRepeatInterval))
        timer.setEventHandler { [weak self, weak timer] in
            guard let self else { return }
            self.lock.lock(); defer { self.lock.unlock() }
            guard let timer, !timer.isCancelled, self.keys.contains(key) else { return }
            let event = CGEvent(keyboardEventSource: nil, virtualKey: key, keyDown: true)
            event?.setIntegerValueField(.keyboardEventAutorepeat, value: 1)
            self.send(event)
        }
        repeater = timer
        timer.resume()
    }

    func type(_ text: String) throws {
        guard !text.isEmpty, text.count <= 32, !text.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else { throw HostError("Characters that can't be sent") }
        lock.lock(); defer { lock.unlock() }
        release()
        for character in text {
            let units = Array(String(character).utf16)
            for down in [true, false] {
                let event = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: down)
                event?.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units)
                send(event)
            }
        }
    }

    func shortcut(_ key: CGKeyCode, control: Bool = false) {
        lock.lock(); defer { lock.unlock() }
        guard !closed else { return }
        let main: CGKeyCode = control ? 59 : 55, held = keys.contains(main)
        for button in buttons { click(button, false) }
        let kept = keys.filter { modifiers[$0] != nil && $0 != main }
        for other in keys where other != main { press(other, false) }
        if !held { press(main, true) }
        press(key, true); press(key, false)
        if !held { press(main, false) }
        for other in kept { press(other, true) }
    }

    func close() {
        lock.lock(); defer { lock.unlock() }
        release()
        closed = true
    }

    func release() {
        lock.lock(); defer { lock.unlock() }
        repeater?.cancel(); repeater = nil
        for button in buttons { click(button, false) }
        for key in keys.filter({ modifiers[$0] == nil }) + keys.filter({ modifiers[$0] != nil }) { press(key, false) }
    }
}
