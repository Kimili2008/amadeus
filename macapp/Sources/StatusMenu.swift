import AppKit
import WebKit

final class MenuPanel: NSPanel {
    override var canBecomeKey: Bool { true }
}

/// NSStatusItem with a drawn template "A" triangle + red error dot, and a borderless panel hosting the
/// B-style LCD dropdown (Resources/ui/menu.html).
@MainActor
final class StatusMenuController: NSObject, NSWindowDelegate, WKNavigationDelegate {
    static let width: CGFloat = 336

    let item: NSStatusItem
    let panel: MenuPanel
    let webView: LocalPageWebView
    private let errorDot = NSView()
    var loaded = false
    private var globalMonitor: Any?
    private var height: CGFloat = 520

    init(handler: WKScriptMessageHandler) {
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        panel = MenuPanel(contentRect: NSRect(x: 0, y: 0, width: StatusMenuController.width, height: 520),
                          styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        webView = makeLocalWebView(handler: handler, frame: NSRect(x: 0, y: 0, width: StatusMenuController.width, height: 520))
        super.init()

        if let b = item.button {
            b.image = StatusMenuController.icon()
            b.image?.isTemplate = true
            b.toolTip = "Amadeus"
            b.target = self
            b.action = #selector(clicked(_:))
            b.sendAction(on: [.leftMouseUp, .rightMouseUp])
            errorDot.wantsLayer = true
            errorDot.layer?.backgroundColor = NSColor.systemRed.cgColor
            errorDot.layer?.cornerRadius = 3
            errorDot.frame = NSRect(x: b.bounds.width - 8, y: 2, width: 6, height: 6)
            errorDot.autoresizingMask = [.minXMargin, .maxYMargin]
            errorDot.isHidden = true
            b.addSubview(errorDot)
        }

        webView.dragStripHeight = 0
        webView.autoresizingMask = [.width, .height]
        webView.navigationDelegate = self
        panel.contentView = webView
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.level = .popUpMenu
        panel.isReleasedWhenClosed = false
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient]
        panel.delegate = self
        webView.loadFileURL(UI.page("menu.html"), allowingReadAccessTo: UI.dir)
    }

    /// Simple drawn triangle "A" glyph (matches the mockup's menu bar icon).
    static func icon() -> NSImage {
        let img = NSImage(size: NSSize(width: 18, height: 14), flipped: true) { _ in
            NSColor.black.setStroke()
            let p = NSBezierPath()
            p.lineWidth = 1.5
            p.lineJoinStyle = .miter
            p.move(to: NSPoint(x: 1.5, y: 13)); p.line(to: NSPoint(x: 9, y: 1.5)); p.line(to: NSPoint(x: 16.5, y: 13)); p.close()
            p.stroke()
            let bar = NSBezierPath()
            bar.lineWidth = 1.5
            bar.move(to: NSPoint(x: 6, y: 9)); bar.line(to: NSPoint(x: 12.5, y: 9))
            bar.stroke()
            return true
        }
        img.isTemplate = true
        return img
    }

    func setError(_ on: Bool) {
        errorDot.isHidden = !on
        item.button?.toolTip = on ? "Amadeus — service fault" : "Amadeus"
    }

    @objc private func clicked(_ sender: Any?) { toggle() }

    var isOpen: Bool { panel.isVisible }

    func toggle() { isOpen ? close() : open() }

    func open() {
        position()
        NSApp.activate(ignoringOtherApps: true)
        panel.makeKeyAndOrderFront(nil)
        panel.makeFirstResponder(webView)
        item.button?.highlight(true)
        globalMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            MainActor.assumeIsolated { self?.close() }
        }
    }

    func close() {
        guard panel.isVisible else { return }
        panel.orderOut(nil)
        item.button?.highlight(false)
        if let m = globalMonitor { NSEvent.removeMonitor(m); globalMonitor = nil }
    }

    func windowDidResignKey(_ notification: Notification) { close() }

    func setHeight(_ h: CGFloat) {
        let nh = max(120, min(h, 900))
        guard abs(nh - height) > 0.5 else { return }
        height = nh
        if panel.isVisible { position() }
    }

    private func position() {
        guard let b = item.button, let bw = b.window else { return }
        let r = bw.convertToScreen(b.convert(b.bounds, to: nil))
        let screen = bw.screen ?? NSScreen.main
        let vf = screen?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        var x = r.minX - 6
        x = min(x, vf.maxX - StatusMenuController.width - 4)
        x = max(x, vf.minX + 4)
        let top = r.minY - 3
        panel.setFrame(NSRect(x: x, y: top - height, width: StatusMenuController.width, height: height), display: true)
    }

    func push(_ state: [String: Any]) {
        guard loaded else { return }
        webView.evaluateJavaScript("window.amadeusUpdate && window.amadeusUpdate(\(UI.json(state)))", completionHandler: nil)
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void) {
        decisionHandler(action.request.url?.isFileURL == true ? .allow : .cancel)
    }
}
