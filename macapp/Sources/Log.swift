import Foundation

/// Append-only log file with size-based rotation (file -> file.1 at `maxBytes`).
/// Thread-safe; writes happen on a private serial queue. Never logs environment values.
final class RotatingLog: @unchecked Sendable {
    let url: URL
    let maxBytes: UInt64
    private let queue: DispatchQueue
    private var handle: FileHandle?

    init(url: URL, maxBytes: UInt64 = 5 * 1024 * 1024) {
        self.url = url
        self.maxBytes = maxBytes
        self.queue = DispatchQueue(label: "amadeus.log." + url.lastPathComponent)
    }

    static var directory: URL {
        let lib = FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Library")
        return lib.appendingPathComponent("Logs/Amadeus", isDirectory: true)
    }

    func write(_ data: Data) {
        queue.async { self.writeLocked(data) }
    }

    func line(_ text: String) {
        let ts = RotatingLog.stamp()
        write(Data("\(ts) \(text)\n".utf8))
    }

    /// Synchronous flush, used at termination.
    func sync() { queue.sync {} }

    private func writeLocked(_ data: Data) {
        let fm = FileManager.default
        if handle == nil {
            try? fm.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            if !fm.fileExists(atPath: url.path) { fm.createFile(atPath: url.path, contents: nil) }
            handle = try? FileHandle(forWritingTo: url)
            _ = try? handle?.seekToEnd()
        }
        guard let h = handle else { return }
        if let size = try? h.offset(), size + UInt64(data.count) > maxBytes {
            try? h.close()
            handle = nil
            let old = url.appendingPathExtension("1")
            try? fm.removeItem(at: old)
            try? fm.moveItem(at: url, to: old)
            fm.createFile(atPath: url.path, contents: nil)
            handle = try? FileHandle(forWritingTo: url)
        }
        try? handle?.write(contentsOf: data)
    }

    private static func stamp() -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd HH:mm:ss.SSS"
        return f.string(from: Date())
    }
}

enum Log {
    static let app = RotatingLog(url: RotatingLog.directory.appendingPathComponent("app.log"))
    static let startAll = RotatingLog(url: RotatingLog.directory.appendingPathComponent("start-all.log"))
    /// COREHEALTH: output of a core the app started on its own (`uv run amadeus run`).
    static let coreSupervised = RotatingLog(url: RotatingLog.directory.appendingPathComponent("core-supervised.log"))

    static func info(_ s: String) { app.line("[info] " + s) }
    static func warn(_ s: String) { app.line("[warn] " + s) }
    static func error(_ s: String) { app.line("[error] " + s) }
}
