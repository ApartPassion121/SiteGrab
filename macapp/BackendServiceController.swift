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
    private let output = BackendOutputMonitor()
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
        output.reset()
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

        output.reset()
        backendProcess = task

        output.attach(to: task, outPipe: outPipe, errPipe: errPipe,
                      onInterfaceURL: { [weak self] url in self?.handleBackendReady(url: url) },
                      onExit: { [weak self] finished, status, detail in
                          self?.handleBackendExit(task: finished, status: status, detail: detail)
                      })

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
