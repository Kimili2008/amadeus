import AppKit
import WebKit

final class CompanionWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

/// The page fills the window up to its top edge, under the clear title bar. A press in that strip which moves drags the
/// window; one that does not is a click for the page.
final class CompanionWebView: WKWebView {
    static let titleStrip: CGFloat = 28
    static let trafficLights: CGFloat = 72
    static let dragSlop: CGFloat = 3
    var stripDrags = false

    override func mouseDown(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        let fromTop = isFlipped ? p.y : bounds.height - p.y
        guard stripDrags, fromTop <= Self.titleStrip, p.x > Self.trafficLights, let win = window else {
            super.mouseDown(with: event); return
        }
        let start = NSEvent.mouseLocation, origin = win.frame.origin
        var dragging = false
        while let e = win.nextEvent(matching: [.leftMouseDragged, .leftMouseUp], until: .distantFuture, inMode: .eventTracking, dequeue: true) {
            if e.type == .leftMouseUp {
                if !dragging { super.mouseDown(with: event); super.mouseUp(with: e) }
                return
            }
            let now = NSEvent.mouseLocation
            if hypot(now.x - start.x, now.y - start.y) >= Self.dragSlop { dragging = true }
            if dragging { win.setFrameOrigin(NSPoint(x: origin.x + now.x - start.x, y: origin.y + now.y - start.y)) }
        }
    }
}

