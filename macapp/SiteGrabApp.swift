import AppKit
import Darwin
import WebKit

private let appDisplayName = "SiteGrab"
private let pythonLink = "https://www.python.org/downloads/macos/"

private extension NSToolbarItem.Identifier {
    static let startItem = NSToolbarItem.Identifier("SiteGrabStart")
    static let stopItem = NSToolbarItem.Identifier("SiteGrabStop")
}

private enum Phase {
    case stopped
    case starting
    case running
    case stopping
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, NSToolbarDelegate,
                        WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var toolbar: NSToolbar!
    private var startButton: NSButton?
    private var stopButton: NSButton?

    private var phase: Phase = .stopped
    private var process: Process?
    private var stdoutPipe: Pipe?
    private var stderrPipe: Pipe?
    private var serverURL: URL?
    private var stdoutText = ""
    private var stderrText = ""
    private var interfaceFound = false
    private let ioQueue = DispatchQueue(label: "sitegrab.app.io")

    private var startTimer: DispatchWorkItem?
    private var stopTimer: DispatchWorkItem?
    private var quitPending = false
    private var startupTimedOut = false

    private var resourcesURL: URL {
        if let resources = Bundle.main.resourceURL {
            return resources
        }
        return Bundle.main.bundleURL.appendingPathComponent("Contents/Resources")
    }

    private var helperRootURL: URL {
        resourcesURL.appendingPathComponent("app")
    }

    private var launcherURL: URL {
        helperRootURL.appendingPathComponent("bin/sitegrab")
    }

    // MARK: - App lifecycle

