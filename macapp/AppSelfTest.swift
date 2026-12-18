import AppKit
import Foundation
import WebKit

enum AppSelfTest {
    private static var driver: Driver?

    static func startIfRequested(window: NSWindow, webView: WKWebView,
                                 backend: BackendServiceController) {
        let path = ProcessInfo.processInfo.environment["SITEGRAB_APP_TEST_RESULT"]?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !path.isEmpty else { return }
        let driver = Driver(outputPath: path, window: window,
                            webView: webView, backend: backend)
        self.driver = driver
        driver.begin()
    }

    fileprivate static func boolValue(_ value: Any?) -> Bool {
        if let flag = value as? Bool { return flag }
        if let number = value as? NSNumber { return number.boolValue }
        return false
    }

    private final class Driver {
        private static let pageProbe = """
        (function () {
          var body = document.body;
          var text = body ? body.innerText : "";
          return {
            ready: document.readyState || "",
            title: document.title || "",
            text: text.slice(0, 2000),
            url: location.href || "",
            hasText: text.indexOf("SiteGrab") !== -1,
            hasBridge: !!(window.webkit && window.webkit.messageHandlers &&
                         window.webkit.messageHandlers.sitegrab),
            hasQuit: !!document.getElementById("quit"),
            hasNavigation: !!document.getElementById("nav-library")
          };
        })()
        """

        private let outputPath: String
        private let window: NSWindow
        private let webView: WKWebView
        private let backend: BackendServiceController
        private var checks: [String: Bool] = [:]
        private var firstURL = ""
        private var secondURL = ""
        private var finished = false
        private var webViewReady = false

        init(outputPath: String, window: NSWindow, webView: WKWebView,
             backend: BackendServiceController) {
            self.outputPath = outputPath
            self.window = window
            self.webView = webView
            self.backend = backend
        }

        func begin() {
            waitForRunningPage(timeout: 20) { [weak self] page in
                guard let self = self else { return }
                guard let page = page else {
                    self.checks["initial_page_loaded"] = false
                    self.finish(error: "The initial SiteGrab page did not load.")
                    return
                }
                self.webViewReady = true
                self.firstURL = self.backend.serverURL?.absoluteString ?? ""
                self.checkInitialWindowAndToolbar(page: page)
                self.testWebViewNavigation {
                    self.stopWithToolbar()
                }
            }
        }

        private func phaseIsRunning() -> Bool {
            if case .running = backend.phase { return true }
            return false
        }

        private func phaseIsStopped() -> Bool {
            if case .stopped = backend.phase { return true }
            return false
        }

        private func toolbarButton(_ title: String) -> NSButton? {
            for item in window.toolbar?.items ?? [] {
                if let button = item.view as? NSButton, button.title == title {
                    return button
                }
            }
            return nil
        }

        private func checkInitialWindowAndToolbar(page: [String: Any]) {
            let webURL = page["url"] as? String ?? ""
            let startButton = toolbarButton("Start")
            let stopButton = toolbarButton("Stop")
            checks["window_visible"] = window.isVisible
            checks["window_title"] = window.title == "SiteGrab"
            checks["window_subtitle_running"] = window.subtitle == "Running"
            checks["toolbar_start_button"] = startButton?.title == "Start"
                && startButton?.toolTip == "Start SiteGrab"
            checks["toolbar_stop_button"] = stopButton?.title == "Stop"
                && stopButton?.toolTip != nil
            checks["start_disabled_when_running"] = startButton?.isEnabled == false
            checks["stop_enabled_when_running"] = stopButton?.isEnabled == true
            checks["initial_page_loaded"] = (page["ready"] as? String) == "complete"
                && AppSelfTest.boolValue(page["hasText"])
                && AppSelfTest.boolValue(page["hasQuit"])
                && AppSelfTest.boolValue(page["hasNavigation"])
                && AppSelfTest.boolValue(page["hasBridge"])
            checks["initial_page_url"] = !firstURL.isEmpty && webURL == firstURL
            let menuTitles = (NSApp.mainMenu?.items ?? []).flatMap { item -> [String] in
                (item.submenu?.items ?? []).map { $0.title }
            }
            checks["menu_quit_item"] = menuTitles.contains("Quit SiteGrab")
        }

        private func testWebViewNavigation(completion: @escaping () -> Void) {
            let script = """
            (function () {
              var button = document.getElementById("nav-library");
              if (!button) return false;
              button.click();
              var view = document.getElementById("view-library");
              var home = document.getElementById("view-home");
              return !!view && view.classList.contains("active") &&
                button.classList.contains("active") &&
                !!home && !home.classList.contains("active");
            })()
            """
            webView.evaluateJavaScript(script) { [weak self] result, error in
                guard let self = self else { return }
                self.checks["webview_navigation"] = error == nil
                    && AppSelfTest.boolValue(result)
                completion()
            }
        }

        private func waitForRunningPage(timeout: TimeInterval,
                                        completion: @escaping ([String: Any]?) -> Void) {
            let deadline = Date().addingTimeInterval(timeout)
            func poll() {
                if self.finished { return }
                if Date() > deadline {
                    completion(nil)
                    return
                }
                guard self.phaseIsRunning(), self.backend.serverURL != nil else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { poll() }
                    return
                }
                self.webView.evaluateJavaScript(Self.pageProbe) { result, _ in
                    if let page = result as? [String: Any],
                       (page["ready"] as? String) == "complete",
                       AppSelfTest.boolValue(page["hasText"]),
                       AppSelfTest.boolValue(page["hasBridge"]),
                       AppSelfTest.boolValue(page["hasNavigation"]),
                       AppSelfTest.boolValue(page["hasQuit"]) {
                        completion(page)
                    } else {
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { poll() }
                    }
                }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { poll() }
        }

