// Root daemon: socket server, enforcement loop, cleanup at end time. Also the `cleanup` job.

import Foundation
import Darwin

final class Daemon {
    private var active: LockState?
    private var listenFD: Int32 = -1

    // pf table contents for the running lock (union of all resolutions during this lock, plus the
    // IPs saved in the state file). A failed lookup never shrinks it.
    private var blockedIPs = Set<String>()
    private var nextResolveAt = Date.distantPast
    private var unresolved: [String] = []          // sites with no IP after the last round
    private var lastRetryLog = Date.distantPast
    private var resolving = false
    private let resolveLock = NSLock()
    private var pendingResolved: ResolveOutcome?
    private var lockGeneration = 0   // bumped per lock so a late resolve from an old lock is ignored

    // App enforcement.
    private var lastAppScan = Date.distantPast
    private var loggedApps = Set<String>()
    private var pendingKills: [pid_t: (Date, String)] = [:]
    private var pendingBundles: [pid_t: String] = [:]      // LOCK1: bundle ID of each pending kill
    private var blockedCount = 0                           // LOCK1: blocked launches in this lock (status)
    private var bundleIDCache: [String: String?] = [:]   // bundle path -> CFBundleIdentifier (lowercased)

    // LOCK3: nightly sleep rule (sleep-rule.json), checked every loop.
    private var sleepRule: SleepRule?
    private var lastSleepCheck = Date.distantPast
    private var sleepFailedKey: String?      // window occurrence whose sleep start failed (logged once)

    func run() -> Never {
        signal(SIGPIPE, SIG_IGN)
        Log.event("daemon_start")
        loadSleepRule()
        bootstrapFromState()
        guard setupSocket() else {
            Log.event("error", ["where": "socket_setup", "errno": Int(errno)])
            exit(1)
        }
        while true {
            var pfd = pollfd(fd: listenFD, events: Int16(POLLIN), revents: 0)
            let n = poll(&pfd, 1, 500)
            if n > 0 && (pfd.revents & Int16(POLLIN)) != 0 {
                let c = accept(listenFD, nil, nil)
                if c >= 0 { handleClient(c) }
            }
            tick()
        }
    }

    // MARK: start-up

    private func loadSleepRule() {
        switch readSleepRule() {
        case .missing:
            sleepRule = nil
        case .corrupt(let why):
            sleepRule = nil
            Log.event("error", ["where": "sleep_rule_read", "detail": why])
        case .ok(let r):
            sleepRule = r
            Log.event("sleep_rule_loaded", ["enabled": r.enabled, "window": r.window.text, "test": r.isTest,
                                            "sites": r.sites.count, "apps": r.apps.count,
                                            "last_run_start": r.lastRunStart ?? ""])
        }
    }

    private func bootstrapFromState() {
        withStateLock {
            switch readState() {
            case .missing:
                if Enforcer.removeAll(token: nil) { Log.event("cleanup", ["reason": "start_state_missing"]) }
            case .corrupt(let why):
                Enforcer.removeAll(token: nil)
                Log.event("cleanup", ["reason": "start_state_corrupt", "detail": why])
            case .ok(var s):
                if s.ended {
                    if Enforcer.removeAll(token: s.pfToken) {
                        s.pfToken = nil
                        writeState(s)
                        Log.event("cleanup", ["reason": "start_state_ended"])
                    }
                } else if let end = s.endDate, end <= Date() {
                    finish(&s, reason: "start_end_passed")
                } else {
                    Log.event("lock_restored", ["kind": s.kind, "end": s.end,
                                                "saved_ips": s.resolvedIPs?.count ?? 0])
                    activate(s, restored: true)
                }
            }
        }
    }

    // MARK: socket

