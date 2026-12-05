import AppKit
import WebKit
import AVFoundation
import UniformTypeIdentifiers

/// Borderless panel that can take key (Enter = answer, Esc = decline) without activating the app.
final class CallPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

/// AMA-23 "phone call" proactive speech.
///
/// While the companion is away (hidden, in mini mode, or the screen is locked / asleep) OLV's idle line must not play.
/// The page script (OLV frontend amadeus-ui/phone/amadeus-call-app.js, app-only) holds back the outgoing
/// `ai-speak-signal` and posts {cmd:"proactiveSuppressed"}; this controller decides whether she calls:
///   calls enabled + enabled for the reason, not already ringing, cooldown passed, core Focus not study/sleep.
/// Ringing = a B-style phone panel (Resources/ui/call.html) top-right + a looping ringtone for 37 s, then a missed card.
/// ANSWER shows the companion (leaves mini) and releases the held line; DECLINE drops it.
/// Locked / asleep: the call is deferred and rings after unlock, unless older than 10 min or she is visible by then.
@MainActor
final class CallController: NSObject, WKScriptMessageHandler, WKNavigationDelegate, AVAudioPlayerDelegate {
    enum Phase: String { case idle, ringing, missed, connected }

    static let ringSeconds: TimeInterval = 37
    static let missedDismissSeconds: TimeInterval = 20
    static let deferMaxAge: TimeInterval = 600
    static let panelSize = NSSize(width: 360, height: 640)
    static let audioExts: Set<String> = ["mp3", "m4a", "aac", "wav", "aif", "aiff", "caf", "mp4"]
    static let studyURL = URL(string: "http://127.0.0.1:12394/study/status")!

    let settings = Settings.shared
    weak var companion: CompanionController?
    /// Level the panel must sit above (the companion's).
    var baseLevel: () -> NSWindow.Level = { .floating }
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

    private var panel: CallPanel?
    private var webView: LocalPageWebView?
    private var pageLoaded = false
    private var player: AVAudioPlayer?
    private var preview: AVAudioPlayer?
    private var ringTimer: Timer?
    private var dismissTimer: Timer?
    private var unlockWork: DispatchWorkItem?
    private var durations: [String: String] = [:]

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

    /// Settings ▸ TEST CALL: rings in 3 s, ignores cooldown and Focus.
    func testCall() {
        Log.info("calls: test call in 3 s")
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.phase == .idle else { return }
                self.ring(reason: self.awayReason() ?? "test")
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

    // MARK: ringing

    private func ring(reason r: String) {
        lastRingBefore = lastRingAt
        phase = .ringing; reason = r; silenced = false; startedAt = Date(); lastRingAt = startedAt; missedAt = nil
        dismissTimer?.invalidate(); ringTimer?.invalidate()
        showPanel()
        startRingtone()
        ringTimer = Timer.scheduledTimer(withTimeInterval: Self.ringSeconds, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.missed() }
        }
        Log.info("calls: RINGING (\(r)), ringtone \(ringtoneURL()?.lastPathComponent ?? "none")")
        push(); onChange?()
    }

