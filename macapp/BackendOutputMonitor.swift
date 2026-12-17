import Foundation

final class BackendOutputMonitor {
    private var standardOutputText = ""
    private var standardErrorText = ""
    private var interfaceURLFound = false
    private let readQueue = DispatchQueue(label: "sitegrab.app.io")

    func reset() {
        standardOutputText = ""
        standardErrorText = ""
        interfaceURLFound = false
    }

    func attach(to task: Process, outPipe: Pipe, errPipe: Pipe,
                onInterfaceURL: @escaping (URL) -> Void,
                onExit: @escaping (Process, Int32, String) -> Void) {
        outPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            guard let chunk = Self.readAvailableText(from: handle) else { return }
            self?.readQueue.async {
                guard let self = self else { return }
                Self.appendOutput(chunk, to: &self.standardOutputText, limit: 40000, keep: 20000)
                if !self.interfaceURLFound, let url = Self.interfaceURL(in: self.standardOutputText) {
                    self.interfaceURLFound = true
                    DispatchQueue.main.async {
                        onInterfaceURL(url)
                    }
                }
            }
        }
        errPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            guard let chunk = Self.readAvailableText(from: handle) else { return }
            self?.readQueue.async {
                guard let self = self else { return }
                Self.appendOutput(chunk, to: &self.standardErrorText, limit: 12000, keep: 6000)
            }
        }
        task.terminationHandler = { [weak self] finished in
            outPipe.fileHandleForReading.readabilityHandler = nil
            errPipe.fileHandleForReading.readabilityHandler = nil
            self?.readQueue.async {
                guard let self = self else { return }
                let rest = errPipe.fileHandleForReading.readDataToEndOfFile()
                if !rest.isEmpty {
                    self.standardErrorText += String(decoding: rest, as: UTF8.self)
                }
                let detail = self.standardErrorText
                DispatchQueue.main.async {
                    onExit(finished, finished.terminationStatus, detail)
                }
            }
        }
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
}
