import AppKit
import CoreGraphics

/// NIGHT: late-night "go to sleep" calls (closes M3). Every night, with or without the sleep lock:
///   night_1 (light) around 00:00, night_2 (firmer) 11-19 min later if before 00:35, nothing after that.
/// Times come from NightPlan (seeded by the date, logged once per night, the same after a relaunch).
/// A call rings only when the user is really at the computer at its planned time: input within the last 5 min,
/// screen unlocked and awake, no call ringing or live. Otherwise it is skipped, never delayed.
/// Rings like the lock calls (CallController.ringNight); events go to the core via /lock/call (audit night_call).
@MainActor
final class NightCalls {
    static let tickSeconds: TimeInterval = 5
    static let activeWithin: TimeInterval = 5 * 60
    static let lateDrop: TimeInterval = 120     // a planned time missed by more than this (app closed, Mac asleep): no call

    let settings = Settings.shared
    weak var call: CallController?
    weak var lock: LockController?
    private var timer: Timer?
    private var loggedKey: String?

    func start() {
        if let a = settings.nightTestAnchor { Log.info("night: TEST anchor \(String(format: "%02d:%02d", a / 60, a % 60)), scale \(settings.nightTestScale)") }
        tick()
        timer = Timer.scheduledTimer(withTimeInterval: Self.tickSeconds, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.tick() }
        }
    }

    private var scale: Int { settings.nightTestScale }

    func plan(now: Date = Date()) -> NightPlan {
        NightPlan.make(now: now, anchorHHMM: settings.nightTestAnchor ?? 0, scale: scale, timeZone: .current)
    }

    private func tick() {
        guard settings.lateNightCalls else { return }
        let now = Date()
        let p = plan(now: now)
        if loggedKey != p.key {
            loggedKey = p.key
            Log.info("night: plan \(p.key): call 1 \(Self.hms(p.call1)), call 2 \(p.call2.map(Self.hms) ?? "skipped (after cutoff)"), cutoff \(Self.hms(p.cutoff))")
        }
        for (n, at) in [(1, Optional(p.call1)), (2, p.call2)] {
            guard let at, now >= at, !settings.nightCallDone(p.key, n) else { continue }
            settings.markNightCall(p.key, n)
            let late = now.timeIntervalSince(at)
            if late > max(15, Self.lateDrop / Double(scale)) || now >= p.cutoff {
                Log.info("night: call \(n) planned \(Self.hms(at)) passed \(Int(late)) s ago (app not running / Mac asleep): no call")
                continue
            }
            ring(n)
        }
    }

    private func ring(_ n: Int) {
        let reason = "night_\(n)"
        guard let call else { return }
        let idle = Self.idleSeconds()
        let within = max(30, Self.activeWithin / Double(scale))
        var why: String?
        if idle > within { why = "no input for \(Int(idle)) s" }
        else if call.screenLocked || call.screensAsleep { why = "screen locked or asleep" }
        else if call.phase != .idle { why = "a call is \(call.phase.rawValue)" }
        if let why {
            Log.info("night: call \(n) skipped (\(why))")
            lock?.callEvent("skipped_inactive", reason: reason, extra: ["why": why])
            return
        }
        Log.info("night: call \(n) RINGING (input \(Int(idle)) s ago)")
        call.ringNight(n)
        lock?.callEvent("rang", reason: reason)
    }

    /// Seconds since the last keyboard / mouse / trackpad input in this login session.
    static func idleSeconds() -> TimeInterval {
        guard let any = CGEventType(rawValue: ~0) else { return 0 }
        return CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: any)
    }

    static func hms(_ d: Date) -> String {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss"
        return f.string(from: d)
    }
}
