import CoreImage
import Foundation
import ImageIO
import Peer
import UniformTypeIdentifiers
import VideoToolbox

private func now() -> Double { ProcessInfo.processInfo.systemUptime }

private func whole(_ value: Any?) -> Int? {
    guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(), !CFNumberIsFloatType(number) else { return nil }
    return number.intValue
}
private func flag(_ value: Any?) -> Bool? {
    guard let number = value as? NSNumber, CFGetTypeID(number) == CFBooleanGetTypeID() else { return nil }
    return number.boolValue
}

struct VideoPlan: Equatable {
    var nominal: Int, rate: Int, fps: Int, refine: Bool, network: Int, decode: Int

    init(width: Int, height: Int, quality: Int, options: [String: Any]) {
        func bounded(_ key: String, _ fallback: Int, _ high: Int) -> Int { whole(options[key]).map { max(0, min(high, $0)) } ?? fallback }
        func round(_ value: Double) -> Int { Int(value.rounded(.toNearestOrEven)) }
        var wanted = bounded("fps", 30, 60)
        if ![15, 30, 45, 60].contains(wanted) { wanted = 30 }
        var profile = options["profile"] as? String ?? ""
        if !["auto", "sharp", "balanced", "latency", "custom"].contains(profile) { profile = "sharp" }
        let manual = bounded("mbps", 0, 100)
        let pixels = Double(width * height)
        let factor = min(1, max(0, Double(wanted - 30) / 30))
        let anchors: [(Double, Double, Double)] = [(0, 0, 0), (1280 * 720, 5000, 8000), (1920 * 1080, 10000, 16000), (2560 * 1440, 18000, 28000), (3840 * 2160, 35000, 55000)]
        let upper = anchors.indices.dropFirst().first { pixels <= anchors[$0].0 } ?? anchors.count - 1
        let (x, a, b) = anchors[upper - 1], (y, c, d) = anchors[upper]
        let ratio = (pixels - x) / (y - x)
        var base = (a + (c - a) * ratio) * (1 - factor) + (b + (d - b) * ratio) * factor
        if wanted == 15 { base *= 0.75 }
        let sharp = profile == "sharp" || (profile == "auto" && wanted <= 30)
        if profile == "latency" { base *= 0.72 } else if profile == "balanced" { base *= 0.9 }
        nominal = manual > 0 ? manual * 1000 : min(100_000, max(1000, round(base * Double(quality) / 75)))
        let adapt = flag(options["adapt"]) != false
        network = adapt ? bounded("network", 0, 4) : 0
        decode = adapt ? bounded("decode", 0, 4) : 0
        let decline = (sharp ? [1, 1, 0.87, 0.72, 0.55] : [1, 0.86, 0.72, 0.58, 0.44])[network]
        rate = round(Double(nominal) * max(flag(options["floor"]) != false ? 0.65 : 0, decline))
        let step = min((sharp ? [1, 0.8, 0.65, 0.5, 0.35] : [1, 0.95, 0.85, 0.70, 0.5])[network], [1, 0.8, 0.6, 0.45, 0.3][decode])
        fps = max(10, round(Double(wanted) * step))
        refine = flag(options["refine"]) == true && network == 0
    }
}

struct VideoOffer {
    let sdp: String, mid: String, type: Int, rtx: Int, format: String

    init(_ offer: Any?) throws {
        guard let offer = offer as? String, offer.utf8.count <= 16000, !offer.contains("\0") else { throw HostError("Invalid video offer") }
        let lines = offer.split(whereSeparator: \.isNewline).map(String.init)
        guard lines.filter({ $0.hasPrefix("m=") }).count == 1, lines.contains(where: { $0.hasPrefix("m=video ") }), lines.contains("a=recvonly"),
              let mid = lines.first(where: { $0.hasPrefix("a=mid:") })?.dropFirst(6), !mid.isEmpty else { throw HostError("Exactly one receive-only video track is required.") }
        for line in lines where line.hasPrefix("a=rtpmap:") && line.uppercased().hasSuffix(" H264/90000") {
            guard let type = Int(line.dropFirst(9).prefix { $0.isNumber }), (96...127).contains(type),
                  let format = lines.first(where: { $0.hasPrefix("a=fmtp:\(type) ") && $0.contains("packetization-mode=1") && $0.contains("profile-level-id=42") }) else { continue }
            self.type = type
            self.format = String(format.drop { $0 != " " }.dropFirst())
            rtx = lines.compactMap { line -> Int? in
                let parts = line.split(separator: " ")
                guard parts.count == 2, parts[0].hasPrefix("a=fmtp:"), parts[1].split(separator: ";").contains("apt=\(type)") else { return nil }
                return Int(parts[0].dropFirst(7))
            }.first ?? 0
            self.mid = String(mid)
            sdp = lines.filter { line in !["a=candidate:", "a=remote-candidates:", "a=end-of-candidates"].contains { line.lowercased().hasPrefix($0) } }.joined(separator: "\r\n") + "\r\n"
            return
        }
        throw HostError("The browser doesn't support H.264.")
    }
}

