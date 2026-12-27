// Pure logic: constants, allow-list, protocol parsing, validation and caps.
// Nothing in this file touches the file system or needs root, so selftest can cover it.

import Foundation

enum Consts {
    static let socketPath = "/var/run/amadeus-lock.sock"
    static let stateDir = "/Library/Application Support/AmadeusLock"
    static let statePath = stateDir + "/state.json"
    static let hostsOrigPath = stateDir + "/hosts.orig"
    static let lockFilePath = stateDir + "/.state.lock"
    static let sleepRulePath = stateDir + "/sleep-rule.json"   // LOCK3: nightly sleep rule (root, 0644)
    static let logDir = "/Library/Logs/AmadeusLock"
    static let logPath = logDir + "/helper.log"
    static let hostsPath = "/private/etc/hosts"
    static let pfctl = "/sbin/pfctl"
    static let pfAnchor = "com.apple/amadeus-lock"

    static let maxSites = 500
    static let maxApps = 100
    static let maxRequestBytes = 1 << 20

    static let testCap: TimeInterval = 10 * 60
    static let studyCap: TimeInterval = 2 * 60 * 60
    static let sleepCap: TimeInterval = 8 * 60 * 60
    static let sleepLatestHour = 6

    // LOCK3: the nightly sleep window, fixed in code (minutes after local midnight): 00:00-06:00.
    static let sleepWindowStart = 0
    static let sleepWindowEnd = 6 * 60
    // Developer test window: 2-10 minutes long.
    static let testWindowMin = 2
    static let testWindowMax = 10
    // The cleanup job ends a lock only this long after its end time, so the daemon (0.5 s loop) always
    // does the gapless study -> sleep hand-over first. The daemon itself ends locks on time.
    static let cleanupGrace: TimeInterval = 15

    // pf block table and the saved `resolved_ips` list share this cap.
    static let maxBlockIPs = 8192
    // DNS lookup schedule: normal interval, and the fast retry while any site has no IP yet.
    static let resolveInterval: TimeInterval = 300
    static let resolveRetryInterval: TimeInterval = 10
    static let resolveRetryLogInterval: TimeInterval = 60
    // Public resolvers tried after the system resolvers. Port 53 to them stays open during a lock
    // (the DoH block in the anchor only covers ports 443 and 853).
    static let fallbackResolvers = ["1.1.1.1", "8.8.8.8"]
    static let maxSystemResolvers = 3
}

// Hard-coded allow-list. Copied from blocklist.yaml `always_allow`, plus the extras required
// by the LOCK0 brief (localhost, 127.0.0.1, apple.com, icloud.com).
enum AllowList {
    static let sites: [String] = [
        // blocklist.yaml always_allow.sites
        "university", "canvas.university", "outlook.office.com", "office.com", "microsoftonline.com",
        "apple.com", "icloud.com", "openrouter.ai", "fish.audio", "localhost",
        // brief extras (apple.com, icloud.com, localhost already above)
        "127.0.0.1",
    ]

    static let apps: [String] = [
        // blocklist.yaml always_allow.apps
        "com.apple.mobilephone", "com.apple.FaceTime", "com.apple.MobileSMS", "com.apple.mail",
        "com.apple.systempreferences", "com.apple.finder", "com.apple.Terminal",
        "com.apple.ActivityMonitor", "com.kimi.amadeus",
    ]

    // Extra safety: system UI processes that must never be killed, otherwise the session breaks.
    // Not in blocklist.yaml; added in phase 0 as a guard against a bad list.
    static let systemCriticalApps: [String] = [
        "com.apple.loginwindow", "com.apple.dock", "com.apple.WindowManager", "com.apple.systemuiserver",
        "com.apple.controlcenter", "com.apple.notificationcenterui", "com.apple.Spotlight",
        "com.apple.SecurityAgent", "com.apple.coreservices.uiagent", "com.apple.Settings",
    ]

    private static let appSet: Set<String> = Set((apps + systemCriticalApps).map { $0.lowercased() })

    static func siteAllowed(_ domain: String) -> Bool {
        let d = domain.lowercased()
        return sites.contains { d == $0 || d.hasSuffix("." + $0) }
    }

    static func appAllowed(_ bundleID: String) -> Bool {
        appSet.contains(bundleID.lowercased())
    }

    // Names resolved during a lock so their IPs are never put into the pf block table
    // (shared CDN addresses would otherwise also block allowed sites).
    static var resolvableSites: [String] {
        let base = sites.filter { $0 != "localhost" && $0 != "127.0.0.1" }
        return base + base.map { "www." + $0 }
    }
}