    private func setupSocket() -> Bool {
        unlink(Consts.socketPath)
        listenFD = socket(AF_UNIX, SOCK_STREAM, 0)
        if listenFD < 0 { return false }
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let pathBytes = Array(Consts.socketPath.utf8CString)
        let cap = MemoryLayout.size(ofValue: addr.sun_path)
        guard pathBytes.count <= cap else { return false }
        withUnsafeMutableBytes(of: &addr.sun_path) { raw in
            for (i, b) in pathBytes.enumerated() { raw[i] = UInt8(bitPattern: b) }
        }
        addr.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        let bound = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                bind(listenFD, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        if bound != 0 { return false }
        chmod(Consts.socketPath, 0o666)
        if listen(listenFD, 16) != 0 { return false }
        let flags = fcntl(listenFD, F_GETFL)
        _ = fcntl(listenFD, F_SETFL, flags | O_NONBLOCK)
        return true
    }

    private func handleClient(_ fd: Int32) {
        defer { close(fd) }
        let flags = fcntl(fd, F_GETFL)
        _ = fcntl(fd, F_SETFL, flags & ~O_NONBLOCK)
        var tv = timeval(tv_sec: 2, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        var one: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))

        var uid: uid_t = 0, gid: gid_t = 0
        getpeereid(fd, &uid, &gid)

        var buf = Data()
        var chunk = [UInt8](repeating: 0, count: 4096)
        var tooBig = false
        while true {
            let n = read(fd, &chunk, chunk.count)
            if n <= 0 { break }
            buf.append(contentsOf: chunk[0..<n])
            if buf.count > Consts.maxRequestBytes { tooBig = true; break }
            if chunk[0..<n].contains(0x0A) { break }
        }

        let reply: [String: Any]
        if tooBig {
            reply = errorReply(ProtoError("too_large", "request over 1 MB"))
        } else {
            let lineData = buf.split(separator: 0x0A, omittingEmptySubsequences: false).first ?? Data()
            let line = String(decoding: lineData, as: UTF8.self)
            reply = handleLine(line, uid: Int(uid))
        }
        var out = (try? JSONSerialization.data(withJSONObject: reply, options: [.sortedKeys])) ?? Data("{\"ok\":false,\"error\":\"internal\"}".utf8)
        out.append(0x0A)
        out.withUnsafeBytes { _ = write(fd, $0.baseAddress, $0.count) }
    }

    private func errorReply(_ e: ProtoError) -> [String: Any] {
        ["ok": false, "error": e.code, "detail": e.detail]
    }

    private func handleLine(_ line: String, uid: Int) -> [String: Any] {
        switch parseRequest(line) {
        case .failure(let e):
            Log.event("request_rejected", ["uid": uid, "error": e.code, "detail": e.detail])
            return errorReply(e)
        case .success(.status):
            return statusReply()
        case .success(.start(let req)):
            return handleStart(req, uid: uid)
        case .success(.sleepRule(let req)):
            return handleSleepRule(req, uid: uid)
        }
    }

    private func statusReply() -> [String: Any] {
        guard let s = active, let end = s.endDate else {
            return ["ok": true, "state": "unlocked", "sleep_rule": sleepRuleStatus()]
        }
        var r: [String: Any] = ["ok": true, "state": "locked", "kind": s.kind, "start": s.start, "end": s.end,
                                "remaining_seconds": max(0, Int(end.timeIntervalSinceNow.rounded())),
                                "sites": s.sites, "apps": s.apps, "blocked_ips": blockedIPs.count,
                                "blocked_count": blockedCount, "sleep_rule": sleepRuleStatus()]
        if let h = s.handoverFrom { r["handover_from"] = ["kind": h.kind, "start": h.start, "end": h.end] }
        return r
    }

    // LOCK3: status.sleep_rule = {enabled, next_start, next_end, window, test, sites, apps}
    private func sleepRuleStatus() -> [String: Any] {
        guard let rule = sleepRule else {
            return ["enabled": false, "next_start": NSNull(), "next_end": NSNull()]
        }
        let next = sleepRuleNext(rule: rule, now: Date(), timeZone: TimeZone.current)
        return ["enabled": rule.enabled,
                "next_start": next.map { formatISO($0.start) as Any } ?? NSNull(),
                "next_end": next.map { formatISO($0.end) as Any } ?? NSNull(),
                "window": rule.window.text, "test": rule.isTest,
                "sites": rule.sites.count, "apps": rule.apps.count]
    }