final class Encoder {
    private var session: VTCompressionSession?
    private let done: (Data, Double, Double) -> Void
    private var applied = (rate: 0, fps: 0, sharp: false)

    init(width: Int, height: Int, done: @escaping (Data, Double, Double) -> Void) throws {
        self.done = done
        let hardware = [kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder: true] as CFDictionary
        guard VTCompressionSessionCreate(allocator: nil, width: Int32(width + width % 2), height: Int32(height + height % 2), codecType: kCMVideoCodecType_H264,
                                         encoderSpecification: hardware, imageBufferAttributes: nil, compressedDataAllocator: nil, outputCallback: nil, refcon: nil,
                                         compressionSessionOut: &session) == noErr, let session else { throw HostError("Couldn't open the H.264 encoder.") }
        let options: [CFString: Any] = [
            kVTCompressionPropertyKey_RealTime: false, kVTCompressionPropertyKey_AllowFrameReordering: false,
            kVTCompressionPropertyKey_ProfileLevel: kVTProfileLevel_H264_ConstrainedBaseline_AutoLevel,
            kVTCompressionPropertyKey_MaxKeyFrameInterval: 600, kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration: 10,
            kVTCompressionPropertyKey_ColorPrimaries: kCVImageBufferColorPrimaries_ITU_R_709_2,
            kVTCompressionPropertyKey_TransferFunction: kCVImageBufferTransferFunction_ITU_R_709_2,
            kVTCompressionPropertyKey_YCbCrMatrix: kCVImageBufferYCbCrMatrix_ITU_R_709_2,
        ]
        for (key, value) in options where VTSessionSetProperty(session, key: key, value: value as CFTypeRef) != noErr { throw HostError("H.264 setup failed: \(key)") }
        VTCompressionSessionPrepareToEncodeFrames(session)
    }
    deinit { if let session { VTCompressionSessionInvalidate(session) } }

    func set(rate: Int, fps: Int, sharp: Bool) {
        guard let session, applied != (rate, fps, sharp) else { return }
        applied = (rate, fps, sharp)
        VTSessionSetProperty(session, key: kVTCompressionPropertyKey_MaxAllowedFrameQP, value: (sharp ? 26 : 51) as CFNumber)
        VTSessionSetProperty(session, key: kVTCompressionPropertyKey_AverageBitRate, value: rate * 700 as CFNumber)
        VTSessionSetProperty(session, key: kVTCompressionPropertyKey_DataRateLimits, value: [rate * 125, 1] as CFArray)
        VTSessionSetProperty(session, key: kVTCompressionPropertyKey_ExpectedFrameRate, value: fps as CFNumber)
    }

    func encode(_ buffer: CVPixelBuffer, at seconds: Double, key: Bool) -> Bool {
        guard let session else { return false }
        let began = now(), done = done
        let options = key ? [kVTEncodeFrameOptionKey_ForceKeyFrame: true] as CFDictionary : nil
        return VTCompressionSessionEncodeFrame(session, imageBuffer: buffer, presentationTimeStamp: CMTime(seconds: seconds, preferredTimescale: 90000),
                                               duration: .invalid, frameProperties: options, infoFlagsOut: nil) { status, _, sample in
            let data = status == noErr ? sample.flatMap(Encoder.bytes) : nil
            done(data ?? Data(), seconds, (now() - began) * 1000)
        } == noErr
    }

