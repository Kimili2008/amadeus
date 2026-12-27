import AppKit
import Foundation

/// Offers the bundled "Amadeus Focus" shortcut (Do Not Disturb / Sleep) on launch and
/// when study or sleep mode is triggered, if it is missing from Shortcuts.app OR the
/// version stored under `focusShortcutVersion` is older than `currentVersion`.
/// The version gate matters because an older, broken "Amadeus Focus" may already be
/// installed under the same name, so a name-only `shortcuts list` check would never
/// re-offer the fixed one. Opening the signed .shortcut file brings up Apple's Add
/// Shortcut dialog; that one click is required (macOS will not install silently).
@MainActor
final class FocusShortcut {
    static let shared = FocusShortcut()
    static let name = "Amadeus Focus"
    static let offeredKey = "focusShortcutOffered"
    static let versionKey = "focusShortcutVersion"
    /// Bump whenever Resources/Amadeus Focus.shortcut changes in a way that must replace
    /// an already-installed copy. v2: complete FocusModes on every Set Focus, Text "Mode"
    /// routing for If, Off turns off both Do Not Disturb and Sleep.
    static let currentVersion = 2
    static let bin = "/usr/bin/shortcuts"

    private var offering = false

    /// Launch: offer if the shortcut is missing or the stored version is outdated.
    func offerOnLaunchIfNeeded() {
        offerIfNeeded(reason: "launch")
    }

    /// Study / sleep was requested: offer if the shortcut is missing or outdated.
    func offerIfMissing(reason: String) {
        offerIfNeeded(reason: reason)
    }

    private func offerIfNeeded(reason: String) {
        guard Brand.current.isAmadeus else { return }   // another app ships no shortcut to offer
        Task.detached {
            let installed = Self.isInstalled()
            await MainActor.run {
                let stored = Settings.shared.defaults.integer(forKey: Self.versionKey)
                let outdated = stored < Self.currentVersion
                if installed && !outdated { return }
                let why = installed ? "\(reason), version \(stored) < \(Self.currentVersion)" : "\(reason), missing"
                self.offer(reason: why)
            }
        }
    }

    private func offer(reason: String) {
        guard !offering else { return }
        guard let url = Self.bundledURL() else {
            Log.error("focus shortcut: bundled Amadeus Focus.shortcut is missing from the app")
            return
        }
        offering = true
        Settings.shared.defaults.set(true, forKey: Self.offeredKey)
        Settings.shared.defaults.set(Self.currentVersion, forKey: Self.versionKey)
        Log.info("focus shortcut: opening Add Shortcut dialog (\(reason))")
        NSWorkspace.shared.open(url)
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in
            self?.offering = false
        }
    }

    static func bundledURL() -> URL? {
        Bundle.main.url(forResource: "Amadeus Focus", withExtension: "shortcut")
    }

    /// `shortcuts list` stdout, one name per line. Runs off the main thread.
    nonisolated static func isInstalled() -> Bool {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/shortcuts")
        p.arguments = ["list"]
        let out = Pipe()
        p.standardOutput = out
        p.standardError = Pipe()
        do { try p.run() } catch { return false }
        p.waitUntilExit()
        let data = out.fileHandleForReading.readDataToEndOfFile()
        let text = String(data: data, encoding: .utf8) ?? ""
        return text.split(whereSeparator: \.isNewline).contains {
            $0.trimmingCharacters(in: .whitespaces) == "Amadeus Focus"
        }
    }
}
