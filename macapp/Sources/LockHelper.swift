import Foundation
import Darwin

/// LOCK1: client for the root lock helper (phase 0, lockhelper/). One JSON line per connection on
/// /var/run/amadeus-lock.sock; only `status` and `start` exist (there is no stop). Blocking calls:
/// run them off the main thread.
enum LockHelper {
    static let socketPath = "/var/run/amadeus-lock.sock"
    static let statePath = "/Library/Application Support/AmadeusLock/state.json"   // root-owned, 0644
    static let logPath = "/Library/Logs/AmadeusLock/helper.log"                     // root-owned, 0644

    struct Status {
        var reachable: Bool
        var locked: Bool
        var kind: String?
        var start: String?
        var end: String?
        var blockedCount: Int?      // nil = this helper build has no blocked_count field
        var error: String?
        var sleepRule: SleepRuleStatus?             // LOCK3; nil = helper build without sleep_rule
        var handoverFrom: (kind: String, end: Date)? = nil   // LOCK3: this sleep lock took over from a study / test lock
    }

    /// LOCK3: `status.sleep_rule` (also in the reply to `sleep_rule`).
    struct SleepRuleStatus: Equatable {
        var enabled: Bool
        var nextStart: Date?
        var nextEnd: Date?
        var window: String?     // "HH:MM-HH:MM"
        var test: Bool
        var sites: Int?
        var apps: Int?

        static func from(_ any: Any?) -> SleepRuleStatus? {
            guard let o = any as? [String: Any] else { return nil }
            return SleepRuleStatus(enabled: (o["enabled"] as? Bool) ?? false,
                                   nextStart: (o["next_start"] as? String).flatMap(LockHelper.parseISO),
                                   nextEnd: (o["next_end"] as? String).flatMap(LockHelper.parseISO),
                                   window: o["window"] as? String, test: (o["test"] as? Bool) ?? false,
                                   sites: (o["sites"] as? NSNumber)?.intValue, apps: (o["apps"] as? NSNumber)?.intValue)
        }
    }

    /// Sends one request and returns the parsed reply, or nil when the helper is not reachable.
    static func send(_ obj: [String: Any], timeout: Int = 5) -> [String: Any]? {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        if fd < 0 { return nil }
        defer { close(fd) }
        var one: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
        var tv = timeval(tv_sec: timeout, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let path = Array(socketPath.utf8CString)
        withUnsafeMutableBytes(of: &addr.sun_path) { raw in
            for (i, b) in path.enumerated() where i < raw.count { raw[i] = UInt8(bitPattern: b) }
        }
        addr.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        let rc = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        if rc != 0 { return nil }
        guard var data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) else { return nil }
        data.append(0x0A)
        let wrote = data.withUnsafeBytes { write(fd, $0.baseAddress, $0.count) }
        if wrote != data.count { return nil }
        var reply = Data()
        var chunk = [UInt8](repeating: 0, count: 4096)
        while reply.count < (1 << 20) {
            let n = read(fd, &chunk, chunk.count)
            if n <= 0 { break }
            reply.append(contentsOf: chunk[0..<n])
            if chunk[0..<n].contains(0x0A) { break }
        }
        guard let o = try? JSONSerialization.jsonObject(with: reply) as? [String: Any] else { return nil }
        return o
    }

    static func status() -> Status {
        guard let r = send(["cmd": "status"], timeout: 3) else {
            return Status(reachable: false, locked: false, error: "no_daemon")
        }
        let locked = (r["state"] as? String) == "locked"
        var st = Status(reachable: true, locked: locked, kind: r["kind"] as? String, start: r["start"] as? String,
                        end: r["end"] as? String, blockedCount: (r["blocked_count"] as? NSNumber)?.intValue,
                        error: (r["ok"] as? Bool) == false ? (r["error"] as? String ?? "error") : nil,
                        sleepRule: SleepRuleStatus.from(r["sleep_rule"]))
        if let h = r["handover_from"] as? [String: Any], let k = h["kind"] as? String,
           let e = (h["end"] as? String).flatMap(parseISO) { st.handoverFrom = (k, e) }
        return st
    }

