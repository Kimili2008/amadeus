import Foundation

/// Listens to the core hub SSE stream (GET http://127.0.0.1:12394/events) so voice
/// `window_self` actions reach the native app. Hammerspoon only looks for a
/// browser window whose title contains "Amadeus", so those actions would otherwise
/// be ignored while the app is the front end. Dim and other types are left to
/// their existing paths (the app has its own dimmer; the page already listens).
final class HubClient: NSObject, URLSessionDataDelegate {
    static let url = URL(string: "http://127.0.0.1:12394/events")!

    var onAction: (([String: Any]) -> Void)?

    private var session: URLSession?
    private var task: URLSessionDataTask?
    private var buffer = Data()
    private var retry: Timer?
    private var started = false

    func start() {
        guard !started else { return }
        started = true
        connect()
    }

    func stop() {
        started = false
        retry?.invalidate()
        retry = nil
        task?.cancel()
        task = nil
        session?.invalidateAndCancel()
        session = nil
    }

    private func connect() {
        retry?.invalidate()
        task?.cancel()
        buffer = Data()
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 60 * 60 * 24
        cfg.timeoutIntervalForResource = 60 * 60 * 24
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        session?.invalidateAndCancel()
        session = URLSession(configuration: cfg, delegate: self, delegateQueue: .main)
        var req = URLRequest(url: Self.url)
        req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        task = session?.dataTask(with: req)
        task?.resume()
        Log.info("hub: connecting")
    }

    private func scheduleReconnect() {
        retry?.invalidate()
        retry = Timer.scheduledTimer(withTimeInterval: 3, repeats: false) { [weak self] _ in
            self?.connect()
        }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        buffer.append(data)
        let sep = Data([0x0a, 0x0a])
        while let range = buffer.range(of: sep) {
            let chunk = buffer.subdata(in: buffer.startIndex..<range.lowerBound)
            buffer.removeSubrange(buffer.startIndex..<range.upperBound)
            parseEvent(chunk)
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard started else { return }
        let why = error?.localizedDescription ?? "eof"
        Log.info("hub: stream ended (\(why)); retry in 3s")
        scheduleReconnect()
    }

    private func parseEvent(_ data: Data) {
        guard let text = String(data: data, encoding: .utf8) else { return }
        var event = "message"
        var payload = ""
        for raw in text.split(separator: "\n", omittingEmptySubsequences: false) {
            let line = String(raw)
            if line.hasPrefix(":") { continue } // comment / keepalive
            if line.hasPrefix("event:") {
                event = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
            } else if line.hasPrefix("data:") {
                let part = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                if !payload.isEmpty { payload += "\n" }
                payload += part
            }
        }
        guard event == "action" else { return }
        guard let bytes = payload.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: bytes) as? [String: Any] else { return }
        onAction?(obj)
    }
}
