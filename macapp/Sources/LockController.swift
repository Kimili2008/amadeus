import AppKit

/// LOCK1: the study lock in the app (phase 1: study only; sleep is phase 3).
///
///   core  "I want to study" -> SSE lock_card            (core/lock.py decides card vs. plain study mode)
///   app   big window opens on the card (OLV page: amadeus-ui/phone/amadeus-lock-app.js, window.__amdLockUi)
///         OK key / click             -> start at once
///         SSE lock_voice_confirm     -> 5 s countdown on the card, then start; CANCEL / "cancel" stops it
///         CANCEL / "no" / window hidden / 60 s -> declined: the core enters study mode without a lock
///   app   start -> helper socket {"cmd":"start","kind":"study","end":now+2h,"sites","apps"} (blocklist.yaml)
///         ok   -> POST /lock/started (core runs study mode actions + audit), window -> small phone (mini) countdown
///         fail -> error code on the card, POST /lock/failed (Kurisu says it failed); no silent study mode
///   app   poll helper `status` every 5 s; locked -> unlocked: POST /lock/ended (core exits study mode) and the
///         lock_end call rings (CallController.ringLockEnd), once per lock. App started within 30 min after an end
///         it missed: rings once on start. App started during a lock: straight to the mini countdown.
/// LOCK3 sleep lock: the root helper owns the nightly rule (sleep-rule.json) and starts the sleep lock itself, also
/// without this app, and hands a study / test lock over to it without a gap. The app only:
///   - sends `sleep_rule` from Settings ▸ SLEEP LOCK (refused by the helper while any lock runs),
///   - shows the mini countdown (title SLEEP), reports sleep start / end to the core (audit, LLM context),
///   - rings the reminder call at next_start - 30 min (reason sleep_soon; no catch-up if the app was not running),
///   - rings the study-end call at a hand-over with a note that the sleep lock runs until 06:00. No call at 06:00.
/// Nothing here can end a lock: the helper has no stop command.
@MainActor
final class LockController {
    enum Phase: String { case idle, card, list, countdown, starting, error, locked }

    static let pollSeconds: TimeInterval = 5
    static let cardTimeout: TimeInterval = 60
    static let countdownSeconds = 5
    static let studyLength: TimeInterval = 2 * 60 * 60
    static let lateRingWindow: TimeInterval = 30 * 60
    static let hubBase = "http://127.0.0.1:12394"
    static let allowed = ["PHONE", "FACETIME", "OXFORD", "CANVAS", "AMADEUS"]

    struct Running { var kind: String; var start: Date; var end: Date; var blocked: Int }

    let settings = Settings.shared
    weak var companion: CompanionController?
    weak var call: CallController?
    var onChange: (() -> Void)?

    private(set) var phase: Phase = .idle
    private(set) var helperReachable = false
    private(set) var running: Running?
    private var blocklist: Blocklist?
    private var pollTimer: Timer?
    private var cardTimer: Timer?
    private var countdownTimer: Timer?
    private var countdownEnds: Date?
    private var polling = false
    private var firstPoll = true
    private var errorCode: String?
    private var miniOnNextLoad = false
    // LOCK3
    private(set) var sleep: LockHelper.SleepRuleStatus?
    private var sleepBusy = false
    private var sleepError: String?
    private var sleepResyncDone = false
    private var loggedLeadKey: String?
    private var callInfo: [String: [String: Any]] = [:]   // reason -> extra fields for /lock/call
    static let reminderLate: TimeInterval = 120            // a reminder more than 2 min late is dropped (no catch-up)

    // MARK: lifecycle