// Known DNS-over-HTTPS / DNS-over-TLS resolvers. Only ports 443 and 853 are blocked during a lock,
// so plain DNS (port 53) to these resolvers keeps working.
enum DoHList {
    static let ips: [String] = [
        "1.1.1.1", "1.0.0.1", "2606:4700:4700::1111", "2606:4700:4700::1001",       // Cloudflare
        "8.8.8.8", "8.8.4.4", "2001:4860:4860::8888", "2001:4860:4860::8844",       // Google
        "9.9.9.9", "149.112.112.112", "2620:fe::fe", "2620:fe::9",                  // Quad9
        "208.67.222.222", "208.67.220.220",                                         // OpenDNS
        "94.140.14.14", "94.140.15.15",                                             // AdGuard
        "45.90.28.0", "45.90.30.0",                                                 // NextDNS
    ]
}

enum LockKind: String, Codable {
    case test, study, sleep
}

struct ProtoError: Error, Equatable {
    let code: String
    let detail: String
    init(_ code: String, _ detail: String = "") {
        self.code = code
        self.detail = detail
    }
}

struct StartRequest: Equatable {
    let kind: String
    let end: String
    let sites: [String]
    let apps: [String]
}

// LOCK3: {"cmd":"sleep_rule","enabled":bool,"sites":[...],"apps":[...],"test_window":{"start":"HH:MM","end":"HH:MM"}}
struct SleepRuleRequest: Equatable {
    let enabled: Bool
    let sites: [String]?
    let apps: [String]?
    let testWindow: TestWindowRequest?
}

struct TestWindowRequest: Equatable {
    let start: String
    let end: String
}

enum Request: Equatable {
    case status
    case start(StartRequest)
    case sleepRule(SleepRuleRequest)
}

// Parses one request line. Rejects malformed JSON, unknown commands and unknown fields.
func parseRequest(_ line: String) -> Result<Request, ProtoError> {
    guard let data = line.data(using: .utf8),
          let obj = try? JSONSerialization.jsonObject(with: data, options: []),
          let dict = obj as? [String: Any]
    else { return .failure(ProtoError("bad_json", "request must be one JSON object")) }

    guard let cmdAny = dict["cmd"] else { return .failure(ProtoError("missing_field", "cmd")) }
    guard let cmd = cmdAny as? String else { return .failure(ProtoError("bad_field", "cmd must be a string")) }

    func unknownFields(_ allowed: Set<String>) -> ProtoError? {
        let extra = Set(dict.keys).subtracting(allowed)
        if extra.isEmpty { return nil }
        return ProtoError("unknown_field", extra.sorted().joined(separator: ","))
    }

    func stringList(_ key: String) -> Result<[String], ProtoError> {
        guard let any = dict[key] as? [Any] else { return .failure(ProtoError("bad_field", "\(key) must be an array")) }
        var out: [String] = []
        for x in any {
            guard let str = x as? String else { return .failure(ProtoError("bad_field", "\(key) must contain strings")) }
            out.append(str)
        }
        return .success(out)
    }

    switch cmd {
    case "status":
        if let e = unknownFields(["cmd"]) { return .failure(e) }
        return .success(.status)
    case "start":
        if let e = unknownFields(["cmd", "kind", "end", "sites", "apps"]) { return .failure(e) }
        for key in ["kind", "end", "sites", "apps"] where dict[key] == nil {
            return .failure(ProtoError("missing_field", key))
        }
        guard let kind = dict["kind"] as? String else { return .failure(ProtoError("bad_field", "kind must be a string")) }
        guard let end = dict["end"] as? String else { return .failure(ProtoError("bad_field", "end must be a string")) }
        guard let sitesAny = dict["sites"] as? [Any] else { return .failure(ProtoError("bad_field", "sites must be an array")) }
        guard let appsAny = dict["apps"] as? [Any] else { return .failure(ProtoError("bad_field", "apps must be an array")) }
        var sites: [String] = []
        for s in sitesAny {
            guard let str = s as? String else { return .failure(ProtoError("bad_field", "sites must contain strings")) }
            sites.append(str)
        }
        var apps: [String] = []
        for a in appsAny {
            guard let str = a as? String else { return .failure(ProtoError("bad_field", "apps must contain strings")) }
            apps.append(str)
        }
        return .success(.start(StartRequest(kind: kind, end: end, sites: sites, apps: apps)))
    case "sleep_rule":
        if let e = unknownFields(["cmd", "enabled", "sites", "apps", "test_window"]) { return .failure(e) }
        guard let enabledAny = dict["enabled"] else { return .failure(ProtoError("missing_field", "enabled")) }
        // JSONSerialization gives NSNumber for both bools and numbers: accept only a real JSON bool.
        guard let num = enabledAny as? NSNumber, CFGetTypeID(num) == CFBooleanGetTypeID() else {
            return .failure(ProtoError("bad_field", "enabled must be true or false"))
        }
        let enabled = num.boolValue
        if enabled {
            for key in ["sites", "apps"] where dict[key] == nil { return .failure(ProtoError("missing_field", key)) }
        }
        var sites: [String]? = nil, apps: [String]? = nil
        if dict["sites"] != nil {
            switch stringList("sites") { case .failure(let e): return .failure(e); case .success(let v): sites = v }
        }
        if dict["apps"] != nil {
            switch stringList("apps") { case .failure(let e): return .failure(e); case .success(let v): apps = v }
        }
        var tw: TestWindowRequest? = nil
        if let twAny = dict["test_window"] {
            guard let t = twAny as? [String: Any] else { return .failure(ProtoError("bad_field", "test_window must be an object")) }
            let extra = Set(t.keys).subtracting(["start", "end"])
            if !extra.isEmpty { return .failure(ProtoError("unknown_field", "test_window." + extra.sorted().joined(separator: ","))) }
            guard let a = t["start"] as? String, let b = t["end"] as? String else {
                return .failure(ProtoError("bad_field", "test_window needs start and end strings"))
            }
            if !enabled { return .failure(ProtoError("bad_field", "test_window needs enabled true")) }
            tw = TestWindowRequest(start: a, end: b)
        }
        return .success(.sleepRule(SleepRuleRequest(enabled: enabled, sites: sites, apps: apps, testWindow: tw)))
    default:
        return .failure(ProtoError("unknown_cmd", String(cmd.prefix(40))))
    }
}

