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
                    self.testSearchMenuCommand {
                        self.testChangeReportSheet {
                            self.stopWithToolbar()
                        }
                    }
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
            let searchItem = Self.findMenuItem(title: "Search Saved Pages…")
            checks["menu_search_item"] = searchItem != nil
                && searchItem?.action != nil && searchItem?.target != nil
            let mask = searchItem?.keyEquivalentModifierMask ?? []
            checks["menu_search_shortcut"] = searchItem?.keyEquivalent == "f"
                && mask.contains(.command) && mask.contains(.shift)
        }

        private static func findMenuItem(title: String) -> NSMenuItem? {
            for item in NSApp.mainMenu?.items ?? [] {
                for child in item.submenu?.items ?? [] {
                    if child.title == title { return child }
                }
            }
            return nil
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

        private func testSearchMenuCommand(completion: @escaping () -> Void) {
            checks["search_menu_navigation"] = false
            checks["search_menu_focus"] = false
            checks["search_menu_results"] = false
            checks["search_menu_highlights"] = false
            guard let item = Self.findMenuItem(title: "Search Saved Pages…"),
                  let action = item.action else {
                completion()
                return
            }
            let goHome = """
            (function () {
              var home = document.getElementById('nav-home');
              if (home) { home.click(); }
              return !!home;
            })()
            """
            webView.evaluateJavaScript(goHome) { [weak self] _, _ in
                guard let self = self else { return }
                NSApp.sendAction(action, to: item.target, from: item)
                self.pollSearchMenuFocus(deadline: Date().addingTimeInterval(8),
                                         completion: completion)
            }
        }

        private func pollSearchMenuFocus(deadline: Date,
                                         completion: @escaping () -> Void) {
            if Date() > deadline {
                completion()
                return
            }
            let script = """
            (function () {
              var view = document.getElementById('view-library');
              var input = document.getElementById('library-search');
              return {
                active: !!view && view.classList.contains('active'),
                focused: !!input && document.activeElement === input
              };
            })()
            """
            webView.evaluateJavaScript(script) { [weak self] result, _ in
                guard let self = self else { return }
                let state = result as? [String: Any] ?? [:]
                let active = AppSelfTest.boolValue(state["active"])
                let focused = AppSelfTest.boolValue(state["focused"])
                if active && focused {
                    self.checks["search_menu_navigation"] = true
                    self.checks["search_menu_focus"] = true
                    self.typeSearchQueryAndWait(deadline: Date().addingTimeInterval(10),
                                                completion: completion)
                } else if Date() > deadline {
                    self.checks["search_menu_navigation"] = active
                    self.checks["search_menu_focus"] = focused
                    completion()
                } else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) {
                        self.pollSearchMenuFocus(deadline: deadline,
                                                 completion: completion)
                    }
                }
            }
        }

        private func typeSearchQueryAndWait(deadline: Date,
                                            completion: @escaping () -> Void) {
            let typeScript = """
            (function () {
              var input = document.getElementById('library-search');
              if (!input) return false;
              input.value = 'New words';
              input.dispatchEvent(new Event('input', {bubbles: true}));
              return true;
            })()
            """
            webView.evaluateJavaScript(typeScript) { [weak self] result, error in
                guard let self = self else { return }
                if error != nil || !AppSelfTest.boolValue(result) {
                    completion()
                    return
                }
                self.pollSearchMenuResults(deadline: deadline, completion: completion)
            }
        }

        private func pollSearchMenuResults(deadline: Date,
                                           completion: @escaping () -> Void) {
            let script = """
            (function () {
              var results = document.querySelectorAll('#library-results .search-result');
              var marks = document.querySelectorAll('#library-results mark');
              var sites = document.querySelectorAll('#library-results .search-result-site');
              var text = '';
              for (var i = 0; i < results.length; i++) {
                text += (results[i].innerText || '') + ' ';
              }
              var errorBox = document.getElementById('library-search-error');
              var errorText = document.getElementById('library-search-error-text');
              return {
                results: results.length,
                marks: marks.length,
                site: sites.length ? (sites[0].textContent || '') : '',
                text: text.slice(0, 600),
                error: errorBox && !errorBox.classList.contains('hidden') && errorText
                  ? (errorText.textContent || '') : ''
              };
            })()
            """
            webView.evaluateJavaScript(script) { [weak self] result, _ in
                guard let self = self else { return }
                let state = result as? [String: Any] ?? [:]
                let count = (state["results"] as? NSNumber)?.intValue ?? 0
                let marks = (state["marks"] as? NSNumber)?.intValue ?? 0
                let site = state["site"] as? String ?? ""
                let text = (state["text"] as? String ?? "")
                    .split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
                let errorText = state["error"] as? String ?? ""
                if count > 0 && marks > 0
                    && site == "sheet-site" && text.contains("New words") {
                    self.checks["search_menu_results"] = true
                    self.checks["search_menu_highlights"] = true
                    self.clearSearchAndFinish(completion: completion)
                } else if Date() > deadline || !errorText.isEmpty {
                    self.checks["search_menu_results"] = count > 0
                        && site == "sheet-site" && text.contains("New words")
                    self.checks["search_menu_highlights"] = marks > 0
                    self.clearSearchAndFinish(completion: completion)
                } else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                        self.pollSearchMenuResults(deadline: deadline,
                                                   completion: completion)
                    }
                }
            }
        }

        private func clearSearchAndFinish(completion: @escaping () -> Void) {
            let script = """
            (function () {
              var input = document.getElementById('library-search');
              if (input) {
                input.value = '';
                input.dispatchEvent(new Event('input', {bubbles: true}));
              }
              return true;
            })()
            """
            webView.evaluateJavaScript(script) { _, _ in completion() }
        }

        private static func findWebView(in view: NSView?) -> WKWebView? {
            guard let view = view else { return nil }
            if let found = view as? WKWebView { return found }
            for child in view.subviews {
                if let found = findWebView(in: child) { return found }
            }
            return nil
        }

        private static func findButton(title: String, in view: NSView?) -> NSButton? {
            guard let view = view else { return nil }
            if let button = view as? NSButton, button.title == title { return button }
            for child in view.subviews {
                if let found = findButton(title: title, in: child) { return found }
            }
            return nil
        }

        private func testChangeReportSheet(completion: @escaping () -> Void) {
            let deadline = Date().addingTimeInterval(10)
            func clickReport() {
                let script = """
                (function () {
                  var cards = document.querySelectorAll('#recent .change-card');
                  var button = null;
                  for (var i = 0; i < cards.length; i++) {
                    if (cards[i].dataset.site === 'sheet-site') {
                      button = cards[i].querySelector('button[data-role="open"]');
                    }
                  }
                  if (!button) return 'waiting';
                  if (button.disabled) return 'disabled';
                  if (button.getAttribute('data-clicked') === '1') return 'clicked';
                  button.setAttribute('data-clicked', '1');
                  button.click();
                  return 'clicked';
                })()
                """
                self.webView.evaluateJavaScript(script) { [weak self] result, _ in
                    guard let self = self else { return }
                    let state = result as? String ?? ""
                    if state == "clicked" {
                        self.checks["change_report_button"] = true
                        self.waitForReportSheet(deadline: Date().addingTimeInterval(8),
                                                completion: completion)
                    } else if Date() > deadline {
                        self.checks["change_report_button"] = false
                        self.checks["report_sheet_opened"] = false
                        self.checks["report_sheet_content"] = false
                        self.checks["report_sheet_done_button"] = false
                        self.checks["report_sheet_closed"] = false
                        completion()
                    } else {
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { clickReport() }
                    }
                }
            }
            clickReport()
        }

        private func waitForReportSheet(deadline: Date, completion: @escaping () -> Void) {
            if Date() > deadline {
                self.checks["report_sheet_content"] = self.checks["report_sheet_content"] ?? false
                self.checks["report_sheet_done_button"] = self.checks["report_sheet_done_button"] ?? false
                self.checks["report_sheet_closed"] = false
                if let sheet = self.window.sheets.first {
                    self.window.endSheet(sheet)
                    sheet.orderOut(nil)
                }
                completion()
                return
            }
            guard let sheet = self.window.sheets.first else {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) {
                    self.waitForReportSheet(deadline: deadline, completion: completion)
                }
                return
            }
            self.checks["report_sheet_opened"] = sheet.title == "Change report"
            guard let reportView = Self.findWebView(in: sheet.contentView) else {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                    self.waitForReportSheet(deadline: deadline, completion: completion)
                }
                return
            }
            let probe = """
            (function () {
              var text = document.body ? document.body.innerText : "";
              return { ready: document.readyState || "", text: text.slice(0, 8000) };
            })()
            """
            reportView.evaluateJavaScript(probe) { [weak self] result, _ in
                guard let self = self else { return }
                let page = result as? [String: Any]
                let text = page?["text"] as? String ?? ""
                if (page?["ready"] as? String) == "complete",
                   text.contains("Change report"), text.contains("Old words"),
                   text.contains("New words") {
                    self.checks["report_sheet_content"] = true
                    if let done = Self.findButton(title: "Done", in: sheet.contentView) {
                        self.checks["report_sheet_done_button"] = true
                        done.performClick(nil)
                    } else {
                        self.checks["report_sheet_done_button"] = false
                        self.window.endSheet(sheet)
                        sheet.orderOut(nil)
                    }
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
                        self.checks["report_sheet_closed"] = self.window.sheets.isEmpty
                        completion()
                    }
                } else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                        self.waitForReportSheet(deadline: deadline, completion: completion)
                    }
                }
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
