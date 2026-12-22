import AppKit

final class Clipboard {
    typealias Reply = ([String: Any], Data) -> Void
    private let board: NSPasteboard, input: Input, login: LoginSession
    private let queue = DispatchQueue(label: "rd-web.clipboard", qos: .userInitiated)
    private let lock = NSLock()
    private var closed = false, busy = false, own = -1, ownFiles = false, handled = -1
    private var copied: (epoch: Int, count: Int)?, image: (epoch: Int, count: Int)?

    static let files = "x-special/gnome-copied-files"
    private static let failed = "transfer-failed"

    init(board: NSPasteboard = .general, input: Input, login: LoginSession) { self.board = board; self.input = input; self.login = login }

    private func locked<T>(_ work: () -> T) -> T { lock.lock(); defer { lock.unlock() }; return work() }

    static var allowed: Bool {
        if #available(macOS 15.4, *) { return NSPasteboard.general.accessBehavior == .alwaysAllow }
        return true
    }
    static func ask() { DispatchQueue.global().async { _ = NSPasteboard.general.string(forType: .string) } }

    func close() {
        let (count, files) = locked { () -> (Int, Bool) in closed = true; return (own, ownFiles) }
        if files { queue.async { [board] in if board.changeCount == count { board.clearContents() } } }
    }

    func run(_ request: [String: Any], _ data: Data, _ reply: @escaping Reply) {
        do {
            guard waitUntil(1, { !locked { busy } }) else { throw HostError("copy-busy") }
            try usable()
            switch request["op"] as? String {
            case "check": reply([:], Data())
            case "put":
                try put(request, data)
                reply([:], Data())
            case "fetch":
                let before = board.changeCount, copy = request["copy"] as? Bool == true
                if copy { input.shortcut(8) }
                locked { busy = true }
                queue.async { [self] in
                    var answer: [String: Any], body = Data()
                    do { (answer, body) = try fetch(request, copy ? before : nil); try usable() } catch { answer = ["error": error.localizedDescription]; body = Data() }
                    let count = board.changeCount
                    if locked({ busy = false; handled = count; return !closed }) { reply(answer, body) }
                }
            default: throw HostError(Clipboard.failed)
            }
        } catch { reply(["error": error.localizedDescription], Data()) }
    }

    private func usable() throws {
        if locked({ closed }) { throw HostError("session-ended") }
        if login.locked { throw HostError("locked") }
    }

    private func fetch(_ request: [String: Any], _ before: Int?) throws -> ([String: Any], Data) {
        if let before {
            guard waitUntil(0.8, { board.changeCount != before }) else {
                if request["interrupt"] as? Bool == true { input.shortcut(8, control: true); return (["mime": ""], Data()) }
                throw HostError(Clipboard.failed)
            }
            var last = -1
            _ = waitUntil(0.5) { let now = board.changeCount; defer { last = now }; return now == last && board.types?.isEmpty == false }
        }
        let types = Set(board.types ?? []), kinds = request["kinds"] as? [String] ?? []
        let jpeg = NSPasteboard.PasteboardType("public.jpeg")
        let kind = types.contains(.fileURL) ? "files" : types.contains(.string) ? "text/plain"
            : !types.isDisjoint(with: [.png, .tiff, jpeg]) ? "image/png" : ""
        guard kinds.contains(kind) else { throw HostError(Clipboard.failed) }
        var mime = kind, data: Data?
        switch kind {
        case "files":
            let urls = board.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [NSURL] ?? []
            let paths = urls.compactMap { $0.filePathURL }.map { url -> String in
                guard let real = realpath(url.deletingLastPathComponent().path, nil) else { return url.absoluteString }
                defer { free(real) }
                return URL(fileURLWithPath: String(cString: real)).appendingPathComponent(url.lastPathComponent).absoluteString
            }
            mime = Clipboard.files
            data = paths.isEmpty ? nil : Data((["copy"] + paths).joined(separator: "\n").utf8)
        case "image/png": (mime, data) = picture()
        default:
            if request["rich"] as? Bool == true, let html = board.data(forType: .html), !html.isEmpty { mime = "text/html"; data = html }
            else { data = board.string(forType: .string).map { Data($0.utf8) } }
        }
        guard let data, !data.isEmpty else {
            throw HostError(Clipboard.allowed ? Clipboard.failed : "paste-permission")
        }
        guard data.count <= 16 << 20 else { throw HostError(Clipboard.failed) }
        return (["mime": mime], data)
    }

    private func picture() -> (String, Data?) {
        if let data = board.data(forType: .png) { return ("image/png", data) }
        if let data = board.data(forType: NSPasteboard.PasteboardType("public.jpeg")) { return ("image/jpeg", data) }
        return ("image/png", board.data(forType: .tiff).flatMap { NSBitmapImageRep(data: $0) }?.representation(using: .png, properties: [:]))
    }

    private func put(_ request: [String: Any], _ data: Data) throws {
        let paths = request["files"] as? [String] ?? []
        var at = data.startIndex, written: Bool
        let item = NSPasteboardItem()
        for part in request["parts"] as? [[Any]] ?? [] {
            guard part.count == 2, let type = part[0] as? String, let size = part[1] as? Int, size > 0, size <= data.endIndex - at else { throw HostError(Clipboard.failed) }
            item.setData(data[at..<at + size], forType: NSPasteboard.PasteboardType(type))
            at += size
        }
        guard !paths.isEmpty || !item.types.isEmpty else { throw HostError(Clipboard.failed) }
        board.clearContents()
        written = paths.isEmpty ? board.writeObjects([item]) : board.writeObjects(paths.map { NSURL(fileURLWithPath: $0) })
        locked { own = board.changeCount; ownFiles = !paths.isEmpty }
        guard written else { throw HostError(Clipboard.failed) }
        input.shortcut(9)
    }

    func watch(_ message: [String: Any], _ send: @escaping Reply) -> [String: Any] {
        func epoch(_ key: String) -> Int? { (message[key] as? Int).flatMap { (1..<1 << 31).contains($0) ? $0 : nil } }
        if locked({ busy }) { return [:] }
        let count = board.changeCount
        let (mine, done) = locked { (own == count, handled == count) }
        var result: [String: Any] = [:]
        if let now = epoch("pasteEpoch") {
            if let old = copied, old.epoch == now, old.count != count, !mine, !login.locked, board.types?.isEmpty == false { result["remoteCopy"] = now }
            copied = (now, count)
        }
        guard let now = epoch("imageEpoch") else { image = nil; return result }
        defer { image = (now, count) }
        guard let old = image, old.epoch == now, old.count != count, !mine, !done, !login.locked, Clipboard.allowed || board != .general else { return result }
        let types = Set(board.types ?? [])
        let secret = NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType")
        guard types.isDisjoint(with: [.fileURL, .string, secret]), !types.isDisjoint(with: [.png, .tiff, NSPasteboard.PasteboardType("public.jpeg")]) else { return result }
        locked { busy = true }
        queue.async { [self] in
            defer { locked { busy = false } }
            let (mime, data) = picture()
            guard let data, data.count <= 16 << 20, board.changeCount == count, (try? usable()) != nil else { return }
            send(["push": "image", "epoch": now, "mime": mime], data)
        }
        return result
    }
}
