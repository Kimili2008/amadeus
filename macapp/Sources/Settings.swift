import Foundation
import Carbon.HIToolbox

/// Global hotkey actions. Raw values are persisted and used as Carbon hotkey ids (index + 1).
enum HotkeyAction: String, CaseIterable {
    case showHide, mute, dim, clickThrough, talk, sizeUp, sizeDown, sizeReset

    var carbonID: UInt32 { UInt32(HotkeyAction.allCases.firstIndex(of: self)! + 1) }
    static func from(carbonID: UInt32) -> HotkeyAction? {
        let i = Int(carbonID) - 1
        return HotkeyAction.allCases.indices.contains(i) ? HotkeyAction.allCases[i] : nil
    }
}

/// A key combo: macOS virtual key code + Carbon modifier mask (controlKey | optionKey | cmdKey | shiftKey).
struct HotkeyBinding: Codable, Equatable {
    var keyCode: UInt32
    var mods: UInt32

    static let ctrlOpt = UInt32(controlKey | optionKey)

    static let defaults: [HotkeyAction: HotkeyBinding] = [
        .showHide: .init(keyCode: UInt32(kVK_ANSI_A), mods: ctrlOpt),
        .mute: .init(keyCode: UInt32(kVK_ANSI_M), mods: ctrlOpt),
        .dim: .init(keyCode: UInt32(kVK_ANSI_D), mods: ctrlOpt),
        .clickThrough: .init(keyCode: UInt32(kVK_ANSI_T), mods: ctrlOpt),
        .talk: .init(keyCode: UInt32(kVK_Space), mods: ctrlOpt),
        .sizeUp: .init(keyCode: UInt32(kVK_ANSI_Equal), mods: ctrlOpt),
        .sizeDown: .init(keyCode: UInt32(kVK_ANSI_Minus), mods: ctrlOpt),
        .sizeReset: .init(keyCode: UInt32(kVK_ANSI_0), mods: ctrlOpt),
    ]

    /// Chips for the B-style UI: modifiers then the key.
    var chips: [[String: Any]] {
        var out: [[String: Any]] = []
        if mods & UInt32(controlKey) != 0 { out.append(["glyph": "⌃", "label": "CTRL"]) }
        if mods & UInt32(optionKey) != 0 { out.append(["glyph": "⌥", "label": "OPT"]) }
        if mods & UInt32(shiftKey) != 0 { out.append(["glyph": "⇧", "label": "SHIFT"]) }
        if mods & UInt32(cmdKey) != 0 { out.append(["glyph": "⌘", "label": "CMD"]) }
        let k = KeyNames.name(for: keyCode)
        out.append(["glyph": k.glyph, "label": k.label, "wide": k.wide])
        return out
    }

    var short: String {
        var s = ""
        if mods & UInt32(controlKey) != 0 { s += "⌃" }
        if mods & UInt32(optionKey) != 0 { s += "⌥" }
        if mods & UInt32(shiftKey) != 0 { s += "⇧" }
        if mods & UInt32(cmdKey) != 0 { s += "⌘" }
        return s + KeyNames.name(for: keyCode).short
    }
}

enum KeyNames {
    struct Name { let glyph: String; let label: String; let short: String; let wide: Bool }

