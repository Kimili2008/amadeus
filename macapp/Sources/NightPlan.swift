import Foundation

/// NIGHT: pure maths for the late-night "go to sleep" calls and the jittered sleep-lock reminder.
/// Foundation only (no AppKit, no MainActor), so build/night-check can compile it with a tiny main.
///
///   call 1   anchor (00:00) + random -2 ... +6 min          (23:58-00:06)
///   call 2   call 1 + random 11 ... 19 min, only if before anchor + 35 min (00:35), else skipped
///   cutoff   anchor + 35 min: no night call after it
///   sleep_soon reminder lead: random 24 ... 36 min before the sleep lock start
/// The random numbers come from a generator seeded by the night (and the test settings), so the plan
/// is the same after a relaunch the same night. `scale` (1-20, test only) divides every gap and jitter.
struct NightPlan: Equatable {
    let key: String          // "yyyy-MM-dd@HH:MM/sN": evening date, anchor, scale
    let anchor: Date
    let call1: Date
    let call2: Date?
    let cutoff: Date

    static let call1Early = 120          // s before the anchor
    static let call1Late = 360           // s after the anchor
    static let gapMin = 11 * 60
    static let gapMax = 19 * 60
    static let cutoffAfter = 35 * 60
    static let leadMin = 24 * 60
    static let leadMax = 36 * 60

    /// The anchor occurrence nearest to `now` (within 12 h): tonight's 00:00 from 12:00 on, last night's before.
    static func anchor(near now: Date, hhmm: Int, timeZone: TimeZone) -> Date {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = timeZone
        var best: Date?
        for d in -1...1 {
            guard let day = cal.date(byAdding: .day, value: d, to: now) else { continue }
            var c = cal.dateComponents([.year, .month, .day], from: day)
            c.hour = hhmm / 60; c.minute = hhmm % 60; c.second = 0
            guard let a = cal.date(from: c) else { continue }
            if best == nil || abs(a.timeIntervalSince(now)) < abs(best!.timeIntervalSince(now)) { best = a }
        }
        return best ?? now
    }

    /// Local date of the evening an anchor belongs to (anchor - 12 h), plus the test settings.
    static func key(anchor: Date, hhmm: Int, scale: Int, timeZone: TimeZone) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = timeZone
        f.dateFormat = "yyyy-MM-dd"
        return f.string(from: anchor.addingTimeInterval(-12 * 3600)) + "@" + String(format: "%02d:%02d", hhmm / 60, hhmm % 60) + "/s\(scale)"
    }

    static func make(now: Date, anchorHHMM: Int = 0, scale: Int = 1, timeZone: TimeZone) -> NightPlan {
        let s = max(1, min(20, scale))
        let a = anchor(near: now, hhmm: anchorHHMM, timeZone: timeZone)
        let k = key(anchor: a, hhmm: anchorHHMM, scale: s, timeZone: timeZone)
        var rng = SeededRandom(seed: k)
        let off1 = rng.int(in: -call1Early...call1Late)
        let gap = rng.int(in: gapMin...gapMax)
        let d = { (secs: Int) in TimeInterval(secs) / TimeInterval(s) }
        let c1 = a.addingTimeInterval(d(off1))
        let cut = a.addingTimeInterval(d(cutoffAfter))
        let c2 = c1.addingTimeInterval(d(gap))
        return NightPlan(key: k, anchor: a, call1: c1, call2: c2 < cut ? c2 : nil, cutoff: cut)
    }

    /// Jittered lead (seconds) for the sleep_soon reminder of the sleep lock starting at `start`, picked once
    /// per night (seeded by the start time).
    static func sleepLead(start: Date) -> Int {
        var rng = SeededRandom(seed: "sleep_soon@\(Int(start.timeIntervalSince1970))")
        return rng.int(in: leadMin...leadMax)
    }
}

/// SplitMix64 seeded with FNV-1a of a string: stable across launches and Swift versions (unlike Hasher).
struct SeededRandom {
    private var state: UInt64

    init(seed: String) {
        var h: UInt64 = 0xcbf29ce484222325
        for b in seed.utf8 { h ^= UInt64(b); h = h &* 0x100000001b3 }
        state = h
    }

    mutating func next() -> UInt64 {
        state = state &+ 0x9E3779B97F4A7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58476D1CE4E5B9
        z = (z ^ (z >> 27)) &* 0x94D049BB133111EB
        return z ^ (z >> 31)
    }

    /// Uniform integer in the closed range.
    mutating func int(in r: ClosedRange<Int>) -> Int {
        let span = UInt64(r.upperBound - r.lowerBound + 1)
        return r.lowerBound + Int(next() % span)
    }
}