// Domain: lowercase, ^[a-z0-9.-]+$, sane labels, no paths.
func isValidDomain(_ d: String) -> Bool {
    let bytes = Array(d.utf8)
    guard !bytes.isEmpty, bytes.count <= 253 else { return false }
    for b in bytes {
        let ok = (b >= 0x61 && b <= 0x7A) || (b >= 0x30 && b <= 0x39) || b == 0x2E || b == 0x2D
        if !ok { return false }
    }
    let labels = d.split(separator: ".", omittingEmptySubsequences: false)
    for l in labels {
        if l.isEmpty || l.count > 63 { return false }
        if l.hasPrefix("-") || l.hasSuffix("-") { return false }
    }
    return true
}

// Bundle ID: ^[A-Za-z0-9.-]+$
func isValidBundleID(_ b: String) -> Bool {
    let bytes = Array(b.utf8)
    guard !bytes.isEmpty, bytes.count <= 255 else { return false }
    for c in bytes {
        let ok = (c >= 0x61 && c <= 0x7A) || (c >= 0x41 && c <= 0x5A) || (c >= 0x30 && c <= 0x39) || c == 0x2E || c == 0x2D
        if !ok { return false }
    }
    return true
}

func parseISO(_ s: String) -> Date? {
    guard s.count <= 40 else { return nil }
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    if let d = f.date(from: s) { return d }
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return f.date(from: s)
}

func formatISO(_ d: Date) -> String {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    f.timeZone = TimeZone(identifier: "UTC")
    return f.string(from: d)
}

// The next 06:00 local time strictly after `now`.
func nextSleepDeadline(after now: Date, timeZone: TimeZone) -> Date {
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = timeZone
    var comps = cal.dateComponents([.year, .month, .day], from: now)
    comps.hour = Consts.sleepLatestHour
    comps.minute = 0
    comps.second = 0
    let today = cal.date(from: comps)!
    if now < today { return today }
    return cal.date(byAdding: .day, value: 1, to: today)!
}

struct LockPlan: Equatable {
    let kind: LockKind
    let end: Date
    let sites: [String]
    let apps: [String]
    let droppedSites: [String]
    let droppedApps: [String]
}