    // LOCK3: {"cmd":"sleep_rule", ...}. Refused while any lock runs (memory or state file).
    private func handleSleepRule(_ req: SleepRuleRequest, uid: Int) -> [String: Any] {
        let now = Date()
        var lockRunning = active != nil
        if !lockRunning, case .ok(let d) = readState(), !d.ended, let e = d.endDate, e > now { lockRunning = true }
        let rule: SleepRule
        switch applySleepRule(req, current: sleepRule, lockRunning: lockRunning, now: now, timeZone: TimeZone.current) {
        case .failure(let e):
            Log.event("request_rejected", ["uid": uid, "cmd": "sleep_rule", "error": e.code, "detail": e.detail])
            return errorReply(e)
        case .success(let r):
            rule = r
        }
        let written: Bool = withStateLock { writeSleepRule(rule) }
        guard written else {
            Log.event("error", ["where": "sleep_rule_write"])
            return errorReply(ProtoError("write_failed", "sleep-rule.json could not be written"))
        }
        let skipped = rule.enabled && rule.lastRunStart != sleepRule?.lastRunStart
        sleepRule = rule
        sleepFailedKey = nil
        Log.event("sleep_rule", ["uid": uid, "enabled": rule.enabled, "window": rule.window.text, "test": rule.isTest,
                                 "sites": rule.sites.count, "apps": rule.apps.count,
                                 "skipped_current_window": skipped])
        return ["ok": true, "sleep_rule": sleepRuleStatus()]
    }

    private func handleStart(_ req: StartRequest, uid: Int) -> [String: Any] {
        if let s = active {
            Log.event("request_rejected", ["uid": uid, "error": "already_locked", "end": s.end])
            return errorReply(ProtoError("already_locked", "a lock is running until \(s.end)"))
        }
        let plan: LockPlan
        switch validateStart(req, now: Date(), timeZone: TimeZone.current) {
        case .failure(let e):
            Log.event("request_rejected", ["uid": uid, "error": e.code, "detail": e.detail, "kind": req.kind])
            return errorReply(e)
        case .success(let p):
            plan = p
        }
        for d in plan.droppedSites { Log.event("allow_list_drop", ["site": d]) }
        for d in plan.droppedApps { Log.event("allow_list_drop", ["app": d]) }

        let state = LockState(kind: plan.kind.rawValue, start: formatISO(Date()), end: formatISO(plan.end),
                              sites: plan.sites, apps: plan.apps, pfToken: nil, ended: false, endedAt: nil)
        let ok: Bool = withStateLock {
            // Re-check on disk in case a lock was written by an earlier daemon instance.
            if case .ok(let onDisk) = readState(), !onDisk.ended, let e = onDisk.endDate, e > Date() {
                return false
            }
            guard writeState(state) else { return false }
            Log.event("lock_start", ["uid": uid, "kind": state.kind, "start": state.start, "end": state.end,
                                     "sites": state.sites, "apps": state.apps])
            activate(state, restored: false)
            return true
        }
        if !ok {
            return errorReply(ProtoError("already_locked", "state file shows a running lock, or it could not be written"))
        }
        return ["ok": true, "state": "locked", "kind": state.kind, "end": state.end,
                "sites": state.sites, "apps": state.apps,
                "dropped_sites": plan.droppedSites, "dropped_apps": plan.droppedApps]
    }

    // MARK: enforcement

