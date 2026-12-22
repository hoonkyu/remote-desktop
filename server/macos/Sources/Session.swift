import Foundation

final class Wire {
    private let source: Int32, target: Int32
    private let writing = NSLock()
    init(read: Int32, write: Int32) { source = read; target = write }

    func readable(_ seconds: Double) -> Bool {
        var item = pollfd(fd: source, events: Int16(POLLIN), revents: 0)
        return poll(&item, 1, Int32(seconds * 1000)) > 0
    }

    private func bytes(_ count: Int) throws -> Data {
        var data = Data(count: count), done = 0
        while done < count {
            let n = data.withUnsafeMutableBytes { Darwin.read(source, $0.baseAddress! + done, count - done) }
            if n < 0 && errno == EINTR { continue }
            guard n > 0 else { throw HostError("The web server connection closed.") }
            done += n
        }
        return data
    }

    func receive() throws -> (message: [String: Any], data: Data) {
        let head = [UInt8](try bytes(8))
        func number(_ i: Int) -> Int { head[i..<i + 4].reduce(0) { $0 << 8 | Int($1) } }
        guard number(0) > 0, number(0) <= 262_144, number(4) <= 20 << 20,
              let object = try JSONSerialization.jsonObject(with: bytes(number(0))) as? [String: Any] else { throw HostError("Invalid message") }
        return (object, try bytes(number(4)))
    }

    func send(_ meta: [String: Any], _ data: Data = Data()) throws {
        let raw = try JSONSerialization.data(withJSONObject: meta, options: [.sortedKeys, .withoutEscapingSlashes])
        var packet = Data()
        for size in [raw.count, data.count] { withUnsafeBytes(of: UInt32(size).bigEndian) { packet.append(contentsOf: $0) } }
        packet.append(raw); packet.append(data)
        writing.lock(); defer { writing.unlock() }
        var done = 0
        while done < packet.count {
            let n = packet.withUnsafeBytes { Darwin.write(target, $0.baseAddress! + done, packet.count - done) }
            if n < 0 && errno == EINTR { continue }
            guard n > 0 else { throw HostError("The web server connection closed.") }
            done += n
        }
    }
}

final class RemoteSession {
    private let screen: ScreenSource, input: Input, login: LoginSession
    private var generation = 1, quality = 75, sent = -1
    private var shared = false, checked = 0.0, warning = ""
    private var layout: KeyboardLayout?, awake: Awake?
    private var video: VideoStream?
    private var cursor = Data()
    private let clipboard: Clipboard, sound: SoundSource, speaker: Speaker?
    private var listening = 0, quiet = false, meter = SoundMeter()
    private let makeSite: () -> SiteGuard
    private var site: SiteGuard?
    private var wasLocked = false, coveredTimes = 0
    private(set) var notes: [String] = []
    private(set) var ended = false
    private(set) var locked = false

    init(screen: ScreenSource, input: Input, login: LoginSession, clipboard: Clipboard, sound: SoundSource, speaker: Speaker?, protected: Bool, site: @escaping () -> SiteGuard, prepare: Bool = true) throws {
        self.screen = screen; self.input = input; self.login = login
        self.clipboard = clipboard; self.sound = sound; self.speaker = speaker; makeSite = site
        try login.check()
        wasLocked = login.locked
        if prepare { awake = Awake(); layout = KeyboardLayout() }
        do { if protected { try protect() }; try screen.open(nil) } catch { finish(); throw error }
    }

    func finish() {
        guard !ended else { return }
        ended = true
        clipboard.close()
        input.close()
        stopSound()
        stopVideo()
        screen.close()
        if shared { locked = login.lock() }
        site?.finish(); site = nil
        if quiet { speaker?.restore(); note("speaker restored") }
        layout?.restore(); layout = nil; awake = nil
    }

    private func stopSound() {
        guard listening > 0 else { return }
        sound.stop()
        note("sound rate=\(listening) " + meter.summary)
        listening = 0; meter = SoundMeter()
    }

