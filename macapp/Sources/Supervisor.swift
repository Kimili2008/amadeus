import AppKit
import Darwin

enum UnitState: String {
    case running      // listening and started by us
    case attached     // listening, started outside the app (never killed by us)
    case starting     // we started it, waiting for the port
    case restarting   // manual restart in progress
    case stopped      // not listening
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

    init(pid: pid_t, readFD: Int32) {
        self.pid = pid
        let h = FileHandle(fileDescriptor: readFD, closeOnDealloc: true)
        h.readabilityHandler = { fh in
            let data = fh.availableData
            if data.isEmpty { fh.readabilityHandler = nil; return }
            Log.startAll.write(data)
            if let s = String(data: data, encoding: .utf8) {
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
    static let launcherDir = home + "/Developer/kurisu-tts"
    static let launcherScript = launcherDir + "/start-all.sh"
    static let pollInterval: TimeInterval = 3
    static let startGrace: TimeInterval = 180       // OLV may load models / warm up TTS for a while
    static let restartWindow: TimeInterval = 600     // 10 min
    static let maxRestarts = 3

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

    var anyError: Bool { units.contains { $0.state == .error } }

    func start() {
        Log.info("supervisor: attach-first probe of :12393 :12394 :12396")
        tick()
        timer = Timer.scheduledTimer(withTimeInterval: Supervisor.pollInterval, repeats: true) { _ in
            MainActor.assumeIsolated { self.tick() }
        }
    }

    // MARK: probing

    private func tick() {
        if let l = launcher { l.reap() }
        guard !probing else { return }
        probing = true
        let ports = units.map { $0.port }
        DispatchQueue.global(qos: .utility).async {
            let res = ports.map { Supervisor.probe(port: $0) }
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self.probing = false
                    self.apply(res)
                }
            }
        }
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

    private func apply(_ listening: [Bool]) {
        guard !quitting else { return }
        let now = Date()
        let launcherAlive = launcher.map { !$0.exited } ?? false

        for (u, l) in zip(units, listening) {
            let was = u.listening
            u.listening = l
            u.note = nil
            if l {
                u.owned = launcherAlive && ownedIDs.contains(u.id)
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
                        u.note = u.id == "core" ? "core exited while OLV runs; RESTART relaunches start-all (OLV too)" : nil
                    }
                } else {
                    u.state = .stopped
                    u.detail = Settings.shared.supervise(u.id) ? "" : "unsupervised"
                }
            }
            if !core.listening && olv.listening && !(launcherAlive && ownedIDs.contains("core")) {
                core.note = "start-all.sh does not start core while OLV is already up; start core from a terminal or restart OLV"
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
                        apply(listening)
                        return
                    }
                    launcherRestartTimes.append(now)
                    for u in [olv, core] where ownedIDs.contains(u.id) { u.restarts += 1 }
                    Log.warn("auto-restarting start-all.sh (\(launcherRestartTimes.count)/\(Supervisor.maxRestarts) in 10 min)")
                }
                spawnLauncher()
            }
        }

        // ---- hands: Hammerspoon ----
        if !hands.listening {
            if !Settings.shared.supervise("hands") {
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

    // MARK: launching

    private func spawnLauncher() {
        let fm = FileManager.default
        guard fm.isReadableFile(atPath: Supervisor.launcherScript) else {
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
        guard let p = Supervisor.spawn(executable: "/bin/bash", args: [Supervisor.launcherScript], cwd: Supervisor.launcherDir) else {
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
    static func spawn(executable: String, args: [String], cwd: String) -> OwnedProcess? {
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
        return OwnedProcess(pid: pid, readFD: fds[0])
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
    }

    func logURL(for id: String) -> URL {
        switch id {
        case "olv": return URL(fileURLWithPath: Supervisor.launcherDir + "/logs/olv.log")
        case "core": return URL(fileURLWithPath: Supervisor.launcherDir + "/logs/core.log")
        case "launcher": return Log.startAll.url
        default: return Log.app.url
        }
    }

    func launcherJSON() -> [String: Any] {
        let alive = launcher.map { !$0.exited } ?? false
        return ["pid": launcher.map { Int($0.pid) } ?? NSNull(), "running": alive,
                "script": "~/Developer/kurisu-tts/start-all.sh", "lastExit": lastLauncherExit]
    }

    // MARK: helpers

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
