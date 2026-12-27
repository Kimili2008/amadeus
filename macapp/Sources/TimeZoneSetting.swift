import Foundation

/// Settings ▸ TIME ZONE. The value lives in the core's own config (`timezone:` in config/amadeus.yaml, under the
/// core dir from AppPaths, so the dev layout and the beta install both work). The core watches that file and
/// re-reads it within seconds, so a change applies live: no core restart, no app rebuild.
/// `system` = follow this Mac; otherwise an IANA name.
enum TimeZoneSetting {
    static let system = "system"
    static let common = [
        "Europe/London", "Europe/Paris", "Europe/Berlin", "Asia/Shanghai", "Asia/Hong_Kong", "Asia/Tokyo",
        "Asia/Singapore", "Asia/Kolkata", "Australia/Sydney", "America/New_York", "America/Chicago",
        "America/Denver", "America/Los_Angeles", "UTC",
    ]

    static var configURL: URL {
        URL(fileURLWithPath: AppPaths.current.coreDir).appendingPathComponent("config/amadeus.yaml")
    }

    private static let line = try! NSRegularExpression(
        pattern: #"^timezone:[ \t]*("[^"]*"|'[^']*'|[^\s#]+)(.*)$"#, options: [.anchorsMatchLines])

    /// The top-level `timezone:` value of a config text (quotes stripped); nil if the key is absent.
    static func parse(_ text: String) -> String? {
        let ns = text as NSString
        guard let m = line.firstMatch(in: text, range: NSRange(location: 0, length: ns.length)) else { return nil }
        var v = ns.substring(with: m.range(at: 1))
        if v.count >= 2, let f = v.first, f == "\"" || f == "'", v.last == f { v = String(v.dropFirst().dropLast()) }
        return v
    }

    /// The same text with the `timezone:` line set to `value` (its trailing comment is kept). The key is added at
    /// the top if it is missing. Every other line is untouched, so comments elsewhere survive.
    static func rewrite(_ text: String, to value: String) -> String {
        let ns = text as NSString
        if let m = line.firstMatch(in: text, range: NSRange(location: 0, length: ns.length)) {
            let rest = ns.substring(with: m.range(at: 2))
            return ns.replacingCharacters(in: m.range, with: "timezone: \(value)\(rest)")
        }
        return "timezone: \(value)\n" + text
    }

    static func isValid(_ id: String) -> Bool { id == system || TimeZone(identifier: id) != nil }

    static func read() -> String {
        guard let t = try? String(contentsOf: configURL, encoding: .utf8) else { return system }
        return parse(t) ?? system
    }

    @discardableResult
    static func set(_ id: String) -> Bool {
        guard isValid(id) else { Log.warn("timezone: refused unknown zone \(id)"); return false }
        do {
            let t = try String(contentsOf: configURL, encoding: .utf8)
            try rewrite(t, to: id).write(to: configURL, atomically: true, encoding: .utf8)
            Log.info("timezone: set to \(id) in \(configURL.path) (the core re-reads it live)")
            return true
        } catch {
            Log.error("timezone: could not write \(configURL.path): \(error.localizedDescription)")
            return false
        }
    }

    /// Options in menu order: follow the Mac, the common zones, and the current explicit zone if it is none of them.
    static func options(current: String) -> [String] {
        var o = [system] + common
        if current != system, !o.contains(current) { o.insert(current, at: 1) }
        return o
    }

    static func step(by d: Int) {
        let cur = read()
        let o = options(current: cur)
        let i = o.firstIndex(of: cur) ?? 0
        set(o[((i + d) % o.count + o.count) % o.count])
    }

    static func json() -> [String: Any] {
        let cur = read()
        return [
            "setting": cur,
            "options": options(current: cur),
            "system": TimeZone.current.identifier,
            "writable": FileManager.default.isWritableFile(atPath: configURL.path),
        ]
    }
}
