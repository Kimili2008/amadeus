import AppKit

/// Black, click-through overlay window per screen. Sits one level below the main menu so the menu bar stays
/// visible; the companion window is raised above it while dimming (see CompanionWindowController.applyLevel).
@MainActor
final class Dimmer {
    static let overlayLevel = NSWindow.Level(rawValue: NSWindow.Level.mainMenu.rawValue - 1)
    static let maxAlpha: CGFloat = 0.85

    private var windows: [NSWindow] = []
    private(set) var isOn = false
    /// Current level in percent (0...85). 0 means off.
    private(set) var level = 0
    var onChange: (() -> Void)?

    init() {
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.rebuild() }
        }
    }

    /// Toggle at the last used level (default 40%).
    func toggle() { set(level: isOn ? 0 : Settings.shared.dimLevel) }

    func set(level pct: Int) {
        let p = min(85, max(0, pct))
        level = p
        isOn = p > 0
        if p > 0 { Settings.shared.dimLevel = p }
        rebuild()
        Log.info("dim -> \(p)%")
        onChange?()
    }

    private func rebuild() {
        if !isOn {
            for w in windows { w.orderOut(nil) }
            windows.removeAll()
            return
        }
        let screens = NSScreen.screens
        if windows.count != screens.count {
            for w in windows { w.orderOut(nil) }
            windows = screens.map { _ in makeWindow() }
        }
        let alpha = min(Dimmer.maxAlpha, CGFloat(level) / 100)
        for (w, s) in zip(windows, screens) {
            w.setFrame(s.frame, display: false)
            w.alphaValue = alpha
            w.orderFrontRegardless()
            Log.info("dim overlay frame \(NSStringFromRect(w.frame)) on screen \(NSStringFromRect(s.frame)) alpha \(alpha)")
        }
    }

    /// Overlay windows must cover the whole screen; never let AppKit constrain them.
    private final class OverlayWindow: NSWindow {
        override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }
    }

    private func makeWindow() -> NSWindow {
        let w = OverlayWindow(contentRect: .zero, styleMask: .borderless, backing: .buffered, defer: false)
        w.isReleasedWhenClosed = false
        w.backgroundColor = .black
        w.isOpaque = false
        w.hasShadow = false
        w.ignoresMouseEvents = true
        w.level = Dimmer.overlayLevel
        w.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        w.animationBehavior = .none
        return w
    }
}