// Full validation of a start request. The daemon calls this; the client is never trusted.
func validateStart(_ r: StartRequest, now: Date, timeZone: TimeZone) -> Result<LockPlan, ProtoError> {
    guard let kind = LockKind(rawValue: r.kind) else {
        return .failure(ProtoError("bad_kind", "kind must be test, study or sleep"))
    }
    guard let end = parseISO(r.end) else {
        return .failure(ProtoError("bad_end", "end must be ISO8601"))
    }
    if end <= now { return .failure(ProtoError("end_in_past", "end must be in the future")) }

    let length = end.timeIntervalSince(now)
    switch kind {
    case .test:
        if length > Consts.testCap { return .failure(ProtoError("cap_exceeded", "test lock is at most 10 minutes")) }
    case .study:
        if length > Consts.studyCap { return .failure(ProtoError("cap_exceeded", "study lock is at most 2 hours")) }
    case .sleep:
        if length > Consts.sleepCap { return .failure(ProtoError("cap_exceeded", "sleep lock is at most 8 hours")) }
        if end > nextSleepDeadline(after: now, timeZone: timeZone) {
            return .failure(ProtoError("cap_exceeded", "sleep lock must end at or before 06:00 local time"))
        }
    }

    switch validateLists(sites: r.sites, apps: r.apps) {
    case .failure(let e): return .failure(e)
    case .success(let l):
        return .success(LockPlan(kind: kind, end: end, sites: l.sites, apps: l.apps,
                                 droppedSites: l.droppedSites, droppedApps: l.droppedApps))
    }
}

struct ValidLists: Equatable {
    let sites: [String]
    let apps: [String]
    let droppedSites: [String]
    let droppedApps: [String]
}

// Site / app list checks shared by `start` and `sleep_rule`: sizes, formats, de-duplication, allow-list.
func validateLists(sites rs: [String], apps ra: [String]) -> Result<ValidLists, ProtoError> {
    if rs.count > Consts.maxSites { return .failure(ProtoError("too_many_sites", "at most \(Consts.maxSites)")) }
    if ra.count > Consts.maxApps { return .failure(ProtoError("too_many_apps", "at most \(Consts.maxApps)")) }
    for s in rs where !isValidDomain(s) {
        return .failure(ProtoError("invalid_site", String(s.prefix(80))))
    }
    for a in ra where !isValidBundleID(a) {
        return .failure(ProtoError("invalid_app", String(a.prefix(80))))
    }

    var sites: [String] = [], droppedSites: [String] = []
    var seen = Set<String>()
    for s in rs where seen.insert(s).inserted {
        if AllowList.siteAllowed(s) { droppedSites.append(s) } else { sites.append(s) }
    }
    var apps: [String] = [], droppedApps: [String] = []
    var seenApps = Set<String>()
    for a in ra where seenApps.insert(a.lowercased()).inserted {
        if AllowList.appAllowed(a) { droppedApps.append(a) } else { apps.append(a) }
    }
    if sites.isEmpty && apps.isEmpty {
        return .failure(ProtoError("nothing_to_block", "no sites or apps left after the allow-list"))
    }
    return .success(ValidLists(sites: sites, apps: apps, droppedSites: droppedSites, droppedApps: droppedApps))
}

// /etc/hosts section handling. Lines outside the section are never touched.
enum HostsSection {
    static let begin = "# BEGIN AMADEUS LOCK"
    static let end = "# END AMADEUS LOCK"
    static let header = "# Managed by amadeus-lockhelper. Removed automatically when the lock ends."
    // Present only when the original file had no trailing newline, so removal can restore it exactly.
    static let noEOLMarker = "# amadeus-lock: original file had no trailing newline"

    static func hostnames(for site: String) -> [String] {
        site.hasPrefix("www.") ? [site] : [site, "www." + site]
    }

    static func contains(_ text: String) -> Bool {
        text.components(separatedBy: "\n").contains(begin)
    }

    static func add(to text: String, sites: [String]) -> String {
        let base = remove(from: text)
        var prefix = base
        var lines = [begin]
        if !base.isEmpty && !base.hasSuffix("\n") {
            prefix += "\n"
            lines.append(noEOLMarker)
        }
        lines.append(header)
        for s in sites {
            for h in hostnames(for: s) {
                lines.append("0.0.0.0 \(h)")
                lines.append(":: \(h)")
            }
        }
        lines.append(end)
        return prefix + lines.joined(separator: "\n") + "\n"
    }

    private static func isManagedLine(_ l: String) -> Bool {
        l.hasPrefix("0.0.0.0 ") || l.hasPrefix(":: ") || l == header || l == noEOLMarker
    }