    private func missed() {
        guard phase == .ringing else { return }
        stopRingtone()
        phase = .missed; missedAt = Date()
        Log.info("calls: missed")
        companion?.callDrop()
        dismissTimer?.invalidate()
        dismissTimer = Timer.scheduledTimer(withTimeInterval: Self.missedDismissSeconds, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.dismiss() }
        }
        push(); onChange?()
    }

    func answer() {
        guard phase == .ringing || phase == .missed else { return }
        Log.info("calls: ANSWER (\(phase.rawValue))")
        stopRingtone(); ringTimer?.invalidate(); dismissTimer?.invalidate()
        let fromMissed = phase == .missed
        phase = .connected; push()
        guard let c = companion else { endCall(drop: false); return }
        // She shows in full: hidden -> shown; mini -> back to the large layout (the Live2D is not visible in mini).
        let wasMini = c.miniOn
        if !c.isVisible { c.show() }
        if wasMini { c.exitMini() }
        presenceChanged()
        DispatchQueue.main.asyncAfter(deadline: .now() + (wasMini ? 1.0 : 0.5)) { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.presenceChanged()
                c.callSpeak(fresh: fromMissed)
                self.endCall(drop: false)
            }
        }
        onChange?()
    }

    func decline() {
        guard phase == .ringing else { return }
        Log.info("calls: DECLINE")
        endCall(drop: true)
    }

    func dismiss() {
        guard phase == .missed else { return }
        endCall(drop: true)
    }

    func silence() {
        guard phase == .ringing, !silenced else { return }
        silenced = true
        stopRingtone()
        Log.info("calls: silenced (still ringing visually)")
        push()
    }

    private func endCall(drop: Bool) {
        stopRingtone(); ringTimer?.invalidate(); dismissTimer?.invalidate()
        phase = .idle
        if drop { companion?.callDrop() }
        panel?.orderOut(nil)
        onChange?()
    }

    // MARK: panel

    private func ensurePanel() -> CallPanel {
        if let p = panel { return p }
        let p = CallPanel(contentRect: NSRect(origin: .zero, size: Self.panelSize), styleMask: [.borderless, .nonactivatingPanel],
                          backing: .buffered, defer: false)
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = true
        p.isReleasedWhenClosed = false
        p.hidesOnDeactivate = false
        p.isFloatingPanel = true
        p.becomesKeyOnlyIfNeeded = true
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        let wv = makeLocalWebView(handler: self, frame: NSRect(origin: .zero, size: Self.panelSize))
        wv.dragStripHeight = 28
        wv.dragExcludeLeft = 0
        wv.autoresizingMask = [.width, .height]
        wv.navigationDelegate = self
        p.contentView = wv
        wv.loadFileURL(UI.page("call.html"), allowingReadAccessTo: UI.dir)
        panel = p; webView = wv
        return p
    }

    private func showPanel() {
        let p = ensurePanel()
        // top-right of the screen, inside the visible frame (below the menu bar)
        let scr = NSScreen.main ?? NSScreen.screens.first
        let vf = scr?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let s = Self.panelSize
        p.setFrame(NSRect(x: vf.maxX - s.width - 16, y: max(vf.minY, vf.maxY - s.height - 10), width: s.width, height: s.height), display: false)
        p.level = NSWindow.Level(rawValue: max(baseLevel().rawValue + 1, NSWindow.Level.floating.rawValue + 1))
        p.orderFrontRegardless()   // do not steal focus from whatever Kimi is doing
        p.invalidateShadow()
    }

    private func push() {
        guard pageLoaded, let wv = webView else { return }
        wv.evaluateJavaScript("window.amadeusUpdate && window.amadeusUpdate(\(UI.json(["call": callJSON()])))", completionHandler: nil)
    }

    private func callJSON() -> [String: Any] {
        [
            "phase": phase.rawValue,
            "caller": "Kurisu",
            "callerFull": "Makise Kurisu",
            "startedAt": Int(startedAt.timeIntervalSince1970 * 1000),
            "ringSeconds": Int(Self.ringSeconds),
            "missedAt": missedAt.map(Self.hhmm) ?? "",
            "silenced": silenced,
            "cooldownMin": settings.callCooldownMinutes,
            "reason": reason,
            "dismissIn": Int(Self.missedDismissSeconds),
        ]
    }

    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.request.url?.isFileURL == true || message.frameInfo.securityOrigin.protocol == "file" else { return }
        guard let body = message.body as? [String: Any], let cmd = body["cmd"] as? String else { return }
        switch cmd {
        case "ready": pageLoaded = true; push(); panel?.invalidateShadow()
        case "answer", "callback": answer()
        case "decline": decline()
        case "dismiss": dismiss()
        case "silence": silence()
        default: break
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void) {
        decisionHandler(action.request.url?.isFileURL == true ? .allow : .cancel)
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
