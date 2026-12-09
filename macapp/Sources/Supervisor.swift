import AppKit
import Darwin

enum UnitState: String {
    case running      // listening and started by us
    case attached     // listening, started outside the app (never killed by us)
    case starting     // we started it, waiting for the port
    case restarting   // manual restart in progress
    case stopped      // not listening
    case hung         // COREHEALTH: core listening but /health unanswered 3× in a row
    case error        // gave up (restart limit) or cannot be started
}

@MainActor
final class ServiceUnit {
    let id: String
    let name: String
    let port: UInt16
    var listening = false
    var state: UnitState = .stopped
    var owned = false
    var pid: Int32?
    var started: Date?
    var detail = ""
    var errText: String?
    var note: String?
    var restarts = 0
    var seenSinceSpawn = false
    var lookupInFlight = false

    init(id: String, name: String, port: UInt16) { self.id = id; self.name = name; self.port = port }

    func json() -> [String: Any] {
        var d: [String: Any] = [
            "id": id, "name": name, "port": Int(port), "state": state.rawValue, "owned": owned,
            "restarts": restarts, "supervise": Settings.shared.supervise(id), "detail": detail,
        ]
        d["pid"] = pid.map { Int($0) } ?? NSNull()
        d["uptime"] = started.map { Date().timeIntervalSince($0) } ?? NSNull()
        d["errText"] = errText ?? NSNull()
        d["note"] = note ?? NSNull()
        return d
    }
}

/// A child process we own: own process group, stdout/stderr piped into a rotating log.
@MainActor
final class OwnedProcess {
    let pid: pid_t
    let startedAt = Date()
    private(set) var exited = false
    private(set) var exitDescription = ""
    private var source: DispatchSourceProcess?
    private var reader: FileHandle?
    var onExit: ((OwnedProcess) -> Void)?
    /// Last lines of output (for error display; start-all.sh never prints key values).
    static var tail: [String] = []

    init(pid: pid_t, readFD: Int32, log: RotatingLog = Log.startAll) {
        self.pid = pid
        let keepTail = log === Log.startAll
        let h = FileHandle(fileDescriptor: readFD, closeOnDealloc: true)
        h.readabilityHandler = { fh in
            let data = fh.availableData
            if data.isEmpty { fh.readabilityHandler = nil; return }
            log.write(data)
            if keepTail, let s = String(data: data, encoding: .utf8) {
                let lines = s.split(separator: "\n").map(String.init).filter { !$0.isEmpty }
                DispatchQueue.main.async {
                    MainActor.assumeIsolated {
                        OwnedProcess.tail.append(contentsOf: lines)
                        if OwnedProcess.tail.count > 6 { OwnedProcess.tail.removeFirst(OwnedProcess.tail.count - 6) }
                    }
                }
            }
        }
        reader = h
        let src = DispatchSource.makeProcessSource(identifier: pid, eventMask: .exit, queue: .main)
        src.setEventHandler { [weak self] in
            MainActor.assumeIsolated { _ = self?.reap(blocking: true) }
        }
        source = src
        src.resume()
    }

    /// Reaps the child if it has exited. Returns true if it is gone.
    @discardableResult
    func reap(blocking: Bool = false) -> Bool {
        if exited { return true }
        var st: Int32 = 0
        let r = waitpid(pid, &st, blocking ? 0 : WNOHANG)
        if r == pid || (r == -1 && errno == ECHILD) {
            exited = true
            if r == pid {
                let sig = st & 0x7f
                exitDescription = sig == 0 ? "exit \((st >> 8) & 0xff)" : "signal \(sig)"
            } else {
                exitDescription = "gone"
            }
            source?.cancel()
            source = nil
            onExit?(self)
            return true
        }
        return false
    }

    /// True while any process of the group is alive.
    var groupAlive: Bool { kill(-pid, 0) == 0 || errno == EPERM }

    func signalGroup(_ sig: Int32) {
        if kill(-pid, sig) != 0 { _ = kill(pid, sig) }
    }

    /// Blocking stop used at quit: SIGTERM to the group, wait up to `timeout`, then SIGKILL leftovers.
    func terminateBlocking(timeout: TimeInterval = 5) {
        signalGroup(SIGTERM)
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            reap()
            if exited && !groupAlive { return }
            usleep(100_000)
        }
        Log.warn("process group \(pid) still alive after \(Int(timeout)) s, sending SIGKILL")
        signalGroup(SIGKILL)
        usleep(200_000)
        reap()
    }

    /// Non-blocking stop: SIGTERM, then SIGKILL after `timeout`, then completion.
    func terminate(timeout: TimeInterval = 5, completion: @escaping () -> Void) {
        signalGroup(SIGTERM)
        let deadline = Date().addingTimeInterval(timeout)
        func check() {
            reap()
            if exited && !groupAlive { completion(); return }
            if Date() >= deadline {
                Log.warn("process group \(pid) still alive after \(Int(timeout)) s, sending SIGKILL")
                signalGroup(SIGKILL)
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { MainActor.assumeIsolated { self.reap(); completion() } }
                return
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { MainActor.assumeIsolated { check() } }
        }
        check()
    }
}