    static func remove(from text: String) -> String {
        var lines = text.components(separatedBy: "\n")
        var changed = false
        while let b = lines.firstIndex(of: begin) {
            changed = true
            if let e = lines[b...].firstIndex(of: end) {
                let noEOL = lines[b..<e].contains(noEOLMarker)
                lines.removeSubrange(b...e)
                // Section was the last thing in the file and we had added a newline before it.
                if noEOL && b > 0 && b == lines.count - 1 && lines[b].isEmpty {
                    lines.removeLast()
                }
            } else {
                // Corrupt section without END: remove BEGIN and our own entry lines only.
                var e = b
                while e + 1 < lines.count && isManagedLine(lines[e + 1]) { e += 1 }
                lines.removeSubrange(b...e)
            }
        }
        return changed ? lines.joined(separator: "\n") : text
    }
}

// MARK: - IP sets and DNS lookup logic (pure; the dig/scutil runs live in System.swift)

func isIPAddress(_ s: String) -> Bool {
    var a4 = in_addr(), a6 = in6_addr()
    return inet_pton(AF_INET, s, &a4) == 1 || inet_pton(AF_INET6, s, &a6) == 1
}

func isUselessIP(_ s: String) -> Bool {
    s == "0.0.0.0" || s == "::" || s == "::1" || s.hasPrefix("127.") || s.hasPrefix("0.")
}

// Merge newly resolved IPs into the known set. Known IPs are never dropped; new ones are added
// (in sorted order, so the result is deterministic) until the cap is reached.
func mergeIPs(_ known: Set<String>, _ new: Set<String>, cap: Int = Consts.maxBlockIPs) -> Set<String> {
    var out = known
    for ip in new.subtracting(known).sorted() {
        if out.count >= cap { break }
        out.insert(ip)
    }
    return out
}

// Clean a saved IP list (from the state file) before it goes into pf rules text.
func sanitizeIPs(_ list: [String], cap: Int = Consts.maxBlockIPs) -> [String] {
    var seen = Set<String>(), out: [String] = []
    for ip in list where out.count < cap && isIPAddress(ip) && !isUselessIP(ip) && seen.insert(ip).inserted {
        out.append(ip)
    }
    return out
}

// Seconds until the next lookup: fast retry while any site is still unresolved.
func nextResolveDelay(unresolvedSites: Int) -> TimeInterval {
    unresolvedSites > 0 ? Consts.resolveRetryInterval : Consts.resolveInterval
}

// A retry round only asks again for the sites that are still unresolved; otherwise all sites.
func planResolveRound(allSites: [String], unresolved: [String]) -> [String] {
    if unresolved.isEmpty { return allSites }
    let u = Set(unresolved)
    let round = allSites.filter { u.contains($0) }
    return round.isEmpty ? allSites : round
}

// Answers collected from one or more `dig +noall +answer` runs.
struct DigAnswers {
    var ips: [String: Set<String>] = [:]      // owner name -> A/AAAA addresses
    var cnames: [String: Set<String>] = [:]   // owner name -> CNAME targets

    static func norm(_ n: String) -> String {
        var s = n.lowercased()
        while s.hasSuffix(".") { s.removeLast() }
        return s
    }

    mutating func merge(_ o: DigAnswers) {
        for (k, v) in o.ips { ips[k, default: []].formUnion(v) }
        for (k, v) in o.cnames { cnames[k, default: []].formUnion(v) }
    }

    // Addresses for a name, following CNAME chains (depth-limited, loop-safe).
    func addresses(for name: String) -> Set<String> {
        var out = Set<String>()
        var frontier = [DigAnswers.norm(name)]
        var seen = Set(frontier)
        var depth = 0
        while !frontier.isEmpty && depth < 10 {
            var next: [String] = []
            for n in frontier {
                out.formUnion(ips[n] ?? [])
                for t in cnames[n] ?? [] where seen.insert(t).inserted { next.append(t) }
            }
            frontier = next
            depth += 1
        }
        return out
    }
}

// Parse `dig +noall +answer` output: "owner. TTL IN TYPE RDATA". Comment lines (";;") and
// useless addresses (0.0.0.0, ::, loopback) are ignored.
func parseDigAnswers(_ text: String) -> DigAnswers {
    var a = DigAnswers()
    for raw in text.components(separatedBy: "\n") {
        let line = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if line.isEmpty || line.hasPrefix(";") { continue }
        let f = line.split(whereSeparator: { $0 == " " || $0 == "\t" }).map(String.init)
        guard f.count >= 4, let inIdx = f.firstIndex(of: "IN"), inIdx + 2 < f.count else { continue }
        let owner = DigAnswers.norm(f[0])
        let type = f[inIdx + 1].uppercased()
        let rdata = f[inIdx + 2]
        switch type {
        case "A", "AAAA":
            if isIPAddress(rdata) && !isUselessIP(rdata) { a.ips[owner, default: []].insert(rdata) }
        case "CNAME":
            a.cnames[owner, default: []].insert(DigAnswers.norm(rdata))
        default:
            break
        }
    }
    return a
}