    func applicationDidFinishLaunching(_ notification: Notification) {
        if let icon = NSImage(contentsOf: resourcesURL.appendingPathComponent("AppIcon.icns")) {
            NSApp.applicationIconImage = icon
        }
        buildMenu()
        buildWindow()
        window.makeKeyAndOrderFront(nil)
        if #available(macOS 14.0, *) {
            NSApp.activate()
        } else {
            NSApp.activate(ignoringOtherApps: true)
        }
        startService()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }

    func applicationShouldHandleReopen(_ sender: NSApplication,
                                       hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            window.makeKeyAndOrderFront(nil)
        }
        return true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if let task = process, task.isRunning {
            if !quitPending {
                quitPending = true
                startTimer?.cancel()
                startTimer = nil
                phase = .stopping
                updateControls()
                task.terminate()
                scheduleForceKill(for: task)
                DispatchQueue.main.asyncAfter(deadline: .now() + 5.0) { [weak self] in
                    guard let self = self, self.quitPending else { return }
                    if let running = self.process, running.isRunning {
                        self.killProcessTree(running)
                    }
                    self.quitPending = false
                    self.finishTermination()
                }
            }
            return .terminateLater
        }
        return .terminateNow
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let task = process, task.isRunning {
            task.terminate()
        }
    }

    private func finishTermination() {
        process = nil
        stdoutPipe = nil
        stderrPipe = nil
        NSApp.reply(toApplicationShouldTerminate: true)
    }

    // MARK: - Menu and window

    private func buildMenu() {
        let mainMenu = NSMenu()

        let appItem = NSMenuItem()
        mainMenu.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About \(appDisplayName)",
                        action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)),
                        keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide \(appDisplayName)",
                        action: #selector(NSApplication.hide(_:)),
                        keyEquivalent: "h")
        let hideOthers = appMenu.addItem(withTitle: "Hide Others",
                                         action: #selector(NSApplication.hideOtherApplications(_:)),
                                         keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(withTitle: "Show All",
                        action: #selector(NSApplication.unhideAllApplications(_:)),
                        keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit \(appDisplayName)",
                        action: #selector(NSApplication.terminate(_:)),
                        keyEquivalent: "q")
        appItem.submenu = appMenu

        let editItem = NSMenuItem()
        mainMenu.addItem(editItem)
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu

        let windowItem = NSMenuItem()
        mainMenu.addItem(windowItem)
        let windowMenu = NSMenu(title: "Window")
        windowMenu.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windowMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        windowMenu.addItem(.separator())
        windowMenu.addItem(withTitle: "Bring All to Front",
                           action: #selector(NSApplication.arrangeInFront(_:)),
                           keyEquivalent: "")
        windowItem.submenu = windowMenu
        NSApp.windowsMenu = windowMenu

        NSApp.mainMenu = mainMenu
    }

    private func buildWindow() {
        let visible = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let width = min(1060, max(740, visible.width - 80))
        let height = min(780, max(540, visible.height - 80))
        let frame = NSRect(x: visible.midX - width / 2, y: visible.midY - height / 2,
                           width: width, height: height)
        window = NSWindow(contentRect: frame,
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered,
                          defer: false)
        window.title = appDisplayName
        window.minSize = NSSize(width: 740, height: 540)
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.setFrameAutosaveName("SiteGrabMainWindow")
        window.toolbarStyle = .unified

        toolbar = NSToolbar(identifier: "SiteGrabToolbar")
        toolbar.delegate = self
        toolbar.displayMode = .iconOnly
        toolbar.allowsUserCustomization = false
        toolbar.autosavesConfiguration = false
        window.toolbar = toolbar

        let configuration = WKWebViewConfiguration()
        let controller = WKUserContentController()
        controller.add(self, name: "sitegrab")
        let quitScript = """
        document.addEventListener('click', function (event) {
          var target = event.target;
          if (target && target.id === 'quit') {
            event.preventDefault();
            event.stopImmediatePropagation();
            if (window.confirm('Quit SiteGrab?')) {
              window.webkit.messageHandlers.sitegrab.postMessage('quit');
            }
          }
        }, true);
        """
        controller.addUserScript(WKUserScript(source: quitScript,
                                              injectionTime: .atDocumentEnd,
                                              forMainFrameOnly: true))
        configuration.userContentController = controller

        webView = WKWebView(frame: frame, configuration: configuration)
        webView.autoresizingMask = [.width, .height]
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = false
        if #available(macOS 12.0, *) {
            webView.underPageBackgroundColor = .windowBackgroundColor
        }
        window.contentView = webView
        updateControls()
    }

    // MARK: - Toolbar

    func toolbarAllowedItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        return [.startItem, .stopItem, .flexibleSpace]
    }

    func toolbarDefaultItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        return [.startItem, .stopItem, .flexibleSpace]
    }

    func toolbar(_ toolbar: NSToolbar,
                 itemForItemIdentifier itemIdentifier: NSToolbarItem.Identifier,
                 willBeInsertedIntoToolbar flag: Bool) -> NSToolbarItem? {
        switch itemIdentifier {
        case .startItem:
            let item = NSToolbarItem(itemIdentifier: itemIdentifier)
            let button = makeToolbarButton(title: "Start", symbol: "play.fill",
                                           tooltip: "Start SiteGrab",
                                           action: #selector(startService))
            startButton = button
            item.view = button
            item.label = "Start"
            item.paletteLabel = "Start SiteGrab"
            item.toolTip = "Start SiteGrab"
            return item
        case .stopItem:
            let item = NSToolbarItem(itemIdentifier: itemIdentifier)
            let button = makeToolbarButton(title: "Stop", symbol: "stop.fill",
                                           tooltip: "Stop SiteGrab, its downloads and local servers",
                                           action: #selector(stopService))
            stopButton = button
            item.view = button
            item.label = "Stop"
            item.paletteLabel = "Stop SiteGrab"
            item.toolTip = "Stop SiteGrab, its downloads and local servers"
            return item
        default:
            return nil
        }
    }

    private func makeToolbarButton(title: String, symbol: String, tooltip: String,
                                   action: Selector) -> NSButton {
        let button = NSButton(title: title, target: self, action: action)
        button.bezelStyle = .texturedRounded
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: tooltip)
        button.imagePosition = .imageLeading
        button.imageHugsTitle = true
        button.font = NSFont.systemFont(ofSize: 13)
        button.toolTip = tooltip
        button.setAccessibilityLabel(tooltip)
        return button
    }

    private func updateControls() {
        startButton?.isEnabled = (phase == .stopped)
        stopButton?.isEnabled = (phase == .running || phase == .starting)
        guard window != nil else { return }
        switch phase {
        case .stopped:
            window.subtitle = "Stopped"
        case .starting:
            window.subtitle = "Starting…"
        case .running:
            window.subtitle = "Running"
        case .stopping:
            window.subtitle = "Stopping…"
        }
    }

    // MARK: - Service control

    @objc private func startService() {
        guard phase == .stopped, process == nil else { return }
        startupTimedOut = false
        stdoutText = ""
        stderrText = ""
        interfaceFound = false
        serverURL = nil
        phase = .starting
        updateControls()
        webView.stopLoading()
        loadPage(title: "Starting SiteGrab…",
                 message: "Opening the local SiteGrab window.",
                 detail: "",
                 linkTitle: nil,
                 linkHref: nil,
                 busy: true)
        DispatchQueue.main.async { [weak self] in
            self?.launchBackend()
        }
    }

    @objc private func stopService() {
        guard phase == .running || phase == .starting else { return }
        phase = .stopping
        startTimer?.cancel()
        startTimer = nil
        updateControls()
        webView.stopLoading()
        loadPage(title: "Stopping SiteGrab…",
                 message: "Stopping downloads and local servers.",
                 detail: "",
                 linkTitle: nil,
                 linkHref: nil,
                 busy: true)
        guard let task = process else {
            finishExpectedStop()
            return
        }
        if task.isRunning {
            task.terminate()
            scheduleForceKill(for: task)
        }
    }

    private func finishExpectedStop() {
        serverURL = nil
        phase = .stopped
        updateControls()
        loadPage(title: "SiteGrab is stopped.",
                 message: "Press Start in the toolbar to open SiteGrab again.",
                 detail: "",
                 linkTitle: nil,
                 linkHref: nil,
                 busy: false)
    }

    private func launchBackend() {
        guard phase == .starting, process == nil else { return }
        guard FileManager.default.isExecutableFile(atPath: launcherURL.path) else {
            failStartup(title: "SiteGrab is not complete.",
                        message: "The app cannot find its SiteGrab files. Build SiteGrab.app again.",
                        detail: launcherURL.path)
            return
        }
        let python = findPython()
        guard let pythonPath = python.path else {
            let overrideError = python.error?.hasPrefix("SITEGRAB_PYTHON") == true
            failStartup(title: "SiteGrab needs Python 3.9 or newer.",
                        message: overrideError
                            ? "Fix SITEGRAB_PYTHON, or install Python from python.org. Then press Start again."
                            : "Install Python from python.org, then press Start again.",
                        detail: python.error ?? "",
                        linkTitle: "Download Python",
                        linkHref: pythonLink)
            return
        }

        let task = Process()
        task.executableURL = URL(fileURLWithPath: pythonPath)
        task.arguments = [launcherURL.path, "--gui", "--no-browser", "--port", "0"]
        task.currentDirectoryURL = helperRootURL
        task.environment = backendEnvironment(pythonPath: pythonPath)
        task.standardInput = FileHandle.nullDevice

        let outPipe = Pipe()
        let errPipe = Pipe()
        task.standardOutput = outPipe
        task.standardError = errPipe

        stdoutText = ""
        stderrText = ""
        interfaceFound = false
        process = task
        stdoutPipe = outPipe
        stderrPipe = errPipe

        outPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else {
                handle.readabilityHandler = nil
                return
            }
            let chunk = String(decoding: data, as: UTF8.self)
            self?.ioQueue.async {
                guard let self = self else { return }
                self.stdoutText += chunk
                if self.stdoutText.count > 40000 {
                    self.stdoutText = String(self.stdoutText.suffix(20000))
                }
                if !self.interfaceFound, let url = Self.interfaceURL(in: self.stdoutText) {
                    self.interfaceFound = true
                    DispatchQueue.main.async { [weak self] in
                        self?.backendReady(url: url)
                    }
                }
            }
        }
        errPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else {
                handle.readabilityHandler = nil
                return
            }
            let chunk = String(decoding: data, as: UTF8.self)
            self?.ioQueue.async {
                guard let self = self else { return }
                self.stderrText += chunk
                if self.stderrText.count > 12000 {
                    self.stderrText = String(self.stderrText.suffix(6000))
                }
            }
        }
        task.terminationHandler = { [weak self] finished in
            outPipe.fileHandleForReading.readabilityHandler = nil
            errPipe.fileHandleForReading.readabilityHandler = nil
            self?.ioQueue.async {
                guard let self = self else { return }
                let rest = errPipe.fileHandleForReading.readDataToEndOfFile()
                if !rest.isEmpty {
                    self.stderrText += String(decoding: rest, as: UTF8.self)
                }
                let detail = self.stderrText
                DispatchQueue.main.async { [weak self] in
                    self?.backendExited(task: finished,
                                        status: finished.terminationStatus,
                                        detail: detail)
                }
            }
        }

        do {
            try task.run()
        } catch {
            stdoutPipe?.fileHandleForReading.readabilityHandler = nil
            stderrPipe?.fileHandleForReading.readabilityHandler = nil
            process = nil
            stdoutPipe = nil
            stderrPipe = nil
            failStartup(title: "SiteGrab could not start.",
                        message: "The local SiteGrab service could not start. Press Start to try again.",
                        detail: error.localizedDescription)
            return
        }

        let timer = DispatchWorkItem { [weak self] in
            guard let self = self, self.phase == .starting, let running = self.process else { return }
            self.startupTimedOut = true
            running.terminate()
            self.scheduleForceKill(for: running)
        }
        startTimer = timer
        DispatchQueue.main.asyncAfter(deadline: .now() + 20.0, execute: timer)
    }

    private func backendEnvironment(pythonPath: String) -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        let pythonDir = URL(fileURLWithPath: pythonPath).deletingLastPathComponent().path
        var parts = [pythonDir, "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        if let current = env["PATH"] {
            parts.append(contentsOf: current.split(separator: ":").map(String.init))
        }
        var seen = Set<String>()
        env["PATH"] = parts.filter { !$0.isEmpty && seen.insert($0).inserted }.joined(separator: ":")
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["SITEGRAB_PARENT_PID"] = String(ProcessInfo.processInfo.processIdentifier)
        return env
    }

    private func findPython() -> (path: String?, error: String?) {
        let environment = ProcessInfo.processInfo.environment
        if let override = environment["SITEGRAB_PYTHON"]?
            .trimmingCharacters(in: .whitespacesAndNewlines), !override.isEmpty {
            let path = (override as NSString).expandingTildeInPath
            if validPython(path) {
                return (path, nil)
            }
            return (nil, "SITEGRAB_PYTHON is not a Python 3.9 or newer program: \(override)")
        }
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        var candidates = [
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
            "/Library/Developer/CommandLineTools/usr/bin/python3",
            "/Applications/Xcode.app/Contents/Developer/usr/bin/python3",
        ]
        if let versions = try? FileManager.default.contentsOfDirectory(
            atPath: "/Library/Frameworks/Python.framework/Versions") {
            for version in versions.filter({ $0 != "Current" }).sorted(by: >) {
                candidates.append("/Library/Frameworks/Python.framework/Versions/\(version)/bin/python3")
            }
        }
        for minor in (9...20).reversed() {
            candidates.append("/opt/homebrew/bin/python3.\(minor)")
            candidates.append("/usr/local/bin/python3.\(minor)")
        }
        candidates.append(contentsOf: [
            "\(home)/.local/bin/python3",
            "/usr/bin/python3",
        ])
        var seen = Set<String>()
        for candidate in candidates where seen.insert(candidate).inserted {
            if validPython(candidate) {
                return (candidate, nil)
            }
        }
        return (nil, "No Python 3.9 or newer program was found on this Mac.")
    }

    private func validPython(_ path: String) -> Bool {
        guard FileManager.default.isExecutableFile(atPath: path) else { return false }
        let probe = Process()
        probe.executableURL = URL(fileURLWithPath: path)
        probe.arguments = ["-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)"]
        probe.standardOutput = FileHandle.nullDevice
        probe.standardError = FileHandle.nullDevice
        probe.standardInput = FileHandle.nullDevice
        do {
            try probe.run()
        } catch {
            return false
        }
        let done = DispatchSemaphore(value: 0)
        DispatchQueue.global(qos: .userInitiated).async {
            probe.waitUntilExit()
            done.signal()
        }
        if done.wait(timeout: .now() + 5) == .timedOut {
            if probe.isRunning {
                kill(probe.processIdentifier, SIGKILL)
            }
            return false
        }
        return probe.terminationStatus == 0
    }

    private static func interfaceURL(in text: String) -> URL? {
        guard let range = text.range(of: "SITEGRAB_URL=") else { return nil }
        let tail = text[range.upperBound...]
        let line = tail.split(whereSeparator: { $0 == "\n" || $0 == "\r" }).first.map(String.init) ?? ""
        let value = line.trimmingCharacters(in: .whitespaces)
        guard let url = URL(string: value), url.scheme == "http",
              let host = url.host, host == "127.0.0.1", url.port != nil else {
            return nil
        }
        return url
    }

    private func backendReady(url: URL) {
        guard phase == .starting, process != nil else { return }
        startTimer?.cancel()
        startTimer = nil
        serverURL = url
        phase = .running
        updateControls()
        var request = URLRequest(url: url)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.timeoutInterval = 30
        webView.load(request)
    }

    private func scheduleForceKill(for task: Process) {
        stopTimer?.cancel()
        let work = DispatchWorkItem { [weak self, weak task] in
            guard let self = self, let task = task, self.process === task, task.isRunning else { return }
            self.killProcessTree(task)
        }
        stopTimer = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 4.0, execute: work)
    }

    private func descendantPIDs(of root: pid_t) -> [pid_t] {
        var result: [pid_t] = []
        var seen: Set<pid_t> = []
        var pending = [root]
        while let current = pending.popLast() {
            let lookup = Process()
            lookup.executableURL = URL(fileURLWithPath: "/usr/bin/pgrep")
            lookup.arguments = ["-P", String(current)]
            lookup.standardError = FileHandle.nullDevice
            let pipe = Pipe()
            lookup.standardOutput = pipe
            do {
                try lookup.run()
            } catch {
                continue
            }
            lookup.waitUntilExit()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            let text = String(decoding: data, as: UTF8.self)
            for item in text.split(whereSeparator: { $0.isWhitespace }) {
                guard let child = Int32(item), child > 0, seen.insert(child).inserted else { continue }
                result.append(child)
                pending.append(child)
            }
        }
        return result
    }

    private func killProcessTree(_ task: Process) {
        let children = descendantPIDs(of: task.processIdentifier)
        for child in children.reversed() {
            kill(child, SIGKILL)
        }
        if task.isRunning {
            kill(task.processIdentifier, SIGKILL)
        }
    }

    private func backendExited(task: Process, status: Int32, detail: String) {
        guard process === task else { return }
        startTimer?.cancel()
        startTimer = nil
        stopTimer?.cancel()
        stopTimer = nil
        let wasStopping = phase == .stopping
        let wasStarting = phase == .starting
        let timedOut = startupTimedOut
        let hadURL = serverURL != nil
        process = nil
        stdoutPipe = nil
        stderrPipe = nil
        serverURL = nil
        startupTimedOut = false

        if quitPending {
            quitPending = false
            finishTermination()
            return
        }

        if wasStopping {
            finishExpectedStop()
            return
        }
        let clean = detail.trimmingCharacters(in: .whitespacesAndNewlines)
        if wasStarting || timedOut {
            let title = timedOut ? "SiteGrab did not start in time." : "SiteGrab could not start."
            let message = "Press Start to try again."
            let extra = clean.isEmpty ? "The local service stopped before it was ready (exit code \(status))." : clean
            phase = .stopped
            updateControls()
            loadPage(title: title, message: message, detail: extra,
                     linkTitle: nil, linkHref: nil, busy: false)
        } else if hadURL && status == 0 {
            finishExpectedStop()
        } else {
            let extra = clean.isEmpty ? "The local service closed with exit code \(status)." : clean
            phase = .stopped
            updateControls()
            loadPage(title: "SiteGrab stopped unexpectedly.",
                     message: "Press Start to try again.",
                     detail: extra,
                     linkTitle: nil, linkHref: nil, busy: false)
        }
    }

    private func failStartup(title: String, message: String, detail: String,
                             linkTitle: String? = nil, linkHref: String? = nil) {
        startTimer?.cancel()
        startTimer = nil
        stopTimer?.cancel()
        stopTimer = nil
        if let task = process, task.isRunning {
            task.terminate()
        }
        process = nil
        stdoutPipe = nil
        stderrPipe = nil
        serverURL = nil
        phase = .stopped
        updateControls()
        loadPage(title: title, message: message, detail: detail,
                 linkTitle: linkTitle, linkHref: linkHref, busy: false)
    }

    // MARK: - Message pages and web view delegates

    private func escapeHTML(_ text: String) -> String {
        return text
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }

    private func loadPage(title: String, message: String, detail: String,
                          linkTitle: String?, linkHref: String?, busy: Bool) {
        let detailHTML = detail.isEmpty ? "" : "<pre>\(escapeHTML(detail))</pre>"
        var linkHTML = ""
        if let linkTitle = linkTitle, let linkHref = linkHref, !linkHref.isEmpty {
            linkHTML = "<a class=\"btn\" href=\"\(escapeHTML(linkHref))\">\(escapeHTML(linkTitle))</a>"
        }
        let busyHTML = busy ? "<div class=\"spinner\" aria-hidden=\"true\"></div>" : ""
        let html = """
        <!doctype html>
        <html lang="en">
        <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>\(escapeHTML(title))</title>
        <style>
        :root{color-scheme:light dark;--bg:#f5f5f7;--card:#ffffff;--text:#1d1d1f;--muted:#6e6e73;--line:#e3e3e8;--accent:#0071e3;--code:#f5f5f7}
        @media (prefers-color-scheme:dark){:root{--bg:#000000;--card:#1c1c1e;--text:#f5f5f7;--muted:#98989d;--line:#2c2c2e;--accent:#0a84ff;--code:#2c2c2e}}
        *{box-sizing:border-box}
        html,body{margin:0;height:100%}
        body{background:var(--bg);color:var(--text);font:15px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue",Arial,sans-serif;display:flex;align-items:center;justify-content:center;padding:40px 24px;-webkit-font-smoothing:antialiased}
        .card{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:38px 40px;max-width:620px;width:100%;text-align:center;box-shadow:0 12px 40px rgba(0,0,0,.08)}
        .logo{width:76px;height:76px;margin:0 auto 22px;border-radius:21px;background:linear-gradient(160deg,#4aa8ff,#0062cc);color:#fff;font-size:42px;line-height:74px;font-weight:700;box-shadow:0 8px 22px rgba(0,113,227,.28);user-select:none}
        h1{font-size:24px;letter-spacing:-.3px;margin:0 0 10px}
        p{color:var(--muted);margin:0}
        pre{text-align:left;white-space:pre-wrap;overflow-wrap:anywhere;max-height:220px;overflow:auto;background:var(--code);border:1px solid var(--line);border-radius:10px;padding:12px;margin:18px 0 0;font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--text)}
        .btn{display:inline-block;margin-top:22px;background:var(--accent);color:#fff;text-decoration:none;font-weight:600;padding:10px 18px;border-radius:10px}
        .spinner{width:22px;height:22px;margin:22px auto 0;border:3px solid var(--line);border-top-color:var(--accent);border-radius:50%;animation:spin .8s linear infinite}
        @keyframes spin{to{transform:rotate(360deg)}}
        @media (prefers-reduced-motion:reduce){.spinner{animation:none}}
        </style>
        </head>
        <body><main class="card"><div class="logo">↓</div><h1>\(escapeHTML(title))</h1><p>\(escapeHTML(message))</p>\(detailHTML)\(linkHTML)\(busyHTML)</main></body>
        </html>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        guard message.name == "sitegrab", let command = message.body as? String else { return }
        if command == "quit" {
            NSApp.terminate(nil)
        }
    }

    func webView(_ webView: WKWebView,
                 decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.allow)
            return
        }
        if url.scheme == "about" || url.scheme == "data" || url.scheme == "blob" {
            decisionHandler(.allow)
            return
        }
        if navigationAction.targetFrame == nil {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        if let base = serverURL, url.scheme == "http",
           url.host == base.host, url.port == base.port {
            decisionHandler(.allow)
            return
        }
        if navigationAction.navigationType == .linkActivated {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
                 withError error: Error) {
        handleLoadError(error)
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        handleLoadError(error)
    }

    private func handleLoadError(_ error: Error) {
        let nsError = error as NSError
        if nsError.domain == NSURLErrorDomain && nsError.code == NSURLErrorCancelled {
            return
        }
        guard phase == .running else { return }
        loadPage(title: "SiteGrab could not open its window.",
                 message: "Press Stop, then Start to try again.",
                 detail: nsError.localizedDescription,
                 linkTitle: nil, linkHref: nil, busy: false)
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping () -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        present(alert) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        present(alert) { response in
            completionHandler(response == .alertFirstButtonReturn)
        }
    }

    private func present(_ alert: NSAlert,
                         completion: @escaping (NSApplication.ModalResponse) -> Void) {
        if let window = window, window.isVisible {
            alert.beginSheetModal(for: window, completionHandler: completion)
        } else {
            completion(alert.runModal())
        }
    }
}

let application = NSApplication.shared
let delegate = AppDelegate()
application.delegate = delegate
application.setActivationPolicy(.regular)
application.run()