@MainActor
final class Supervisor {
    static let home = NSHomeDirectory()
    // BETA-PACK: every path comes from AppPaths (AMADEUS_HOME / defaults amadeusHome; else ~/Developer)
    static let paths = AppPaths.current
    static let launcherDir = paths.launcherScript.map { ($0 as NSString).deletingLastPathComponent } ?? (paths.root ?? home)
    static let launcherScript = paths.launcherScript ?? "(built-in beta launcher)"
    static let pollInterval: TimeInterval = 3
    static let startGrace: TimeInterval = 180       // OLV may load models / warm up TTS for a while
    static let restartWindow: TimeInterval = 600     // 10 min
    static let maxRestarts = 3
    // COREHEALTH
    static let coreDir = paths.coreDir
    nonisolated static let healthURL = URL(string: "http://127.0.0.1:12394/health")!
    nonisolated static let healthTimeout: TimeInterval = 2
    static let hungAfterMisses = 3
    static let coreStartGrace: TimeInterval = 90
    static let askAgainAfter: TimeInterval = 600
    /// BETA-PACK: the beta launcher (in place of start-all.sh): keys from keys.env, core + OLV from the beta root,
    /// logs in root/logs. Same rules as start-all.sh: nothing is started twice; the group stops on quit.
    static let betaLauncherScript = """
    set -u
    ROOT="$AMADEUS_HOME"
    if [ -f "$ROOT/keys.env" ]; then set -a; . "$ROOT/keys.env"; set +a; fi
    [ -n "${OPENROUTER_API_KEY:-}" ] || echo "WARNING: OPENROUTER_API_KEY is not set; the LLM will fail (401)"
    [ -n "${FISH_API_KEY:-}" ] || echo "WARNING: FISH_API_KEY is not set; there will be no voice"
    mkdir -p "$ROOT/logs"
    export AMADEUS_FILLER_DIR="$ROOT/fillers"
    CORE_PID="" OLV_PID=""
    cleanup() {
      trap - INT TERM EXIT
      [ -n "$CORE_PID" ] && kill "$CORE_PID" 2>/dev/null
      [ -n "$OLV_PID" ] && kill "$OLV_PID" 2>/dev/null
      wait 2>/dev/null
    }
    trap cleanup INT TERM EXIT
    if lsof -nP -iTCP:12393 -sTCP:LISTEN >/dev/null 2>&1; then echo "OLV already listening on :12393"; exit 0; fi
    if ! lsof -nP -iTCP:12394 -sTCP:LISTEN >/dev/null 2>&1; then
      echo "starting Amadeus core (log: $ROOT/logs/core.log)"
      (cd "$ROOT/core" && exec uv run amadeus run >>"$ROOT/logs/core.log" 2>&1) &
      CORE_PID=$!
    fi
    echo "starting OLV (log: $ROOT/logs/olv.log)"
    cd "$ROOT/olv" || exit 1
    uv run python "$ROOT/core/integrations/olv/run_server_amadeus.py" >>"$ROOT/logs/olv.log" 2>&1 &
    OLV_PID=$!
    wait "$OLV_PID"
    """

    /// Starts the core alone, with the environment start-all.sh builds: OPENROUTER_API_KEY is loaded from
    /// ~/.zshrc by a zsh subshell when it is not exported already, and never printed (same code as start-all.sh).
    static let coreScript = """
    set -u
    load_key() {
      local name=$1 val
      if [ -z "${!name:-}" ] && [ -f "$HOME/.zshrc" ]; then
        val=$(zsh -c "source ~/.zshrc >/dev/null 2>&1; printf %s \\"\\$$name\\"")
        [ -n "$val" ] && export "$name=$val"
      fi
      [ -n "${!name:-}" ]
    }
    # BETA-PACK: a beta install keeps the tester's keys in keys.env (mode 600); loaded, never printed
    if [ -n "${AMADEUS_KEYS_FILE:-}" ] && [ -f "$AMADEUS_KEYS_FILE" ]; then set -a; . "$AMADEUS_KEYS_FILE"; set +a; fi
    load_key OPENROUTER_API_KEY || echo "WARNING: OPENROUTER_API_KEY is not set; the LLM will fail (401)"
    cd "${AMADEUS_CORE_DIR:-$HOME/Developer/amadeus}" || exit 1
    echo "---- Amadeus app: starting core (uv run amadeus run) ----"
    exec uv run amadeus run
    """

    let olv = ServiceUnit(id: "olv", name: "OLV", port: 12393)
    let core = ServiceUnit(id: "core", name: "CORE", port: 12394)
    let hands = ServiceUnit(id: "hands", name: "HANDS", port: 12396)
    var units: [ServiceUnit] { [olv, core, hands] }

    var onChange: (() -> Void)?
    private(set) var launcher: OwnedProcess?
    private var ownedIDs: Set<String> = []
    private var launcherRestartTimes: [Date] = []
    private var launcherGaveUp = false
    private var launcherSpawnedOnce = false
    private var lastLauncherExit = ""
    private var handsOpenTimes: [Date] = []
    private var handsGaveUp = false
    private var manualRestart = false
    private var quitting = false
    private var timer: Timer?
    private var probing = false
    // COREHEALTH: the core's own health and the core the app runs by itself
    private(set) var coreProc: OwnedProcess?
    private var coreMisses = 0
    private var coreHung = false
    private var coreBusy = false            // stopping / restarting a core right now
    private var coreRestartTimes: [Date] = []
    private var coreGaveUp = false
    private var coreGaveUpWhy = ""
    private var coreOwnedOnce = false       // an owned core ran before (a new start counts as a restart)
    private var lastCoreExit = ""
    private var lastAskAt: Date?
    private var asking = false
    // COREHEALTH2: a core that has listened and whose process is still alive is never "starting" again
    private var coreSeenListening = false   // the current core process has listened at least once
    private var coreWasOwned = false        // ... and it was ours (owned) when it last listened
    private var lastCorePID: Int32?         // its pid when it last listened (python, from lsof)

    var anyError: Bool { units.contains { $0.state == .error || $0.state == .hung } }
    private var coreProcAlive: Bool { coreProc.map { !$0.exited } ?? false }