// Sites for which none of the looked-up hostnames (site and www.site) has an address.
func unresolvedSites(_ sites: [String], _ answers: DigAnswers) -> [String] {
    sites.filter { s in HostsSection.hostnames(for: s).allSatisfy { answers.addresses(for: $0).isEmpty } }
}

// Upstream DNS servers from `scutil --dns` ("nameserver[0] : 1.2.3.4") or resolv.conf
// ("nameserver 1.2.3.4"). Loopback and unspecified addresses are dropped, so dig never asks a
// local stub. Link-local IPv6 with a scope ("fe80::1%en0") is kept. Order kept, duplicates removed.
func parseNameservers(_ text: String) -> [String] {
    var out: [String] = [], seen = Set<String>()
    for raw in text.components(separatedBy: "\n") {
        let line = raw.trimmingCharacters(in: .whitespaces)
        guard line.hasPrefix("nameserver") else { continue }
        var value: String
        if let colon = line.firstIndex(of: ":"), line.hasPrefix("nameserver[") {
            value = String(line[line.index(after: colon)...])
        } else {
            value = String(line.dropFirst("nameserver".count))
        }
        value = value.trimmingCharacters(in: .whitespaces)
        if let sp = value.firstIndex(where: { $0 == " " || $0 == "\t" }) { value = String(value[..<sp]) }
        let parts = value.split(separator: "%", maxSplits: 1).map(String.init)
        guard let base = parts.first, isIPAddress(base), !isUselessIP(base) else { continue }
        if parts.count == 2 {
            let scope = parts[1]
            guard !scope.isEmpty, scope.count <= 16, scope.allSatisfy({ $0.isLetter || $0.isNumber }) else { continue }
        }
        if seen.insert(value).inserted { out.append(value) }
    }
    return out
}

// LOCK1: read-only `blocked_count` in `status` = blocked app launches during the running lock.
// One scan can catch several processes of one launch (helpers), so each blocked bundle ID counts
// once per scan, and not at all while an earlier kill of the same bundle ID is still pending.
func countBlockedLaunches(hits: [String], pending: Set<String>) -> Int {
    Set(hits.map { $0.lowercased() }).subtracting(pending).count
}

// pf anchor rules text.
func renderPFRules(blockIPs: [String], dohIPs: [String]) -> String {
    var out = ""
    out += blockIPs.isEmpty ? "table <amadeus_block> persist\n"
                            : "table <amadeus_block> persist { \(blockIPs.joined(separator: ", ")) }\n"
    out += dohIPs.isEmpty ? "table <amadeus_doh> persist\n"
                          : "table <amadeus_doh> persist { \(dohIPs.joined(separator: ", ")) }\n"
    out += "block drop out quick to <amadeus_block>\n"
    out += "block drop out quick proto { tcp udp } to <amadeus_doh> port { 443 853 }\n"
    return out
}

// MARK: - LOCK3: nightly sleep rule (pure: window maths, rule validation, start decision, hand-over)

// A daily window in local time, as minutes after midnight. end <= start means it runs past midnight.
struct SleepWindow: Equatable {
    let start: Int
    let end: Int

    static let nightly = SleepWindow(start: Consts.sleepWindowStart, end: Consts.sleepWindowEnd)

    // Length in minutes (wall clock; a DST change inside the window makes the real length differ).
    var length: Int { (end - start + 1440) % 1440 }
    var text: String { formatHHMM(start) + "-" + formatHHMM(end) }
}

// Strict "HH:MM", 00:00-23:59.
func parseHHMM(_ s: String) -> Int? {
    let b = Array(s.utf8)
    guard b.count == 5, b[2] == 0x3A else { return nil }
    let digits = [b[0], b[1], b[3], b[4]]
    guard digits.allSatisfy({ $0 >= 0x30 && $0 <= 0x39 }) else { return nil }
    let h = Int(digits[0] - 0x30) * 10 + Int(digits[1] - 0x30)
    let m = Int(digits[2] - 0x30) * 10 + Int(digits[3] - 0x30)
    guard h < 24, m < 60 else { return nil }
    return h * 60 + m
}