    private static let letters: [Int: String] = [
        kVK_ANSI_A: "A", kVK_ANSI_B: "B", kVK_ANSI_C: "C", kVK_ANSI_D: "D", kVK_ANSI_E: "E", kVK_ANSI_F: "F",
        kVK_ANSI_G: "G", kVK_ANSI_H: "H", kVK_ANSI_I: "I", kVK_ANSI_J: "J", kVK_ANSI_K: "K", kVK_ANSI_L: "L",
        kVK_ANSI_M: "M", kVK_ANSI_N: "N", kVK_ANSI_O: "O", kVK_ANSI_P: "P", kVK_ANSI_Q: "Q", kVK_ANSI_R: "R",
        kVK_ANSI_S: "S", kVK_ANSI_T: "T", kVK_ANSI_U: "U", kVK_ANSI_V: "V", kVK_ANSI_W: "W", kVK_ANSI_X: "X",
        kVK_ANSI_Y: "Y", kVK_ANSI_Z: "Z",
        kVK_ANSI_0: "0", kVK_ANSI_1: "1", kVK_ANSI_2: "2", kVK_ANSI_3: "3", kVK_ANSI_4: "4",
        kVK_ANSI_5: "5", kVK_ANSI_6: "6", kVK_ANSI_7: "7", kVK_ANSI_8: "8", kVK_ANSI_9: "9",
        kVK_ANSI_Equal: "=", kVK_ANSI_Minus: "-", kVK_ANSI_LeftBracket: "[", kVK_ANSI_RightBracket: "]",
        kVK_ANSI_Semicolon: ";", kVK_ANSI_Quote: "'", kVK_ANSI_Comma: ",", kVK_ANSI_Period: ".",
        kVK_ANSI_Slash: "/", kVK_ANSI_Backslash: "\\", kVK_ANSI_Grave: "`",
    ]
    private static let specials: [Int: (String, String, String, Bool)] = [
        kVK_Space: ("␣", "SPACE", "SPACE", true),
        kVK_Return: ("↩", "RETURN", "↩", false),
        kVK_Tab: ("⇥", "TAB", "⇥", false),
        kVK_Delete: ("⌫", "DEL", "⌫", false),
        kVK_ForwardDelete: ("⌦", "FDEL", "⌦", false),
        kVK_LeftArrow: ("←", "LEFT", "←", false), kVK_RightArrow: ("→", "RIGHT", "→", false),
        kVK_UpArrow: ("↑", "UP", "↑", false), kVK_DownArrow: ("↓", "DOWN", "↓", false),
        kVK_Home: ("↖", "HOME", "↖", false), kVK_End: ("↘", "END", "↘", false),
        kVK_PageUp: ("⇞", "PGUP", "⇞", false), kVK_PageDown: ("⇟", "PGDN", "⇟", false),
        kVK_F1: ("F1", "FN", "F1", false), kVK_F2: ("F2", "FN", "F2", false), kVK_F3: ("F3", "FN", "F3", false),
        kVK_F4: ("F4", "FN", "F4", false), kVK_F5: ("F5", "FN", "F5", false), kVK_F6: ("F6", "FN", "F6", false),
        kVK_F7: ("F7", "FN", "F7", false), kVK_F8: ("F8", "FN", "F8", false), kVK_F9: ("F9", "FN", "F9", false),
        kVK_F10: ("F10", "FN", "F10", false), kVK_F11: ("F11", "FN", "F11", false), kVK_F12: ("F12", "FN", "F12", false),
    ]

    static func name(for keyCode: UInt32) -> Name {
        let k = Int(keyCode)
        if let l = letters[k] { return Name(glyph: l, label: "KEY", short: l, wide: false) }
        if let s = specials[k] { return Name(glyph: s.0, label: s.1, short: s.2, wide: s.3) }
        return Name(glyph: "#\(k)", label: "KEY", short: "#\(k)", wide: false)
    }
}

/// All persisted settings. Stored in the defaults domain of this app (Brand).
@MainActor
final class Settings {
    static let shared = Settings()
    static let suiteName = Brand.current.defaultsDomain
    #if STANDALONE
    static let defaultRingtone = "/System/Library/Sounds/Glass.aiff"
    #else
    static let defaultRingtone = "gate-of-steiner.mp3"
    #endif

    let defaults: UserDefaults

