import Foundation

enum ServicePhase {
    case stopped
    case starting
    case running
    case stopping
}

struct StartupFailure {
    let title: String
    let message: String
    let detail: String
    let linkTitle: String?
    let linkHref: String?
}

final class BackendServiceController {
    private let launcherURL: URL
    private let helperRootURL: URL
    private let pythonLink: String
    private var backendProcess: Process?
    private var standardOutputText = ""
    private var standardErrorText = ""
    private var interfaceURLFound = false
    private let pipeReadQueue = DispatchQueue(label: "sitegrab.app.io")
    private var startupTimer: DispatchWorkItem?
    private var forceKillTimer: DispatchWorkItem?
    private var quitWaitingForExit = false
    private var startupTimedOut = false
    private(set) var phase: ServicePhase = .stopped
    private(set) var serverURL: URL?

    var onPhaseChanged: ((ServicePhase) -> Void)?
    var onReady: ((URL) -> Void)?
    var onStopped: (() -> Void)?
    var onStartupFailed: ((StartupFailure) -> Void)?
    var onUnexpectedExit: ((String) -> Void)?
    var onTerminationComplete: (() -> Void)?

    var canStart: Bool {
        phase == .stopped && backendProcess == nil
    }

    var canStop: Bool {
        phase == .running || phase == .starting
    }

    init(launcherURL: URL, helperRootURL: URL, pythonLink: String) {
        self.launcherURL = launcherURL
        self.helperRootURL = helperRootURL
        self.pythonLink = pythonLink
    }

    func start() {
        guard canStart else { return }
        startupTimedOut = false
        standardOutputText = ""
        standardErrorText = ""
        interfaceURLFound = false
        serverURL = nil
        phase = .starting
        onPhaseChanged?(phase)
        DispatchQueue.main.async { [weak self] in
            self?.launchBackend()
        }
    }

    func beginStop() {
        guard canStop else { return }
        phase = .stopping
        startupTimer?.cancel()
        startupTimer = nil
        onPhaseChanged?(phase)
    }

    func terminateOrFinishStop() {
        guard let task = backendProcess else {
            finishStop()
            return
        }
        if task.isRunning {
            task.terminate()
            scheduleForceKill(for: task)
        }
    }

    func handleApplicationShouldTerminate() -> Bool {
        guard let task = backendProcess, task.isRunning else {
            return false
        }
        if !quitWaitingForExit {
            quitWaitingForExit = true
            startupTimer?.cancel()
            startupTimer = nil
            phase = .stopping
            onPhaseChanged?(phase)
            task.terminate()
            scheduleForceKill(for: task)
            DispatchQueue.main.asyncAfter(deadline: .now() + 5.0) { [weak self] in
                guard let self = self, self.quitWaitingForExit else { return }
                if let running = self.backendProcess, running.isRunning {
                    ProcessTree.killTree(running)
                }
                self.quitWaitingForExit = false
                self.completeTermination()
            }
        }
        return true
    }

    func terminateIfRunning() {
        if let task = backendProcess, task.isRunning {
            task.terminate()
        }
    }

