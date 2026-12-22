import AppKit
import SwiftUI

final class Delegate: NSObject, NSApplicationDelegate {
    var model: Model?
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let model, model.server.running else { return .terminateNow }
        let leaving = NSAppleEventManager.shared().currentAppleEvent?.attributeDescriptor(forKeyword: AEKeyword(kAEQuitReason)) != nil
        if model.connected, !leaving {
            let alert = NSAlert()
            alert.messageText = "Disconnect remote access and quit?"
            alert.informativeText = "Another device is using this Mac right now. Quitting disconnects it and locks the screen. Remote access won't be available until you open RD Web again."
            alert.addButton(withTitle: "Cancel")
            alert.addButton(withTitle: "Disconnect and Quit").hasDestructiveAction = true
            NSApp.activate(ignoringOtherApps: true)
            if alert.runModal() == .alertFirstButtonReturn { return .terminateCancel }
        }
        model.server.stop { DispatchQueue.main.async { sender.reply(toApplicationShouldTerminate: true) } }
        return .terminateLater
    }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool { true }
}

struct HostApp: App {
    @NSApplicationDelegateAdaptor(Delegate.self) var delegate
    @StateObject private var model = Model()
    var body: some Scene {
        Window("RD Web", id: "main") { MainView(model: model).onAppear { delegate.model = model } }
            .defaultSize(width: 800, height: 600)
            .windowResizability(.contentMinSize)
            .commands {
                CommandGroup(replacing: .help) {
                    Button("View Log") { NSWorkspace.shared.open(model.folders.log) }
                    Button("Open Source Software") { openLicenses() }
                }
            }
        MenuBarExtra { MenuContent(model: model) } label: {
            Image(systemName: model.phase.menuSymbol).accessibilityLabel("RD Web, " + model.phase.title)
        }
    }
}

@main enum Main {
    static func main() {
        signal(SIGPIPE, SIG_IGN)
        let args = CommandLine.arguments
        if args.contains("--verify-password") { exit(verifyPassword(FileHandle.standardInput.readData(ofLength: 513)) ? 0 : 1) }
        if let i = args.firstIndex(of: "--recover-lock"), i + 1 < args.count { exit(Console.recover(args[i + 1])) }
        if let i = args.firstIndex(of: "--watch"), i + 2 < args.count, let parent = pid_t(args[i + 1]) {
            exit(Watchdog.run(parent) { _ = Console.recover(args[i + 2]) })
        }
        if let i = args.firstIndex(of: "--check-sound"), i + 1 < args.count {
            let sound = SystemSound(), meter = SoundMeter(), failed = DispatchSemaphore(value: 0)
            sound.start(rate: 24000, sink: meter.add, failed: { failed.signal() })
            let bad = failed.wait(timeout: .now() + 3) == .success
            sound.stop()
            try? (bad ? "failed" : meter.summary).write(toFile: args[i + 1], atomically: true, encoding: .utf8)
            exit(0)
        }
        HostApp.main()
    }
}
