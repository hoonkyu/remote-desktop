import AppKit
import CoreImage
import ScreenCaptureKit

struct Pointer {
    var at: CGPoint, hot: CGPoint, size: CGSize, image: CGImage

    func drawn(on screen: Geometry) -> (pixels: Data, png: () -> Data?, hot: [Int])? {
        guard screen.bounds.width > 0 else { return nil }
        let scale = Double(screen.width) / screen.bounds.width
        let w = Int((size.width * scale).rounded(.up)), h = Int((size.height * scale).rounded(.up))
        guard (1...512).contains(w), (1...512).contains(h),
              let c = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue), let data = c.data else { return nil }
        c.interpolationQuality = .high
        c.draw(image, in: CGRect(x: 0, y: 0, width: size.width * scale, height: size.height * scale).offsetBy(dx: 0, dy: Double(h) - size.height * scale))
        return (Data(bytes: data, count: w * h * 4), { c.makeImage().flatMap { NSBitmapImageRep(cgImage: $0).representation(using: .png, properties: [:]) } },
                [Int((hot.x * scale).rounded()), Int((hot.y * scale).rounded())])
    }
}

protocol ScreenSource: AnyObject {
    var pointer: Pointer? { get }

    var geometry: Geometry { get }
    var displays: [String] { get }
    var primary: String { get }
    func open(_ display: String?) throws
    var guarded: Bool { get set }
    var covered: Bool { get }
    var stale: Bool { get }
    var sequence: Int { get }
    func jpeg(_ quality: Int) throws -> Data
    var buffer: CVPixelBuffer? { get }
    var onFrame: (() -> Void)? { get set }
    func setRate(_ fps: Int)
    func close()
}

private final class Box<T>: @unchecked Sendable { var value: Result<T, Error>? }

func blocking<T>(_ seconds: Double, _ name: String, _ work: @escaping () async throws -> T) throws -> T {
    let box = Box<T>(), done = DispatchSemaphore(value: 0)
    let task = Task.detached {
        do { box.value = .success(try await work()) } catch { box.value = .failure(error) }
        done.signal()
    }
    guard done.wait(timeout: .now() + seconds) == .success, let value = box.value else {
        task.cancel()
        throw HostError("\(name) timed out.")
    }
    return try value.get()
}