func formatHHMM(_ minutes: Int) -> String {
    let m = ((minutes % 1440) + 1440) % 1440
    return String(format: "%02d:%02d", m / 60, m % 60)
}

// Stored in sleep-rule.json. The lists are already validated and allow-list filtered.
struct SleepRule: Codable, Equatable {
    var version: Int = 1
    var enabled: Bool
    var sites: [String]
    var apps: [String]
    var testStart: String? = nil       // developer test window, replaces 00:00-06:00 while set
    var testEnd: String? = nil
    // Start (ISO, UTC) of the window occurrence whose sleep lock already ran, or that was skipped because
    // the rule was turned on inside it. Never two sleep locks in one window.
    var lastRunStart: String? = nil
    var updatedAt: String? = nil

    enum CodingKeys: String, CodingKey {
        case version, enabled, sites, apps
        case testStart = "test_start"
        case testEnd = "test_end"
        case lastRunStart = "last_run_start"
        case updatedAt = "updated_at"
    }

    var window: SleepWindow {
        if let a = testStart.flatMap(parseHHMM), let b = testEnd.flatMap(parseHHMM) { return SleepWindow(start: a, end: b) }
        return .nightly
    }
    var isTest: Bool { testStart != nil }
}

struct WindowOccurrence: Equatable {
    let start: Date
    let end: Date
    var key: String { formatISO(start) }
}

// The occurrence of `w` that starts on the local calendar day of `day`. A wall time that does not
// exist (DST gap) moves to the next valid time, as Calendar does.
func windowOccurrence(onDayOf day: Date, _ w: SleepWindow, timeZone: TimeZone) -> WindowOccurrence? {
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = timeZone
    let ymd = cal.dateComponents([.year, .month, .day], from: day)
    var sc = ymd
    sc.hour = w.start / 60; sc.minute = w.start % 60; sc.second = 0
    guard let midday = cal.date(from: DateComponents(year: ymd.year, month: ymd.month, day: ymd.day, hour: 12)),
          let start = cal.date(from: sc) else { return nil }
    let endDayNoon = w.end <= w.start ? cal.date(byAdding: .day, value: 1, to: midday)! : midday
    var ec = cal.dateComponents([.year, .month, .day], from: endDayNoon)
    ec.hour = w.end / 60; ec.minute = w.end % 60; ec.second = 0
    guard let end = cal.date(from: ec), end > start else { return nil }
    return WindowOccurrence(start: start, end: end)
}

func sleepOccurrences(around now: Date, _ w: SleepWindow, timeZone: TimeZone) -> [WindowOccurrence] {
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = timeZone
    var out: [WindowOccurrence] = []
    for d in -1...2 {
        guard let day = cal.date(byAdding: .day, value: d, to: now),
              let o = windowOccurrence(onDayOf: day, w, timeZone: timeZone) else { continue }
        if !out.contains(o) { out.append(o) }
    }
    return out.sorted { $0.start < $1.start }
}

// The occurrence that contains `now` (start <= now < end), if any.
func currentSleepOccurrence(_ now: Date, _ w: SleepWindow, timeZone: TimeZone) -> WindowOccurrence? {
    sleepOccurrences(around: now, w, timeZone: timeZone).first { $0.start <= now && now < $0.end }
}

// The first occurrence that starts after `now`.
func nextSleepOccurrence(after now: Date, _ w: SleepWindow, timeZone: TimeZone) -> WindowOccurrence? {
    sleepOccurrences(around: now, w, timeZone: timeZone).first { $0.start > now }
}

// Test window bounds: 2-10 minutes, and it must not run across 06:00 (the sleep cap).
func validateTestWindow(_ tw: TestWindowRequest) -> Result<SleepWindow, ProtoError> {
    guard let a = parseHHMM(tw.start), let b = parseHHMM(tw.end) else {
        return .failure(ProtoError("bad_test_window", "start and end must be HH:MM"))
    }
    let w = SleepWindow(start: a, end: b)
    guard (Consts.testWindowMin...Consts.testWindowMax).contains(w.length) else {
        return .failure(ProtoError("bad_test_window", "test window must be \(Consts.testWindowMin)-\(Consts.testWindowMax) minutes"))
    }
    let toSix = (Consts.sleepLatestHour * 60 - a + 1440) % 1440
    if toSix > 0 && toSix < w.length {
        return .failure(ProtoError("bad_test_window", "test window must not run across 06:00"))
    }
    return .success(w)
}