    func side(_ message: [String: Any], _ data: Data, _ wire: Wire) {
        guard shared, !ended else { return }
        if let request = message["clip"] as? [String: Any], let id = request["id"] as? Int {
            let reply: Clipboard.Reply = { try? wire.send($0.merging(["push": "clip", "id": id]) { $1 }, $1) }
            guard request["generation"] as? Int == generation else { return reply(["error": "screen-changed"], Data()) }
            clipboard.run(request, data, reply)
        }
        if let request = message["audio"] as? [String: Any] {
            let rate = request["on"] as? Bool != true ? 0 : request["rate"] as? Int == 48000 ? 48000 : 24000
            if rate != listening {
                stopSound()
                listening = rate
                if rate > 0 {
                    let meter = meter
                    sound.start(rate: rate, sink: { meter.add($0); try? wire.send(["push": "pcm"], $0) }, failed: { try? wire.send(["push": "audio-error"]) })
                }
            }
            let mute = request["quiet"] as? Bool == true
            if mute != quiet {
                quiet = mute
                if !mute { speaker?.restore(); note("speaker restored") } else if speaker?.mute() == true { note("speaker muted") } else { quiet = false; note("speaker has no mute"); try? wire.send(["push": "output-error"]) }
            }
        }
    }

    private func protect() throws {
        let began = ProcessInfo.processInfo.systemUptime, made = makeSite()
        try made.start()
        site = made
        screen.guarded = true
        note("protected after \(Int((ProcessInfo.processInfo.systemUptime - began) * 1000)) ms")
    }

    private func stopVideo(_ reason: String? = nil) {
        if let video { note(video.close()) }
        video = nil
        if let reason { note("video fallback: " + reason) }
    }
    private func note(_ text: String) { if notes.count < 50 { notes.append(text) } }

    private func updateVideo(_ message: [String: Any], _ result: inout [String: Any]) -> Still.Picture? {
        let options = message["videoSettings"] as? [String: Any] ?? [:]
        if message["fallback"] != nil {
            let known = ["error", "nodata", "failed"]
            stopVideo("browser " + (known.first { $0 == message["fallbackReason"] as? String } ?? "request"))
        }
        if message["offer"] != nil {
            stopVideo()
            do { video = try VideoStream(offer: message["offer"], address: message["local"], screen: screen, quality: quality, options: options) } catch {
                stopVideo(error.localizedDescription)
                result["rtc"] = ["fallback": true]
            }
        }
        guard let video else { return nil }
        if let failure = video.failure {
            stopVideo(failure)
            result["rtc"] = ["fallback": true]
            return nil
        }
        let (info, picture) = video.update(quality: quality, options: options)
        result["rtc"] = info
        return picture
    }

    private func addCursor(_ result: inout [String: Any]) {
        let at = screen.geometry
        guard let pointer = screen.pointer else { return }
        guard at.bounds.contains(pointer.at) else { result["cursor"] = NSNull(); return }
        var info: [String: Any] = ["x": Int((pointer.at.x - at.bounds.minX) * Double(at.width) / at.bounds.width),
                                   "y": Int((pointer.at.y - at.bounds.minY) * Double(at.height) / at.bounds.height)]
        if let drawn = pointer.drawn(on: at), drawn.pixels != cursor, let png = drawn.png() {
            cursor = drawn.pixels
            info["png"] = png.base64EncodedString()
            info["hot"] = drawn.hot
        }
        result["cursor"] = info
    }

    private func verify() throws {
        let now = ProcessInfo.processInfo.systemUptime
        guard now >= checked else { return }
        try login.check()
        let lockedNow = login.locked, unlocked = site != nil && wasLocked && !lockedNow
        wasLocked = lockedNow
        let covered = site != nil && !lockedNow && !unlocked && screen.covered
        coveredTimes = covered ? coveredTimes + 1 : 0
        if coveredTimes > 5 { throw HostError("Couldn't remove the curtain from the remote screen.") }
        if unlocked { note("capture reopened after unlock") } else if covered { note("capture reopened: curtain in picture") }
        if screen.stale || unlocked || covered {
            input.release()
            stopVideo()
            try screen.open(screen.geometry.name)
            generation += 1
        }
        checked = now + (site != nil && lockedNow ? 0.2 : 1)
    }