    /// LOCK3: `{"cmd":"sleep_rule","enabled",...}`. The helper refuses it while any lock runs (`locked`).
    /// testWindow = ("HH:MM", "HH:MM") replaces 00:00-06:00 (2-10 min, developer test only).
    static func sleepRule(enabled: Bool, sites: [String], apps: [String], testWindow: (String, String)?) -> (Bool, String?, [String: Any]) {
        var req: [String: Any] = ["cmd": "sleep_rule", "enabled": enabled]
        if enabled { req["sites"] = sites; req["apps"] = apps }
        if enabled, let tw = testWindow { req["test_window"] = ["start": tw.0, "end": tw.1] }
        guard let r = send(req, timeout: 5) else { return (false, "no_daemon", [:]) }
        if (r["ok"] as? Bool) == true { return (true, nil, r) }
        return (false, (r["error"] as? String) ?? "error", r)
    }

    /// (ok, error code, reply)
    static func start(kind: String, end: Date, sites: [String], apps: [String]) -> (Bool, String?, [String: Any]) {
        let req: [String: Any] = ["cmd": "start", "kind": kind, "end": iso(end), "sites": sites, "apps": apps]
        guard let r = send(req, timeout: 10) else { return (false, "no_daemon", [:]) }
        if (r["ok"] as? Bool) == true { return (true, nil, r) }
        return (false, (r["error"] as? String) ?? "error", r)
    }

    /// The helper's state file (readable by everyone): kind, start, end, ended. nil = missing / unreadable.
    static func stateFile() -> (kind: String, start: Date?, end: Date, ended: Bool)? {
        guard let d = FileManager.default.contents(atPath: statePath),
              let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              let kind = o["kind"] as? String, let e = (o["end"] as? String).flatMap(parseISO) else { return nil }
        return (kind, (o["start"] as? String).flatMap(parseISO), e, (o["ended"] as? Bool) ?? false)
    }

    /// Fallback for helpers without `blocked_count`: distinct apps blocked since `since`, from the helper log
    /// (`app_blocked` is logged once per app per lock). Reads only the last 512 KB.
    static func blockedFromLog(since: Date) -> Int? {
        guard let h = FileHandle(forReadingAtPath: logPath) else { return nil }
        defer { try? h.close() }
        let size = (try? h.seekToEnd()) ?? 0
        let from = size > 512 * 1024 ? size - 512 * 1024 : 0
        try? h.seek(toOffset: from)
        guard let data = try? h.readToEnd(), let text = String(data: data, encoding: .utf8) else { return nil }
        var n = 0
        for line in text.split(separator: "\n") where line.contains("\"app_blocked\"") {
            guard let o = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any] else { continue }
            let ts = (o["ts"] as? String).flatMap(parseISO) ?? (o["time"] as? String).flatMap(parseISO)
            if let ts, ts >= since { n += 1 }
        }
        return n
    }

    static func iso(_ d: Date) -> String {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        f.timeZone = TimeZone(identifier: "UTC")
        return f.string(from: d)
    }

    static func parseISO(_ s: String) -> Date? {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        if let d = f.date(from: s) { return d }
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f.date(from: s)
    }
}

/// LOCK1: `blocklist.yaml` (bundled into the app's Resources by build.sh). Only the small YAML subset that
/// file uses: nested `key:` maps by indentation, flow lists `[a, b]` that may span lines, `#` comments.
struct Blocklist {
    var modes: [String: [String]] = [:]
    var sites: [String: [String]] = [:]     // category -> domains
    var apps: [String: [String]] = [:]      // category -> bundle IDs

    /// The card's first chips, in this order (as in the mockup); the rest of the mode's categories are "+N".
    static let cardOrder = ["social", "video", "games", "shopping", "news"]