/// The companion: the core web UI. A normal macOS window, and borderless only while it is a small thing on the desktop.
@MainActor
final class CompanionController: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    static let pageURL = URL(string: Brand.current.hubBase + "/ui/?embed")!
    static let defaultSize = NSSize(width: 480, height: 820)

    let window: CompanionWindow
    let webView: CompanionWebView
    /// The window as a small widget on the desktop, when the page asks for it (CompactWidget.swift).
    let widget: CompactWidget
    private var levelNow = (onTop: false, dimOn: false)
    private var dev = false
    private var retryTimer: Timer?
    private var attempt = 0
    private var showingPlaceholder = false
    private var dragMonitor: Any?

    /// User-forced click-through (⌃⌥T / menu). Always wins over mini-mode hover tracking.
    var clickThrough = false { didSet { Log.info("click-through (user) \(clickThrough)"); updateMouse(); onChange?() } }

    // Mini mode (phone floating alone over the desktop): the page is transparent; clicks pass through except over
    // the rects the page reports (CSS px, top-left origin, viewport coords).
    private(set) var miniOn = false
    /// CALLFIX4: mini (transparent page) only after the page loaded and the login overlay is gone.
    private var miniGate = MiniGate()
    private var orbRect = CGRect.zero
    private var miniRects: [CGRect] = []
    private var miniMonitors: [Any] = []
    private var miniTimer: Timer?
    var micLive: Bool?
    var onChange: (() -> Void)?
    /// Hooks from the companion page: {"cmd":"clickThrough"|"dim"|"mute"|"proactiveSuppressed"|"callAnswer"|"callDecline", ...}
    var onPageCommand: ((String, [String: Any]) -> Void)?
    /// LOCK1: the companion page finished loading (the lock screens are rebuilt from the app's state).
    var onPageLoad: (() -> Void)?

    override init() {
        let frame = CompanionController.defaultFrame()
        window = CompanionWindow(contentRect: frame, styleMask: [.borderless, .resizable], backing: .buffered, defer: false)
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .default()                 // persistent: localStorage survives restarts
        cfg.mediaTypesRequiringUserActionForPlayback = [] // TTS audio may autoplay
        // (allowsInlineMediaPlayback is iOS-only; macOS WKWebView always plays inline)
        // what this app can do for the page beyond the first version of the bridge
        cfg.userContentController.addUserScript(WKUserScript(source: "window.__amdNative = Object.freeze({ compact: true });",
                                                             injectionTime: .atDocumentStart, forMainFrameOnly: true))
        webView = CompanionWebView(frame: NSRect(origin: .zero, size: frame.size), configuration: cfg)
        widget = CompactWidget(window: window)
        super.init()
        widget.onChange = { [weak self] in self?.widgetChanged() }

        cfg.userContentController.add(WeakScriptHandler(self), name: "amadeus")
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.isInspectable = true
        webView.autoresizingMask = [.width, .height]
        webView.setValue(false, forKey: "drawsBackground")
        webView.underPageBackgroundColor = .clear

        window.isReleasedWhenClosed = false
        window.delegate = self
        window.contentView = webView
        window.minSize = NSSize(width: 200, height: 260)
        window.setFrame(frame, display: false)

        applyMode(dev: Settings.shared.devMode)

        // Ctrl+Opt+drag anywhere moves the window (the page itself eats normal drags).
        dragMonitor = NSEvent.addLocalMonitorForEvents(matching: .leftMouseDown) { [weak self] e in
            guard let self, e.window === self.window else { return e }
            let f = e.modifierFlags.intersection(.deviceIndependentFlagsMask)
            if f.contains(.control) && f.contains(.option) {
                self.window.performDrag(with: e)
                return nil
            }
            return e
        }
    }

    static func defaultFrame() -> NSRect {
        let vf = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        return vf  // fill the screen like the browser UI (menu bar stays visible)
    }

    // MARK: window modes

    func applyMode(dev: Bool) {
        leaveWidget()
        self.dev = dev
        webView.setValue(dev, forKey: "drawsBackground")
        webView.underPageBackgroundColor = dev ? nil : .clear
        updateChrome()
    }

    /// The page is only a small thing on the desktop (the mini orb, or a widget), not the full window.
    private var bare: Bool { !dev && (miniOn || widget.on) }

    /// One place decides the frame of the window, from its state alone: the full window always has its traffic lights.
    /// The page has the same size with and without them (.fullSizeContentView), so nothing in it moves.
    private func updateChrome() {
        let full: NSWindow.StyleMask = [.titled, .closable, .miniaturizable, .resizable]
        let mask: NSWindow.StyleMask = bare ? [.borderless] : dev ? full : full.union(.fullSizeContentView)
        if window.styleMask != mask {
            let frame = window.frame
            window.styleMask = mask
            window.setFrame(frame, display: true)
            window.makeFirstResponder(webView)
            Log.info("window: \(bare ? "borderless" : "titled")")
        }
        window.title = dev ? "\(Brand.current.name) — companion (dev mode)" : Brand.current.name
        window.titleVisibility = dev ? .visible : .hidden
        window.titlebarAppearsTransparent = !dev
        window.isOpaque = !bare
        window.backgroundColor = bare ? .clear : .windowBackgroundColor
        window.hasShadow = !bare
        for b in [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton] { window.standardWindowButton(b)?.isHidden = false }
        webView.stripDrags = !bare && !dev
        window.invalidateShadow()
    }

    /// The red button and Cmd+W hide the window, as the menu does; the app keeps running.
    func windowShouldClose(_ sender: NSWindow) -> Bool { hide(); return false }
    func windowDidMiniaturize(_ notification: Notification) { onChange?() }
    func windowDidDeminiaturize(_ notification: Notification) { onChange?() }

    func applyLevel(onTop: Bool, dimOn: Bool) {
        levelNow = (onTop, dimOn)
        if !dev && (miniOn || widget.small) {   // the orb and the widget float above every app, on every Space
            window.level = CompactWidget.level
            window.collectionBehavior = CompactWidget.behavior
            return
        }
        if dimOn {
            // above the dim overlay (mainMenu - 1) so she glows above the dim
            window.level = NSWindow.Level(rawValue: NSWindow.Level.mainMenu.rawValue)
        } else {
            window.level = .normal   // also with "always on top": other apps can cover the full window
        }
        window.collectionBehavior = onTop || dimOn ? [.canJoinAllSpaces, .fullScreenAuxiliary] : [.fullScreenAuxiliary]
    }

    private func widgetChanged() {
        updateChrome()
        applyLevel(onTop: levelNow.onTop, dimOn: levelNow.dimOn)
        trackMouse()
        if window.isVisible { window.orderFrontRegardless() }   // no activation, no focus
        window.makeFirstResponder(webView)
        onChange?()
    }

    /// The app itself needs the full window again; the page follows.
    func leaveWidget() {
        guard widget.on else { return }
        widget.exit()
        webView.evaluateJavaScript("window.amadeusUI?.leaveCompact?.()", completionHandler: nil)
    }

    var isVisible: Bool { window.isVisible }

    func show() {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.orderFrontRegardless()
        if !clickThrough { window.makeKey() }
        onChange?()
    }
    func hide() { leaveWidget(); window.orderOut(nil); onChange?() }
    func toggleVisible() { isVisible ? hide() : show() }

    /// Grow or shrink around `anchor`, clamped to the visible screen (same rules as hands).
    /// The window fills the screen at launch, so grow is a no-op until you shrink first.
    func scale(by k: CGFloat, anchor: String = "center") {
        guard !widget.on else { Log.info("companion size: ignored while the window is a widget"); return }
        let vf = window.screen?.visibleFrame ?? CompanionController.defaultFrame()
        applyFrame(Self.computeFrame(current: window.frame, scale: k, anchor: anchor, screen: vf))
    }

    func resetSize() {
        leaveWidget()
        applyFrame(CompanionController.defaultFrame())
    }

    /// Voice / hub `window_self` (grow, shrink, reset, set).
    func applyWindowSelf(op: String, scale: CGFloat?, w: CGFloat?, h: CGFloat?, anchor: String) {
        let vf = window.screen?.visibleFrame ?? CompanionController.defaultFrame()
        switch op {
        case "grow":
            self.scale(by: scale ?? 1.25, anchor: anchor)
        case "shrink":
            self.scale(by: scale ?? 0.8, anchor: anchor)
        case "reset":
            resetSize()
        case "set":
            guard !widget.on else { Log.info("window_self set: ignored while the window is a widget"); return }
            let cw = (w ?? 1) * vf.width
            let ch = (h ?? 1) * vf.height
            let kW = window.frame.width == 0 ? 1 : cw / window.frame.width
            let kH = window.frame.height == 0 ? 1 : ch / window.frame.height
            applyFrame(Self.computeFrame(current: window.frame, scale: min(kW, kH), anchor: anchor, screen: vf, width: cw, height: ch))
        default:
            Log.info("window_self ignored op=\(op)")
        }
    }

    static func computeFrame(current: NSRect, scale k: CGFloat, anchor: String, screen vf: NSRect,
                             width: CGFloat? = nil, height: CGFloat? = nil) -> NSRect {
        let minW = max(200, vf.width * 0.3)
        let minH = max(260, vf.height * 0.3)
        let w = width ?? max(minW, min(vf.width, current.width * k))
        let h = height ?? max(minH, min(vf.height, current.height * k))
        let ww = max(minW, min(vf.width, w))
        let hh = max(minH, min(vf.height, h))
        var x: CGFloat
        if anchor == "left" { x = current.minX }
        else if anchor == "right" { x = current.maxX - ww }
        else { x = current.minX + (current.width - ww) / 2 }
        var y = current.minY + (current.height - hh) / 2
        x = max(vf.minX, min(vf.maxX - ww, x))
        y = max(vf.minY, min(vf.maxY - hh, y))
        return NSRect(x: x, y: y, width: ww, height: hh)
    }

    private func applyFrame(_ f: NSRect) {
        let cur = window.frame
        if abs(cur.width - f.width) < 0.5 && abs(cur.height - f.height) < 0.5
            && abs(cur.origin.x - f.origin.x) < 0.5 && abs(cur.origin.y - f.origin.y) < 0.5 {
            Log.info("companion size unchanged (\(Int(f.width))x\(Int(f.height))); already at the limit")
            return
        }
        window.setFrame(f, display: true, animate: true)
        Log.info("companion frame \(Int(f.width))x\(Int(f.height)) at (\(Int(f.origin.x)),\(Int(f.origin.y)))")
    }

    // MARK: loading / connecting placeholder

    func start() { connect() }

    private func connect() {
        retryTimer?.invalidate()
        DispatchQueue.global(qos: .userInitiated).async {
            let up = Supervisor.probe(port: Brand.current.hubPort)
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    if up { self.loadPage() } else { self.showPlaceholder(); self.scheduleRetry() }
                }
            }
        }
    }

    private func scheduleRetry() {
        retryTimer?.invalidate()
        retryTimer = Timer.scheduledTimer(withTimeInterval: 2, repeats: false) { _ in
            MainActor.assumeIsolated { self.connect() }
        }
    }

    private func showPlaceholder() {
        setMini(false)
        widget.exit()
        attempt += 1
        if !showingPlaceholder {
            showingPlaceholder = true
            webView.loadFileURL(UI.page("connecting.html"), allowingReadAccessTo: UI.dir)
        } else {
            webView.evaluateJavaScript("window.amadeusAttempt && window.amadeusAttempt(\(attempt))", completionHandler: nil)
        }
    }

    private func loadPage() {
        showingPlaceholder = false
        attempt = 0
        webView.load(CoreHub.request(Self.pageURL))
    }

    func reload() {
        Log.info("companion reload")
        if showingPlaceholder { connect() } else { webView.reloadFromOrigin() }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        Log.warn("companion load failed: \(error.localizedDescription)")
        showingPlaceholder = false
        showPlaceholder()
        scheduleRetry()
    }

    // any (re)load starts the page fresh: drop mini state until the page reports it again
    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        miniGate.pageStarted()
        setMini(false)
        widget.exit()
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        Log.warn("companion navigation failed: \(error.localizedDescription)")
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        Log.warn("companion web content process terminated; reconnecting")
        miniGate.pageStarted()
        setMini(false)
        widget.exit()
        showingPlaceholder = false
        connect()
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard isCompanion(webView.url) else { return }
        applyIdleNow()
        installPanels()
        refreshMicState()
        setCallPresence(away: callAway)
        perform(miniGate.pageFinished(loginShown: false), why: "page loaded")
        onPageLoad?()
    }

    private func installPanels() {
        guard let css = try? String(contentsOf: UI.page("panels.css")),
              let script = try? String(contentsOf: UI.page("panels.js")) else { return }
        webView.callAsyncJavaScript("const node = document.createElement('style'); node.textContent = css; document.head.appendChild(node)",
                                    arguments: ["css": css], in: nil, in: .page, completionHandler: nil)
        webView.evaluateJavaScript(script, completionHandler: nil)
    }

    /// MINIFIX: what the page shows now: (mini layout, login overlay up).
    private func readPage(_ done: @escaping @MainActor (_ mini: Bool, _ locked: Bool) -> Void) {
        webView.evaluateJavaScript("""
        (function(){ var b = document.body; return b ? [window.amadeusUI?.info().orb === true, b.classList.contains('amd-locked')] : [false, false]; })()
        """) { r, _ in
            let a = r as? [Bool] ?? [false, false]
            MainActor.assumeIsolated { done(a.first ?? false, a.count > 1 ? a[1] : false) }
        }
    }

    /// MINIFIX invariant: `miniOn` follows what the page actually shows. If the page did not leave mini when asked
    /// (or was mini already), the app's state follows the page; never "big window" while the page is mini.
    private func confirmPageMini(after delay: TimeInterval) {
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            MainActor.assumeIsolated {
                guard let self, !self.showingPlaceholder else { return }
                self.readPage { [weak self] mini, _ in
                    guard let self, let v = MiniGate.follow(appMini: self.miniOn, pageMini: mini) else { return }
                    if v { Log.warn("mini: page stayed mini, state follows the page") }
                    self.setMini(v)
                }
            }
        }
    }

    /// MINIFIX: status menu / show-hide hotkey while in mini: back to the big window (the restore bar is gone).
    func restoreBigWindow() {
        Log.info("mini: restore the big window")
        if !isVisible { show() }
        exitMini()
        confirmPageMini(after: 1.5)
    }

    /// CALLFIX4: carry out what the mini gate decided.
    private func perform(_ a: MiniGate.Action, why: String) {
        switch a {
        case .none, .acceptMini: break
        case .enterMini:
            Log.info("mini: entering mini now (\(why))")
            pageEnterMini()
            confirmPageMini(after: 1.5)   // MINIFIX: already-mini pages send no new message: follow the page
        case .leaveMini:
            Log.info("mini: the page went mini before login; back to the opaque window until login (\(why))")
            pageExitMini()   // keeps the request pending (exitMini() would cancel it)
            confirmPageMini(after: 1.5)
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        if isCompanion(url) || url == UI.page("connecting.html") || url.scheme == "about" {
            decisionHandler(.allow)
        } else {
            if action.targetFrame?.isMainFrame ?? true, url.scheme == "http" || url.scheme == "https" {
                NSWorkspace.shared.open(url)
                decisionHandler(.cancel)
            } else {
                decisionHandler(.cancel)
            }
        }
    }

    // window.open / target=_blank -> default browser
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        return nil
    }

    // MARK: microphone and camera permission (localhost only)

    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType, decisionHandler: @escaping @MainActor @Sendable (WKPermissionDecision) -> Void) {
        let local = origin.host == "localhost" || origin.host == "127.0.0.1"
        // Each is opened only by its own button on the page; macOS asks the user the first time (Info.plist).
        let ok = local && origin.port == Int(Brand.current.hubPort) && frame.isMainFrame && (type == .microphone || type == .camera)
        Log.info("media capture request from \(origin.protocol)://\(origin.host):\(origin.port) type \(type.rawValue) -> \(ok ? "grant" : "deny")")
        decisionHandler(ok ? .grant : .deny)
    }

    private func isLocal(_ url: URL?) -> Bool {
        guard let h = url?.host else { return false }
        return h == "localhost" || h == "127.0.0.1"
    }
    private func isCompanion(_ url: URL?) -> Bool {
        guard let url, url.scheme == "http", url.host == "127.0.0.1", url.port == Int(Brand.current.hubPort) else { return false }
        return url.path == "/ui" || url.path.hasPrefix("/ui/")   // URL.path drops the last slash of "/ui/"
    }

    // MARK: JS bridge from the companion page

    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        let o = message.frameInfo.securityOrigin
        guard o.host == "127.0.0.1", o.port == Int(Brand.current.hubPort), message.frameInfo.isMainFrame else { return }
        if let body = message.body as? [String: Any], body["type"] as? String == "orb" {
            let x = body["x"] as? Double ?? 0, y = body["y"] as? Double ?? 0
            orbRect = CGRect(x: x - 80, y: y - 80, width: 160, height: 160)
            setMini(body["on"] as? Bool == true)
            return
        }
        if let body = message.body as? [String: Any], let type = body["type"] as? String, type == "compact" || type == "orbMove" {
            if type == "orbMove" { widget.move(body) }
            else if body["on"] as? Bool != true { widget.exit() }
            else if !miniOn && !dev { widget.enter(body) }
            return
        }
        guard let body = message.body as? [String: Any], let cmd = body["cmd"] as? String else { return }
        switch cmd {
        case "clickThrough", "dim", "mute", "proactiveSuppressed", "callAnswer", "callDecline", "lockKey":
            onPageCommand?(cmd, body)
        case "mini":
            let on = body["on"] as? Bool ?? false
            if on && !miniGate.ready {   // CALLFIX4: never a transparent login page ...
                // MINIFIX: ... but do not trust the cached login flag alone: look at the page first.
                readPage { [weak self] mini, locked in
                    guard let self else { return }
                    let a = self.miniGate.pageEnteredMini(overlayUp: locked)
                    if a == .acceptMini {
                        Log.info("mini: login overlay already gone (no login message); login treated as done")
                        self.setMini(mini)
                        return
                    }
                    self.perform(a, why: "page mini before login")
                }
                return
            }
            setMini(on)
        case "login":   // CALLFIX4: amadeus-ui login overlay shown / dismissed
            let shown = body["shown"] as? Bool ?? false
            Log.info("companion login page \(shown ? "shown" : "dismissed")")
            perform(miniGate.login(shown: shown), why: shown ? "login shown" : "login done")
            if shown && miniOn {   // logged out while mini: opaque window now, mini again after the next login
                pageExitMini()
                _ = miniGate.requestMini()
            }
        case "orbRects":
            let arr = body["rects"] as? [[String: Any]] ?? []
            miniRects = arr.compactMap { d in
                func n(_ k: String) -> CGFloat? { (d[k] as? NSNumber).map { CGFloat(truncating: $0) } }
                guard let x = n("x"), let y = n("y"), let w = n("w"), let h = n("h"), w > 0, h > 0 else { return nil }
                return CGRect(x: x, y: y, width: w, height: h)
            }
            updateMouse()
        default:
            break
        }
    }

    // MARK: mini mode click-through

    func setMini(_ on: Bool) {
        guard on != miniOn else { return }
        miniOn = on
        Log.info("mini mode \(on ? "on" : "off") (user click-through \(clickThrough))")
        if !on { miniRects = [] }
        updateChrome()
        applyLevel(onTop: levelNow.onTop, dimOn: levelNow.dimOn)
        trackMouse()
        onChange?()   // AMA-23: mini counts as "away" for calls
    }

    /// Follow the pointer while only a part of the window takes clicks: mini mode, or a widget that is not a full rectangle.
    private func trackMouse() {
        let on = miniOn || (widget.small && !widget.hit.isEmpty)
        miniMonitors.forEach { NSEvent.removeMonitor($0) }
        miniMonitors = []
        miniTimer?.invalidate(); miniTimer = nil
        if on {
            let mask: NSEvent.EventTypeMask = [.mouseMoved, .leftMouseDragged, .leftMouseUp, .leftMouseDown]
            if let g = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: { [weak self] _ in
                MainActor.assumeIsolated { self?.updateMouse() }
            }) { miniMonitors.append(g) }
            if let l = NSEvent.addLocalMonitorForEvents(matching: mask, handler: { [weak self] e in
                MainActor.assumeIsolated { self?.updateMouse() }; return e
            }) { miniMonitors.append(l) }
            // fallback: monitors do not fire for every case (e.g. cursor parked while the phone moves under it)
            miniTimer = Timer.scheduledTimer(withTimeInterval: 1.0 / 60.0, repeats: true) { [weak self] _ in
                MainActor.assumeIsolated { self?.updateMouse() }
            }
        }
        updateMouse()
    }

    // MARK: AMA-23 calls (page side: amadeus-ui/phone/amadeus-call-app.js)

    private var callAway = false

    func setCallPresence(away: Bool) {
        guard away != callAway else { return }
        callAway = away
        CoreHub.post("voice/idle", ["away": away])
    }

    func callSpeak(fresh: Bool = false, call: String? = nil, answeredAt: Int? = nil) {
        var body: [String: Any] = ["proactive": true]
        if let call { body["call"] = ["reason": call, "answered_at": answeredAt ?? 0] as [String: Any] }
        CoreHub.post("turn", body)
    }

    /// AMA-23 (t308u): drive the incoming-call look on the existing small phone (page: window.__amdCallUi).
    func callUI(_ action: String, borrow: Bool = false) {
        if action == "ring" { leaveWidget() }   // its answer button is in the page, not in the widget
        webView.evaluateJavaScript("window.__amdCallUi ? window.__amdCallUi('\(action)', {borrow: \(borrow)}) : 'no-script'") { r, e in
            Log.info("calls: phone ui \(action) -> \(r as? String ?? "nil")\(e.map { " err=\($0.localizedDescription)" } ?? "")")
        }
    }

    /// Bring the companion window up without taking keyboard focus (it shows only the small phone while a call rings).
    func showPhoneOnly() {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.orderFrontRegardless()
    }

    func callDrop() {
        callUI("end")
    }

    /// Leave mini mode (MINIFIX: through the page's amadeus.restoreBig(); the restore bar is gone).
    func exitMini() {
        leaveWidget()
        miniGate.cancel()
        pageExitMini()
    }

    private func pageExitMini() {
        webView.evaluateJavaScript("window.amadeusUI?.requestOrb(false)", completionHandler: nil)
    }

    /// LOCK1: switch the page to mini (the small phone) the way the M key does; no-op if already mini.
    /// CALLFIX4: waits until the page has loaded and the login page is gone (MiniGate).
    func enterMini() {
        leaveWidget()
        let a = miniGate.requestMini()
        if a == .none { Log.info("mini: requested; waiting for the page to load and the login to finish"); return }
        perform(a, why: "requested")
    }

    private func pageEnterMini() {
        webView.evaluateJavaScript("window.amadeusUI?.requestOrb(true)", completionHandler: nil)
    }

    /// LOCK1: drive the study lock screens in the page (amadeus-ui/phone/amadeus-lock-app.js).
    /// action: card | list | countdown | error | locked | close | end
    func lockUI(_ action: String, _ data: [String: Any] = [:]) {
        guard !showingPlaceholder else { return }
        let json = (try? JSONSerialization.data(withJSONObject: data)).flatMap { String(data: $0, encoding: .utf8) } ?? "{}"
        let safe = action.filter { $0.isLetter }
        if ["card", "list", "countdown", "error"].contains(safe) { leaveWidget() }
        webView.evaluateJavaScript("window.__amdLockUi ? window.__amdLockUi('\(safe)', \(json)) : 'no-script'") { r, e in
            if safe != "locked" || e != nil {
                Log.info("lock: page ui \(safe) -> \(r as? String ?? "nil")\(e.map { " err=\($0.localizedDescription)" } ?? "")")
            }
        }
    }

    /// Is the cursor over something the page reported as interactive?
    private func cursorOver(_ rects: [CGRect]) -> Bool {
        guard window.isVisible, !rects.isEmpty else { return false }
        let pw = window.convertPoint(fromScreen: NSEvent.mouseLocation)
        let p = webView.convert(pw, from: nil)
        let top = webView.isFlipped ? p.y : webView.bounds.height - p.y   // top-left origin like CSS
        let k = max(0.01, webView.pageZoom * webView.magnification)         // points -> CSS px (Retina-independent)
        let css = CGPoint(x: p.x / k, y: top / k)
        return rects.contains { $0.contains(css) }
    }

    private func updateMouse() {
        let ignore: Bool
        if clickThrough {
            ignore = true
        } else if miniOn {
            // keep interactive while a button is held after pressing on the phone (dragging it around)
            let held = (NSEvent.pressedMouseButtons & 1) != 0 && !window.ignoresMouseEvents
            ignore = !(held || cursorOver(miniRects.isEmpty ? [] : [orbRect] + miniRects))
        } else if widget.small && !widget.hit.isEmpty {
            let held = (NSEvent.pressedMouseButtons & 1) != 0 && !window.ignoresMouseEvents
            ignore = !(held || cursorOver(widget.hit))
        } else {
            ignore = false
        }
        if window.ignoresMouseEvents != ignore {
            window.ignoresMouseEvents = ignore
            if miniOn { Log.info("mini click-through -> \(ignore ? "pass-through" : "interactive")") }
        }
    }

    func miniDebug(_ done: @escaping (String) -> Void) {
        webView.evaluateJavaScript("JSON.stringify(window.amadeusMiniState ? window.amadeusMiniState() : null)") { [weak self] r, e in
            MainActor.assumeIsolated {
                guard let self else { return }
                let s = "mini page=\(r as? String ?? "nil") err=\(e.map { "\($0)" } ?? "none") app.miniOn=\(self.miniOn) rects=\(self.miniRects.map { "\(Int($0.minX)),\(Int($0.minY)) \(Int($0.width))x\(Int($0.height))" }) ignoresMouse=\(self.window.ignoresMouseEvents) userClickThrough=\(self.clickThrough) frame=\(self.window.frame)"
                Log.info(s); done(s)
            }
        }
    }

    /// want: nil = toggle. Calls back with the new state (nil = mic button not found).
    func setMic(_ want: Bool?, completion: ((Bool?) -> Void)? = nil) {
        let w = want.map { $0 ? "true" : "false" } ?? "null"
        let js = "window.__amdMic?.(\(w))"
        webView.evaluateJavaScript(js) { [weak self] r, _ in
            MainActor.assumeIsolated {
                let s = r as? String
                let v: Bool? = s == "on" ? true : (s == "off" ? false : nil)
                if s == "none" || s == nil { Log.warn("mic toggle: microphone unavailable") }
                self?.micLive = v
                self?.onChange?()
                completion?(v)
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { MainActor.assumeIsolated { self?.refreshMicState() } }
            }
        }
    }

    func refreshMicState() {
        guard !showingPlaceholder else { micLive = nil; return }
        let js = "window.__amdMic?.('state')"
        webView.evaluateJavaScript(js) { [weak self] r, _ in
            MainActor.assumeIsolated {
                let s = r as? String
                let v: Bool? = s == "on" ? true : (s == "off" ? false : nil)
                if self?.micLive != v { self?.micLive = v; self?.onChange?() }
            }
        }
    }

    func debugProbe() {
        let js = """
        JSON.stringify({ url: location.href, placeholder: \(showingPlaceholder),
          proactiveSpeakSettings: localStorage.getItem('proactiveSpeakSettings'),
          micBtn: document.querySelectorAll('button[data-amd-btn="mic"]').length,
          micOn: (document.querySelector('button[data-amd-btn="mic"]')||{dataset:{}}).dataset.on || null,
          htmlBg: getComputedStyle(document.documentElement).backgroundColor,
          bodyBg: document.body ? getComputedStyle(document.body).backgroundColor : null })
        """
        webView.evaluateJavaScript(js) { r, e in
            Log.info("debug probe: \(r as? String ?? "nil") err=\(e.map { "\($0)" } ?? "none") window.isOpaque=\(self.window.isOpaque) visible=\(self.window.isVisible) ignoresMouse=\(self.window.ignoresMouseEvents)")
        }
    }

    func applyIdleNow() {
        CoreHub.post("voice/idle", ["away": callAway, "enabled": Settings.shared.proactiveSpeak,
                                    "seconds": Settings.shared.idleIntervalSeconds])
    }
}