// The whole `sleep_rule` command as a pure function: refusal while locked, list and window checks.
// Turning the rule on (or changing its window) inside a window applies from the next window, so a
// change never starts a lock by surprise ("edits apply from tomorrow").
func applySleepRule(_ req: SleepRuleRequest, current: SleepRule?, lockRunning: Bool,
                    now: Date, timeZone: TimeZone) -> Result<SleepRule, ProtoError> {
    if lockRunning {
        return .failure(ProtoError("locked", "a lock is running; the sleep rule cannot change until it ends"))
    }
    if !req.enabled {
        return .success(SleepRule(enabled: false, sites: current?.sites ?? [], apps: current?.apps ?? [],
                                  lastRunStart: current?.lastRunStart, updatedAt: formatISO(now)))
    }
    guard let rs = req.sites, let ra = req.apps else { return .failure(ProtoError("missing_field", "sites,apps")) }
    let lists: ValidLists
    switch validateLists(sites: rs, apps: ra) {
    case .failure(let e): return .failure(e)
    case .success(let l): lists = l
    }
    var rule = SleepRule(enabled: true, sites: lists.sites, apps: lists.apps,
                         lastRunStart: current?.lastRunStart, updatedAt: formatISO(now))
    if let tw = req.testWindow {
        switch validateTestWindow(tw) {
        case .failure(let e): return .failure(e)
        case .success: rule.testStart = tw.start; rule.testEnd = tw.end
        }
    }
    let unchangedWindow = current?.enabled == true && current?.window == rule.window
    if !unchangedWindow, let cur = currentSleepOccurrence(now, rule.window, timeZone: timeZone) {
        rule.lastRunStart = cur.key
    }
    return .success(rule)
}

enum SleepDecision: Equatable {
    case none(String)
    case start(WindowOccurrence)
}

// Should a sleep lock start now? `lockRunning` = another lock is still enforced (at a hand-over the
// daemon asks with false, in the same loop iteration in which the old lock ends).
func sleepStartDecision(rule: SleepRule?, now: Date, timeZone: TimeZone, lockRunning: Bool) -> SleepDecision {
    guard let r = rule, r.enabled else { return .none("disabled") }
    guard let cur = currentSleepOccurrence(now, r.window, timeZone: timeZone) else { return .none("outside_window") }
    if r.lastRunStart == cur.key { return .none("ran_tonight") }
    if lockRunning { return .none("lock_running") }
    return .start(cur)
}

// `status.sleep_rule.next_start / next_end`: the window still to come tonight (also while a study lock
// runs into it), else the next one. nil when the rule is off.
func sleepRuleNext(rule: SleepRule?, now: Date, timeZone: TimeZone) -> WindowOccurrence? {
    guard let r = rule, r.enabled else { return nil }
    if let cur = currentSleepOccurrence(now, r.window, timeZone: timeZone), r.lastRunStart != cur.key { return cur }
    return nextSleepOccurrence(after: now, r.window, timeZone: timeZone)
}

// The request a sleep lock is validated with (normal caps apply).
func sleepStartRequest(_ occ: WindowOccurrence, rule: SleepRule) -> StartRequest {
    StartRequest(kind: LockKind.sleep.rawValue, end: formatISO(occ.end), sites: rule.sites, apps: rule.apps)
}

// Gapless hand-over: the old lock's state becomes the sleep lock's state in one write. The pf token is
// kept (pf is never disabled in between). Saved IPs are kept when every old site is still blocked;
// otherwise the table starts empty and is resolved again at once.
func handOverState(from old: LockState, plan: LockPlan, now: Date) -> LockState {
    var s = LockState(kind: plan.kind.rawValue, start: formatISO(now), end: formatISO(plan.end),
                      sites: plan.sites, apps: plan.apps, pfToken: old.pfToken, ended: false, endedAt: nil)
    if Set(old.sites).isSubset(of: Set(plan.sites)) { s.resolvedIPs = old.resolvedIPs }
    s.handoverFrom = HandoverFrom(kind: old.kind, start: old.start, end: old.end)
    return s
}

// The launchd cleanup job (second line) ends a lock only after the grace, so it never races the daemon's
// hand-over. The daemon ends locks at their end time.
func cleanupJobShouldEnd(end: Date, now: Date) -> Bool {
    now >= end.addingTimeInterval(Consts.cleanupGrace)
}