    // Must be called with the state lock held.
    // `restored`: the lock came from the state file after a reboot or daemon restart.
    // `handover`: the sleep lock took over from a running lock in the same loop iteration. pf and hosts are
    // rewritten in place (anchor reloaded with -f, hosts section replaced in one atomic write), and the pf
    // token is kept, so there is no moment without rules.
    private func activate(_ s: LockState, restored: Bool, handover: Bool = false) {
        var s = s
        active = s
        resolveLock.lock(); lockGeneration += 1; pendingResolved = nil; resolveLock.unlock()
        // On restore, block the saved IPs at once, before any new lookup (the network may not be up).
        let saved = (restored || handover) ? sanitizeIPs(s.resolvedIPs ?? []) : []
        blockedIPs = Set(saved)
        s.resolvedIPs = saved
        loggedApps = []
        pendingKills = [:]
        pendingBundles = [:]
        blockedCount = 0
        unresolved = []
        lastRetryLog = .distantPast
        _ = Enforcer.loadAnchor(blockIPs: saved.sorted())
        let hostsChanged = Enforcer.applyHosts(sites: s.sites)
        if !(handover && s.pfToken != nil) {
            let newToken = Enforcer.enablePF()
            if let old = s.pfToken, old != newToken { Enforcer.releasePF(token: old) }
            s.pfToken = newToken
        }
        writeState(s)
        active = s
        // After a restore, always flush DNS so no cached answer from before the hosts section
        // (or from boot) is used. applyHosts already flushed if it rewrote the file.
        if restored && !hostsChanged { Enforcer.flushDNS() }
        nextResolveAt = .distantPast
        lastAppScan = .distantPast
    }

    // Must be called with the state lock held.
    private func finish(_ s: inout LockState, reason: String) {
        Enforcer.removeAll(token: s.pfToken)
        s.pfToken = nil
        s.resolvedIPs = nil
        s.ended = true
        s.endedAt = formatISO(Date())
        writeState(s)
        Log.event("lock_end", ["reason": reason, "kind": s.kind, "end": s.end])
    }

    private func tick() {
        let now = Date()
        guard var s = active else { checkSleepStart(now: now); return }

        if let end = s.endDate, now >= end {
            // LOCK3: a study / test lock that ends inside tonight's sleep window hands over to the sleep lock
            // in this same iteration: one state write, rules rewritten in place.
            var handed = false
            withStateLock {
                if case .start(let occ) = sleepStartDecision(rule: sleepRule, now: now, timeZone: TimeZone.current,
                                                            lockRunning: false) {
                    handed = handOver(from: s, occ: occ, now: now)
                }
                if !handed { finish(&s, reason: "end_time") }
            }
            if !handed { clearActive() }
            return
        }

        if now.timeIntervalSince(lastAppScan) >= 2 {
            lastAppScan = now
            // The state file is the source of truth: if the cleanup job ended it, or it became
            // unreadable, stop enforcing and remove everything.
            switch readState() {
            case .ok(let disk) where disk.ended:
                Log.event("lock_end_seen_on_disk")
                withStateLock { _ = Enforcer.removeAll(token: active?.pfToken) }
                clearActive()
                return
            case .missing, .corrupt:
                Log.event("cleanup", ["reason": "state_unreadable_during_lock"])
                withStateLock { _ = Enforcer.removeAll(token: active?.pfToken) }
                clearActive()
                return
            default:
                break
            }
            scanApps(blocked: Set(s.apps.map { $0.lowercased() }))
        }
        reapKills(now: now)

        resolveLock.lock()
        let busy = resolving
        let fresh = pendingResolved
        pendingResolved = nil
        resolveLock.unlock()
        // Apply a finished round first, so the next round is scheduled from its result.
        if let fresh = fresh { applyResolveOutcome(fresh, lock: s, now: now) }
        if !busy && now >= nextResolveAt && !s.sites.isEmpty {
            let round = planResolveRound(allSites: s.sites, unresolved: unresolved)
            startResolve(sites: round, retryRound: !unresolved.isEmpty)
        }
    }

    // MARK: LOCK3 sleep lock