    private static func bytes(_ sample: CMSampleBuffer) -> Data? {
        guard let block = sample.dataBuffer, let format = sample.formatDescription else { return nil }
        var data = Data()
        let info = (CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false) as? [[CFString: Any]])?.first
        if info?[kCMSampleAttachmentKey_NotSync] as? Bool != true {
            for i in 0..<2 {
                var pointer: UnsafePointer<UInt8>?, size = 0
                guard CMVideoFormatDescriptionGetH264ParameterSetAtIndex(format, parameterSetIndex: i, parameterSetPointerOut: &pointer, parameterSetSizeOut: &size, parameterSetCountOut: nil, nalUnitHeaderLengthOut: nil) == noErr, let pointer else { return nil }
                withUnsafeBytes(of: UInt32(size).bigEndian) { data.append(contentsOf: $0) }
                data.append(pointer, count: size)
            }
        }
        let start = data.count, size = CMBlockBufferGetDataLength(block)
        data.count += size
        guard data.withUnsafeMutableBytes({ CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: size, destination: $0.baseAddress! + start) }) == noErr else { return nil }
        return data
    }
}

final class Still {
    struct Picture { let data: Data, format: String, base: Int?, rect: [Int]?, parent: Int? }
    private struct Pixels { let base: Int, width: Int, height: Int, bytes: Data }
    private final class Job: @unchecked Sendable { let lock = NSLock(); var result: (Picture?, Pixels)?; }

    private var reference: Pixels?
    private var job: (sequence: Int, work: Job)?
    private var finished = -1, tries = 0, sentAt = 0.0
    private var base: Int?
    private(set) var status = "waiting"
    var confirmed: Int? { status == "sent" ? base : nil }
    private static let queue = DispatchQueue(label: "rd-web.still", qos: .userInitiated)

    func poll(_ buffer: CVPixelBuffer?, sequence: Int, quiet: Double, ack: Int?, rate: Int) -> Picture? {
        if finished != sequence { status = "waiting" }
        if let current = job {
            current.work.lock.lock()
            let result = current.work.result
            current.work.lock.unlock()
            guard let (picture, pixels) = result else { return nil }
            job = nil
            guard current.sequence == sequence else { return nil }
            finished = sequence
            guard let picture else { status = "budget"; return nil }
            status = "sent"; sentAt = now(); base = picture.base
            reference = picture.base == nil ? nil : pixels
            return picture
        }
        guard let buffer, quiet >= 0.65 else { return nil }
        if finished == sequence {
            guard status == "sent", let base, ack != base, tries < 2, now() - sentAt > 1 else { return nil }
            tries += 1
        } else { tries = 0 }
        let work = Job(), old = reference?.base == ack ? reference : nil
        let budget = min(CVPixelBufferGetWidth(buffer) * CVPixelBufferGetHeight(buffer) > 2560 * 1440 ? 3_200_000 : 2_000_000, rate * 90)
        status = "encoding"
        job = (sequence, work)
        Still.queue.async {
            let pixels = Still.copy(buffer, sequence)
            let picture = Still.encode(pixels, old, budget)
            work.lock.lock(); work.result = (picture, pixels); work.lock.unlock()
        }
        return nil
    }

    private static func copy(_ buffer: CVPixelBuffer, _ base: Int) -> Pixels {
        CVPixelBufferLockBaseAddress(buffer, .readOnly); defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        let w = CVPixelBufferGetWidth(buffer), h = CVPixelBufferGetHeight(buffer), stride = CVPixelBufferGetBytesPerRow(buffer)
        var bytes = Data(count: w * h * 4)
        let source = CVPixelBufferGetBaseAddress(buffer)!
        bytes.withUnsafeMutableBytes { target in for y in 0..<h { memcpy(target.baseAddress! + y * w * 4, source + y * stride, w * 4) } }
        return Pixels(base: base, width: w, height: h, bytes: bytes)
    }

    private static func difference(_ a: Pixels, _ b: Pixels) -> [Int] {
        let w = a.width, h = a.height
        return a.bytes.withUnsafeBytes { a in b.bytes.withUnsafeBytes { b in
            let p = a.bindMemory(to: UInt32.self).baseAddress!, q = b.bindMemory(to: UInt32.self).baseAddress!
            func same(_ y: Int) -> Bool { memcmp(p + y * w, q + y * w, w * 4) == 0 }
            guard let top = (0..<h).first(where: { !same($0) }), let bottom = (0..<h).last(where: { !same($0) }) else { return [0, 0, 1, 1] }
            var left = w, right = 0
            for y in top...bottom where !same(y) {
                let row = p + y * w, old = q + y * w
                var x = 0
                while x < left && row[x] == old[x] { x += 1 }
                left = min(left, x)
                x = w - 1
                while x >= right && row[x] == old[x] { x -= 1 }
                right = max(right, x + 1)
            }
            return [left, top, right, bottom + 1]
        } }
    }