final class DisplayCapture: NSObject, ScreenSource, SCStreamOutput, SCStreamDelegate {
    private let lock = NSLock()
    private var stream: SCStream?
    private var latest: CVPixelBuffer?
    private var frames = 0
    private var stopped = false
    private var id = CGDirectDisplayID(0)
    private var cache: (frame: Int, quality: Int, data: Data)?
    private let context = CIContext(options: [.cacheIntermediates: false])
    private let queue = DispatchQueue(label: "rd-web.capture", qos: .userInteractive)
    private(set) var geometry = Geometry()
    var guarded = false
    var covered: Bool { buffer.map(Curtain.shows) ?? false }
    private var separate = false
    var pointer: Pointer? {
        guard separate, let cursor = NSCursor.currentSystem, let at = CGEvent(source: nil)?.location else { return nil }
        let size = cursor.image.size, wide = Int(size.width * Double(geometry.width) / max(geometry.bounds.width, 1))
        let images = cursor.image.representations.sorted { $0.pixelsWide < $1.pixelsWide }
        guard let best = images.first(where: { $0.pixelsWide >= wide }) ?? images.last,
              let image = best.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return nil }
        return Pointer(at: at, hot: cursor.hotSpot, size: size, image: image)
    }
    private var rate = 30
    private var updating: Task<Void, Never>?
    private var following: Task<Void, Never>?
    private var listener: (() -> Void)?
    var onFrame: (() -> Void)? { get { locked { listener } } set { locked { listener = newValue } } }
    var buffer: CVPixelBuffer? { locked { latest } }

    private static func list() -> [(name: String, id: CGDirectDisplayID)] {
        var ids = [CGDirectDisplayID](repeating: 0, count: 16), count: UInt32 = 0
        guard CGGetActiveDisplayList(16, &ids, &count) == .success else { return [] }
        var outside = 0
        return ids.prefix(Int(count)).filter { CGDisplayMirrorsDisplay($0) == kCGNullDirectDisplay }.map { id in
            if CGDisplayIsBuiltin(id) != 0 { return ("Built-in Display", id) }
            outside += 1
            return ("Display \(outside)", id)
        }
    }
    var displays: [String] { DisplayCapture.list().map(\.name) }
    var primary: String { DisplayCapture.list().first { $0.id == CGMainDisplayID() }?.name ?? displays.first ?? "" }

    func open(_ display: String?) throws {
        close()
        let all = DisplayCapture.list()
        guard let target = all.first(where: { $0.name == display }) ?? all.first(where: { $0.id == CGMainDisplayID() }) ?? all.first else { throw HostError("No active display.") }
        let content = try blocking(5, "Display list") { try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false) }
        guard let source = content.displays.first(where: { $0.displayID == target.id }) else { throw HostError("Can't capture the display.") }
        let bounds = CGDisplayBounds(target.id)
        id = target.id
        let mode = CGDisplayCopyDisplayMode(target.id)
        let size = Geometry.fit(max(mode?.pixelWidth ?? 0, Int(bounds.width)), max(mode?.pixelHeight ?? 0, Int(bounds.height)))
        geometry = Geometry(name: target.name, bounds: bounds, width: size.width, height: size.height)
        separate = NSCursor.currentSystem != nil
        let config = configuration()
        let others = Curtain.others()
        let made = SCStream(filter: guarded ? try Curtain.hiding(content, source, showing: others) : SCContentFilter(display: source, excludingWindows: []), configuration: config, delegate: self)
        try made.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
        stream = made
        try blocking(5, "Screen capture") { try await made.startCapture() }
        guard waitUntil(4, { self.locked { self.latest != nil } }) else { throw HostError("Didn't receive the first frame.") }
        if guarded { following = follow(made, target.id, others) }
    }

    private func follow(_ stream: SCStream, _ display: CGDirectDisplayID, _ first: Set<CGWindowID>) -> Task<Void, Never> {
        Task.detached(priority: .userInitiated) {
            var shown = first, tries = 0
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(150))
                let others = Curtain.others()
                guard others != shown, !Console.screenLocked, !Task.isCancelled else { continue }
                do {
                    let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
                    guard let source = content.displays.first(where: { $0.displayID == display }) else { continue }
                    try await stream.updateContentFilter(Curtain.hiding(content, source, showing: others))
                    tries += 1
                    if tries >= 5 || others.isSubset(of: content.windows.map(\.windowID)) { shown = others; tries = 0 }
                } catch { try? await Task.sleep(for: .seconds(1)) }
            }
        }
    }

    func setRate(_ fps: Int) {
        guard fps != rate else { return }
        rate = fps
        guard let stream else { return }
        let config = configuration()
        let before = updating
        updating = Task { await before?.value; try? await stream.updateConfiguration(config) }
    }

    private func configuration() -> SCStreamConfiguration {
        let config = SCStreamConfiguration()
        config.width = geometry.width
        config.height = geometry.height
        config.pixelFormat = kCVPixelFormatType_32BGRA
        config.colorSpaceName = CGColorSpace.sRGB
        config.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(rate))
        config.queueDepth = 7
        config.showsCursor = !separate
        return config
    }

    private func locked<T>(_ work: () -> T) -> T { lock.lock(); defer { lock.unlock() }; return work() }

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, let buffer = sample.imageBuffer,
              let info = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
              let status = info.first?[.status] as? Int, SCFrameStatus(rawValue: status) == .complete else { return }
        let notify = locked { () -> (() -> Void)? in
            guard stream === self.stream else { return nil }
            latest = buffer; frames += 1
            return listener
        }
        notify?()
    }
    func stream(_ stream: SCStream, didStopWithError error: Error) {
        locked { if stream === self.stream { stopped = true } }
    }

    var stale: Bool { locked { stopped } || CGDisplayIsActive(id) == 0 || CGDisplayBounds(id) != geometry.bounds }
    var sequence: Int { locked { frames } }

    func jpeg(_ quality: Int) throws -> Data {
        let (buffer, frame) = locked { (latest, frames) }
        if let cache, cache.frame == frame, cache.quality == quality { return cache.data }
        guard let buffer, let data = context.jpegRepresentation(of: CIImage(cvPixelBuffer: buffer), colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!,
            options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: Double(quality) / 100]) else { throw HostError("Couldn't compress the screen image.") }
        cache = (frame, quality, data)
        return data
    }

    func close() {
        following?.cancel(); following = nil
        let old = stream
        locked { stream = nil; latest = nil; stopped = false }
        cache = nil
        if let old { _ = try? blocking(2, "Capture stop") { try await old.stopCapture() } }
    }
}