    static func load() -> Blocklist? {
        var candidates = [Bundle.main.url(forResource: "blocklist", withExtension: "yaml")]
        #if !STANDALONE
        candidates.append(FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Developer/amadeus-app/blocklist.yaml"))
        #endif
        for u in candidates.compactMap({ $0 }) {
            if let t = try? String(contentsOf: u, encoding: .utf8), let b = parse(t), !(b.modes["study"] ?? []).isEmpty { return b }
        }
        return nil
    }

    static func parse(_ text: String) -> Blocklist? {
        // 1. strip comments, 2. join flow lists that span lines
        var logical: [String] = []
        var pending: String?
        for raw in text.components(separatedBy: "\n") {
            var line = raw
            if let h = line.firstIndex(of: "#") { line = String(line[..<h]) }
            if line.trimmingCharacters(in: .whitespaces).isEmpty { continue }
            if var p = pending {
                p += " " + line.trimmingCharacters(in: .whitespaces)
                if p.filter({ $0 == "[" }).count <= p.filter({ $0 == "]" }).count { logical.append(p); pending = nil } else { pending = p }
                continue
            }
            if line.filter({ $0 == "[" }).count > line.filter({ $0 == "]" }).count { pending = line } else { logical.append(line) }
        }
        if let p = pending { logical.append(p) }
        // 3. walk with an indentation stack
        var b = Blocklist()
        var stack: [(indent: Int, key: String)] = []
        for line in logical {
            let indent = line.prefix(while: { $0 == " " }).count
            let body = line.trimmingCharacters(in: .whitespaces)
            guard let colon = body.firstIndex(of: ":") else { continue }
            let key = String(body[..<colon]).trimmingCharacters(in: .whitespaces)
            let value = String(body[body.index(after: colon)...]).trimmingCharacters(in: .whitespaces)
            while let last = stack.last, last.indent >= indent { stack.removeLast() }
            let path = stack.map { $0.key } + [key]
            if value.isEmpty { stack.append((indent, key)); continue }
            guard value.hasPrefix("["), value.hasSuffix("]") else { continue }
            let items = value.dropFirst().dropLast().split(separator: ",")
                .map { $0.trimmingCharacters(in: .whitespaces).trimmingCharacters(in: CharacterSet(charactersIn: "\"'")) }
                .filter { !$0.isEmpty }
            if path.count == 2 && path[0] == "modes" { b.modes[path[1]] = items }
            else if path.count == 3 && path[0] == "categories" && path[2] == "sites" { b.sites[path[1]] = items }
            else if path.count == 3 && path[0] == "categories" && path[2] == "apps" { b.apps[path[1]] = items }
        }
        return b
    }

    func categories(_ mode: String) -> [String] { modes[mode] ?? [] }

    /// Card chips: [(LABEL, site count)] for the first five, and the number of further categories.
    func cardChips(_ mode: String) -> (chips: [(String, Int)], more: Int) {
        let cats = categories(mode)
        var first = Self.cardOrder.filter { cats.contains($0) }
        for c in cats where first.count < 5 && !first.contains(c) { first.append(c) }
        let chips = first.prefix(5).map { (Self.label($0), sites[$0]?.count ?? 0) }
        return (chips, max(0, cats.count - chips.count))
    }

    /// LIST page: every category of the mode with its site count (and app count).
    func listRows(_ mode: String) -> [[String: Any]] {
        categories(mode).map { ["name": Self.label($0), "sites": sites[$0]?.count ?? 0, "apps": apps[$0]?.count ?? 0] }
    }

    /// All domains / bundle IDs of the mode, deduplicated, in file order, lowercased domains.
    func plan(_ mode: String) -> (sites: [String], apps: [String]) {
        var s: [String] = [], a: [String] = [], seenS = Set<String>(), seenA = Set<String>()
        for c in categories(mode) {
            for d in sites[c] ?? [] { let x = d.lowercased(); if seenS.insert(x).inserted { s.append(x) } }
            for id in apps[c] ?? [] where seenA.insert(id.lowercased()).inserted { a.append(id) }
        }
        return (s, a)
    }

    static func label(_ cat: String) -> String { cat.replacingOccurrences(of: "_", with: " ").uppercased() }
}