    private init() {
        // A suite named like our own bundle id *is* the standard domain; macOS warns if you open it as a
        // suite, so use .standard in that case (same plist: ~/Library/Preferences/com.kimi.amadeus.plist).
        if Bundle.main.bundleIdentifier == Settings.suiteName {
            defaults = .standard
        } else {
            defaults = UserDefaults(suiteName: Settings.suiteName) ?? .standard
        }
        defaults.register(defaults: [
            "idleIntervalSeconds": 3600,   // IDLE1H (the user, 2026-12-06): 1 hour
            "proactiveSpeak": true,
            "alwaysOnTop": false,
            "startClickThrough": false,
            "devMode": false,
            "dimLevel": 40,
            "supervise.core": true,
            "permissionsDone": false,
            // AMA-23 phone calls
            "callsEnabled": Brand.current.isAmadeus,     // elsewhere a call is something the user turns on
            "callWhen.hidden": true,
            "callWhen.mini": true,
            "callWhen.locked": true,
            "callCooldownMinutes": 10,
            "ringtone": Settings.defaultRingtone,
            // LOCK1 study lock
            "proposeLocks": true,
            // NIGHT
            "lateNightCalls": Brand.current.isAmadeus,
        ])
        // IDLE1H: one-time move of the stored value to the new 1 hour default (registered defaults never override it)
        if defaults.object(forKey: "idle1hMigrated") == nil {
            defaults.set(3600, forKey: "idleIntervalSeconds")
            defaults.set(true, forKey: "idle1hMigrated")
            Log.info("idle interval migrated to 3600 s (IDLE1H)")
        }
    }

    // MARK: LOCK1 study lock

    /// Settings ▸ PROPOSE LOCKS. Off = Kurisu never offers a lock on her own; the user's own request still shows the card.
    var proposeLocks: Bool {
        get { defaults.bool(forKey: "proposeLocks") }
        set { defaults.set(newValue, forKey: "proposeLocks") }
    }

    /// Hidden developer setting (not in the Settings UI): a short test lock instead of the real 2 h study lock.
    /// `defaults write com.kimi.amadeus lock_test_seconds -int 120` (or env AMADEUS_LOCK_TEST_SECONDS=120).
    /// Valid 60...600; anything else (or unset) = off. The card still says 2:00; the request is kind "test",
    /// that many seconds, site example.com, app com.apple.Chess.
    var lockTestSeconds: Int? {
        var v = defaults.object(forKey: "lock_test_seconds") != nil ? defaults.integer(forKey: "lock_test_seconds") : 0
        if v == 0, let e = ProcessInfo.processInfo.environment["AMADEUS_LOCK_TEST_SECONDS"], let n = Int(e) { v = n }
        return (60...600).contains(v) ? v : nil
    }

    // MARK: LOCK3 sleep lock (the rule itself lives in the root helper: sleep-rule.json)

    /// Hidden developer setting: a 2-10 min test window instead of 00:00-06:00, "HH:MM-HH:MM".
    /// `defaults write com.kimi.amadeus sleep_test_window "14:04-14:07"` (or env AMADEUS_SLEEP_TEST_WINDOW).
    /// While set, SLEEP LOCK ON sends that window with example.com + com.apple.Chess.
    var sleepTestWindow: (String, String)? {
        var v = defaults.string(forKey: "sleep_test_window") ?? ""
        if v.isEmpty, let e = ProcessInfo.processInfo.environment["AMADEUS_SLEEP_TEST_WINDOW"] { v = e }
        let parts = v.trimmingCharacters(in: .whitespaces).split(separator: "-").map { String($0) }
        guard parts.count == 2, parts.allSatisfy({ Self.isHHMM($0) }) else { return nil }
        return (parts[0], parts[1])
    }
    static func isHHMM(_ s: String) -> Bool {
        let c = Array(s)
        guard c.count == 5, c[2] == ":", let h = Int(String(c[0...1])), let m = Int(String(c[3...4])) else { return false }
        return c[0].isNumber && c[1].isNumber && c[3].isNumber && c[4].isNumber && h < 24 && m < 60
    }
    /// Hidden: seconds before the sleep lock that the reminder call rings. 60...3600. nil (default) = NIGHT jitter:
    /// a random 24-36 min picked once per night (NightPlan.sleepLead).
    var sleepReminderLeadSeconds: Int? {
        let v = defaults.integer(forKey: "sleep_reminder_lead_seconds")
        return (60...3600).contains(v) ? v : nil
    }

