import AppKit
import WebKit

/// Breaks the WKUserContentController -> handler retain cycle.
final class WeakScriptHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?
    init(_ target: WKScriptMessageHandler) { self.target = target }
    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(c, didReceive: message)
    }
}

enum UI {
    static var dir: URL { Bundle.main.resourceURL!.appendingPathComponent("ui", isDirectory: true) }
    static func page(_ name: String) -> URL { dir.appendingPathComponent(name) }

    static func json(_ obj: Any) -> String {
        guard JSONSerialization.isValidJSONObject(obj),
              let d = try? JSONSerialization.data(withJSONObject: obj, options: []),
              let s = String(data: d, encoding: .utf8) else { return "null" }
        return s
    }
}

/// WKWebView for the bundled B-style pages. The top 30 px (the phone's "top strip") drags the window,
/// except where the strip's little window buttons are (left 48 px).
final class LocalPageWebView: WKWebView {
    var dragStripHeight: CGFloat = 30
    var dragExcludeLeft: CGFloat = 48

    override func mouseDown(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        let fromTop = isFlipped ? p.y : bounds.height - p.y
        if dragStripHeight > 0, fromTop <= dragStripHeight, p.x > dragExcludeLeft {
            window?.performDrag(with: event)
            return
        }
        super.mouseDown(with: event)
    }

    override var acceptsFirstResponder: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

/// Borderless window that can still become key (for keyboard navigation of the LCD pages).
final class KeyableBorderlessWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

@MainActor
func makeLocalWebView(handler: WKScriptMessageHandler, frame: NSRect) -> LocalPageWebView {
    let cfg = WKWebViewConfiguration()
    cfg.userContentController.add(WeakScriptHandler(handler), name: "amadeus")
    cfg.websiteDataStore = .nonPersistent()
    let wv = LocalPageWebView(frame: frame, configuration: cfg)
    wv.setValue(false, forKey: "drawsBackground")
    wv.underPageBackgroundColor = .clear
    wv.isInspectable = true
    wv.allowsMagnification = false
    return wv
}

/// `retro`: borderless, the page draws the device. `plain`: a standard titled window around a paper page.
enum PageLook: String { case retro, plain }

/// A window hosting one bundled page (settings, permissions).
@MainActor
class LocalPageWindowController: NSObject, NSWindowDelegate, WKNavigationDelegate {
    let window: KeyableBorderlessWindow
    let webView: LocalPageWebView
    let pageName: String
    var loaded = false
    var onMessage: ((String, [String: Any]) -> Void)?
    var onReady: (() -> Void)?
    /// The title bar's close button or Cmd+W closed the window.
    var onClose: (() -> Void)?
    private(set) var look: PageLook = .retro
    private let sizes: [PageLook: NSSize]

    init(page: String, size: NSSize, plainSize: NSSize? = nil, look: PageLook = .retro, autosave: String, handler: WKScriptMessageHandler) {
        pageName = page
        sizes = [.retro: size, .plain: plainSize ?? size]
        window = KeyableBorderlessWindow(contentRect: NSRect(origin: .zero, size: size),
                                         styleMask: [.borderless, .miniaturizable], backing: .buffered, defer: false)
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = true
        window.isReleasedWhenClosed = false
        window.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
        webView = makeLocalWebView(handler: handler, frame: NSRect(origin: .zero, size: size))
        webView.autoresizingMask = [.width, .height]
        super.init()
        window.contentView = webView
        window.delegate = self
        webView.navigationDelegate = self
        window.center()
        window.setFrameAutosaveName(autosave)
        // keep the fixed design size even if an older autosaved frame differs
        var f = window.frame; f.size = size; window.setFrame(f, display: false)
        var url = URLComponents(url: UI.page(page), resolvingAgainstBaseURL: true)!   // the bundle URL is relative
        if look == .plain { setLook(.plain) }
        if plainSize != nil { url.queryItems = [URLQueryItem(name: "look", value: look.rawValue)] }
        webView.loadFileURL(url.url!, allowingReadAccessTo: UI.dir)
    }

    /// Changes the window and the page in place: the page keeps its section, the window its top left corner.
    func setLook(_ new: PageLook) {
        guard new != look, let size = sizes[new] else { return }
        look = new
        let old = window.frame, plain = new == .plain
        window.styleMask = plain ? [.titled, .closable, .miniaturizable] : [.borderless, .miniaturizable]
        window.title = plain ? "Settings" : ""
        window.titlebarAppearsTransparent = plain    // the bar takes the paper colour
        window.titlebarSeparatorStyle = plain ? .line : .automatic
        window.appearance = plain ? NSAppearance(named: .aqua) : nil
        window.isOpaque = plain
        window.backgroundColor = plain ? NSColor(srgbRed: 0xF6 / 255, green: 0xF4 / 255, blue: 0xEF / 255, alpha: 1) : .clear
        webView.dragStripHeight = plain ? 0 : 30
        var f = window.frameRect(forContentRect: NSRect(origin: .zero, size: size))
        f.origin = NSPoint(x: old.minX, y: old.maxY - f.height)
        window.setFrame(window.constrainFrameRect(f, to: window.screen ?? NSScreen.main), display: true)
        syncLook()
        if window.isVisible { window.makeFirstResponder(webView) }
        // the shadow of a transparent window follows what the page has drawn
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { [weak self] in self?.window.invalidateShadow() }
    }

    /// Also when the page reports ready: the look may have changed while it was loading.
    func syncLook() { js("window.amadeusLook && window.amadeusLook('\(look.rawValue)')") }

    /// Sit above the companion, which may be `.floating` or (when dimming) `.mainMenu`.
    /// The plain window is an ordinary one, and only goes up while the companion is above the dim overlay.
    func raise(above level: NSWindow.Level) {
        if look == .plain && level != .mainMenu { window.level = .normal; return }
        window.level = NSWindow.Level(rawValue: max(level.rawValue + 1, NSWindow.Level.floating.rawValue + 1))
    }

    func show() {
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(webView)
    }

    func close() { window.orderOut(nil) }
    func windowWillClose(_ notification: Notification) { onClose?() }
    var isVisible: Bool { window.isVisible }

    func push(_ state: [String: Any]) {
        guard loaded else { return }
        webView.evaluateJavaScript("window.amadeusUpdate && window.amadeusUpdate(\(UI.json(state)))", completionHandler: nil)
    }

    func js(_ s: String) { webView.evaluateJavaScript(s, completionHandler: nil) }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void) {
        // bundled pages only
        decisionHandler(action.request.url?.isFileURL == true ? .allow : .cancel)
    }
}
