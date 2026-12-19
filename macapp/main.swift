import AppKit
import WebKit

private let appDisplayName = "SiteGrab"
private let pythonLink = "https://www.python.org/downloads/macos/"

private final class AppDelegate: NSObject, NSApplicationDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var toolbarController: ToolbarController?
    private var reportSheet: ReportSheetController?
    private var webViewCoordinator: WebViewCoordinator!

    private lazy var backend: BackendServiceController = makeBackendController()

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
        AppMenu.install(appDisplayName: appDisplayName, searchTarget: self,
                        searchAction: #selector(searchSavedPages(_:)))
        buildMainWindow()
        window.makeKeyAndOrderFront(nil)
        if #available(macOS 14.0, *) {
            NSApp.activate()
        } else {
            NSApp.activate(ignoringOtherApps: true)
        }
        startService()
        AppSelfTest.startIfRequested(window: window, webView: webView,
                                     backend: backend)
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
        return backend.handleApplicationShouldTerminate() ? .terminateLater : .terminateNow
    }

    func applicationWillTerminate(_ notification: Notification) {
        backend.terminateIfRunning()
    }

    private func makeBackendController() -> BackendServiceController {
        let controller = BackendServiceController(launcherURL: launcherURL,
                                                  helperRootURL: helperRootURL,
                                                  pythonLink: pythonLink)
        controller.onPhaseChanged = { [weak self] _ in self?.updateControls() }
        controller.onReady = { [weak self] url in self?.loadBackendPage(url) }
        controller.onStopped = { [weak self] in self?.showStoppedPage() }
        controller.onStartupFailed = { [weak self] failure in self?.showStartupFailure(failure) }
        controller.onUnexpectedExit = { [weak self] detail in
            self?.showMessagePage(title: "SiteGrab stopped unexpectedly.",
                                  message: "Press Start to try again.",
                                  detail: detail,
                                  busy: false)
        }
        controller.onTerminationComplete = { NSApp.reply(toApplicationShouldTerminate: true) }
        return controller
    }

    // MARK: - Window

    private func buildMainWindow() {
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
        window.setFrameAutosaveName("SiteGrabMainWindow")
        window.toolbarStyle = .unified

        let toolbarController = ToolbarController(
            onStart: { [weak self] in self?.startService() },
            onStop: { [weak self] in self?.stopService() })
        self.toolbarController = toolbarController
        window.toolbar = toolbarController.makeToolbar()

        let configuration = WKWebViewConfiguration()
        let controller = WKUserContentController()
        webViewCoordinator = WebViewCoordinator(
            backendURL: { [weak self] in self?.backend.serverURL },
            isBackendRunning: { [weak self] in self?.backend.phase == .running },
            showLoadError: { [weak self] error in self?.showLoadErrorPage(error) },
            openReport: { [weak self] relative in self?.showReportSheet(relative) },
            presentAlert: { [weak self] alert, completion in
                guard let self = self else {
                    completion(alert.runModal())
                    return
                }
                self.presentAlert(alert, completion: completion)
            })
        controller.add(webViewCoordinator, name: "sitegrab")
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
        webView.navigationDelegate = webViewCoordinator
        webView.uiDelegate = webViewCoordinator
        webView.allowsBackForwardNavigationGestures = false
        if #available(macOS 12.0, *) {
            webView.underPageBackgroundColor = .windowBackgroundColor
        }
        window.contentView = webView
        updateControls()
    }

    @objc func searchSavedPages(_ sender: Any?) {
        guard backend.phase == .running else { return }
        let script = """
        (function () {
          var nav = document.getElementById('nav-library');
          if (nav) { nav.click(); }
          var input = document.getElementById('library-search');
          if (!input) { return false; }
          input.focus();
          if (input.select) { input.select(); }
          return document.activeElement === input;
        })()
        """
        webView.evaluateJavaScript(script, completionHandler: nil)
    }

    // MARK: - Controls and service actions

    private func updateControls() {
        toolbarController?.setControlsEnabled(start: backend.phase == .stopped,
                                              stop: backend.phase == .running || backend.phase == .starting)
        guard window != nil else { return }
        switch backend.phase {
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

    private func startService() {
        guard backend.canStart else { return }
        backend.start()
        webView.stopLoading()
        showMessagePage(title: "Starting SiteGrab…",
                        message: "Opening the local SiteGrab window.",
                        busy: true)
    }

    private func stopService() {
        guard backend.canStop else { return }
        backend.beginStop()
        webView.stopLoading()
        showMessagePage(title: "Stopping SiteGrab…",
                        message: "Stopping downloads and local servers.",
                        busy: true)
        backend.terminateOrFinishStop()
    }

    private func loadBackendPage(_ url: URL) {
        var request = URLRequest(url: url)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.timeoutInterval = 30
        webView.load(request)
    }

    // MARK: - Message pages and alerts

    private func showStoppedPage() {
        showMessagePage(title: "SiteGrab is stopped.",
                        message: "Press Start in the toolbar to open SiteGrab again.",
                        busy: false)
    }

    private func showStartupFailure(_ failure: StartupFailure) {
        showMessagePage(title: failure.title,
                        message: failure.message,
                        detail: failure.detail,
                        linkTitle: failure.linkTitle,
                        linkHref: failure.linkHref,
                        busy: false)
    }

    private func showLoadErrorPage(_ error: Error) {
        let nsError = error as NSError
        showMessagePage(title: "SiteGrab could not open its window.",
                        message: "Press Stop, then Start to try again.",
                        detail: nsError.localizedDescription,
                        busy: false)
    }

    private func showMessagePage(title: String, message: String, detail: String = "",
                                 linkTitle: String? = nil, linkHref: String? = nil, busy: Bool) {
        let html = StatusPage.html(title: title, message: message, detail: detail,
                                   linkTitle: linkTitle, linkHref: linkHref, busy: busy)
        webView.loadHTMLString(html, baseURL: nil)
    }

    private func showReportSheet(_ relative: String) {
        guard relative.hasPrefix("/report?"), let base = backend.serverURL,
              let url = URL(string: relative, relativeTo: base)?.absoluteURL,
              url.scheme == base.scheme, url.host == base.host,
              url.port == base.port else { return }
        if let sheet = reportSheet {
            sheet.update(url: url)
            return
        }
        let sheet = ReportSheetController(parent: window, url: url) { [weak self] in
            self?.reportSheet = nil
        }
        reportSheet = sheet
        sheet.show()
    }

    private func presentAlert(_ alert: NSAlert,
                              completion: @escaping (NSApplication.ModalResponse) -> Void) {
        if let window = window, window.isVisible {
            alert.beginSheetModal(for: window, completionHandler: completion)
        } else {
            completion(alert.runModal())
        }
    }
}

private let application = NSApplication.shared
private let delegate = AppDelegate()
application.delegate = delegate
application.setActivationPolicy(.regular)
application.run()
