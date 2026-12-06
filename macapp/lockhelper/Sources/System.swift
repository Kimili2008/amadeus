// System side: logging, running tools, atomic files, state file, and the enforcement primitives
// (hosts section, pf anchor, DNS flush). Used by the root daemon and the cleanup job.

import Foundation
import Darwin

enum Log {
    static var enabled = true

    static func event(_ name: String, _ fields: [String: Any] = [:]) {
        guard enabled else { return }
        var obj = fields
        obj["ts"] = formatISO(Date())
        obj["event"] = name
        obj["pid"] = Int(getpid())
        guard JSONSerialization.isValidJSONObject(obj),
              var data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])
        else { return }
        data.append(0x0A)
        mkdir(Consts.logDir, 0o755)
        let fd = open(Consts.logPath, O_WRONLY | O_APPEND | O_CREAT, 0o644)
        if fd >= 0 {
            data.withUnsafeBytes { _ = write(fd, $0.baseAddress, $0.count) }
            close(fd)
        }
        if fd < 0 || isatty(STDERR_FILENO) != 0 {
            data.withUnsafeBytes { _ = write(STDERR_FILENO, $0.baseAddress, $0.count) }
        }
    }
}

struct ProcResult {
    let status: Int32
    let out: String
    let err: String
}

@discardableResult
func runTool(_ path: String, _ args: [String], stdin: String? = nil, timeout: TimeInterval = 30) -> ProcResult {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: path)
    p.arguments = args
    let outPipe = Pipe(), errPipe = Pipe(), inPipe = Pipe()
    p.standardOutput = outPipe
    p.standardError = errPipe
    p.standardInput = stdin != nil ? inPipe : FileHandle.nullDevice
    do { try p.run() } catch { return ProcResult(status: -1, out: "", err: "\(error)") }

    var outData = Data(), errData = Data()
    let group = DispatchGroup()
    group.enter()
    DispatchQueue.global().async { outData = outPipe.fileHandleForReading.readDataToEndOfFile(); group.leave() }
    group.enter()
    DispatchQueue.global().async { errData = errPipe.fileHandleForReading.readDataToEndOfFile(); group.leave() }
    if let s = stdin {
        inPipe.fileHandleForWriting.write(Data(s.utf8))
        try? inPipe.fileHandleForWriting.close()
    }
    let killer = DispatchWorkItem { if p.isRunning { p.terminate() } }
    DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: killer)
    p.waitUntilExit()
    killer.cancel()
    group.wait()
    return ProcResult(status: p.terminationStatus,
                      out: String(decoding: outData, as: UTF8.self),
                      err: String(decoding: errData, as: UTF8.self))
}

// Write to a temp file in the same directory, fsync, then rename over the target.
func atomicWrite(_ data: Data, to path: String, mode: mode_t) -> Bool {
    let tmp = path + ".amadeus-tmp.\(getpid())"
    let fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC, mode)
    if fd < 0 { return false }
    var ok = true
    data.withUnsafeBytes { buf in
        var off = 0
        while off < buf.count {
            let n = write(fd, buf.baseAddress! + off, buf.count - off)
            if n <= 0 { ok = false; break }
            off += n
        }
    }
    fchmod(fd, mode)
    fsync(fd)
    close(fd)
    if !ok { unlink(tmp); return false }
    if rename(tmp, path) != 0 { unlink(tmp); return false }
    return true
}

func ensureStateDir() {
    mkdir(Consts.stateDir, 0o755)
}

// Serialises the daemon and the cleanup job around state + rule changes.
func withStateLock<T>(_ body: () -> T) -> T {
    ensureStateDir()
    let fd = open(Consts.lockFilePath, O_RDWR | O_CREAT, 0o600)
    if fd < 0 { return body() }
    flock(fd, LOCK_EX)
    defer { flock(fd, LOCK_UN); close(fd) }
    return body()
}

struct LockState: Codable {
    var version: Int = 1
    var kind: String
    var start: String
    var end: String
    var sites: [String]
    var apps: [String]
    var pfToken: String?
    var ended: Bool
    var endedAt: String?
    // IPs in the pf table for this lock, so a restart can block at once (capped at Consts.maxBlockIPs).
    // Optional so state files written before LOCK0B still decode.
    var resolvedIPs: [String]? = nil
    // LOCK3: set on a sleep lock that took over from a study / test lock without a gap (the app rings the
    // study-end call from it, also when it was not running at the hand-over).
    var handoverFrom: HandoverFrom? = nil

    enum CodingKeys: String, CodingKey {
        case version, kind, start, end, sites, apps, ended
        case pfToken = "pf_token"
        case endedAt = "ended_at"
        case resolvedIPs = "resolved_ips"
        case handoverFrom = "handover_from"
    }

    var endDate: Date? { parseISO(end) }
}

struct HandoverFrom: Codable, Equatable {
    var kind: String
    var start: String
    var end: String
}

enum StateRead {
    case missing
    case corrupt(String)
    case ok(LockState)
}