    private static func encode(_ pixels: Pixels, _ old: Pixels?, _ budget: Int) -> Picture? {
        guard let provider = CGDataProvider(data: pixels.bytes as CFData), let space = CGColorSpace(name: CGColorSpace.sRGB),
              let image = CGImage(width: pixels.width, height: pixels.height, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: pixels.width * 4, space: space,
                                  bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue),
                                  provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent) else { return nil }
        if let old, old.width == pixels.width, old.height == pixels.height {
            let r = difference(pixels, old), area = (r[2] - r[0]) * (r[3] - r[1])
            if area * 4 < pixels.width * pixels.height * 3, let part = image.cropping(to: CGRect(x: r[0], y: r[1], width: r[2] - r[0], height: r[3] - r[1])),
               let data = write(part, .png), data.count <= budget { return Picture(data: data, format: "png", base: pixels.base, rect: r, parent: old.base) }
        }
        if let data = write(image, .png), data.count <= budget { return Picture(data: data, format: "png", base: pixels.base, rect: nil, parent: nil) }
        if let data = write(image, .jpeg), data.count <= budget { return Picture(data: data, format: "jpeg", base: nil, rect: nil, parent: nil) }
        return nil
    }

    private static func write(_ image: CGImage, _ type: UTType) -> Data? {
        let data = NSMutableData()
        guard let target = CGImageDestinationCreateWithData(data, type.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(target, image, [kCGImageDestinationLossyCompressionQuality: 0.94] as CFDictionary)
        return CGImageDestinationFinalize(target) ? data as Data : nil
    }
}

final class VideoStream {
    private let screen: ScreenSource, peer: OpaquePointer, geometry: Geometry
    private var encoder: Encoder!
    private let queue = DispatchQueue(label: "rd-web.video", qos: .userInteractive)
    private let began = now()
    private var timer: DispatchSourceTimer?
    private var plan: VideoPlan
    private var inFlight = 0, sequence = -1, repeats = 0, next = 0.0, changed = now(), last = 0.0
    private var frames = 0, bytes = 0, full = 0, stills = 0, slowest = 0, times: [Double] = []
    private var started = false, broken: String?, closed = false
    private var answered = false
    private let still = Still()