    // No lock running: start tonight's sleep lock when the rule says so (checked once a second).
    private func checkSleepStart(now: Date) {
        guard now.timeIntervalSince(lastSleepCheck) >= 1 else { return }
        lastSleepCheck = now
        guard case .start(let occ) = sleepStartDecision(rule: sleepRule, now: now, timeZone: TimeZone.current,
                                                        lockRunning: false),
              var rule = sleepRule, sleepFailedKey != occ.key else { return }
        guard let plan = sleepPlan(occ, rule: rule, now: now) else { return }
        withStateLock {
            if case .ok(let onDisk) = readState(), !onDisk.ended, let e = onDisk.endDate, e > now { return }
            let state = LockState(kind: plan.kind.rawValue, start: formatISO(now), end: formatISO(plan.end),
                                  sites: plan.sites, apps: plan.apps, pfToken: nil, ended: false, endedAt: nil)
            guard writeState(state) else {
                Log.event("error", ["where": "sleep_state_write"])
                sleepFailedKey = occ.key
                return
            }
            rule.lastRunStart = occ.key
            writeSleepRule(rule)
            sleepRule = rule
            Log.event("lock_start", ["uid": 0, "by": "sleep_rule", "kind": state.kind, "start": state.start,
                                     "end": state.end, "window": rule.window.text, "test": rule.isTest,
                                     "sites": state.sites, "apps": state.apps])
            activate(state, restored: false)
        }
    }

    // Validates tonight's sleep lock with the normal caps. nil = rejected (logged once per window).
    private func sleepPlan(_ occ: WindowOccurrence, rule: SleepRule, now: Date) -> LockPlan? {
        switch validateStart(sleepStartRequest(occ, rule: rule), now: now, timeZone: TimeZone.current) {
        case .success(let p):
            return p
        case .failure(let e):
            if sleepFailedKey != occ.key {
                sleepFailedKey = occ.key
                Log.event("sleep_start_rejected", ["error": e.code, "detail": e.detail, "window_start": occ.key])
            }
            return nil
        }
    }

    // Must be called with the state lock held. true = the sleep lock now runs in place of `old`.
    private func handOver(from old: LockState, occ: WindowOccurrence, now: Date) -> Bool {
        guard var rule = sleepRule, let plan = sleepPlan(occ, rule: rule, now: now) else { return false }
        let new = handOverState(from: old, plan: plan, now: now)
        guard writeState(new) else {
            Log.event("error", ["where": "handover_state_write"])
            return false
        }
        rule.lastRunStart = occ.key
        writeSleepRule(rule)
        sleepRule = rule
        Log.event("lock_end", ["reason": "handover", "kind": old.kind, "end": old.end])
        Log.event("lock_start", ["uid": 0, "by": "sleep_rule", "handover": true, "kind": new.kind, "start": new.start,
                                 "end": new.end, "window": rule.window.text, "test": rule.isTest,
                                 "kept_ips": new.resolvedIPs?.count ?? 0, "sites": new.sites, "apps": new.apps])
        activate(new, restored: false, handover: true)
        return true
    }

    private func applyResolveOutcome(_ o: ResolveOutcome, lock s: LockState, now: Date) {
        let merged = mergeIPs(blockedIPs, o.ips)
        let newIPs = merged.subtracting(blockedIPs)
        unresolved = o.unresolvedSites
        nextResolveAt = now.addingTimeInterval(nextResolveDelay(unresolvedSites: unresolved.count))

        // During fast retries only log a round when something changed, so the log stays small.
        if !o.retryRound || !newIPs.isEmpty || unresolved.isEmpty {
            Log.event("resolved", ["names": o.names, "ips": o.ips.count, "new_ips": newIPs.count,
                                   "table_ips": merged.count, "unresolved_sites": unresolved.count,
                                   "retry_round": o.retryRound, "servers": o.servers,
                                   "excluded_allow_list_ips": o.excludedAllowListIPs])
        }
        if !unresolved.isEmpty && now.timeIntervalSince(lastRetryLog) >= Consts.resolveRetryLogInterval {
            lastRetryLog = now
            Log.event("resolve_retry", ["unresolved": unresolved.count, "unresolved_names": o.unresolvedNames,
                                        "sites": Array(unresolved.prefix(10)),
                                        "retry_in_seconds": Int(Consts.resolveRetryInterval)])
        }

        guard !newIPs.isEmpty else { return }
        blockedIPs = merged
        if Enforcer.loadAnchor(blockIPs: blockedIPs.sorted()) {
            Enforcer.killStates(newIPs.sorted())
        }
        saveResolvedIPs(lock: s)
    }

