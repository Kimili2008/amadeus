import Foundation

/// Receives native window and study actions from the loopback hub.
enum CoreHub {
    static func request(_ url: URL, timeout: TimeInterval = 3) -> URLRequest {
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        let path = AppPaths.current.coreDir + "/data/state/hub-token"
        if url.host == "127.0.0.1", url.port == Int(Brand.current.hubPort),
           let token = try? String(contentsOfFile: path, encoding: .utf8) {
            request.setValue(token.trimmingCharacters(in: .whitespacesAndNewlines), forHTTPHeaderField: "X-Anagno-Token")
        }
        return request
    }

    static func post(_ path: String, _ body: [String: Any]) {
        guard let url = URL(string: Brand.current.hubBase + "/" + path) else { return }
        var request = self.request(url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try? JSONSerialization.data(withJSONObject: body)
        URLSession.shared.dataTask(with: request).resume()
    }
}

final class HubClient: NSObject, URLSessionDataDelegate {
    static let url = URL(string: Brand.current.hubBase + "/events")!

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
        var req = CoreHub.request(Self.url, timeout: 86400)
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