func readState() -> StateRead {
    guard FileManager.default.fileExists(atPath: Consts.statePath) else { return .missing }
    guard let data = FileManager.default.contents(atPath: Consts.statePath) else { return .corrupt("unreadable") }
    guard let s = try? JSONDecoder().decode(LockState.self, from: data) else { return .corrupt("bad json") }
    guard s.endDate != nil else { return .corrupt("bad end date") }
    return .ok(s)
}

@discardableResult
func writeState(_ s: LockState) -> Bool {
    ensureStateDir()
    let enc = JSONEncoder()
    enc.outputFormatting = [.prettyPrinted, .sortedKeys]
    guard let data = try? enc.encode(s) else { return false }
    return atomicWrite(data, to: Consts.statePath, mode: 0o644)
}

// LOCK3: sleep-rule.json. Missing = rule off. Corrupt = rule off (logged by the daemon).
enum RuleRead {
    case missing
    case corrupt(String)
    case ok(SleepRule)
}

func readSleepRule() -> RuleRead {
    guard FileManager.default.fileExists(atPath: Consts.sleepRulePath) else { return .missing }
    guard let data = FileManager.default.contents(atPath: Consts.sleepRulePath) else { return .corrupt("unreadable") }
    guard let r = try? JSONDecoder().decode(SleepRule.self, from: data) else { return .corrupt("bad json") }
    return .ok(r)
}

@discardableResult
func writeSleepRule(_ r: SleepRule) -> Bool {
    ensureStateDir()
    let enc = JSONEncoder()
    enc.outputFormatting = [.prettyPrinted, .sortedKeys]
    guard let data = try? enc.encode(r) else { return false }
    return atomicWrite(data, to: Consts.sleepRulePath, mode: 0o644)
}

enum Enforcer {
    // Hosts file I/O keeps the exact bytes: UTF-8 if valid, otherwise Latin-1 (lossless both ways).
    static func readHosts() -> (String, String.Encoding)? {
        guard let data = FileManager.default.contents(atPath: Consts.hostsPath) else { return nil }
        if let s = String(data: data, encoding: .utf8) { return (s, .utf8) }
        if let s = String(data: data, encoding: .isoLatin1) { return (s, .isoLatin1) }
        return nil
    }

    static func writeHosts(_ text: String, _ enc: String.Encoding) -> Bool {
        guard let data = text.data(using: enc) else { return false }
        return atomicWrite(data, to: Consts.hostsPath, mode: 0o644)
    }

    // Returns true if the file changed.
    @discardableResult
    static func applyHosts(sites: [String]) -> Bool {
        guard let (text, enc) = readHosts() else {
            Log.event("error", ["where": "hosts_read"])
            return false
        }
        if !FileManager.default.fileExists(atPath: Consts.hostsOrigPath) {
            let orig = HostsSection.remove(from: text)
            if let data = orig.data(using: enc), atomicWrite(data, to: Consts.hostsOrigPath, mode: 0o644) {
                Log.event("hosts_backup", ["path": Consts.hostsOrigPath])
            }
        }
        let new = HostsSection.add(to: text, sites: sites)
        if new == text { return false }
        if writeHosts(new, enc) {
            Log.event("hosts_section_added", ["sites": sites.count])
            flushDNS()
            return true
        }
        Log.event("error", ["where": "hosts_write"])
        return false
    }

    @discardableResult
    static func removeHosts() -> Bool {
        guard let (text, enc) = readHosts() else {
            Log.event("error", ["where": "hosts_read"])
            return false
        }
        let new = HostsSection.remove(from: text)
        if new == text { return false }
        if writeHosts(new, enc) {
            Log.event("hosts_section_removed")
            flushDNS()
            return true
        }
        Log.event("error", ["where": "hosts_write"])
        return false
    }

    static func flushDNS() {
        runTool("/usr/bin/dscacheutil", ["-flushcache"], timeout: 10)
        runTool("/usr/bin/killall", ["-HUP", "mDNSResponder"], timeout: 10)
        Log.event("dns_flushed")
    }

    static func loadAnchor(blockIPs: [String]) -> Bool {
        let rules = renderPFRules(blockIPs: blockIPs, dohIPs: DoHList.ips)
        let r = runTool(Consts.pfctl, ["-a", Consts.pfAnchor, "-f", "-"], stdin: rules, timeout: 30)
        if r.status != 0 {
            Log.event("error", ["where": "pf_load", "status": Int(r.status), "stderr": String(r.err.prefix(500))])
            return false
        }
        Log.event("pf_anchor_loaded", ["ips": blockIPs.count])
        return true
    }

    static func flushAnchor() {
        runTool(Consts.pfctl, ["-a", Consts.pfAnchor, "-F", "all"], timeout: 30)
    }