    // Store the table in the state file, but only if the file still holds this running lock
    // (never overwrite an `ended` mark written by the cleanup job).
    private func saveResolvedIPs(lock s: LockState) {
        let list = blockedIPs.sorted()
        withStateLock {
            guard case .ok(var disk) = readState(), !disk.ended,
                  disk.start == s.start, disk.end == s.end else { return }
            disk.resolvedIPs = list
            if writeState(disk) { active?.resolvedIPs = list }
        }
    }

    private func clearActive() {
        active = nil
        blockedIPs = []
        pendingKills = [:]
        pendingBundles = [:]
        blockedCount = 0
        loggedApps = []
        unresolved = []
        nextResolveAt = .distantPast
        resolveLock.lock(); lockGeneration += 1; pendingResolved = nil; resolveLock.unlock()
    }

    private func startResolve(sites: [String], retryRound: Bool) {
        resolveLock.lock(); resolving = true; let gen = lockGeneration; resolveLock.unlock()
        nextResolveAt = .distantFuture   // set again when the result is applied
        let known = blockedIPs
        DispatchQueue.global().async { [weak self] in
            let outcome = runResolveRound(sites: sites, retryRound: retryRound, known: known)
            guard let self = self else { return }
            // The main loop picks this up on its next tick.
            self.resolveLock.lock()
            if gen == self.lockGeneration { self.pendingResolved = outcome }
            self.resolving = false
            self.resolveLock.unlock()
        }
    }

    // MARK: apps

    private func bundleIDs(forExecutable path: String) -> [String] {
        var ids: [String] = []
        let comps = path.split(separator: "/", omittingEmptySubsequences: false)
        for (i, c) in comps.enumerated() where c.hasSuffix(".app") {
            let bundlePath = comps[0...i].joined(separator: "/")
            if let cached = bundleIDCache[bundlePath] {
                if let id = cached { ids.append(id) }
                continue
            }
            var id: String? = nil
            if let data = FileManager.default.contents(atPath: bundlePath + "/Contents/Info.plist"),
               let plist = try? PropertyListSerialization.propertyList(from: data, options: [], format: nil) as? [String: Any],
               let bid = plist["CFBundleIdentifier"] as? String {
                id = bid.lowercased()
            }
            if bundleIDCache.count > 4000 { bundleIDCache.removeAll() }
            bundleIDCache[bundlePath] = id
            if let id = id { ids.append(id) }
        }
        return ids
    }

    private func pidPath(_ pid: pid_t) -> String? {
        var buf = [CChar](repeating: 0, count: 4096)
        let r = proc_pidpath(pid, &buf, UInt32(buf.count))
        if r <= 0 { return nil }
        return String(cString: buf)
    }

    private func scanApps(blocked: Set<String>) {
        guard !blocked.isEmpty else { return }
        let n = proc_listallpids(nil, 0)
        if n <= 0 { return }
        var pids = [pid_t](repeating: 0, count: Int(n) + 128)
        let count = pids.withUnsafeMutableBytes { proc_listallpids($0.baseAddress, Int32($0.count)) }
        if count <= 0 { return }
        let me = getpid()
        let now = Date()
        let pendingBefore = Set(pendingBundles.values)
        var hits: [String] = []
        defer { blockedCount += countBlockedLaunches(hits: hits, pending: pendingBefore) }
        for pid in pids.prefix(Int(count)) where pid > 1 && pid != me {
            if pendingKills[pid] != nil { continue }
            guard let path = pidPath(pid) else { continue }
            let ids = bundleIDs(forExecutable: path)
            if ids.isEmpty { continue }
            if ids.contains(where: { AllowList.appAllowed($0) }) { continue }
            guard let hit = ids.first(where: { blocked.contains($0) }) else { continue }
            kill(pid, SIGTERM)
            pendingKills[pid] = (now, path)
            pendingBundles[pid] = hit
            hits.append(hit)
            if loggedApps.insert(hit).inserted {
                Log.event("app_blocked", ["bundle_id": hit, "pid": Int(pid), "path": path])
            }
        }
    }

