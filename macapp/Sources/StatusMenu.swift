import AppKit
import Carbon.HIToolbox

/// What the status menu shows, read fresh each time it opens.
struct StatusMenuState {
    var core: UnitState
    var micLive: Bool?          // nil = not known yet
    var windowShown: Bool       // the full window (false when hidden, mini or widget)
    var muteKey: HotkeyBinding?
    var showHideKey: HotkeyBinding?
}

/// NSStatusItem with a template icon, a red error dot and a native NSMenu (AMA-140).
///
/// Shortcuts are real key equivalents, so AppKit draws them in the system style, but the items carry them only while
/// this menu is open: set in `menuNeedsUpdate`, cleared in `menuDidClose` (and `menuHasKeyEquivalent` keeps AppKit from
/// filling a closed menu to look one up). Otherwise the main menu (cmd shortcuts) and the Carbon hotkeys are the only
/// handlers. `onOpenChange` lets the owner pause the Carbon hotkeys while the menu tracks the keyboard.
@MainActor
final class StatusMenuController: NSObject, NSMenuDelegate {
    private static let name = "Anagno"

    let item: NSStatusItem
    let menu = NSMenu()
    var onOpenChange: ((Bool) -> Void)?

    private let read: () -> StatusMenuState
    private let perform: (String, [String: Any]) -> Void
    private let errorDot = NSView()
    private let statusLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
    private var micItem: NSMenuItem!
    private var windowItem: NSMenuItem!
    private var settingsItem: NSMenuItem!
    private var logsItem: NSMenuItem!
    private var quitItem: NSMenuItem!
    private(set) var isOpen = false

