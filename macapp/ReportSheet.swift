import AppKit
import WebKit

/// One sheet that shows a change report inside the Mac app.
final class ReportSheetController: NSObject, NSWindowDelegate, WKNavigationDelegate {
    private let parent: NSWindow
    private var url: URL
    private let onClose: () -> Void
    private var sheetWindow: NSWindow?
    private var webView: WKWebView?
    private var closed = false

    init(parent: NSWindow, url: URL, onClose: @escaping () -> Void) {
        self.parent = parent
        self.url = url
        self.onClose = onClose
        super.init()
    }

    func show() {
        let frame = NSRect(x: 0, y: 0, width: 880, height: 700)
        let window = NSWindow(contentRect: frame,
                              styleMask: [.titled, .closable, .resizable],
                              backing: .buffered,
                              defer: false)
        window.title = "Change report"
        window.minSize = NSSize(width: 560, height: 420)
        window.isReleasedWhenClosed = false
        window.delegate = self

        let configuration = WKWebViewConfiguration()
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = self
        view.translatesAutoresizingMaskIntoConstraints = false
        if #available(macOS 12.0, *) {
            view.underPageBackgroundColor = .windowBackgroundColor
        }
        let done = NSButton(title: "Done", target: self, action: #selector(donePressed))
        done.bezelStyle = .rounded
        done.keyEquivalent = "\u{1b}"
        done.toolTip = "Close the change report"
        done.setAccessibilityLabel("Close the change report")
        done.translatesAutoresizingMaskIntoConstraints = false

        let container = NSView(frame: frame)
        container.addSubview(view)
        container.addSubview(done)
        NSLayoutConstraint.activate([
            view.topAnchor.constraint(equalTo: container.topAnchor),
            view.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            view.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            view.bottomAnchor.constraint(equalTo: done.topAnchor, constant: -12),
            done.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -16),
            done.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -12),
            done.widthAnchor.constraint(greaterThanOrEqualToConstant: 84),
        ])
        window.contentView = container
        sheetWindow = window
        webView = view
        loadReport()
        parent.beginSheet(window)
        window.makeFirstResponder(view)
    }

    func update(url: URL) {
        guard !closed else { return }
        self.url = url
        loadReport()
        sheetWindow?.makeKey()
    }

    private func loadReport() {
        guard let view = webView, !closed else { return }
        var request = URLRequest(url: url)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.timeoutInterval = 30
        view.load(request)
    }

    @objc private func donePressed() {
        close()
    }

    func close() {
        guard !closed, let window = sheetWindow else { return }
        if let parentSheet = window.sheetParent {
            parentSheet.endSheet(window)
        }
        window.orderOut(nil)
        finishClose()
    }

    func windowWillClose(_ notification: Notification) {
        finishClose()
    }

    private func finishClose() {
        guard !closed else { return }
        closed = true
        webView?.stopLoading()
        webView?.navigationDelegate = nil
        sheetWindow?.delegate = nil
        sheetWindow = nil
        webView = nil
        onClose()
    }

    func webView(_ webView: WKWebView,
                 decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let target = navigationAction.request.url else {
            decisionHandler(.allow)
            return
        }
        if target.scheme == "about" {
            decisionHandler(.allow)
            return
        }
        if let base = URL(string: "/", relativeTo: url)?.absoluteURL,
           target.scheme == base.scheme, target.host == base.host,
           target.port == base.port {
            decisionHandler(.allow)
            return
        }
        NSWorkspace.shared.open(target)
        decisionHandler(.cancel)
    }
}