    private func reapKills(now: Date) {
        for (pid, entry) in pendingKills {
            let (t, path) = entry
            if now.timeIntervalSince(t) < 3 { continue }
            if kill(pid, 0) == 0, pidPath(pid) == path {
                kill(pid, SIGKILL)
                Log.event("app_force_killed", ["pid": Int(pid), "path": path])
            }
            pendingKills[pid] = nil
            pendingBundles[pid] = nil
        }
    }
}

// MARK: - cleanup job (launchd, every 60 s)

func runCleanupJob() -> Int32 {
    withStateLock {
        switch readState() {
        case .missing:
            if Enforcer.removeAll(token: nil) { Log.event("cleanup", ["reason": "job_state_missing"]) }
        case .corrupt(let why):
            if Enforcer.removeAll(token: nil) { Log.event("cleanup", ["reason": "job_state_corrupt", "detail": why]) }
        case .ok(var s):
            if s.ended {
                if Enforcer.removeAll(token: s.pfToken) {
                    s.pfToken = nil
                    writeState(s)
                    Log.event("cleanup", ["reason": "job_state_ended"])
                }
            } else if let end = s.endDate, cleanupJobShouldEnd(end: end, now: Date()) {
                Enforcer.removeAll(token: s.pfToken)
                s.pfToken = nil
                s.resolvedIPs = nil
                s.ended = true
                s.endedAt = formatISO(Date())
                writeState(s)
                Log.event("lock_end", ["reason": "cleanup_job", "kind": s.kind, "end": s.end])
            }
            // else: lock still running, the daemon enforces it. Nothing to do.
        }
    }
    return 0
}

// MARK: - client side (status, start-test)

func sendRequest(_ obj: [String: Any]) -> (String, Bool) {
    signal(SIGPIPE, SIG_IGN)
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    if fd < 0 { return ("{\"ok\":false,\"error\":\"client\",\"detail\":\"socket() failed\"}", false) }
    defer { close(fd) }
    var addr = sockaddr_un()
    addr.sun_family = sa_family_t(AF_UNIX)
    let pathBytes = Array(Consts.socketPath.utf8CString)
    withUnsafeMutableBytes(of: &addr.sun_path) { raw in
        for (i, b) in pathBytes.enumerated() where i < raw.count { raw[i] = UInt8(bitPattern: b) }
    }
    addr.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
    let rc = withUnsafePointer(to: &addr) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
        }
    }
    if rc != 0 {
        return ("{\"ok\":false,\"error\":\"no_daemon\",\"detail\":\"cannot connect to \(Consts.socketPath); is the helper installed?\"}", false)
    }
    var tv = timeval(tv_sec: 10, tv_usec: 0)
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
    guard var data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) else {
        return ("{\"ok\":false,\"error\":\"client\"}", false)
    }
    data.append(0x0A)
    data.withUnsafeBytes { _ = write(fd, $0.baseAddress, $0.count) }
    var reply = Data()
    var chunk = [UInt8](repeating: 0, count: 4096)
    while true {
        let n = read(fd, &chunk, chunk.count)
        if n <= 0 { break }
        reply.append(contentsOf: chunk[0..<n])
        if chunk[0..<n].contains(0x0A) { break }
    }
    let text = String(decoding: reply, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
    let ok = (try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any])?["ok"] as? Bool ?? false
    return (text.isEmpty ? "{\"ok\":false,\"error\":\"no_reply\"}" : text, ok)
}
