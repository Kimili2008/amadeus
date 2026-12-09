import AppKit
import Carbon.HIToolbox
import WebKit
import AVFoundation
import UniformTypeIdentifiers

/// AMA-23 "phone call" proactive speech.
///
/// While the companion is away (hidden, in mini mode, or the screen is locked / asleep) OLV's idle line must not play.
/// The page script (OLV frontend amadeus-ui/phone/amadeus-call-app.js, app-only) holds back the outgoing
/// `ai-speak-signal` and posts {cmd:"proactiveSuppressed"}; this controller decides whether she calls:
///   calls enabled + enabled for the reason, not already ringing, cooldown passed, core Focus not study/sleep.
/// Ringing (the user, t308u) = the EXISTING small phone of mini mode (OLV frontend amadeus-ui/phone) on the desktop, lid closed,
/// "INCOMING / KURISU" on its outer screen, transparent around it like mini mode, + a looping ringtone for 37 s, then the
/// phone's MISSED chip. No separate call panel. The companion page is asked via window.__amdCallUi(...).
/// Opening the lid of that phone = ANSWER (page posts {cmd:"callAnswer"}); Esc = DECLINE ({cmd:"callDecline"}).
/// ANSWER releases the held line; DECLINE drops it. CALLFIX2: answered while the visible window is in mini -> stays mini,
/// the call is shown connected on the small phone (page: __amdCallUi("connected")) until HANG UP / first END / Esc /
/// leaving mini. Answered after ringing on a borrowed (hidden) window -> shows the companion and leaves mini as before.
/// TEST CALL rings only when away in mini or hidden.
/// Locked / asleep: the call is deferred and rings after unlock, unless older than 10 min or she is visible by then.
@MainActor
final class CallController: NSObject, AVAudioPlayerDelegate {
    enum Phase: String { case idle, ringing, missed, connected }

    static let ringSeconds: TimeInterval = 37
    static let missedDismissSeconds: TimeInterval = 20
    static let deferMaxAge: TimeInterval = 600
    static let audioExts: Set<String> = ["mp3", "m4a", "aac", "wav", "aif", "aiff", "caf", "mp4"]
    static let studyURL = URL(string: "http://127.0.0.1:12394/study/status")!

    let settings = Settings.shared
    weak var companion: CompanionController?
    weak var lock: LockController?   // LOCK1: lock_end calls report answered / missed to the core
    var onChange: (() -> Void)?

    private(set) var phase: Phase = .idle
    private(set) var screenLocked = false
    private(set) var screensAsleep = false
    private var lastRingAt: Date?
    private var lastRingBefore: Date?      // restored when a ringing call is pushed back by a lock
    private var deferredAt: Date?
    private var startedAt = Date()
    private var reason = "hidden"
    private var silenced = false
    private var missedAt: Date?
    /// LOCK1 / LOCK3: the current (or deferred) call is a lock call ("lock_end" = end of a study lock,
    /// "sleep_soon" = the sleep lock starts in 30 min), not an idle line.
    private var lockCall: String?
    private var deferredLockCall: String?

    /// The companion window was hidden when the call started: it is shown only as the small phone, and hidden again
    /// unless the call is answered.
    private var borrowedWindow = false
    private var uiOnScreen = false
    /// CALLFIX2: answered while in mini -> the call stays on the small phone until hang-up (or she leaves mini).
    private var connectedInMini = false
    private var player: AVAudioPlayer?
    private var preview: AVAudioPlayer?
    private var ringTimer: Timer?
    private var dismissTimer: Timer?
    private var unlockWork: DispatchWorkItem?
    private var durations: [String: String] = [:]
    private var escMonitor: Any?

    // MARK: lifecycle

