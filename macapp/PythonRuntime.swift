import Darwin
import Foundation

enum PythonRuntime {
    static func environment(pythonPath: String) -> [String: String] {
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

    static func find() -> (path: String?, error: String?) {
        let environment = ProcessInfo.processInfo.environment
        if let override = environment["SITEGRAB_PYTHON"]?
            .trimmingCharacters(in: .whitespacesAndNewlines), !override.isEmpty {
            let path = (override as NSString).expandingTildeInPath
            if valid(path) {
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
            if valid(candidate) {
                return (candidate, nil)
            }
        }
        return (nil, "No Python 3.9 or newer program was found on this Mac.")
    }

    private static func valid(_ path: String) -> Bool {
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

}