    private func launchBackend() {
        guard phase == .starting, backendProcess == nil else { return }
        guard FileManager.default.isExecutableFile(atPath: launcherURL.path) else {
            failStartup(StartupFailure(
                title: "SiteGrab is not complete.",
                message: "The app cannot find its SiteGrab files. Build SiteGrab.app again.",
                detail: launcherURL.path,
                linkTitle: nil,
                linkHref: nil))
            return
        }
        let python = PythonRuntime.find()
        guard let pythonPath = python.path else {
            let overrideError = python.error?.hasPrefix("SITEGRAB_PYTHON") == true
            failStartup(StartupFailure(
                title: "SiteGrab needs Python 3.9 or newer.",
                message: overrideError
                    ? "Fix SITEGRAB_PYTHON, or install Python from python.org. Then press Start again."
                    : "Install Python from python.org, then press Start again.",
                detail: python.error ?? "",
                linkTitle: "Download Python",
                linkHref: pythonLink))
            return
        }

        let task = Process()
        task.executableURL = URL(fileURLWithPath: pythonPath)
        task.arguments = [launcherURL.path, "--gui", "--no-browser", "--port", "0"]
        task.currentDirectoryURL = helperRootURL
        task.environment = PythonRuntime.environment(pythonPath: pythonPath)
        task.standardInput = FileHandle.nullDevice

        let outPipe = Pipe()
        let errPipe = Pipe()
        task.standardOutput = outPipe
        task.standardError = errPipe

        standardOutputText = ""
        standardErrorText = ""
        interfaceURLFound = false
        backendProcess = task

        outPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            guard let chunk = Self.readAvailableText(from: handle) else { return }
            self?.pipeReadQueue.async {
                guard let self = self else { return }
                Self.appendOutput(chunk, to: &self.standardOutputText, limit: 40000, keep: 20000)
                if !self.interfaceURLFound, let url = PythonRuntime.interfaceURL(in: self.standardOutputText) {
                    self.interfaceURLFound = true
                    DispatchQueue.main.async { [weak self] in
                        self?.handleBackendReady(url: url)
                    }
                }
            }
        }
        errPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            guard let chunk = Self.readAvailableText(from: handle) else { return }
            self?.pipeReadQueue.async {
                guard let self = self else { return }
                Self.appendOutput(chunk, to: &self.standardErrorText, limit: 12000, keep: 6000)
            }
        }
        task.terminationHandler = { [weak self] finished in
            outPipe.fileHandleForReading.readabilityHandler = nil
            errPipe.fileHandleForReading.readabilityHandler = nil
            self?.pipeReadQueue.async {
                guard let self = self else { return }
                let rest = errPipe.fileHandleForReading.readDataToEndOfFile()
                if !rest.isEmpty {
                    self.standardErrorText += String(decoding: rest, as: UTF8.self)
                }
                let detail = self.standardErrorText
                DispatchQueue.main.async { [weak self] in
                    self?.handleBackendExit(task: finished,
                                            status: finished.terminationStatus,
                                            detail: detail)
                }
            }
        }

        do {
            try task.run()
        } catch {
            outPipe.fileHandleForReading.readabilityHandler = nil
            errPipe.fileHandleForReading.readabilityHandler = nil
            backendProcess = nil
            failStartup(StartupFailure(
                title: "SiteGrab could not start.",
                message: "The local SiteGrab service could not start. Press Start to try again.",
                detail: error.localizedDescription,
                linkTitle: nil,
                linkHref: nil))
            return
        }

        let timer = DispatchWorkItem { [weak self] in
            guard let self = self, self.phase == .starting, let running = self.backendProcess else { return }
            self.startupTimedOut = true
            running.terminate()
            self.scheduleForceKill(for: running)
        }
        startupTimer = timer
        DispatchQueue.main.asyncAfter(deadline: .now() + 20.0, execute: timer)
    }

    private static func readAvailableText(from handle: FileHandle) -> String? {
        let data = handle.availableData
        guard !data.isEmpty else {
            handle.readabilityHandler = nil
            return nil
        }
        return String(decoding: data, as: UTF8.self)
    }

    private static func appendOutput(_ chunk: String, to text: inout String, limit: Int, keep: Int) {
        text += chunk
        if text.count > limit {
            text = String(text.suffix(keep))
        }
    }

    private func handleBackendReady(url: URL) {
        guard phase == .starting, backendProcess != nil else { return }
        startupTimer?.cancel()
        startupTimer = nil
        serverURL = url
        phase = .running
        onPhaseChanged?(phase)
        onReady?(url)
    }

    private func scheduleForceKill(for task: Process) {
        forceKillTimer?.cancel()
        let work = DispatchWorkItem { [weak self, weak task] in
            guard let self = self, let task = task,
                  self.backendProcess === task, task.isRunning else { return }
            ProcessTree.killTree(task)
        }
        forceKillTimer = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 4.0, execute: work)
    }

    private func handleBackendExit(task: Process, status: Int32, detail: String) {
        guard backendProcess === task else { return }
        startupTimer?.cancel()
        startupTimer = nil
        forceKillTimer?.cancel()
        forceKillTimer = nil
        let wasStopping = phase == .stopping
        let wasStarting = phase == .starting
        let timedOut = startupTimedOut
        let hadURL = serverURL != nil
        backendProcess = nil
        serverURL = nil
        startupTimedOut = false

        if quitWaitingForExit {
            quitWaitingForExit = false
            completeTermination()
            return
        }

        if wasStopping {
            finishStop()
            return
        }
        let clean = detail.trimmingCharacters(in: .whitespacesAndNewlines)
        if wasStarting || timedOut {
            let title = timedOut ? "SiteGrab did not start in time." : "SiteGrab could not start."
            let message = "Press Start to try again."
            let extra = clean.isEmpty ? "The local service stopped before it was ready (exit code \(status))." : clean
            phase = .stopped
            onPhaseChanged?(phase)
            onStartupFailed?(StartupFailure(title: title, message: message, detail: extra,
                                           linkTitle: nil, linkHref: nil))
        } else if hadURL && status == 0 {
            finishStop()
        } else {
            let extra = clean.isEmpty ? "The local service closed with exit code \(status)." : clean
            phase = .stopped
            onPhaseChanged?(phase)
            onUnexpectedExit?(extra)
        }
    }

    private func finishStop() {
        serverURL = nil
        phase = .stopped
        onPhaseChanged?(phase)
        onStopped?()
    }

    private func failStartup(_ failure: StartupFailure) {
        startupTimer?.cancel()
        startupTimer = nil
        forceKillTimer?.cancel()
        forceKillTimer = nil
        if let task = backendProcess, task.isRunning {
            task.terminate()
        }
        backendProcess = nil
        serverURL = nil
        phase = .stopped
        onPhaseChanged?(phase)
        onStartupFailed?(failure)
    }

    private func completeTermination() {
        backendProcess = nil
        onTerminationComplete?()
    }
}