    // pfctl -E prints "Token : <number>" (on stderr on current macOS); read both streams.
    static func enablePF() -> String? {
        let r = runTool(Consts.pfctl, ["-E"], timeout: 30)
        for line in (r.err + "\n" + r.out).components(separatedBy: "\n") {
            let parts = line.components(separatedBy: ":")
            if parts.count == 2, parts[0].trimmingCharacters(in: .whitespaces).lowercased() == "token" {
                let tok = parts[1].trimmingCharacters(in: .whitespaces)
                if !tok.isEmpty && tok.allSatisfy({ $0.isNumber }) {
                    Log.event("pf_enabled", ["token": tok])
                    return tok
                }
            }
        }
        Log.event("error", ["where": "pf_enable", "status": Int(r.status), "stderr": String(r.err.prefix(500))])
        return nil
    }

    static func releasePF(token: String) {
        guard token.allSatisfy({ $0.isNumber }), !token.isEmpty else { return }
        let r = runTool(Consts.pfctl, ["-X", token], timeout: 30)
        Log.event("pf_token_released", ["token": token, "status": Int(r.status)])
    }

    // Drop existing pf states to the given IPs so open keep-alive connections are cut.
    static func killStates(_ ips: [String]) {
        for ip in ips.prefix(64) {
            let any = ip.contains(":") ? "::/0" : "0.0.0.0/0"
            runTool(Consts.pfctl, ["-k", any, "-k", ip], timeout: 5)
        }
    }

    // Removes every rule. Safe to call any number of times, with or without a state file.
    // Returns true if anything was actually changed.
    @discardableResult
    static func removeAll(token: String?) -> Bool {
        let hostsChanged = removeHosts()
        flushAnchor()
        if let t = token { releasePF(token: t) }
        return hostsChanged || token != nil
    }
}

// MARK: - DNS resolution for the pf table (bypasses /etc/hosts by asking DNS servers directly).

// Real upstream resolvers of the system (never loopback). Empty right after boot if the network
// is not up yet; the 10 s retry in the daemon covers that.
func systemNameservers() -> [String] {
    let r = runTool("/usr/sbin/scutil", ["--dns"], timeout: 10)
    var list = parseNameservers(r.out)
    if list.isEmpty, let rc = try? String(contentsOfFile: "/etc/resolv.conf", encoding: .utf8) {
        list = parseNameservers(rc)
    }
    return Array(list.prefix(Consts.maxSystemResolvers))
}

// Server order for one lookup: system upstreams first, then the public fallbacks.
func resolverChain() -> [String] {
    var out: [String] = [], seen = Set<String>()
    for s in systemNameservers() + Consts.fallbackResolvers where seen.insert(s).inserted { out.append(s) }
    return out
}

// Ask each server in turn; a later server is only asked for names that still have no address.
// Returns the merged answers and the servers that gave at least one address.
func resolveWithFallback(_ names: [String], servers: [String]) -> (DigAnswers, [String]) {
    var answers = DigAnswers()
    var used: [String] = []
    var pending = names
    for server in servers where !pending.isEmpty {
        let before = pending.count
        var i = 0
        while i < pending.count {
            let batch = pending[i..<min(i + 20, pending.count)]
            i += 20
            var args = ["@" + server, "+noall", "+answer", "+time=2", "+tries=1"]
            for n in batch { args += [n, "A", n, "AAAA"] }
            let r = runTool("/usr/bin/dig", args, timeout: 120)
            answers.merge(parseDigAnswers(r.out))
        }
        pending = pending.filter { answers.addresses(for: $0).isEmpty }
        if pending.count < before { used.append(server) }
    }
    return (answers, used)
}

struct ResolveOutcome {
    var sites: [String]            // sites asked in this round
    var retryRound: Bool
    var names: Int
    var ips: Set<String>           // addresses for the asked sites, allow-list IPs removed
    var excludedAllowListIPs: Int
    var unresolvedSites: [String]
    var unresolvedNames: Int
    var servers: [String]          // servers that answered
}

// One lookup round. `known` is the current pf table: the allow-list is only looked up when the
// round found addresses that are not in the table yet (saves time when DNS is down).
func runResolveRound(sites: [String], retryRound: Bool, known: Set<String>) -> ResolveOutcome {
    let names = sites.flatMap { HostsSection.hostnames(for: $0) }
    let chain = resolverChain()
    let (answers, used) = resolveWithFallback(names, servers: chain)
    var found = Set<String>()
    for n in names { found.formUnion(answers.addresses(for: n)) }
    var allowed = Set<String>()
    if !found.subtracting(known).isEmpty {
        let allowNames = AllowList.resolvableSites
        let (a, _) = resolveWithFallback(allowNames, servers: chain)
        for n in allowNames { allowed.formUnion(a.addresses(for: n)) }
    }
    return ResolveOutcome(sites: sites, retryRound: retryRound, names: names.count,
                          ips: found.subtracting(allowed),
                          excludedAllowListIPs: found.intersection(allowed).count,
                          unresolvedSites: unresolvedSites(sites, answers),
                          unresolvedNames: names.filter { answers.addresses(for: $0).isEmpty }.count,
                          servers: used)
}