    func start() {
        let dnc = DistributedNotificationCenter.default()
        dnc.addObserver(forName: Notification.Name("com.apple.screenIsLocked"), object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.setLocked(true) }
        }
        dnc.addObserver(forName: Notification.Name("com.apple.screenIsUnlocked"), object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.setLocked(false) }
        }
        let wnc = NSWorkspace.shared.notificationCenter
        for (name, asleep) in [(NSWorkspace.screensDidSleepNotification, true), (NSWorkspace.willSleepNotification, true),
                               (NSWorkspace.screensDidWakeNotification, false), (NSWorkspace.didWakeNotification, false)] {
            wnc.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.setAsleep(asleep) }
            }
        }
        Log.info("calls: ready (ringtones \(settings.ringtoneDir.path), cooldown \(settings.callCooldownMinutes) min)")
    }

    // MARK: presence

    /// nil = present (visible, normal mode, screen unlocked).
    func awayReason() -> String? {
        if screenLocked || screensAsleep { return "locked" }
        guard let c = companion else { return nil }
        if !c.isVisible { return "hidden" }
        if c.miniOn { return "mini" }
        return nil
    }

    /// Tell the page whether to hold back idle lines (it also checks mini itself).
    func presenceChanged() {
        companion?.setCallPresence(away: awayReason() != nil)
        // CALLFIX2: a call connected in mini ends when she leaves mini (double-click, status menu, hotkey, M) or hides / locks
        if phase == .connected, connectedInMini, awayReason() != "mini" { hangUp("left mini") }
    }

    private func setLocked(_ on: Bool) {
        guard on != screenLocked else { return }
        screenLocked = on
        Log.info("calls: screen \(on ? "locked" : "unlocked")")
        on ? wentAway() : cameBack()
    }

    private func setAsleep(_ on: Bool) {
        guard on != screensAsleep else { return }
        screensAsleep = on
        Log.info("calls: screens \(on ? "asleep" : "awake")")
        on ? wentAway() : cameBack()
    }

    private func wentAway() {
        presenceChanged()
        // a ringing call cannot be answered on the lock screen: push it back until unlock
        if phase == .ringing {
            Log.info("calls: locked while ringing -> deferred until unlock")
            deferredAt = deferredAt ?? startedAt
            if let r = lockCall { deferredLockCall = r }
            lastRingAt = lastRingBefore
            endCall(drop: false)
        }
        onChange?()
    }

    private func cameBack() {
        presenceChanged()
        unlockWork?.cancel()
        guard !screenLocked && !screensAsleep, deferredAt != nil else { onChange?(); return }
        // unlock and wake arrive in either order; let things settle first
        let w = DispatchWorkItem { [weak self] in MainActor.assumeIsolated { self?.checkDeferred() } }
        unlockWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.0, execute: w)
        onChange?()
    }

    private func checkDeferred() {
        guard let at = deferredAt, !screenLocked, !screensAsleep else { return }
        deferredAt = nil
        let age = Date().timeIntervalSince(at)
        defer { onChange?() }
        if let r = deferredLockCall {   // LOCK1: a lock call rings after unlock (within 30 min), even if she is visible
            deferredLockCall = nil
            if age > 30 * 60 { Log.info("calls: deferred \(r) call dropped (\(Int(age)) s old)"); return }
            ringLock(r); return
        }
        if age > Self.deferMaxAge { Log.info("calls: deferred call dropped (\(Int(age)) s old > \(Int(Self.deferMaxAge)) s)"); companion?.callDrop(); return }
        guard awayReason() != nil else {
            Log.info("calls: deferred call dropped, she is visible now (her normal idle talk resumes)")
            companion?.callDrop(); return
        }
        attemptRing(reason: "locked")
    }

    // MARK: entry points

    /// The page held back an idle line.
    func proactiveSuppressed(pageMini: Bool) {
        let r = awayReason() ?? (pageMini ? "mini" : nil)
        guard let r else {
            Log.info("calls: suppressed line but she is present (race) -> releasing it")
            companion?.callSpeak(); return
        }
        guard settings.callsEnabled else { Log.info("calls: away (\(r)), calls off -> idle line dropped"); return }
        guard settings.callWhen(r) else { Log.info("calls: away (\(r)), ringing disabled for \(r) -> idle line dropped"); return }
        if phase != .idle { Log.info("calls: already \(phase.rawValue) -> idle line dropped"); return }
        if r == "locked" {
            if deferredAt == nil { deferredAt = Date(); Log.info("calls: screen locked/asleep -> call deferred until unlock") }
            onChange?(); return
        }
        attemptRing(reason: r)
    }

    /// LOCK1: a study lock just ended -> Kurisu calls. Rings even when the big window is visible; ignores the
    /// calls toggle, cooldown and Focus. Screen locked / asleep: rings after unlock. An idle call on screen is replaced.
    func ringLockEnd() { ringLock("lock_end") }

    /// LOCK3: the sleep lock starts in 30 min -> Kurisu calls (same rules as the lock_end call).
    func ringSleepSoon() { ringLock("sleep_soon") }

    /// NIGHT: late-night call 1 / 2 (NightCalls checks first that she is active and no call is on).
    func ringNight(_ n: Int) { ringLock("night_\(n)") }

    private func ringLock(_ r: String) {
        if phase != .idle {
            if lockCall == "lock_end" && r == "sleep_soon" {
                Log.info("calls: sleep_soon call skipped (the lock_end call is on)"); return
            }
            Log.info("calls: \(phase.rawValue) call replaced by the \(r) call"); endCall(drop: true)
        }
        if screenLocked || screensAsleep {
            deferredAt = Date(); deferredLockCall = r
            Log.info("calls: \(r) call deferred until unlock")
            onChange?(); return
        }
        lockCall = r
        ring(reason: r)
    }

    /// Settings ▸ TEST CALL: rings in 3 s, ignores cooldown and Focus.
    /// CALLFIX2: like a real call it rings only while she is away in mini or hidden. Large window visible, or screen
    /// locked / asleep: no ring, just a log line.
    func testCall() {
        Log.info("calls: test call in 3 s")
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                guard self.phase == .idle else { Log.info("calls: test call skipped (already \(self.phase.rawValue))"); return }
                let r = self.awayReason()
                guard let r, r == "mini" || r == "hidden" else {
                    let why = r.map { "screen " + $0 } ?? "large window visible"
                    Log.info("calls: test call skipped (\(why); rings only in mini or hidden)")
                    return
                }
                self.ring(reason: r)
            }
        }
    }

    private func attemptRing(reason r: String) {
        guard phase == .idle else { return }
        let cool = TimeInterval(settings.callCooldownMinutes * 60)
        if let last = lastRingAt, Date().timeIntervalSince(last) < cool {
            Log.info("calls: cooldown (\(Int(Date().timeIntervalSince(last))) s since last ring < \(Int(cool)) s) -> idle line dropped")
            companion?.callDrop(); return
        }
        Self.studyMode { [weak self] mode in
            guard let self else { return }
            if mode == "study" || mode == "sleep" {
                Log.info("calls: Focus \(mode!) -> no call, idle line dropped"); self.companion?.callDrop(); return
            }
            if mode == nil { Log.warn("calls: core /study/status unreachable; ringing anyway") }
            guard self.phase == .idle else { return }
            guard let now = self.awayReason() else { Log.info("calls: she came back before ringing -> releasing the line"); self.companion?.callSpeak(); return }
            self.ring(reason: r == "locked" ? "locked" : now)
        }
    }

    /// GET /study/status (1.5 s timeout). nil = unknown.
    private static func studyMode(_ done: @escaping @MainActor (String?) -> Void) {
        let req = URLRequest(url: studyURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 1.5)
        URLSession.shared.dataTask(with: req) { data, _, _ in
            var mode: String?
            if let d = data, let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any] { mode = o["mode"] as? String }
            DispatchQueue.main.async { MainActor.assumeIsolated { done(mode) } }
        }.resume()
    }

    // MARK: ringing (on the existing small phone of mini mode)

    /// Show a call state on the small phone. borrow = put the page into the mini layout even though it was in the large one.
    private func pageUI(_ action: String, borrow: Bool = false) {
        companion?.callUI(action, borrow: borrow)
    }

    private func ring(reason r: String) {
        lastRingBefore = lastRingAt
        phase = .ringing; reason = r; silenced = false; startedAt = Date(); lastRingAt = startedAt; missedAt = nil
        dismissTimer?.invalidate(); ringTimer?.invalidate()
        if let c = companion {
            borrowedWindow = !c.isVisible
            // hidden window: first switch the page to the phone-only mini look, then bring the (transparent) window up,
            // so Kurisu never flashes on screen.
            pageUI("ring", borrow: borrowedWindow)
            uiOnScreen = true
            if borrowedWindow {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) { [weak self] in
                    MainActor.assumeIsolated {
                        guard let self, self.borrowedWindow, self.phase == .ringing || self.phase == .missed else { return }
                        self.companion?.showPhoneOnly()
                    }
                }
            }
        }
        startRingtone()
        ringTimer = Timer.scheduledTimer(withTimeInterval: Self.ringSeconds, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.missed() }
        }
        Log.info("calls: RINGING (\(r)) on the small phone\(borrowedWindow ? " (window was hidden)" : ""), ringtone \(ringtoneURL()?.lastPathComponent ?? "none")")
        installEscMonitor()
        onChange?()
    }

    private func missed() {
        guard phase == .ringing else { return }
        stopRingtone()
        phase = .missed; missedAt = Date()
        Log.info("calls: missed\(lockCall.map { " (\($0))" } ?? "")")
        if let r = lockCall { lock?.callEvent("missed", reason: r) }
        pageUI("missed")
        companion?.callDrop()
        dismissTimer?.invalidate()
        dismissTimer = Timer.scheduledTimer(withTimeInterval: Self.missedDismissSeconds, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.dismiss() }
        }
        onChange?()
    }

    func answer() {
        guard phase == .ringing || phase == .missed else { return }
        removeEscMonitor()
        stopRingtone(); ringTimer?.invalidate(); dismissTimer?.invalidate()
        let fromMissed = phase == .missed
        let lockReason = lockCall
        // CALLFIX4: the released signal carries the call reason and the answer time, so OLV's bridge plays a
        // greeting at once (filler) and logs the reply latency from this moment.
        let answeredAt = Int((Date().timeIntervalSince1970 * 1000).rounded())
        let callTag = lockReason ?? "idle"
        // LOCK1: tell the core first, so her first line on this call knows why she calls (lock over / sleep soon)
        let speak: (CompanionController) -> Void = { [weak self] c in
            if let r = lockReason { self?.lock?.callEvent("answered", reason: r) { c.callSpeak(fresh: true, call: callTag, answeredAt: answeredAt) } }
            else { c.callSpeak(fresh: fromMissed, call: callTag, answeredAt: answeredAt) }
        }
        // CALLFIX2: the call rang on the small phone of a visible mini window (not a borrowed / hidden window):
        // stay in mini, lid open, talk on the small phone.
        let stayMini = !borrowedWindow && (companion.map { $0.isVisible && $0.miniOn } ?? false)
        Log.info("calls: ANSWER (\(phase.rawValue))\(stayMini ? " in mini" : "")")
        phase = .connected
        borrowedWindow = false
        guard let c = companion else { endCall(drop: false); return }
        if stayMini {
            connectedInMini = true
            pageUI("connected")
            uiOnScreen = true
            installEscMonitor()   // Esc = hang up
            presenceChanged()
            speak(c)
            onChange?()
            return
        }
        // Kurisu appears now: leave the phone-only look for the large layout (Live2D is not visible in mini).
        pageUI("end")
        uiOnScreen = false
        if !c.isVisible { c.show() }
        if c.miniOn { c.exitMini() }
        presenceChanged()
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.presenceChanged()
                speak(c)
                self.endCall(drop: false)
            }
        }
        onChange?()
    }

    func decline() {
        if phase == .connected { hangUp(); return }   // CALLFIX2: END / HANG UP while talking in mini
        guard phase == .ringing else { return }
        Log.info("calls: DECLINE")
        if let r = lockCall { lock?.callEvent("declined", reason: r) }
        endCall(drop: true)
    }

    /// CALLFIX2: end a call that is connected on the small phone (mini stays, lid stays open).
    func hangUp(_ why: String = "") {
        guard phase == .connected, connectedInMini else { return }
        Log.info("calls: HANG UP\(why.isEmpty ? "" : " (\(why))")")
        endCall(drop: false)
    }

    func dismiss() {
        guard phase == .missed else { return }
        if let r = lockCall { lock?.callEvent("dismissed", reason: r) }
        endCall(drop: true)
    }

    func silence() {
        guard phase == .ringing, !silenced else { return }
        silenced = true
        stopRingtone()
        Log.info("calls: silenced (still ringing visually)")
    }

    private func endCall(drop: Bool) {
        removeEscMonitor()
        stopRingtone(); ringTimer?.invalidate(); dismissTimer?.invalidate()
        phase = .idle
        connectedInMini = false
        lockCall = nil
        if drop { companion?.callDrop() }
        if uiOnScreen {
            uiOnScreen = false
            pageUI("end")
        }
        if borrowedWindow {
            borrowedWindow = false
            // back to the prior state: the companion window was hidden before the call
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { [weak self] in
                MainActor.assumeIsolated { self?.companion?.hide() }
            }
        }
        onChange?()
    }

    // MARK: Esc (DECLINE / DISMISS even when the web view is not key, e.g. Settings still has focus)

    private func installEscMonitor() {
        removeEscMonitor()
        escMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] e in
            guard Int(e.keyCode) == kVK_Escape else { return e }
            MainActor.assumeIsolated {
                guard let self else { return }
                if self.phase == .missed { self.dismiss() }
                else if self.phase == .ringing { self.decline() }
                else if self.phase == .connected { self.hangUp("esc") }
            }
            return nil
        }
    }

    private func removeEscMonitor() {
        if let m = escMonitor { NSEvent.removeMonitor(m); escMonitor = nil }
    }

    // MARK: ringtones

    func ringtoneURL() -> URL? {
        let r = settings.ringtone
        let url = r.hasPrefix("/") ? URL(fileURLWithPath: r) : settings.ringtoneDir.appendingPathComponent(r)
        if FileManager.default.fileExists(atPath: url.path) { return url }
        // fall back to the first file in the folder
        return listRingtones().first.map { settings.ringtoneDir.appendingPathComponent($0) }
    }

    private func listRingtones() -> [String] {
        let names = (try? FileManager.default.contentsOfDirectory(atPath: settings.ringtoneDir.path)) ?? []
        return names.filter { Self.audioExts.contains(($0 as NSString).pathExtension.lowercased()) && !$0.hasPrefix(".") }.sorted()
    }

    /// Ids: file names in the folder, plus the custom absolute path if one is selected.
    private func ringtoneIDs() -> [String] {
        var ids = listRingtones()
        if settings.ringtone.hasPrefix("/") { ids.append(settings.ringtone) }
        return ids
    }

    private func duration(_ url: URL) -> String {
        if let d = durations[url.path] { return d }
        var s = ""
        if let p = try? AVAudioPlayer(contentsOf: url) { let t = Int(p.duration.rounded()); s = "\(t / 60):" + String(format: "%02d", t % 60) }
        durations[url.path] = s
        return s
    }

    private func startRingtone() {
        stopPreview()
        guard let url = ringtoneURL() else { Log.warn("calls: no ringtone found in \(settings.ringtoneDir.path); ringing silently"); return }
        do {
            let p = try AVAudioPlayer(contentsOf: url)
            p.numberOfLoops = -1      // loop until answered / declined / the 37 s ring ends
            p.volume = 1
            p.prepareToPlay()
            p.play()
            player = p
        } catch {
            Log.warn("calls: ringtone \(url.lastPathComponent) failed: \(error.localizedDescription)")
        }
    }

    private func stopRingtone() { player?.stop(); player = nil }

    func setRingtone(_ id: String) {
        guard ringtoneIDs().contains(id) else { return }
        settings.ringtone = id
        Log.info("calls: ringtone = \((id as NSString).lastPathComponent)")
        if preview != nil { stopPreview(); togglePreview() }
        onChange?()
    }

    func stepRingtone(by d: Int) {
        let ids = ringtoneIDs()
        guard !ids.isEmpty else { return }
        let i = ids.firstIndex(of: settings.ringtone) ?? 0
        setRingtone(ids[((i + d) % ids.count + ids.count) % ids.count])
    }

    func togglePreview() {
        if preview != nil { stopPreview(); onChange?(); return }
        guard phase != .ringing, let url = ringtoneURL() else { return }
        do {
            let p = try AVAudioPlayer(contentsOf: url)
            p.delegate = self
            p.play()
            preview = p
        } catch {
            Log.warn("calls: preview failed: \(error.localizedDescription)")
        }
        onChange?()
    }

    func stopPreview() { preview?.stop(); preview = nil }

    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        DispatchQueue.main.async { MainActor.assumeIsolated { self.stopPreview(); self.onChange?() } }
    }

    func chooseFile(above parent: NSWindow?) {
        let op = NSOpenPanel()
        op.title = "Choose a ringtone"
        op.allowedContentTypes = [.audio]
        op.allowsMultipleSelection = false
        op.canChooseDirectories = false
        op.directoryURL = settings.ringtoneDir
        if let parent { op.level = NSWindow.Level(rawValue: parent.level.rawValue + 1) }
        NSApp.activate(ignoringOtherApps: true)
        guard op.runModal() == .OK, let url = op.url else { return }
        let dir = settings.ringtoneDir.standardizedFileURL.path
        if url.deletingLastPathComponent().standardizedFileURL.path == dir {
            settings.ringtone = url.lastPathComponent
        } else {
            settings.ringtone = url.path
        }
        Log.info("calls: ringtone chosen \(url.lastPathComponent)")
        if preview != nil { stopPreview() }
        onChange?()
    }

    func revealFolder() {
        let dir = settings.ringtoneDir
        if FileManager.default.fileExists(atPath: dir.path) { NSWorkspace.shared.open(dir) }
        else { NSWorkspace.shared.activateFileViewerSelecting([dir.deletingLastPathComponent()]) }
    }

    // MARK: settings state

    func json() -> [String: Any] {
        let dir = settings.ringtoneDir
        var tones: [[String: Any]] = listRingtones().map { n in
            ["id": n, "name": n, "dur": duration(dir.appendingPathComponent(n)), "custom": false]
        }
        if settings.ringtone.hasPrefix("/") {
            let u = URL(fileURLWithPath: settings.ringtone)
            tones.append(["id": settings.ringtone, "name": u.lastPathComponent, "dur": "", "custom": true])
        }
        var isDir: ObjCBool = false
        let ok = FileManager.default.fileExists(atPath: dir.path, isDirectory: &isDir) && isDir.boolValue
        return [
            "enabled": settings.callsEnabled,
            "when": ["hidden": settings.callWhen("hidden"), "mini": settings.callWhen("mini"), "locked": settings.callWhen("locked")],
            "cooldownMin": settings.callCooldownMinutes,
            "ringSeconds": Int(Self.ringSeconds),
            "ringtone": settings.ringtone,
            "ringtones": tones,
            "previewing": preview != nil,
            "dir": (dir.path as NSString).abbreviatingWithTildeInPath,
            "dirOk": ok,
            "phase": phase.rawValue,
            "deferred": deferredAt != nil,
            "lastRing": lastRingAt.map(Self.hhmm) ?? NSNull(),
            "away": awayReason() ?? NSNull(),
        ]
    }

    private static func hhmm(_ d: Date) -> String {
        let f = DateFormatter(); f.dateFormat = "HH:mm"; return f.string(from: d)
    }
}