    /// `perform` receives the same commands as the settings page (AppController.command).
    init(state: @escaping () -> StatusMenuState, perform: @escaping (String, [String: Any]) -> Void) {
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        read = state
        self.perform = perform
        super.init()

        if let b = item.button {
            b.image = StatusMenuController.icon()
            b.toolTip = StatusMenuController.name
            errorDot.wantsLayer = true
            errorDot.layer?.backgroundColor = NSColor.systemRed.cgColor
            errorDot.layer?.cornerRadius = 3
            errorDot.frame = NSRect(x: b.bounds.width - 8, y: 2, width: 6, height: 6)
            errorDot.autoresizingMask = [.minXMargin, .maxYMargin]
            errorDot.isHidden = true
            b.addSubview(errorDot)
        }

        menu.autoenablesItems = false
        menu.delegate = self
        statusLine.isEnabled = false
        menu.addItem(statusLine)
        add("Restart Core", #selector(restartCore))
        menu.addItem(.separator())
        micItem = add("Mute Microphone", #selector(toggleMic))
        windowItem = add("Hide Window", #selector(toggleWindow))
        menu.addItem(.separator())
        settingsItem = add("Settings…", #selector(openSettings))
        logsItem = add("Show Logs", #selector(showLogs))
        add("Export Diagnostics…", #selector(exportDiagnostics))
        menu.addItem(.separator())
        quitItem = add("Quit \(StatusMenuController.name)", #selector(quit))
        item.menu = menu
    }

    @discardableResult
    private func add(_ title: String, _ action: Selector) -> NSMenuItem {
        let i = NSMenuItem(title: title, action: action, keyEquivalent: "")
        i.target = self   // explicit: an LSUIElement app often has no key window / responder chain
        menu.addItem(i)
        return i
    }

    func setError(_ on: Bool) {
        errorDot.isHidden = !on
        item.button?.toolTip = on ? "\(StatusMenuController.name) — service fault" : StatusMenuController.name
    }

    /// Debug hook: open the menu as a click would (returns when it closes).
    func toggle() { item.button?.performClick(nil) }

    // MARK: NSMenuDelegate

    func menuNeedsUpdate(_ menu: NSMenu) {
        let s = read()
        let word: String
        switch s.core {
        case .running, .attached: word = "Running"
        case .starting, .restarting: word = "Starting"
        case .stopped, .hung, .error: word = "Stopped"
        }
        statusLine.title = "\(StatusMenuController.name) · \(word)"
        micItem.title = s.micLive == false ? "Unmute Microphone" : "Mute Microphone"
        windowItem.title = s.windowShown ? "Hide Window" : "Show Window"
        StatusMenuController.setKey(micItem, s.muteKey)
        StatusMenuController.setKey(windowItem, s.showHideKey)
        // same as the main menu
        StatusMenuController.setKey(settingsItem, HotkeyBinding(keyCode: UInt32(kVK_ANSI_Comma), mods: UInt32(cmdKey)))
        StatusMenuController.setKey(logsItem, HotkeyBinding(keyCode: UInt32(kVK_ANSI_L), mods: UInt32(cmdKey | optionKey)))
        StatusMenuController.setKey(quitItem, HotkeyBinding(keyCode: UInt32(kVK_ANSI_Q), mods: UInt32(cmdKey)))
    }

    func menuWillOpen(_ menu: NSMenu) { isOpen = true; onOpenChange?(true) }
    func menuDidClose(_ menu: NSMenu) {
        isOpen = false
        menu.items.forEach { StatusMenuController.setKey($0, nil) }
        onOpenChange?(false)
    }

    func menuHasKeyEquivalent(_ menu: NSMenu, for event: NSEvent, target: AutoreleasingUnsafeMutablePointer<AnyObject?>,
                              action: UnsafeMutablePointer<Selector?>) -> Bool {
        guard isOpen, let key = event.charactersIgnoringModifiers?.lowercased(), !key.isEmpty else { return false }
        let mods = event.modifierFlags.intersection([.command, .option, .control, .shift])
        guard let hit = menu.items.first(where: { $0.keyEquivalent == key && $0.keyEquivalentModifierMask == mods }) else { return false }
        target.pointee = hit.target
        action.pointee = hit.action
        return true
    }

    /// Shows the user's actual binding (Settings can change or clear it); keys without a plain character show nothing.
    private static func setKey(_ item: NSMenuItem, _ b: HotkeyBinding?) {
        var key = "", mods: NSEvent.ModifierFlags = []
        if let b {
            let k = KeyNames.name(for: b.keyCode).short
            if Int(b.keyCode) == kVK_Space { key = " " } else if k.count == 1, k.first!.isASCII { key = k.lowercased() }
            if b.mods & UInt32(controlKey) != 0 { mods.insert(.control) }
            if b.mods & UInt32(optionKey) != 0 { mods.insert(.option) }
            if b.mods & UInt32(shiftKey) != 0 { mods.insert(.shift) }
            if b.mods & UInt32(cmdKey) != 0 { mods.insert(.command) }
        }
        item.keyEquivalent = key
        item.keyEquivalentModifierMask = mods
    }

    // MARK: actions

    @objc private func restartCore() { perform("restart", ["unit": "core"]) }
    @objc private func toggleMic() { perform("mic", [:]) }
    @objc private func toggleWindow() { perform("showHide", [:]) }
    @objc private func openSettings() { perform("settings", [:]) }
    @objc private func showLogs() { perform("showLogs", [:]) }
    @objc private func exportDiagnostics() { perform("exportDiagnostics", [:]) }
    @objc private func quit() { perform("quit", [:]) }

    // MARK: icon

    /// The logo (Resources/icon-src/astar-icon.svg) as an 18 pt template: the "A", its crossbar and the orbit, from the
    /// SVG's own coordinates. The dotted trail is dropped and the planet enlarged; both turn to mush at this size.
    /// Drawn as vectors, so 1x and 2x menu bars are both sharp.
    static func icon() -> NSImage {
        let img = NSImage(size: NSSize(width: 18, height: 18), flipped: true) { _ in
            let t = NSAffineTransform()   // artwork box 101...406 x 82...388 -> 16 pt, centred
            t.translateX(by: 9, yBy: 9)
            t.scale(by: 16.0 / 306)
            t.translateX(by: -253.5, yBy: -235)
            t.concat()
            NSColor.black.setFill()

            func pt(_ x: CGFloat, _ y: CGFloat) -> NSPoint { NSPoint(x: x, y: y) }
            let a = NSBezierPath()
            a.move(to: pt(101, 380))
            a.line(to: pt(187, 145)); a.curve(to: pt(196, 139), controlPoint: pt(189, 139))
            a.line(to: pt(265, 139)); a.curve(to: pt(275, 145), controlPoint: pt(272, 139))
            a.line(to: pt(402, 380)); a.curve(to: pt(397, 388), controlPoint: pt(406, 388))
            a.line(to: pt(329, 388)); a.curve(to: pt(320, 381), controlPoint: pt(323, 388))
            a.line(to: pt(244, 193)); a.curve(to: pt(237, 193), controlPoint: pt(241, 185))
            a.line(to: pt(168, 381)); a.curve(to: pt(159, 388), controlPoint: pt(165, 388))
            a.line(to: pt(107, 388)); a.curve(to: pt(101, 380), controlPoint: pt(98, 388))
            a.close(); a.fill()

            let bar = NSBezierPath()
            bar.move(to: pt(186, 286))
            bar.curve(to: pt(282, 239), controlPoint1: pt(218, 281), controlPoint2: pt(256, 258))
            bar.line(to: pt(297, 262))
            bar.curve(to: pt(184, 317), controlPoint1: pt(264, 289), controlPoint2: pt(217, 312))
            bar.close(); bar.fill()

            let orbit = NSBezierPath()
            orbit.move(to: pt(322, 224))
            orbit.curve(to: pt(375, 135), controlPoint1: pt(355, 194), controlPoint2: pt(382, 152))
            orbit.curve(to: pt(342, 129), controlPoint1: pt(370, 124), controlPoint2: pt(356, 124))
            orbit.curve(to: pt(334, 126), controlPoint: pt(336, 131))
            orbit.line(to: pt(330, 117)); orbit.curve(to: pt(334, 109), controlPoint: pt(328, 112))
            orbit.curve(to: pt(396, 115), controlPoint1: pt(358, 100), controlPoint2: pt(382, 101))
            orbit.curve(to: pt(338, 249), controlPoint1: pt(423, 142), controlPoint2: pt(397, 198))
            orbit.close(); orbit.fill()

            NSBezierPath(ovalIn: NSRect(x: 276, y: 82, width: 40, height: 40)).fill()
            return true
        }
        img.isTemplate = true
        img.accessibilityDescription = name
        return img
    }
}
