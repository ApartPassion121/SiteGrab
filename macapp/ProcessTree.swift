import Darwin
import Foundation

enum ProcessTree {
    private static func descendants(of root: pid_t) -> [pid_t] {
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

    static func killTree(_ task: Process) {
        let children = descendants(of: task.processIdentifier)
        for child in children.reversed() {
            kill(child, SIGKILL)
        }
        if task.isRunning {
            kill(task.processIdentifier, SIGKILL)
        }
    }
}