    func start() {
        // LAUNCHRESTART: every launch starts core + OLV fresh (new code), unless a study / sleep lock is running.
        // Polling begins only after the old services are gone and their ports are free.
        let supervised = Settings.shared.supervise("olv") && Settings.shared.supervise("core")
        guard supervised else {
            Log.info("launch restart: skipped (olv/core unsupervised)")
            beginPolling()
            return
        }
        DispatchQueue.global(qos: .userInitiated).async {
            let result = Supervisor.freshStartCleanup()
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    Log.info("launch restart: \(result)")
                    self.beginPolling()
                }
            }
        }
    }

    private func beginPolling() {
        guard !quitting, timer == nil else { return }
        Log.info("supervisor: attach-first probe of :12393 :12394 :12396")
        tick()
        timer = Timer.scheduledTimer(withTimeInterval: Supervisor.pollInterval, repeats: true) { _ in
            MainActor.assumeIsolated { self.tick() }
        }
    }

    // MARK: LAUNCHRESTART: stop old core / OLV at launch

    /// Ports whose processes are never touched.
    nonisolated static let protectedPorts: [UInt16] = [7769, 8880]

    private struct PS { let pid: Int32; let ppid: Int32; let pgid: Int32; let cmd: String }

    private nonisolated static func processTable() -> [PS] {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/ps")
        p.arguments = ["-axo", "pid=,ppid=,pgid=,command="]
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return [] }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        var rows: [PS] = []
        for line in (String(data: data, encoding: .utf8) ?? "").split(separator: "\n") {
            let parts = line.split(separator: " ", maxSplits: 3, omittingEmptySubsequences: true)
            guard parts.count >= 3, let a = Int32(parts[0]), let b = Int32(parts[1]), let c = Int32(parts[2]) else { continue }
            rows.append(PS(pid: a, ppid: b, pgid: c, cmd: parts.count > 3 ? String(parts[3]) : ""))
        }
        return rows
    }

    private nonisolated static func listeningPIDs(port: UInt16) -> [Int32] {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
        p.arguments = ["-nP", "-iTCP:\(port)", "-sTCP:LISTEN", "-t"]
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return [] }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return (String(data: data, encoding: .utf8) ?? "").split(separator: "\n")
            .compactMap { Int32($0.trimmingCharacters(in: .whitespaces)) }
    }

    /// Blocking (run off the main thread). Returns a one-line log summary.
    /// No lock running -> SIGTERM (then SIGKILL) the listeners on :12393 / :12394, their descendants, and their
    /// `uv run` / start-all.sh parents; wait up to 15 s for both ports to free. Never touches :7769 / :8880.
    nonisolated static func freshStartCleanup() -> String {
        let targets = listeningPIDs(port: 12393) + listeningPIDs(port: 12394)
        if targets.isEmpty { return "no old core/OLV listening; nothing to stop" }
        let helper = LockHelper.status()
        if helper.locked {
            return "lock active (\(helper.kind ?? "?")); leaving the running services alone and reusing them"
        }
        let table = processTable()
        var children: [Int32: [Int32]] = [:]
        var byPID: [Int32: PS] = [:]
        for r in table { children[r.ppid, default: []].append(r.pid); byPID[r.pid] = r }
        func subtree(_ root: Int32) -> Set<Int32> {
            var seen: Set<Int32> = [root]
            var stack = [root]
            while let n = stack.popLast() {
                for c in children[n] ?? [] where !seen.contains(c) { seen.insert(c); stack.append(c) }
            }
            return seen
        }
        // protected: :7769 / :8880 listeners and everything under them
        var protected: Set<Int32> = []
        for port in protectedPorts { for pid in listeningPIDs(port: port) { protected.formUnion(subtree(pid)) } }
        // roots: the listener, plus ancestors that are `uv run` or start-all.sh (the orphan-makers)
        var roots: Set<Int32> = []
        for t in targets {
            roots.insert(t)
            var cur = byPID[t]
            while let c = cur, let parent = byPID[c.ppid], parent.pid > 1 {
                let isUV = parent.cmd.split(separator: " ").first.map { ($0 as NSString).lastPathComponent == "uv" } ?? false
                let isLauncher = parent.cmd.contains("start-all.sh")
                guard isUV || isLauncher else { break }
                roots.insert(parent.pid)
                cur = parent
            }
        }
        var victims: Set<Int32> = []
        for r in roots { victims.formUnion(subtree(r)) }
        victims.subtract(protected)
        victims.remove(getpid())
        // an ancestor of ours (the shell that launched the app, ...) must never be killed
        var anc = getppid()
        while anc > 1, let r = byPID[anc] { victims.remove(anc); anc = r.ppid }
        let list = victims.sorted()
        // process groups led by a root (own group, not ours): signal the group too, so no child escapes
        let myGroup = getpgrp()
        let groups = Set(roots.compactMap { r -> Int32? in
            guard let row = byPID[r], row.pgid == row.pid, row.pgid != myGroup, row.pgid > 1 else { return nil }
            let members = table.filter { $0.pgid == row.pgid }.map { $0.pid }
            return members.allSatisfy({ victims.contains($0) }) ? row.pgid : nil
        })
        Log.info("launch restart: stopping \(list.count) process(es) of the old core/OLV (listeners \(targets.sorted()))")
        for pid in list { kill(pid, SIGTERM) }
        for g in groups { kill(-g, SIGTERM) }
        func anyAlive() -> Bool { list.contains { pidAlive($0) } }
        var deadline = Date().addingTimeInterval(6)
        while anyAlive() && Date() < deadline { usleep(200_000) }
        var killed = false
        if anyAlive() {
            killed = true
            Log.warn("launch restart: processes still alive after 6 s, sending SIGKILL")
            for pid in list where pidAlive(pid) { kill(pid, SIGKILL) }
            for g in groups { kill(-g, SIGKILL) }
            usleep(500_000)
        }
        deadline = Date().addingTimeInterval(15)
        while Date() < deadline {
            if listeningPIDs(port: 12393).isEmpty && listeningPIDs(port: 12394).isEmpty {
                return "stopped \(list.count) process(es)\(killed ? " (SIGKILL needed)" : ""); ports free, starting fresh"
            }
            usleep(250_000)
        }
        return "stopped old processes but :12393/:12394 still busy after 15 s; the normal supervisor logic takes over"
    }

    // MARK: probing

    private func tick() {
        if let l = launcher { l.reap() }
        guard !probing else { return }
        probing = true
        let ports = units.map { $0.port }
        DispatchQueue.global(qos: .utility).async {
            let res = ports.map { Supervisor.probe(port: $0) }
            // COREHEALTH: TCP alone is not enough for the core (a hung core still accepts connections)
            let healthy = res[1] ? Supervisor.coreHealthy() : false
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self.probing = false
                    self.apply(res, coreHealthy: healthy)
                }
            }
        }
    }

    /// GET /health answered with {"ok": true} within 2 s. Blocking: call off the main thread.
    nonisolated static func coreHealthy() -> Bool {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = healthTimeout
        cfg.timeoutIntervalForResource = healthTimeout
        cfg.connectionProxyDictionary = [:]
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        let session = URLSession(configuration: cfg)
        defer { session.invalidateAndCancel() }
        let sem = DispatchSemaphore(value: 0)
        nonisolated(unsafe) var ok = false
        session.dataTask(with: healthURL) { data, resp, _ in
            if let code = (resp as? HTTPURLResponse)?.statusCode, (200..<300).contains(code), let data,
               let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any], (o["ok"] as? Bool) == true {
                ok = true
            }
            sem.signal()
        }.resume()
        _ = sem.wait(timeout: .now() + healthTimeout + 0.5)
        return ok
    }

    nonisolated static func probe(port: UInt16) -> Bool {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var on: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
        let flags = fcntl(fd, F_GETFL, 0)
        _ = fcntl(fd, F_SETFL, flags | O_NONBLOCK)
        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = port.bigEndian
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        let r = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
        }
        if r == 0 { return true }
        guard errno == EINPROGRESS else { return false }
        var pfd = pollfd(fd: fd, events: Int16(POLLOUT), revents: 0)
        guard poll(&pfd, 1, 400) > 0 else { return false }
        var err: Int32 = 0
        var len = socklen_t(MemoryLayout<Int32>.size)
        getsockopt(fd, SOL_SOCKET, SO_ERROR, &err, &len)
        return err == 0
    }

    private func apply(_ listening: [Bool], coreHealthy: Bool = true) {
        guard !quitting else { return }
        let now = Date()
        let launcherAlive = launcher.map { !$0.exited } ?? false
        if let c = coreProc { c.reap() }

        for (u, l) in zip(units, listening) {
            let was = u.listening
            u.listening = l
            u.note = nil
            if l {
                u.owned = (launcherAlive && ownedIDs.contains(u.id)) || (u.id == "core" && coreProcAlive)
                if u.owned { u.seenSinceSpawn = true }
                u.state = u.owned ? .running : .attached
                u.errText = nil
                u.detail = u.owned ? "" : (u.id == "hands" ? "Hammerspoon" : "")
                if u.state == .attached && u.id != "hands" { u.note = "attached — restart it from the terminal it runs in" }
                if !was || u.pid == nil || !Supervisor.pidAlive(u.pid!) { lookupPID(u) }
                if u.id == "hands" { handsGaveUp = false }
            } else {
                u.pid = nil
                u.started = nil
                u.owned = false
            }
        }

        // ---- OLV + core: start-all.sh ----
        if launcherGaveUp {
            for u in [olv, core] where !u.listening {
                u.state = .error
                u.detail = lastLauncherExit
                u.errText = "start-all.sh \(lastLauncherExit).\nRestarted \(Supervisor.maxRestarts)× in 10 min, then gave up." +
                    (OwnedProcess.tail.last.map { "\nlast: " + $0 } ?? "")
            }
        } else {
            for u in [olv, core] where !u.listening {
                if manualRestart { u.state = .restarting; u.detail = "restarting"; continue }
                if launcherAlive, ownedIDs.contains(u.id), let l = launcher {
                    if !u.seenSinceSpawn && now.timeIntervalSince(l.startedAt) < Supervisor.startGrace {
                        u.state = .starting
                        u.detail = "start-all " + Supervisor.short(now.timeIntervalSince(l.startedAt))
                    } else {
                        u.state = .stopped
                        u.detail = "not listening"
                        u.note = nil   // COREHEALTH: a missing core is started again by applyCore
                    }
                } else {
                    u.state = .stopped
                    u.detail = Settings.shared.supervise(u.id) ? "" : "unsupervised"
                }
            }
            // Spawn decision.
            let needOLV = !olv.listening && Settings.shared.supervise("olv")
            let needCore = !core.listening && !olv.listening && Settings.shared.supervise("core")
            if !launcherAlive && !manualRestart && (needOLV || needCore) {
                if launcherSpawnedOnce {
                    launcherRestartTimes = launcherRestartTimes.filter { now.timeIntervalSince($0) < Supervisor.restartWindow }
                    if launcherRestartTimes.count >= Supervisor.maxRestarts {
                        launcherGaveUp = true
                        Log.error("start-all.sh crashed \(Supervisor.maxRestarts)× within 10 min; giving up until manual RESTART")
                        apply(listening, coreHealthy: coreHealthy)
                        return
                    }
                    launcherRestartTimes.append(now)
                    for u in [olv, core] where ownedIDs.contains(u.id) { u.restarts += 1 }
                    Log.warn("auto-restarting start-all.sh (\(launcherRestartTimes.count)/\(Supervisor.maxRestarts) in 10 min)")
                }
                spawnLauncher()
            }
        }

        // ---- core health, owned core, attached hung core (COREHEALTH) ----
        applyCore(now: now, healthy: coreHealthy, launcherAlive: launcherAlive)

        // ---- hands: Hammerspoon ----
        if !hands.listening {
            if !Supervisor.hammerspoonInstalled {   // BETA-PACK: optional; a Mac without it is not an error
                hands.state = .stopped; hands.detail = "not installed"
            } else if !Settings.shared.supervise("hands") {
                hands.state = .stopped; hands.detail = "unsupervised"
            } else if handsGaveUp {
                hands.state = .error
                hands.detail = "no :12396"
                hands.errText = "Hammerspoon opened \(Supervisor.maxRestarts)× in 10 min but :12396 never answered.\nCheck the amadeus-hands config in Hammerspoon."
            } else if let last = handsOpenTimes.last, now.timeIntervalSince(last) < 20 {
                hands.state = .starting; hands.detail = "opening"
            } else {
                handsOpenTimes = handsOpenTimes.filter { now.timeIntervalSince($0) < Supervisor.restartWindow }
                if handsOpenTimes.count >= Supervisor.maxRestarts {
                    handsGaveUp = true
                    Log.error("hands: :12396 still down after \(Supervisor.maxRestarts) opens; giving up")
                    hands.state = .error
                } else {
                    if !handsOpenTimes.isEmpty { hands.restarts += 1 }
                    handsOpenTimes.append(now)
                    openHammerspoon()
                    hands.state = .starting; hands.detail = "opening"
                }
            }
        } else {
            handsOpenTimes.removeAll()
        }
        onChange?()
    }

    // MARK: COREHEALTH: core health, owned core, attached hung core

    /// Health = TCP connect and GET /health within 2 s. 3 misses in a row = hung.
    /// Owned core (started by this app, alone or through start-all.sh): exited or hung -> stop, start again,
    /// at most 3 times in 10 min, then `error` until manual RESTART. Attached core: never killed without OK.
    private func applyCore(now: Date, healthy: Bool, launcherAlive: Bool) {
        let u = core
        if coreBusy {
            u.state = .restarting; u.detail = "restarting"
            return
        }
        // 1. listening: is it answering?
        if u.listening {
            coreSeenListening = true
            coreWasOwned = u.owned
            if let p = u.pid { lastCorePID = p }
            if healthy {
                if coreHung { Log.info("core health: hung -> ok") }
                coreMisses = 0; coreHung = false
                if u.owned { coreOwnedOnce = true }
                return
            }
            coreMisses += 1
            if coreMisses < Supervisor.hungAfterMisses && !coreHung {
                u.detail = "no /health answer (\(coreMisses))"
                return
            }
            if !coreHung {
                coreHung = true
                Log.warn("core health: ok -> hung (\(coreMisses) misses)")
            }
            u.state = .hung
            u.detail = "no /health answer"
            u.errText = "The core accepts connections on :12394 but does not answer /health."
            if coreGaveUp { markGaveUp(); return }
            if u.owned {
                restartOwnedCore(why: "hung")
            } else {
                u.note = "attached — Amadeus asks before restarting it"
                askAttachedHung(now: now)
            }
            return
        }
        // 2. not listening.
        // COREHEALTH2: a stopped or stuck process never accepts, so its listen backlog fills and new connects
        // fail: the port "vanishes" although the process lives. If this core has listened before and its
        // process is still alive, that is a health miss (-> hung), not a reason for the start grace.
        let processAlive = coreProcAlive || (lastCorePID.map { Supervisor.pidAlive($0) } ?? false)
        if coreSeenListening && processAlive {
            coreMisses += 1
            Log.warn("core health: port vanished while process alive (\(coreMisses))")
            if coreMisses < Supervisor.hungAfterMisses && !coreHung {
                u.state = .starting; u.detail = "no :12394 (\(coreMisses))"
                return
            }
            if !coreHung {
                coreHung = true
                Log.warn("core health: ok -> hung (\(coreMisses) misses; port vanished)")
            }
            u.state = .hung
            u.detail = "port vanished"
            u.errText = "The core process is alive but :12394 no longer accepts connections."
            if coreGaveUp { markGaveUp(); return }
            if coreWasOwned || coreProcAlive {
                restartOwnedCore(why: "hung (port vanished)")
            } else {
                u.note = "attached — Amadeus asks before restarting it"
                askAttachedHung(now: now)
            }
            return
        }
        if coreSeenListening && !processAlive {   // the process is gone: forget it
            coreSeenListening = false; lastCorePID = nil
        }
        coreMisses = 0; coreHung = false
        if coreGaveUp { markGaveUp(); return }
        guard Settings.shared.supervise("core") else { return }
        // our own core is still coming up
        if let c = coreProc, !c.exited {
            let age = now.timeIntervalSince(c.startedAt)
            if age < Supervisor.coreStartGrace {
                u.state = .starting; u.detail = "core " + Supervisor.short(age); u.owned = true
                return
            }
            Log.warn("core: owned core pid \(c.pid) has no :12394 after \(Int(age)) s")
            restartOwnedCore(why: "no port after \(Int(age)) s")
            return
        }
        // start-all.sh is still starting it (cold start): wait
        if launcherAlive, ownedIDs.contains("core"), !u.seenSinceSpawn, let l = launcher,
           now.timeIntervalSince(l.startedAt) < Supervisor.startGrace { return }
        // OLV is up but there is no core: start-all.sh would exit early, so the app starts the core itself.
        // With OLV down, start-all.sh (above) does the cold start of both.
        guard olv.listening else { return }
        if coreOwnedOnce {
            restartOwnedCore(why: lastCoreExit.isEmpty ? "exited" : "exited (\(lastCoreExit))")
        } else {
            Log.info("core: missing while OLV is up; starting an owned core")
            spawnCore()
        }
    }

    private func markGaveUp() {
        core.state = .error
        core.detail = "gave up"
        core.errText = "Core \(coreGaveUpWhy) \(Supervisor.maxRestarts)× in 10 min.\nAutomatic restarts stopped. Press RESTART."
    }

    /// Counts toward the limit, stops the current core (if any) and starts a new owned one.
    private func restartOwnedCore(why: String) {
        let now = Date()
        coreRestartTimes = coreRestartTimes.filter { now.timeIntervalSince($0) < Supervisor.restartWindow }
        if coreRestartTimes.count >= Supervisor.maxRestarts {
            coreGaveUp = true
            coreGaveUpWhy = why.hasPrefix("hung") ? "hung or crashed" : "crashed or hung"
            Log.error("core: \(Supervisor.maxRestarts) restarts within 10 min; giving up until manual RESTART (last: \(why))")
            markGaveUp()
            onChange?()
            return
        }
        coreRestartTimes.append(now)
        core.restarts += 1
        Log.warn("core: restarting owned core (\(coreRestartTimes.count)/\(Supervisor.maxRestarts)) — \(why)")
        stopCore { [weak self] in self?.spawnCore() }
    }

    /// SIGUSR1 once (stacks into the core's log; SIGCONT too so a stopped process can write them), wait 1 s,
    /// then SIGTERM and SIGKILL after 5 s. An owned core of our own is stopped as a process group.
    private func stopCore(completion: @escaping () -> Void) {
        // The pid lookup may not have finished yet: never "stop" nothing and then start a second core on a busy port.
        var pid = core.listening ? (core.pid ?? Supervisor.listeningPID(port: core.port)) : nil
        if pid == nil, let last = lastCorePID, Supervisor.pidAlive(last) { pid = last }   // port vanished, process alive
        let group = coreProcAlive ? coreProc : nil
        if (core.listening || coreSeenListening) && pid == nil && group == nil {
            Log.error("core: cannot find the pid listening on :12394; not starting a second core")
            return
        }
        guard pid != nil || group != nil else { completion(); return }
        coreBusy = true
        core.state = .restarting; core.detail = "stopping"
        onChange?()
        if let pid {
            kill(pid, SIGUSR1)
            kill(pid, SIGCONT)
            Log.info("core: SIGUSR1 sent to pid \(pid) (thread stacks -> \(group != nil ? "core-supervised.log" : "the core's data/logs/core.log"))")
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                let done: () -> Void = { [weak self] in
                    guard let self else { return }
                    self.coreBusy = false
                    self.coreMisses = 0
                    self.coreHung = false
                    self.coreSeenListening = false
                    self.lastCorePID = nil
                    completion()
                }
                if let g = group {
                    g.terminate(timeout: 5, completion: done)
                    if let pid, Supervisor.pidAlive(pid) { kill(pid, SIGTERM) }   // the python process under uv
                } else if let pid {
                    Supervisor.terminatePID(pid, timeout: 5, completion: done)
                } else {
                    done()
                }
            }
        }
    }

    /// SIGTERM, then SIGKILL after `timeout`. For a process that is not ours as a group (start-all child, attached).
    private static func terminatePID(_ pid: Int32, timeout: TimeInterval, completion: @escaping () -> Void) {
        kill(pid, SIGTERM)
        let deadline = Date().addingTimeInterval(timeout)
        func check() {
            if !pidAlive(pid) { completion(); return }
            if Date() >= deadline {
                Log.warn("core: pid \(pid) still alive after \(Int(timeout)) s, sending SIGKILL")
                kill(pid, SIGKILL)
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { MainActor.assumeIsolated { completion() } }
                return
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { MainActor.assumeIsolated { check() } }
        }
        check()
    }

    /// `uv run amadeus run` in ~/Developer/amadeus, own process group, output to core-supervised.log.
    private func spawnCore() {
        guard !quitting else { return }
        guard FileManager.default.fileExists(atPath: Supervisor.coreDir) else {
            core.state = .error; core.detail = "no repo"; core.errText = "\(Supervisor.coreDir) not found."
            onChange?(); return
        }
        Log.coreSupervised.line("---- Amadeus: starting the core ----")
        guard let p = Supervisor.spawn(executable: "/bin/bash", args: ["-c", Supervisor.coreScript],
                                       cwd: Supervisor.coreDir, log: Log.coreSupervised, extraEnv: Supervisor.childEnv) else {
            Log.error("core: posix_spawn of the core failed")
            return
        }
        Log.info("core: started owned core pid \(p.pid) (own process group; log core-supervised.log)")
        p.onExit = { [weak self] proc in
            guard let self else { return }
            Log.info("core: owned core pid \(proc.pid) ended: \(proc.exitDescription)")
            Log.coreSupervised.line("---- Amadeus: core \(proc.exitDescription) ----")
            self.lastCoreExit = proc.exitDescription
            if self.coreProc === proc { self.coreProc = nil }
            if !self.quitting { self.tick() }
        }
        coreProc = p
        coreOwnedOnce = true
        core.seenSinceSpawn = false
        coreSeenListening = false   // the start grace applies only until this process listens once
        lastCorePID = nil
        core.state = .starting; core.detail = "core"; core.owned = true
        onChange?()
    }

    /// Attached core hung: one dialog; Restart = stop it and start an owned core; Not now = ask again in 10 min.
    private func askAttachedHung(now: Date) {
        guard !asking else { return }
        if let last = lastAskAt, now.timeIntervalSince(last) < Supervisor.askAgainAfter { return }
        asking = true
        lastAskAt = now
        Log.warn("core: attached core hung, asking the user")
        DispatchQueue.main.async { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                NSApp.activate(ignoringOtherApps: true)
                let a = NSAlert()
                a.messageText = "Core not responding"
                a.informativeText = "The core on port 12394 has stopped answering. Restart it?"
                a.addButton(withTitle: "Restart")
                a.addButton(withTitle: "Not now")
                let restart = a.runModal() == .alertFirstButtonReturn
                self.asking = false
                guard restart else {
                    Log.info("core: answer Not now (asking again in at most 10 min if it stays hung)")
                    return
                }
                // The dialog may have been open for a while: check once more before killing anything.
                DispatchQueue.global(qos: .userInitiated).async {
                    let ok = Supervisor.coreHealthy()
                    DispatchQueue.main.async {
                        MainActor.assumeIsolated {
                            if ok {
                                Log.info("core: answer Restart, but the core answers again; not restarting")
                                self.coreHung = false; self.coreMisses = 0
                                return
                            }
                            Log.warn("core: answer Restart; stopping the attached core and starting an owned one")
                            self.core.restarts += 1
                            self.stopCore { [weak self] in self?.spawnCore() }
                        }
                    }
                }
            }
        }
    }

    /// Manual RESTART on the core row: clears the limit and restarts only the core (never OLV).
    private func restartCoreManually() {
        guard !coreBusy else { Log.info("core: manual RESTART ignored (a restart is already running)"); return }
        coreGaveUp = false
        coreRestartTimes.removeAll()
        if !Settings.shared.supervise("core") { Settings.shared.setSupervise("core", true) }
        let u = core
        if u.listening && !u.owned && !coreHung {
            alert("CORE is attached", "CORE on :12394 was started outside Amadeus and is answering, so the app does not kill it.\nRestart it from the terminal it runs in.")
            onChange?()
            return
        }
        if u.listening && !u.owned && coreHung {
            Log.warn("core: manual RESTART of the hung attached core")
        }
        if u.listening || coreProcAlive {
            u.restarts += 1
            stopCore { [weak self] in
                guard let self else { return }
                if self.olv.listening { self.spawnCore() } else { self.tick() }
            }
        } else if olv.listening {
            spawnCore()
        } else {
            launcherSpawnedOnce = false
            tick()
        }
    }

    // MARK: launching

    private func spawnLauncher() {
        let fm = FileManager.default
        let beta = Supervisor.paths.beta
        guard beta ? fm.fileExists(atPath: Supervisor.paths.olvDir) : fm.isReadableFile(atPath: Supervisor.launcherScript) else {
            Log.error("launcher missing: \(Supervisor.launcherScript)")
            for u in [olv, core] where !u.listening {
                u.state = .error; u.detail = "no start-all.sh"; u.errText = "\(Supervisor.launcherScript) not found."
            }
            return
        }
        ownedIDs = Set([olv, core].filter { !$0.listening }.map { $0.id })
        for u in [olv, core] { u.seenSinceSpawn = false }
        OwnedProcess.tail.removeAll()
        Log.startAll.line("---- Amadeus: starting \(Supervisor.launcherScript) ----")
        let args = beta ? ["-c", Supervisor.betaLauncherScript] : [Supervisor.launcherScript]
        guard let p = Supervisor.spawn(executable: "/bin/bash", args: args, cwd: Supervisor.launcherDir,
                                       extraEnv: Supervisor.childEnv) else {
            Log.error("posix_spawn of start-all.sh failed")
            return
        }
        launcherSpawnedOnce = true
        Log.info("started start-all.sh pid \(p.pid) (own process group); owns \(ownedIDs.sorted())")
        p.onExit = { [weak self] proc in
            guard let self else { return }
            Log.info("start-all.sh pid \(proc.pid) ended: \(proc.exitDescription)")
            Log.startAll.line("---- Amadeus: start-all.sh \(proc.exitDescription) ----")
            self.lastLauncherExit = proc.exitDescription
            if self.launcher === proc { self.launcher = nil }
            if !self.quitting { self.tick() }
        }
        launcher = p
        for u in [olv, core] where ownedIDs.contains(u.id) { u.state = .starting; u.detail = "start-all" }
        onChange?()
    }

    /// posix_spawn with a new process group, stdin=/dev/null, stdout+stderr -> pipe -> start-all.log.
    static func spawn(executable: String, args: [String], cwd: String, log: RotatingLog = Log.startAll,
                      extraEnv: [String: String] = [:]) -> OwnedProcess? {
        var fds: [Int32] = [0, 0]
        guard pipe(&fds) == 0 else { return nil }
        var fa: posix_spawn_file_actions_t?
        posix_spawn_file_actions_init(&fa)
        defer { posix_spawn_file_actions_destroy(&fa) }
        posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0)
        posix_spawn_file_actions_adddup2(&fa, fds[1], 1)
        posix_spawn_file_actions_adddup2(&fa, fds[1], 2)
        posix_spawn_file_actions_addchdir_np(&fa, cwd)

        var attr: posix_spawnattr_t?
        posix_spawnattr_init(&attr)
        defer { posix_spawnattr_destroy(&attr) }
        posix_spawnattr_setflags(&attr, Int16(POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_CLOEXEC_DEFAULT | POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETSIGMASK))
        posix_spawnattr_setpgroup(&attr, 0)
        var allSigs = sigset_t(); sigfillset(&allSigs)
        var noSigs = sigset_t(); sigemptyset(&noSigs)
        posix_spawnattr_setsigdefault(&attr, &allSigs)
        posix_spawnattr_setsigmask(&attr, &noSigs)

        // Environment: inherited as-is, PATH extended so `uv` resolves (never logged).
        var env = ProcessInfo.processInfo.environment
        let extra = ["\(home)/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        var path = (env["PATH"] ?? "").split(separator: ":").map(String.init)
        for p in extra.reversed() where !path.contains(p) { path.insert(p, at: 0) }
        env["PATH"] = path.joined(separator: ":")
        for (k, v) in extraEnv { env[k] = v }   // BETA-PACK: paths only (keys are read by the child from keys.env)

        let argv: [UnsafeMutablePointer<CChar>?] = ([executable] + args).map { strdup($0) } + [nil]
        let envp: [UnsafeMutablePointer<CChar>?] = env.map { strdup("\($0.key)=\($0.value)") } + [nil]
        defer { for p in argv { free(p) }; for p in envp { free(p) } }

        var pid: pid_t = 0
        let rc = argv.withUnsafeBufferPointer { a in
            envp.withUnsafeBufferPointer { e in
                posix_spawn(&pid, executable, &fa, &attr, a.baseAddress, e.baseAddress)
            }
        }
        close(fds[1])
        guard rc == 0 else { close(fds[0]); Log.error("posix_spawn rc=\(rc)"); return nil }
        return OwnedProcess(pid: pid, readFD: fds[0], log: log)
    }

    private func openHammerspoon() {
        Log.info("hands: :12396 not listening, running open -g -a Hammerspoon")
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        p.arguments = ["-g", "-a", "Hammerspoon"]
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { Log.error("open -a Hammerspoon failed: \(error.localizedDescription)") }
    }

    // MARK: manual actions

    func restart(_ id: String) {
        guard let u = units.first(where: { $0.id == id }) else { return }
        Log.info("manual restart requested: \(id) (state \(u.state.rawValue))")
        if id == "hands" {
            handsGaveUp = false; handsOpenTimes.removeAll()
            if u.listening {
                alert("HANDS is attached", "Hammerspoon is running and :12396 answers. Amadeus never kills Hammerspoon; use “Reload Config” in the Hammerspoon menu if it misbehaves.")
            } else {
                openHammerspoon(); handsOpenTimes.append(Date()); u.state = .starting; u.detail = "opening"; onChange?()
            }
            return
        }
        if id == "core" { restartCoreManually(); return }   // COREHEALTH: only the core, never OLV
        launcherGaveUp = false
        launcherRestartTimes.removeAll()
        if let l = launcher, !l.exited {
            manualRestart = true
            for x in [olv, core] where ownedIDs.contains(x.id) { x.state = .restarting; x.detail = "restarting"; x.restarts += 1 }
            onChange?()
            l.terminate { [weak self] in
                guard let self else { return }
                self.manualRestart = false
                self.launcher = nil
                // wait for the ports to close, then the next tick respawns
                DispatchQueue.main.asyncAfter(deadline: .now() + 1) { MainActor.assumeIsolated { self.tick() } }
            }
        } else if u.listening {
            alert("\(u.name) is attached", "\(u.name) on :\(u.port) was started outside Amadeus, so the app does not own it and will not kill it.\nRestart it from the terminal it runs in (v1).")
        } else {
            if !Settings.shared.supervise(id) { Settings.shared.setSupervise(id, true) }
            launcherSpawnedOnce = false
            tick()
        }
    }

    func setSupervise(_ id: String, _ on: Bool) {
        Settings.shared.setSupervise(id, on)
        if on { if id == "hands" { handsGaveUp = false; handsOpenTimes.removeAll() } else { launcherGaveUp = false; launcherRestartTimes.removeAll() } }
        if on && id == "core" { coreGaveUp = false; coreRestartTimes.removeAll() }
        Log.info("supervise \(id) = \(on)")
        tick()
    }

    /// Quit path: SIGTERM our process group, wait 5 s, SIGKILL leftovers. Attached units and Hammerspoon are left alone.
    func shutdown() {
        quitting = true
        timer?.invalidate()
        if let l = launcher, !l.exited || l.groupAlive {
            Log.info("quit: stopping start-all.sh process group \(l.pid)")
            l.terminateBlocking(timeout: 5)
        }
        launcher = nil
        if let c = coreProc, !c.exited || c.groupAlive {
            Log.info("quit: stopping owned core process group \(c.pid)")
            c.terminateBlocking(timeout: 5)
        }
        coreProc = nil
    }

    func logURL(for id: String) -> URL {
        switch id {
        case "olv": return URL(fileURLWithPath: Supervisor.paths.logDir + "/olv.log")
        case "core":
            if coreProcAlive { return Log.coreSupervised.url }
            let own = Supervisor.coreDir + "/data/logs/core.log"   // COREHEALTH: the core's own log (with stacks)
            if FileManager.default.fileExists(atPath: own) { return URL(fileURLWithPath: own) }
            return URL(fileURLWithPath: Supervisor.paths.logDir + "/core.log")
        case "launcher": return Log.startAll.url
        default: return Log.app.url
        }
    }

    func launcherJSON() -> [String: Any] {
        let alive = launcher.map { !$0.exited } ?? false
        return ["pid": launcher.map { Int($0.pid) } ?? NSNull(), "running": alive,
                "script": Supervisor.paths.beta ? "built-in (AmadeusBeta)" : "~/Developer/kurisu-tts/start-all.sh",
                "lastExit": lastLauncherExit]
    }

    // MARK: helpers

    /// BETA-PACK: Hammerspoon is optional (testers usually do not have it).
    static var hammerspoonInstalled: Bool {
        NSWorkspace.shared.urlForApplication(withBundleIdentifier: "org.hammerspoon.Hammerspoon") != nil
    }

    /// BETA-PACK: environment for the launcher / core children: where things are (no key values).
    static var childEnv: [String: String] {
        var e = ["AMADEUS_CORE_DIR": paths.coreDir, "AMADEUS_FILLER_DIR": paths.fillerDir]
        if let r = paths.root { e["AMADEUS_HOME"] = r }
        if let k = paths.keysFile { e["AMADEUS_KEYS_FILE"] = k }
        return e
    }

    private func alert(_ title: String, _ text: String) {
        NSApp.activate(ignoringOtherApps: true)
        let a = NSAlert()
        a.messageText = title
        a.informativeText = text
        a.addButton(withTitle: "OK")
        a.runModal()
    }

    private func lookupPID(_ u: ServiceUnit) {
        guard !u.lookupInFlight else { return }
        u.lookupInFlight = true
        let port = u.port
        DispatchQueue.global(qos: .utility).async {
            let pid = Supervisor.listeningPID(port: port)
            let started = pid.flatMap { Supervisor.processStart(pid: $0) }
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    u.lookupInFlight = false
                    guard u.listening else { return }
                    u.pid = pid
                    u.started = started ?? Date()
                    Log.info("supervisor: \(u.id) :\(port) \(u.state.rawValue), pid \(pid.map(String.init) ?? "?")")
                    self.onChange?()
                }
            }
        }
    }

    nonisolated static func listeningPID(port: UInt16) -> Int32? {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
        p.arguments = ["-nP", "-iTCP:\(port)", "-sTCP:LISTEN", "-t"]
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return nil }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        let first = String(data: data, encoding: .utf8)?.split(separator: "\n").first
        return first.flatMap { Int32($0.trimmingCharacters(in: .whitespaces)) }
    }

    nonisolated static func processStart(pid: Int32) -> Date? {
        var kp = kinfo_proc()
        var size = MemoryLayout<kinfo_proc>.stride
        var mib: [Int32] = [CTL_KERN, KERN_PROC, KERN_PROC_PID, pid]
        guard sysctl(&mib, 4, &kp, &size, nil, 0) == 0, size > 0 else { return nil }
        let tv = kp.kp_proc.p_un.__p_starttime
        guard tv.tv_sec > 0 else { return nil }
        return Date(timeIntervalSince1970: Double(tv.tv_sec) + Double(tv.tv_usec) / 1_000_000)
    }

    nonisolated static func pidAlive(_ pid: Int32) -> Bool { kill(pid, 0) == 0 || errno == EPERM }

    static func short(_ t: TimeInterval) -> String {
        let s = Int(t)
        return s < 60 ? "\(s)s" : "\(s / 60)m\(s % 60)s"
    }
}