    // MARK: NIGHT late-night calls

    /// Settings ▸ LATE-NIGHT CALLS (default on).
    var lateNightCalls: Bool {
        get { defaults.bool(forKey: "lateNightCalls") }
        set { defaults.set(newValue, forKey: "lateNightCalls") }
    }
    /// Hidden test setting: "HH:MM" replaces 00:00 as the anchor of the night calls.
    var nightTestAnchor: Int? {
        guard let v = defaults.string(forKey: "night_test_anchor"), Self.isHHMM(v) else { return nil }
        return Int(v.prefix(2))! * 60 + Int(v.suffix(2))!
    }
    /// Hidden test setting: 1-20, divides every gap and jitter of the night calls (default 1).
    var nightTestScale: Int {
        let v = defaults.integer(forKey: "night_test_scale")
        return (1...20).contains(v) ? v : 1
    }
    /// Night calls already handled ("<plan key>#<n>"), so a relaunch never rings or skips one twice.
    func nightCallDone(_ key: String, _ n: Int) -> Bool {
        (defaults.stringArray(forKey: "nightCallsDone") ?? []).contains("\(key)#\(n)")
    }
    func markNightCall(_ key: String, _ n: Int) {
        var a = defaults.stringArray(forKey: "nightCallsDone") ?? []
        a.append("\(key)#\(n)")
        defaults.set(Array(a.suffix(20)), forKey: "nightCallsDone")
    }
    /// next_start (ISO) of the sleep lock whose reminder call already rang (never twice the same night).
    var lastSleepReminder: String? {
        get { defaults.string(forKey: "lockLastSleepReminder") }
        set { defaults.set(newValue, forKey: "lockLastSleepReminder") }
    }
    /// End (ISO) of the sleep lock whose start was reported to the core (audit once per lock).
    var lastSleepLockSeen: String? {
        get { defaults.string(forKey: "lockLastSleepSeen") }
        set { defaults.set(newValue, forKey: "lockLastSleepSeen") }
    }

    /// The end time (ISO) of the last study / test lock that already got its lock_end call (never ring twice).
    var lastRungLockEnd: String? {
        get { defaults.string(forKey: "lockLastRungEnd") }
        set { defaults.set(newValue, forKey: "lockLastRungEnd") }
    }
    /// The running lock this app last saw (kind + end), so a lock that ended while the app was closed is noticed.
    var knownLock: [String: String]? {
        get { defaults.dictionary(forKey: "lockKnown") as? [String: String] }
        set { defaults.set(newValue, forKey: "lockKnown") }
    }

    // MARK: AMA-23 calls

