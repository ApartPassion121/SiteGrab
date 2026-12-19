import AppKit
import WebKit

final class WebViewCoordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    private let backendURL: () -> URL?
    private let isBackendRunning: () -> Bool
    private let showLoadError: (Error) -> Void
    private let presentAlert: (NSAlert, @escaping (NSApplication.ModalResponse) -> Void) -> Void
    private let openReport: (String) -> Void

    init(backendURL: @escaping () -> URL?,
         isBackendRunning: @escaping () -> Bool,
         showLoadError: @escaping (Error) -> Void,
         openReport: @escaping (String) -> Void,
         presentAlert: @escaping (NSAlert, @escaping (NSApplication.ModalResponse) -> Void) -> Void) {
        self.backendURL = backendURL
        self.isBackendRunning = isBackendRunning
        self.showLoadError = showLoadError
        self.openReport = openReport
        self.presentAlert = presentAlert
        super.init()
    }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        guard message.name == "sitegrab" else { return }
        if let command = message.body as? String {
            if command == "quit" {
                NSApp.terminate(nil)
            }
            return
        }
        guard let payload = message.body as? [String: Any],
              let command = payload["command"] as? String else { return }
        if command == "open-report", let relative = payload["url"] as? String {
            openReport(relative)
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
        if let base = backendURL(), url.scheme == "http",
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
        guard isBackendRunning() else { return }
        showLoadError(error)
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping () -> Void) {
        showAlert(message: message) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (Bool) -> Void) {
        showAlert(message: message, includeCancelButton: true) { response in
            completionHandler(response == .alertFirstButtonReturn)
        }
    }

    private func showAlert(message: String, includeCancelButton: Bool = false,
                           completion: @escaping (NSApplication.ModalResponse) -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        if includeCancelButton {
            alert.addButton(withTitle: "Cancel")
        }
        presentAlert(alert, completion)
    }
}