    func start() {
        blocklist = Blocklist.load()
        if let b = blocklist {
            let p = b.plan("study")
            Log.info("lock: blocklist loaded (study: \(b.categories("study").count) categories, \(p.sites.count) sites, \(p.apps.count) apps)")
        } else {
            Log.warn("lock: blocklist.yaml not found or empty; the study lock card cannot open (study works as before)")
        }
        if let t = settings.lockTestSeconds { Log.info("lock: TEST MODE lock_test_seconds=\(t) (kind test, example.com + com.apple.Chess)") }
        if let w = settings.sleepTestWindow { Log.info("lock: SLEEP TEST MODE sleep_test_window=\(w.0)-\(w.1) (example.com + com.apple.Chess)") }
        if let l = settings.sleepReminderLeadSeconds { Log.info("lock: sleep reminder lead = \(l) s (hidden setting)") }
        poll()
        pollTimer = Timer.scheduledTimer(withTimeInterval: Self.pollSeconds, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.poll() }
        }
    }

    private func setPhase(_ p: Phase) {
        guard p != phase else { return }
        Log.info("lock: phase \(phase.rawValue) -> \(p.rawValue)")
        phase = p
        postPresence()
        onChange?()
    }

    // MARK: polling the helper

    private func poll() {
        guard !polling else { return }
        polling = true
        let since = running?.start
        let fallbackSince = Date().addingTimeInterval(-Self.studyLength)
        DispatchQueue.global(qos: .utility).async {
            let st = LockHelper.status()
            var fromLog: Int?
            if st.locked && st.blockedCount == nil {
                let start = st.start.flatMap(LockHelper.parseISO) ?? since ?? fallbackSince
                fromLog = LockHelper.blockedFromLog(since: start)
            }
            let state = st.locked ? nil : LockHelper.stateFile()
            DispatchQueue.main.async {
                MainActor.assumeIsolated { self.apply(st, logCount: fromLog, stateFile: state) }
            }
        }
    }

    private func apply(_ st: LockHelper.Status, logCount: Int?, stateFile: (kind: String, start: Date?, end: Date, ended: Bool)?) {
        polling = false
        if st.reachable != helperReachable {
            Log.info("lock: helper \(st.reachable ? "reachable" : "not reachable (\(st.error ?? "?"))")")
            helperReachable = st.reachable
            onChange?()
        }
        defer { firstPoll = false; postPresence() }
        guard st.reachable else { return }
        sleepStatus(st)
        if phase == .starting { return }   // our own start is in flight: its reply sets everything up
        if st.locked, let end = st.end.flatMap(LockHelper.parseISO) {
            let kind = st.kind ?? "study"
            let start = st.start.flatMap(LockHelper.parseISO) ?? running?.start ?? Date()
            let blocked = st.blockedCount ?? logCount ?? running?.blocked ?? 0
            let isNew = running == nil || running?.end != end
            let previous = running
            running = Running(kind: kind, start: start, end: end, blocked: blocked)
            if isNew {
                // LOCK3 hand-over: the study / test lock ended and the sleep lock took over without a gap.
                if let p = previous, p.kind == "study" || p.kind == "test" {
                    lockEnded(kind: p.kind, end: p.end, late: false, handoverEnd: kind == "sleep" ? end : nil)
                } else if previous == nil, let h = st.handoverFrom, h.kind == "study" || h.kind == "test", h.end <= Date() {
                    missedHandover(kind: h.kind, end: h.end, sleepEnd: end)
                }
                settings.knownLock = ["kind": kind, "end": LockHelper.iso(end)]
                Log.info("lock: helper reports a running \(kind) lock until \(LockHelper.iso(end))\(firstPoll ? " (app start)" : "")\(st.handoverFrom != nil && kind == "sleep" ? " (hand-over)" : "")")
                if kind == "sleep" { sleepStarted(start: start, end: end, handover: st.handoverFrom != nil) }
                cancelTimers()
                if phase != .locked {
                    setPhase(.locked)
                    // started elsewhere or before this app ran (app start, reboot, sleep rule): straight to the mini countdown
                    miniOnNextLoad = true
                    showLocked(mini: true)
                } else {
                    pushLocked()   // hand-over: the page shows the new lock
                }
                onChange?()
            } else {
                pushLocked()
            }
            return
        }
        // unlocked
        if let r = running {
            running = nil
            lockEnded(kind: r.kind, end: r.end, late: false)
        } else if firstPoll {
            checkMissedEnd(stateFile)
        }
        if phase == .locked { setPhase(.idle) }
    }

    // MARK: end of a lock

    /// handoverEnd: the sleep lock took over at this end and runs until then (LOCK3).
    private func lockEnded(kind: String, end: Date, late: Bool, handoverEnd: Date? = nil) {
        let endISO = LockHelper.iso(end)
        settings.knownLock = nil
        if sleepError == "locked" { sleepError = nil }
        guard kind == "study" || kind == "test" else {
            Log.info("lock: \(kind) lock ended (no call)")
            pageUI("end")
            if kind == "sleep" { sleepEnded(end: end, late: late) }
            onChange?()
            return
        }
        Log.info("lock: \(kind) lock ended (\(endISO))\(late ? " while the app was not running" : "")\(handoverEnd.map { "; sleep lock until \(LockHelper.iso($0))" } ?? "")")
        if handoverEnd == nil { pageUI("end") }
        var body: [String: Any] = ["kind": kind, "end": endISO, "late": late]
        if let h = handoverEnd { body["handover_end"] = LockHelper.iso(h) }
        post("lock/ended", body)
        if settings.lastRungLockEnd == endISO { Log.info("lock: lock_end call already placed for \(endISO)"); return }
        settings.lastRungLockEnd = endISO
        callInfo["lock_end"] = handoverEnd.map { ["handover_end": LockHelper.iso($0)] } ?? [:]
        call?.ringLockEnd()
    }

    /// LOCK3: app (re)started after a hand-over it did not see: the study-end call rings once, within 30 min.
    private func missedHandover(kind: String, end: Date, sleepEnd: Date) {
        let iso = LockHelper.iso(end)
        if settings.lastRungLockEnd == iso { return }
        let age = Date().timeIntervalSince(end)
        if age <= Self.lateRingWindow {
            lockEnded(kind: kind, end: end, late: true, handoverEnd: sleepEnd)
        } else {
            Log.info("lock: a \(kind) lock handed over to the sleep lock \(Int(age / 60)) min ago while the app was closed (> 30 min: no call)")
            settings.lastRungLockEnd = iso
            post("lock/ended", ["kind": kind, "end": iso, "late": true, "handover_end": LockHelper.iso(sleepEnd)])
        }
    }

    /// App start, helper unlocked: did a study lock end while the app was not running?
    private func checkMissedEnd(_ state: (kind: String, start: Date?, end: Date, ended: Bool)?) {
        // LOCK3: a sleep lock that started while the app ran ended while it was closed: audit the end (no call).
        if let s = state, s.kind == "sleep", s.end <= Date(), settings.lastSleepLockSeen == LockHelper.iso(s.end) {
            sleepEnded(end: s.end, late: true)
            settings.knownLock = nil
            return
        }
        var kind: String?, end: Date?
        if let s = state, s.kind == "study" || s.kind == "test", s.end <= Date() { kind = s.kind; end = s.end }
        else if let k = settings.knownLock, let e = k["end"].flatMap(LockHelper.parseISO), e <= Date() { kind = k["kind"] ?? "study"; end = e }
        guard let kind, let end else { return }
        let iso = LockHelper.iso(end)
        if settings.lastRungLockEnd == iso { settings.knownLock = nil; return }
        let age = Date().timeIntervalSince(end)
        if age <= Self.lateRingWindow {
            lockEnded(kind: kind, end: end, late: true)
        } else {
            Log.info("lock: a \(kind) lock ended \(Int(age / 60)) min ago while the app was closed (> 30 min: no call)")
            settings.lastRungLockEnd = iso
            settings.knownLock = nil
        }
    }

    // MARK: the card

    /// SSE lock_card from the core (the user asked to study, or Kurisu proposed and PROPOSE LOCKS is on).
    func openCard(reason: String, show: String? = nil) {
        if phase == .locked || show == "locked" {
            if running != nil { showLocked(mini: false) }
            return
        }
        guard helperReachable, let b = blocklist, !b.categories("study").isEmpty else {
            Log.warn("lock: card requested but \(helperReachable ? "no blocklist" : "helper not reachable"); study mode without a lock")
            post("lock/declined", ["via": "unavailable"])
            return
        }
        guard let c = companion else { return }
        switch phase {
        case .card, .list, .countdown, .starting, .error:
            c.show(); return   // already open: bring it up
        default: break
        }
        Log.info("lock: CARD open (\(reason))")
        errorCode = nil
        setPhase(.card)
        c.show()
        let wasMini = c.miniOn
        if wasMini { c.exitMini() }
        DispatchQueue.main.asyncAfter(deadline: .now() + (wasMini ? 0.6 : 0.05)) { [weak self] in
            MainActor.assumeIsolated { self?.pushCard() }
        }
        restartCardTimer()
    }

    private func restartCardTimer() {
        cardTimer?.invalidate()
        cardTimer = Timer.scheduledTimer(withTimeInterval: Self.cardTimeout, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.phase == .card || self.phase == .list else { return }
                Log.info("lock: no answer in \(Int(Self.cardTimeout)) s")
                self.decline(via: "timeout")
            }
        }
    }

    private func cardData() -> [String: Any] {
        let (chips, more) = blocklist?.cardChips("study") ?? ([], 0)
        return ["length": "2:00", "lengthSeconds": Int(Self.studyLength),
                "chips": chips.map { ["name": $0.0, "count": $0.1] }, "more": more,
                "allowed": Self.allowed, "list": blocklist?.listRows("study") ?? [],
                "title": "STUDY", "test": settings.lockTestSeconds != nil]
    }

    private func pushCard() {
        switch phase {
        case .card: pageUI("card", cardData())
        case .list: pageUI("list", cardData())
        case .countdown:
            var d = cardData()
            d["seconds"] = max(0, Int(ceil((countdownEnds ?? Date()).timeIntervalSinceNow)))
            pageUI("countdown", d)
        case .error:
            var d = cardData(); d["error"] = errorCode ?? "error"
            pageUI("error", d)
        case .starting: pageUI("card", cardData())
        default: break
        }
    }

    /// Physical keys on the card (page posts {cmd:"lockKey", key}).
    func pageKey(_ key: String) {
        Log.info("lock: key \(key.uppercased()) (\(phase.rawValue))")
        switch (key, phase) {
        case ("ok", .card), ("ok", .countdown), ("ok", .error): startLock(via: phase == .countdown ? "ok_countdown" : "ok")
        case ("ok", .list), ("cancel", .list), ("list", .list):
            setPhase(.card); restartCardTimer(); pushCard()
        case ("list", .card):
            setPhase(.list); restartCardTimer(); pushCard()
        case ("cancel", .card): decline(via: "cancel")
        case ("cancel", .countdown): decline(via: "cancel_countdown")
        case ("cancel", .error): decline(via: "cancel_after_error", study: false)
        default: break
        }
    }

    /// SSE lock_voice_confirm: the core heard a clear yes while the card was open (and says the line).
    func voiceConfirm(seconds: Int) {
        guard phase == .card || phase == .list else { return }
        let s = max(1, min(10, seconds))
        Log.info("lock: voice confirm -> \(s) s countdown")
        cardTimer?.invalidate()
        countdownEnds = Date().addingTimeInterval(TimeInterval(s))
        setPhase(.countdown)
        pushCard()
        countdownTimer?.invalidate()
        countdownTimer = Timer.scheduledTimer(withTimeInterval: TimeInterval(s), repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.phase == .countdown else { return }
                self.startLock(via: "voice")
            }
        }
    }

    /// SSE lock_voice_cancel: "cancel" / "no" while the card (or its countdown) was open.
    func voiceCancel() {
        guard [.card, .list, .countdown].contains(phase) else { return }
        decline(via: "voice")
    }

    /// The companion window was hidden while the card was open = the card was closed.
    func windowChanged() {
        guard let c = companion else { return }
        if (phase == .card || phase == .list) && !c.isVisible { decline(via: "closed") }
    }

    private func decline(via: String, study: Bool = true) {
        Log.info("lock: DECLINED (\(via))\(study ? "; study mode without a lock" : "")")
        cancelTimers()
        errorCode = nil
        setPhase(.idle)
        pageUI("close")
        post("lock/declined", ["via": via, "study": study])
    }

    private func cancelTimers() {
        cardTimer?.invalidate(); cardTimer = nil
        countdownTimer?.invalidate(); countdownTimer = nil
        countdownEnds = nil
    }

    // MARK: start

    private func startLock(via: String) {
        guard [.card, .list, .countdown, .error].contains(phase) else { return }
        cancelTimers()
        setPhase(.starting)
        let now = Date()
        let kind: String, end: Date, sites: [String], apps: [String]
        if let t = settings.lockTestSeconds {
            kind = "test"; end = now.addingTimeInterval(TimeInterval(t)); sites = ["example.com"]; apps = ["com.apple.Chess"]
        } else {
            let p = blocklist?.plan("study") ?? (sites: [], apps: [])
            kind = "study"; end = now.addingTimeInterval(Self.studyLength); sites = p.sites; apps = p.apps
        }
        Log.info("lock: START \(kind) via \(via) until \(LockHelper.iso(end)) (\(sites.count) sites, \(apps.count) apps)")
        DispatchQueue.global(qos: .userInitiated).async {
            let (ok, err, reply) = LockHelper.start(kind: kind, end: end, sites: sites, apps: apps)
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard self.phase == .starting else { return }
                    if ok {
                        let e = (reply["end"] as? String).flatMap(LockHelper.parseISO) ?? end
                        self.started(kind: kind, start: now, end: e, via: via, sites: sites.count, apps: apps.count)
                    } else {
                        self.failed(err ?? "error", detail: reply["detail"] as? String ?? "")
                    }
                }
            }
        }
    }

    private func started(kind: String, start: Date, end: Date, via: String, sites: Int, apps: Int) {
        Log.info("lock: LOCKED (\(kind)) until \(LockHelper.iso(end))")
        running = Running(kind: kind, start: start, end: end, blocked: 0)
        settings.knownLock = ["kind": kind, "end": LockHelper.iso(end)]
        setPhase(.locked)
        post("lock/started", ["kind": kind, "start": LockHelper.iso(start), "end": LockHelper.iso(end), "via": via,
                              "sites": sites, "apps": apps])
        showLocked(mini: true)
    }

    private func failed(_ code: String, detail: String) {
        Log.warn("lock: helper rejected the start: \(code) \(detail)")
        errorCode = code
        setPhase(.error)
        pushCard()
        post("lock/failed", ["error": code, "detail": String(detail.prefix(200))])
    }

    // MARK: locked screens

    private func lockedData() -> [String: Any] {
        guard let r = running else { return [:] }
        return ["kind": r.kind, "title": r.kind == "sleep" ? "SLEEP" : "STUDY", "start": Int(r.start.timeIntervalSince1970 * 1000),
                "end": Int(r.end.timeIntervalSince1970 * 1000), "blocked": r.blocked,
                "list": blocklist?.listRows(r.kind == "sleep" ? "sleep" : "study") ?? []]
    }

    /// mini = switch the window to the small phone (lock started, app start); otherwise show the big window's
    /// countdown page in place of the card.
    private func showLocked(mini: Bool) {
        guard let c = companion else { return }
        var d = lockedData()
        d["show"] = !mini   // big window: the countdown page in the panel; mini: only the small phone's LCD
        pageUI("locked", d)
        if mini {
            if !c.isVisible { c.show() }
            c.enterMini()
        } else {
            c.show()
            if c.miniOn { c.exitMini() }
        }
    }

    private func pushLocked() { pageUI("locked", lockedData()) }

    /// The companion page (re)loaded: rebuild what it should show.
    func pageLoaded() {
        switch phase {
        case .locked:
            pushLocked()
            if miniOnNextLoad { miniOnNextLoad = false; companion?.enterMini() }
        case .idle: break
        default: pushCard()
        }
    }

    private func pageUI(_ action: String, _ data: [String: Any] = [:]) {
        companion?.lockUI(action, data)
    }

    // MARK: calls

    /// From CallController: the lock_end / sleep_soon call was answered / missed / declined.
    func callEvent(_ event: String, reason: String = "lock_end", extra: [String: Any] = [:], then: (() -> Void)? = nil) {
        var body: [String: Any] = ["event": event, "reason": reason]
        for (k, v) in callInfo[reason] ?? [:] { body[k] = v }
        for (k, v) in extra { body[k] = v }
        post("lock/call", body) { _ in then?() }
    }

    // MARK: LOCK3 sleep lock

    /// Every poll: remember the rule, sync it once per app run, and ring the reminder at next_start - lead.
    private func sleepStatus(_ st: LockHelper.Status) {
        let old = sleep
        sleep = st.sleepRule
        if old != sleep { onChange?() }
        guard let r = st.sleepRule, r.enabled else { return }
        resyncSleepRule(r, locked: st.locked)
        guard let ns = r.nextStart else { return }
        let key = LockHelper.iso(ns)
        // NIGHT: the lead moves each night (24-36 min, seeded by the start); the hidden setting overrides it
        let lead = settings.sleepReminderLeadSeconds ?? NightPlan.sleepLead(start: ns)
        if loggedLeadKey != key {
            loggedLeadKey = key
            Log.info("lock: sleep reminder for \(key) planned \(lead / 60) min \(lead % 60) s before\(settings.sleepReminderLeadSeconds != nil ? " (hidden setting)" : "")")
        }
        let at = ns.addingTimeInterval(-TimeInterval(lead))
        let now = Date()
        guard now >= at, now < ns, settings.lastSleepReminder != key else { return }
        settings.lastSleepReminder = key
        if now.timeIntervalSince(at) > Self.reminderLate {
            Log.info("lock: sleep reminder for \(key) is \(Int(now.timeIntervalSince(at))) s late (app was not running): no call")
            return
        }
        Log.info("lock: sleep reminder call (sleep lock at \(key))")
        var info: [String: Any] = ["starts_at": key]
        if let ne = r.nextEnd { info["ends_at"] = LockHelper.iso(ne) }
        callInfo["sleep_soon"] = info
        call?.ringSleepSoon()
    }

    /// The helper keeps the rule; resend it once per app run when its test window or list sizes no longer match
    /// this app (sleep_test_window changed, blocklist.yaml edited). Never while a lock runs.
    private func resyncSleepRule(_ r: LockHelper.SleepRuleStatus, locked: Bool) {
        guard !sleepResyncDone, !locked, !sleepBusy, running == nil else { return }
        sleepResyncDone = true
        let want = sleepRequest()
        let wantWindow = settings.sleepTestWindow.map { "\($0.0)-\($0.1)" }
        let windowOK = wantWindow == nil ? !r.test : (r.test && r.window == wantWindow)
        let listsOK = r.sites == nil || (r.sites == want.sites.count && r.apps == want.apps.count)
        guard !windowOK || !listsOK else { return }
        Log.info("lock: sleep rule resync (helper window \(r.window ?? "?") test=\(r.test), sites \(r.sites ?? -1); app wants \(wantWindow ?? "00:00-06:00"), \(want.sites.count) sites)")
        sendSleepRule(true, via: "resync")
    }

    private func sleepRequest() -> (sites: [String], apps: [String], window: (String, String)?) {
        if let w = settings.sleepTestWindow { return (["example.com"], ["com.apple.Chess"], w) }
        let p = blocklist?.plan("sleep") ?? (sites: [], apps: [])
        return (p.sites, p.apps, nil)
    }

    /// Settings ▸ SLEEP LOCK. Read-only while any lock runs (the helper refuses it too).
    func toggleSleepRule() {
        guard !sleepBusy else { return }
        if running != nil || phase == .locked || phase == .starting {
            Log.info("lock: SLEEP LOCK toggle refused (a lock is running)")
            sleepError = "locked"; onChange?(); return
        }
        guard helperReachable else { sleepError = "no_daemon"; onChange?(); return }
        sendSleepRule(!(sleep?.enabled ?? false), via: "settings")
    }

    private func sendSleepRule(_ on: Bool, via: String) {
        let req = sleepRequest()
        if on && req.sites.isEmpty && req.apps.isEmpty { sleepError = "no_blocklist"; onChange?(); return }
        sleepBusy = true; sleepError = nil; onChange?()
        Log.info("lock: SLEEP LOCK \(on ? "ON" : "OFF") via \(via)\(req.window.map { " (test window \($0.0)-\($0.1))" } ?? "") (\(req.sites.count) sites, \(req.apps.count) apps)")
        DispatchQueue.global(qos: .userInitiated).async {
            let (ok, err, reply) = LockHelper.sleepRule(enabled: on, sites: req.sites, apps: req.apps, testWindow: req.window)
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self.sleepBusy = false
                    if ok {
                        self.sleep = LockHelper.SleepRuleStatus.from(reply["sleep_rule"]) ?? self.sleep
                        Log.info("lock: sleep rule \(on ? "on" : "off"), next \(self.sleep?.nextStart.map(LockHelper.iso) ?? "-")")
                    } else {
                        self.sleepError = err ?? "error"
                        Log.warn("lock: helper rejected sleep_rule: \(err ?? "?") \(reply["detail"] as? String ?? "")")
                    }
                    var body: [String: Any] = ["enabled": on, "ok": ok, "via": via, "test": req.window != nil]
                    if let e = err { body["error"] = e }
                    if let w = req.window { body["window"] = "\(w.0)-\(w.1)" }
                    if let ns = self.sleep?.nextStart, ok { body["next_start"] = LockHelper.iso(ns) }
                    self.post("lock/sleep_rule", body)
                    self.onChange?()
                }
            }
        }
    }

    private func sleepStarted(start: Date, end: Date, handover: Bool) {
        let key = LockHelper.iso(end)
        guard settings.lastSleepLockSeen != key else { return }
        settings.lastSleepLockSeen = key
        Log.info("lock: SLEEP LOCK started (until \(key))\(handover ? " after a hand-over" : "")")
        post("lock/sleep", ["event": "started", "start": LockHelper.iso(start), "end": key, "handover": handover])
    }

    private func sleepEnded(end: Date, late: Bool) {
        let key = LockHelper.iso(end)
        if settings.lastSleepLockSeen == key { settings.lastSleepLockSeen = nil }
        post("lock/sleep", ["event": "ended", "end": key, "late": late])
    }

    // MARK: core

    private func postPresence() {
        var lock: Any = NSNull()
        if let r = running { lock = ["kind": r.kind, "start": LockHelper.iso(r.start), "end": LockHelper.iso(r.end)] }
        post("lock/presence", ["helper": helperReachable && blocklist != nil, "propose": settings.proposeLocks,
                               "phase": phase.rawValue, "lock": lock])
    }

    func settingsChanged() { postPresence() }

    private func post(_ route: String, _ body: [String: Any], done: ((Bool) -> Void)? = nil) {
        guard let url = URL(string: "\(Self.hubBase)/\(route)"),
              let data = try? JSONSerialization.data(withJSONObject: body) else { done?(false); return }
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 3)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = data
        URLSession.shared.dataTask(with: req) { _, resp, err in
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if route != "lock/presence" && (err != nil || code != 200) {
                Log.warn("lock: POST /\(route) -> \(code)\(err.map { " \($0.localizedDescription)" } ?? "")")
            }
            DispatchQueue.main.async { MainActor.assumeIsolated { done?(err == nil && code == 200) } }
        }.resume()
    }

    func json() -> [String: Any] {
        var r: Any = NSNull()
        if let x = running { r = ["kind": x.kind, "end": LockHelper.iso(x.end), "blocked": x.blocked] }
        var sl: [String: Any] = ["enabled": sleep?.enabled ?? false, "busy": sleepBusy,
                                 "readOnly": running != nil || phase == .locked || phase == .starting,
                                 "known": sleep != nil, "error": sleepError ?? NSNull()]
        // test mode: the row shows the test window's times in place of 00:00 – 06:00
        if let w = settings.sleepTestWindow { sl["window"] = "\(w.0) – \(w.1)" }
        if let ns = sleep?.nextStart { sl["next"] = LockHelper.iso(ns) }
        return ["propose": settings.proposeLocks, "helper": helperReachable, "phase": phase.rawValue,
                "running": r, "test": settings.lockTestSeconds ?? NSNull(), "sleep": sl,
                "night": settings.lateNightCalls]
    }
}