    /// Away (hidden / mini / locked): ring instead of speaking. Off = stay silent while away.
    var callsEnabled: Bool {
        get { defaults.bool(forKey: "callsEnabled") }
        set { defaults.set(newValue, forKey: "callsEnabled") }
    }
    /// which: "hidden" | "mini" | "locked"
    func callWhen(_ which: String) -> Bool { defaults.bool(forKey: "callWhen." + which) }
    func setCallWhen(_ which: String, _ on: Bool) {
        guard ["hidden", "mini", "locked"].contains(which) else { return }
        defaults.set(on, forKey: "callWhen." + which)
    }
    /// Minimum gap between two rings (1...60 min, default 10).
    var callCooldownMinutes: Int {
        get { min(60, max(1, defaults.integer(forKey: "callCooldownMinutes"))) }
        set { defaults.set(min(60, max(1, newValue)), forKey: "callCooldownMinutes") }
    }
    /// A file name inside `ringtoneDir`, or an absolute path chosen with the file picker.
    var ringtone: String {
        get { defaults.string(forKey: "ringtone") ?? Settings.defaultRingtone }
        set { defaults.set(newValue, forKey: "ringtone") }
    }
    /// Private (copyrighted, never bundled) ringtones, read at runtime. Order: defaults key "ringtoneDir",
    /// then $AMADEUS_PRIVATE_ASSETS/ringtones (or $AMADEUS_PRIVATE_ASSETS itself), then ~/Developer/amadeus-app/private/ringtones.
    var ringtoneDir: URL {
        let fm = FileManager.default
        if let p = defaults.string(forKey: "ringtoneDir"), !p.isEmpty {
            return URL(fileURLWithPath: (p as NSString).expandingTildeInPath, isDirectory: true)
        }
        if let e = ProcessInfo.processInfo.environment["AMADEUS_PRIVATE_ASSETS"], !e.isEmpty {
            let base = URL(fileURLWithPath: (e as NSString).expandingTildeInPath, isDirectory: true)
            let sub = base.appendingPathComponent("ringtones", isDirectory: true)
            return fm.fileExists(atPath: sub.path) ? sub : base
        }
        if let r = AppPaths.current.root {   // BETA-PACK: a beta install has no private ringtones folder
            return URL(fileURLWithPath: r + "/ringtones", isDirectory: true)
        }
        #if STANDALONE
        return URL(fileURLWithPath: Brand.current.supportDir() + "/ringtones", isDirectory: true)
        #else
        return fm.homeDirectoryForCurrentUser.appendingPathComponent("Developer/amadeus-app/private/ringtones", isDirectory: true)
        #endif
    }

    var idleIntervalSeconds: Int {
        get { min(3600, max(5, defaults.integer(forKey: "idleIntervalSeconds"))) }
        set { defaults.set(min(3600, max(5, newValue)), forKey: "idleIntervalSeconds") }
    }
    var proactiveSpeak: Bool {
        get { defaults.bool(forKey: "proactiveSpeak") }
        set { defaults.set(newValue, forKey: "proactiveSpeak") }
    }
    var alwaysOnTop: Bool {
        get { defaults.bool(forKey: "alwaysOnTop") }
        set { defaults.set(newValue, forKey: "alwaysOnTop") }
    }
    var startClickThrough: Bool {
        get { defaults.bool(forKey: "startClickThrough") }
        set { defaults.set(newValue, forKey: "startClickThrough") }
    }
    var devMode: Bool {
        get { defaults.bool(forKey: "devMode") }
        set { defaults.set(newValue, forKey: "devMode") }
    }
    /// Last non-zero dim level in percent (5...85).
    var dimLevel: Int {
        get { min(85, max(5, defaults.integer(forKey: "dimLevel"))) }
        set { defaults.set(min(85, max(5, newValue)), forKey: "dimLevel") }
    }
    var permissionsDone: Bool {
        get { defaults.bool(forKey: "permissionsDone") }
        set { defaults.set(newValue, forKey: "permissionsDone") }
    }
    func supervise(_ unit: String) -> Bool { defaults.bool(forKey: "supervise." + unit) }
    func setSupervise(_ unit: String, _ on: Bool) { defaults.set(on, forKey: "supervise." + unit) }

    /// Calendar identifiers the user unticked (default: all calendars on).
    var disabledCalendars: Set<String> {
        get { Set(defaults.stringArray(forKey: "calendarsDisabled") ?? []) }
        set { defaults.set(Array(newValue).sorted(), forKey: "calendarsDisabled") }
    }

    /// nil = cleared by the user.
    func hotkey(_ a: HotkeyAction) -> HotkeyBinding? {
        guard let data = defaults.data(forKey: "hotkey." + a.rawValue) else { return HotkeyBinding.defaults[a] }
        if data.isEmpty { return nil }
        return (try? JSONDecoder().decode(HotkeyBinding.self, from: data)) ?? HotkeyBinding.defaults[a]
    }
    func setHotkey(_ a: HotkeyAction, _ b: HotkeyBinding?) {
        if let b, let data = try? JSONEncoder().encode(b) {
            defaults.set(data, forKey: "hotkey." + a.rawValue)
        } else {
            defaults.set(Data(), forKey: "hotkey." + a.rawValue)
        }
    }
}