    init(offer: Any?, address: Any?, screen: ScreenSource, quality: Int, options: [String: Any]) throws {
        let offer = try VideoOffer(offer), geometry = screen.geometry
        guard let address = address as? String, (geometry.width + geometry.width % 2) * (geometry.height + geometry.height % 2) <= 4096 * 2160 else { throw HostError("Size too large to send as video") }
        self.screen = screen; self.geometry = geometry
        plan = VideoPlan(width: geometry.width, height: geometry.height, quality: quality, options: options)
        guard let peer = rd_peer_create(offer.sdp, address, offer.mid, Int32(offer.type), Int32(offer.rtx), offer.format) else { throw HostError("Couldn't create the video connection.") }
        self.peer = peer
        do {
            encoder = try Encoder(width: geometry.width, height: geometry.height) { [weak self] data, at, ms in
                self?.queue.async { self?.deliver(data, at, ms) }
            }
        } catch { rd_peer_destroy(peer); throw error }
        encoder.set(rate: plan.rate, fps: plan.fps, sharp: plan.network == 0)
        screen.setRate(plan.fps)
        screen.onFrame = { [weak self] in self?.queue.async { self?.tick() } }
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now(), repeating: 0.02, leeway: .milliseconds(2))
        timer.setEventHandler { [weak self] in self?.tick() }
        self.timer = timer
        timer.resume()
    }

    private func tick() {
        guard !closed, broken == nil else { return }
        let time = now(), state = rd_peer_state(peer)
        if state == RD_PEER_FAILED { broken = "The video connection was lost."; return }
        guard state == RD_PEER_CONNECTED else {
            if time - began > 6 { broken = "The video connection timed out." }
            return
        }
        let key = rd_peer_take_keyframe_request(peer) != 0
        if key { keyWanted = true }
        let current = screen.sequence
        if current != sequence { changed = time; repeats = 0 }
        let again = repeats < 3 && time - last > 0.1
        guard current != sequence || keyWanted || again, time >= next - 0.002, let buffer = screen.buffer else { return }
        guard inFlight < 3 else { full += 1; return }
        if current == sequence { repeats += 1 }
        sequence = current
        next = max(next + 1 / Double(plan.fps), time + 0.5 / Double(plan.fps))
        last = time
        if encoder.encode(buffer, at: time - began, key: keyWanted || !started) {
            inFlight += 1; started = true; keyWanted = false
        } else { broken = "H.264 compression failed." }
    }
    private var keyWanted = false

    private func deliver(_ data: Data, _ at: Double, _ ms: Double) {
        inFlight -= 1
        guard !closed, !data.isEmpty else { return }
        let sent = data.withUnsafeBytes { rd_peer_send(peer, $0.bindMemory(to: UInt8.self).baseAddress!, Int32(data.count), at) }
        guard sent != 0 else { broken = "Couldn't send video."; return }
        frames += 1; bytes += data.count
        times.append(ms)
        if times.count > 120 { times.removeFirst(60) }
    }

    var active: Bool { queue.sync { started } }
    var failure: String? { queue.sync { broken } }

    func update(quality: Int, options: [String: Any]) -> (info: [String: Any], picture: Still.Picture?) {
        queue.sync {
            let new = VideoPlan(width: geometry.width, height: geometry.height, quality: quality, options: options)
            if new.fps != plan.fps { screen.setRate(new.fps) }
            plan = new
            encoder.set(rate: new.rate, fps: new.fps, sharp: new.network == 0)
            slowest = max(slowest, new.network)
            let recent = times.suffix(30).sorted()
            var info: [String: Any] = [
                "encoder": "videotoolbox", "kbps": new.rate, "fps": new.fps, "baseKbps": new.nominal, "network": new.network, "decode": new.decode,
                "skipDuplicates": false, "tileProbe": false, "frameWake": true, "captureFormat": "BGRA · ScreenCaptureKit",
                "stillStatus": new.network > 0 ? "network" : "off",
            ]
            if !recent.isEmpty {
                info["encodeMs"] = (recent.reduce(0, +) / Double(recent.count) * 10).rounded() / 10
                info["encodeP95Ms"] = (recent[(95 * recent.count - 1) / 100] * 10).rounded() / 10
            }
            if !answered {
                var text = [CChar](repeating: 0, count: 16384)
                if rd_peer_answer(peer, &text, Int32(text.count)) > 0 { info["answer"] = String(cString: text); answered = true }
            }
            if started && now() - last > 0.5 { info["idle"] = true }
            var picture: Still.Picture?
            if new.refine && started {
                let fresh = screen.sequence == sequence
                picture = still.poll(fresh ? screen.buffer : nil, sequence: screen.sequence, quiet: fresh ? now() - changed : 0, ack: whole(options["stillBase"]), rate: new.rate)
                if picture != nil { stills += 1 }
                info["stillStatus"] = still.status
                if let base = still.confirmed { info["confirmedBase"] = base }
            }
            return (info, picture)
        }
    }

    func close() -> String {
        screen.onFrame = nil
        let line = queue.sync { () -> String in
            closed = true
            timer?.cancel(); timer = nil
            let sorted = times.sorted(), seconds = now() - began
            return String(format: "video %dx%d fps=%d target-kbps=%d seconds=%.1f frames=%d kbps=%d encode-ms p50=%.1f p95=%.1f queue-full=%d stills=%d network-worst=%d", geometry.width, geometry.height, plan.fps, plan.rate, seconds, frames,
                          Int(Double(bytes) * 8 / 1000 / max(seconds, 0.1)), sorted.isEmpty ? 0 : sorted[sorted.count / 2], sorted.isEmpty ? 0 : sorted[(95 * sorted.count - 1) / 100], full, stills, slowest)
        }
        screen.setRate(30)
        encoder = nil
        queue.sync { rd_peer_destroy(peer) }
        return line
    }
}