    private func edit(_ request: [String: Any]) -> [String: Any] {
        guard request["op"] as? String == "commit", let text = request["text"] as? String else { return ["error": "unsupported-request"] }
        if login.locked { return ["error": "locked"] }
        do { try input.type(text); return [:] } catch { return ["error": "type-failed"] }
    }

    func handle(_ message: [String: Any], _ wire: Wire) throws {
        try site?.check()
        try verify()
        if message["switch"] != nil, site == nil {
            input.release()
            stopVideo()
            try protect()
            try screen.open(screen.geometry.name)
            generation += 1
        }
        if message["releaseIdle"] != nil || message["background"] != nil {
            input.release()
            if message["background"] != nil { stopVideo() }
            return try wire.send([:])
        }
        var result: [String: Any] = [:]
        let current = message["generation"] as? Int == generation
        let events = message["events"] as? [[Any]] ?? []
        if current {
            if let value = message["quality"] as? Int { quality = max(30, min(92, value)) }
            try input.apply(events, screen.geometry)
            if let request = message["edit"] as? [String: Any] { result["edit"] = edit(request) }
        } else if message["edit"] != nil { result["edit"] = ["error": "screen-changed"] }
        if message["inputOnly"] != nil { return try wire.send(result) }
        if current, let name = message["display"] as? String, name != screen.geometry.name {
            input.release()
            stopVideo()
            if screen.displays.contains(name) { try screen.open(name) } else { warning = "single-display" }
            generation += 1
        }
        let waiting = shared && events.isEmpty && result.isEmpty
        let picture = shared ? updateVideo(message, &result) : nil
        addCursor(&result)
        if shared { result.merge(clipboard.watch(message) { try? wire.send($0, $1) }) { $1 } }
        if let video, video.active {
            result["video"] = true
            guard let picture else { return try wire.send(result) }
            result["still"] = picture.format
            result["generation"] = generation
            result["stillBase"] = picture.base ?? NSNull()
            result["stillRect"] = picture.rect ?? NSNull()
            result["stillParent"] = picture.parent ?? NSNull()
            return try wire.send(result, picture.data)
        }
        if waiting {
            for _ in 0..<10 where screen.sequence == sent && !wire.readable(0.004) {}
        }
        let sequence = screen.sequence
        let image = try screen.jpeg(quality), at = screen.geometry
        if !shared { try login.arm(); shared = true }
        sent = sequence
        try wire.send(result.merging([
            "size": [at.width, at.height], "generation": generation, "tiles": [[at.name, 0, 0, at.width, at.height, image.count]],
            "selected": at.name, "displays": screen.displays, "primary": screen.primary, "warning": warning,
            "dynamic": false, "density": 1, "modes": [String](),
        ]) { a, _ in a }, image)
        warning = ""
    }
}

func serveSessions(_ wire: Wire, open: (_ protected: Bool) throws -> RemoteSession) {
    var session: RemoteSession?, failure: String?
    defer { session?.finish() }
    while true {
        do {
            if let live = session, !live.ended, !wire.readable(10) {
                failure = "The web server isn't responding."
                live.finish()
            }
            let (message, data) = try wire.receive()
            if message["clip"] != nil || message["audio"] != nil {
                session?.side(message, data, wire)
            } else if message["open"] != nil {
                session?.finish(); session = nil; failure = nil
                do { session = try open(message["open"] as? String == "protected") } catch { failure = error.localizedDescription }
            } else if message["end"] != nil {
                session?.finish()
                try wire.send(["closed": true, "locked": session?.locked ?? false, "notes": session?.notes ?? []])
                session = nil
            } else if let live = session, !live.ended {
                do { try live.handle(message, wire) } catch {
                    failure = error.localizedDescription
                    live.finish()
                    try wire.send(["failed": failure!])
                }
            } else { try wire.send(["failed": failure ?? "No open session."]) }
        } catch { return }
    }
}
