import CoreAudio
import Foundation
@preconcurrency import ScreenCaptureKit

protocol SoundSource: AnyObject {
    func start(rate: Int, sink: @escaping (Data) -> Void, failed: @escaping () -> Void)
    func stop()
}

final class SoundMeter {
    private let lock = NSLock()
    private var count = 0, peak = 0
    func add(_ data: Data) {
        let top = data.withUnsafeBytes { $0.bindMemory(to: Int16.self).reduce(0) { max($0, abs(Int($1))) } }
        lock.lock(); count += 1; peak = max(peak, top); lock.unlock()
    }
    var summary: String { lock.lock(); defer { lock.unlock() }; return "packets=\(count) peak=\(peak)" }
}

final class SystemSound: NSObject, SoundSource, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    private let queue = DispatchQueue(label: "rd-web.sound", qos: .userInteractive)
    private var stream: SCStream?, turn = 0
    private var sink: ((Data) -> Void)?, failed: (() -> Void)?
    private var pending = Data(), packet = 0

    func start(rate: Int, sink: @escaping (Data) -> Void, failed: @escaping () -> Void) {
        queue.async { [self] in
            halt()
            turn += 1
            let mine = turn
            self.sink = sink; self.failed = failed
            packet = rate / 50 * 4
            Task {
                do {
                    let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
                    guard let display = content.displays.first else { throw HostError("No active display.") }
                    let config = SCStreamConfiguration()
                    config.capturesAudio = true
                    config.sampleRate = rate
                    config.channelCount = 2
                    config.width = 2; config.height = 2
                    config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
                    let made = SCStream(filter: SCContentFilter(display: display, excludingWindows: []), configuration: config, delegate: self)
                    try made.addStreamOutput(self, type: .audio, sampleHandlerQueue: queue)
                    try await made.startCapture()
                    queue.async { [self] in
                        if turn == mine { stream = made } else { Task { try? await made.stopCapture() } }
                    }
                } catch { queue.async { [self] in if turn == mine { fail() } } }
            }
        }
    }

    func stop() { queue.sync { turn += 1; halt() } }

    private func halt() {
        if let old = stream { Task { try? await old.stopCapture() } }
        stream = nil; sink = nil; failed = nil; pending = Data()
    }
    private func fail() { let tell = failed; halt(); tell?() }

    func stream(_ stream: SCStream, didStopWithError error: Error) { queue.async { [self] in if stream === self.stream { fail() } } }

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, let sink, let format = sample.formatDescription?.audioStreamBasicDescription, format.mFormatFlags & kAudioFormatFlagIsFloat != 0 else { return }
        try? sample.withAudioBufferList { list, _ in pending.append(SystemSound.mix(list, frames: sample.numSamples)) }
        while pending.count >= packet {
            sink(Data(pending.prefix(packet)))
            pending = Data(pending.dropFirst(packet))
        }
    }

    static func mix(_ list: UnsafeMutableAudioBufferListPointer, frames: Int) -> Data {
        var out = [Int16](repeating: 0, count: frames * 2)
        guard let first = list.first else { return Data() }
        for side in 0..<2 {
            let buffer = list.count > 1 ? list[side] : first
            let step = Int(buffer.mNumberChannels), offset = list.count > 1 ? 0 : min(side, step - 1)
            guard step > 0, let data = buffer.mData?.assumingMemoryBound(to: Float32.self) else { continue }
            for i in 0..<min(frames, Int(buffer.mDataByteSize) / 4 / step) { out[i * 2 + side] = Int16(max(-1, min(1, data[i * step + offset])) * 32767) }
        }
        return out.withUnsafeBytes { Data($0) }
    }
}

final class Speaker {
    private let marker: URL
    init(_ runtime: URL) { marker = runtime.appendingPathComponent("muted-output") }

    private static func address(_ selector: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress {
        AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
    }
    private static func number(_ object: AudioObjectID, _ at: AudioObjectPropertyAddress) -> UInt32? {
        var at = at, value: UInt32 = 0, size = UInt32(4)
        return AudioObjectGetPropertyData(object, &at, 0, nil, &size, &value) == noErr ? value : nil
    }
    private static func name(_ device: AudioObjectID) -> String? {
        var at = address(kAudioDevicePropertyDeviceUID), value: Unmanaged<CFString>?, size = UInt32(MemoryLayout<CFString?>.size)
        return AudioObjectGetPropertyData(device, &at, 0, nil, &size, &value) == noErr ? value?.takeRetainedValue() as String? : nil
    }
    private static func all() -> [AudioObjectID] {
        var at = address(kAudioHardwarePropertyDevices), size: UInt32 = 0
        let system = AudioObjectID(kAudioObjectSystemObject)
        guard AudioObjectGetPropertyDataSize(system, &at, 0, nil, &size) == noErr else { return [] }
        var ids = [AudioObjectID](repeating: 0, count: Int(size) / 4)
        return AudioObjectGetPropertyData(system, &at, 0, nil, &size, &ids) == noErr ? ids : []
    }
    private static func mute(_ device: AudioObjectID, _ on: Bool) -> Bool {
        var at = address(kAudioDevicePropertyMute, kAudioDevicePropertyScopeOutput), value: UInt32 = on ? 1 : 0
        return AudioObjectSetPropertyData(device, &at, 0, nil, 4, &value) == noErr
    }

    func mute() -> Bool {
        restore()
        guard let device = Speaker.number(AudioObjectID(kAudioObjectSystemObject), Speaker.address(kAudioHardwarePropertyDefaultOutputDevice)),
              let state = Speaker.number(device, Speaker.address(kAudioDevicePropertyMute, kAudioDevicePropertyScopeOutput)), let name = Speaker.name(device) else { return false }
        if state == 1 { return true }
        guard (try? Data(name.utf8).write(to: marker, options: .atomic)) != nil else { return false }
        if Speaker.mute(device, true) { return true }
        restore()
        return false
    }

    func restore() {
        guard let name = try? String(contentsOf: marker, encoding: .utf8) else { return }
        if let device = Speaker.all().first(where: { Speaker.name($0) == name }), Speaker.mute(device, false) { try? FileManager.default.removeItem(at: marker) }
    }
}