        private func stopWithToolbar() {
            let stopButton = toolbarButton("Stop")
            guard let stopButton = stopButton, stopButton.isEnabled else {
                checks["toolbar_stop_click"] = false
                finish(error: "The Stop toolbar button is not enabled.")
                return
            }
            stopButton.performClick(nil)
            checks["toolbar_stop_click"] = true
            waitForStoppedPage(timeout: 15) { [weak self] page in
                guard let self = self else { return }
                let text = page?["text"] as? String ?? ""
                self.checks["stopped_phase"] = self.phaseIsStopped()
                self.checks["stopped_subtitle"] = self.window.subtitle == "Stopped"
                self.checks["stopped_page"] = text.contains("SiteGrab is stopped.")
                let startButton = self.toolbarButton("Start")
                let stopButton = self.toolbarButton("Stop")
                self.checks["start_enabled_when_stopped"] = startButton?.isEnabled == true
                self.checks["stop_disabled_when_stopped"] = stopButton?.isEnabled == false
                guard page != nil else {
                    self.finish(error: "The app did not show its stopped page.")
                    return
                }
                self.portIsClosed(self.firstURL) { closed in
                    self.checks["stopped_port_closed"] = closed
                    if !closed {
                        self.finish(error: "The local server did not close after Stop.")
                        return
                    }
                    self.startWithToolbar()
                }
            }
        }

        private func portIsClosed(_ value: String, completion: @escaping (Bool) -> Void) {
            guard let url = URL(string: value), !value.isEmpty else {
                completion(false)
                return
            }
            let config = URLSessionConfiguration.ephemeral
            config.timeoutIntervalForRequest = 2
            config.timeoutIntervalForResource = 3
            let session = URLSession(configuration: config)
            session.dataTask(with: url) { _, response, error in
                session.finishTasksAndInvalidate()
                DispatchQueue.main.async {
                    completion(error != nil && response == nil)
                }
            }.resume()
        }

        private func waitForStoppedPage(timeout: TimeInterval,
                                        completion: @escaping ([String: Any]?) -> Void) {
            let deadline = Date().addingTimeInterval(timeout)
            func poll() {
                if self.finished { return }
                if Date() > deadline {
                    completion(nil)
                    return
                }
                guard self.phaseIsStopped(), !self.webView.isLoading else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { poll() }
                    return
                }
                self.webView.evaluateJavaScript(Self.pageProbe) { result, _ in
                    let page = result as? [String: Any]
                    let text = page?["text"] as? String ?? ""
                    if (page?["ready"] as? String) == "complete",
                       text.contains("SiteGrab is stopped.") {
                        completion(page)
                    } else {
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { poll() }
                    }
                }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { poll() }
        }

        private func startWithToolbar() {
            let startButton = toolbarButton("Start")
            guard let startButton = startButton, startButton.isEnabled else {
                checks["toolbar_start_click"] = false
                finish(error: "The Start toolbar button is not enabled.")
                return
            }
            startButton.performClick(nil)
            checks["toolbar_start_click"] = true
            waitForRunningPage(timeout: 15) { [weak self] page in
                guard let self = self else { return }
                guard let page = page else {
                    self.checks["restart_page_loaded"] = false
                    self.finish(error: "The SiteGrab page did not load after Start.")
                    return
                }
                self.secondURL = self.backend.serverURL?.absoluteString ?? ""
                self.checks["restart_running"] = self.phaseIsRunning()
                    && !self.secondURL.isEmpty
                self.checks["restart_subtitle"] = self.window.subtitle == "Running"
                self.checks["restart_page_loaded"] = page["url"] as? String == self.secondURL
                let startButton = self.toolbarButton("Start")
                let stopButton = self.toolbarButton("Stop")
                self.checks["start_disabled_when_running_again"] =
                    startButton?.isEnabled == false
                self.checks["stop_enabled_when_running_again"] =
                    stopButton?.isEnabled == true
                self.finish(error: nil)
            }
        }

        private func finish(error: String?) {
            guard !finished else { return }
            finished = true
            let allTrue = !checks.isEmpty
                && checks.values.allSatisfy { $0 }
            let result: [String: Any] = [
                "ok": error == nil && allTrue,
                "error": error ?? "",
                "checks": checks,
                "first_url": firstURL,
                "second_url": secondURL,
            ]
            do {
                let data = try JSONSerialization.data(withJSONObject: result,
                                                       options: .prettyPrinted)
                try data.write(to: URL(fileURLWithPath: outputPath),
                               options: .atomic)
            } catch {
                NSLog("SiteGrab self-test cannot write its result: %@",
                      error.localizedDescription)
            }
            quitApp()
        }

        private func quitApp() {
            guard webViewReady else {
                NSApp.terminate(nil)
                return
            }
            let script = "window.webkit.messageHandlers.sitegrab.postMessage('quit');"
            webView.evaluateJavaScript(script) { _, error in
                if error != nil {
                    NSApp.terminate(nil)
                }
            }
        }
    }
}
