import AppKit
import WebKit

final class CompanionWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

/// The companion: OLV at http://localhost:12393 exactly as the browser shows it, in a transparent window.
@MainActor
final class CompanionController: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    static let olvURL = URL(string: "http://localhost:12393")!
    static let defaultSize = NSSize(width: 480, height: 820)

    let window: CompanionWindow
    let webView: WKWebView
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
    private var miniRects: [CGRect] = []
    private var miniMonitors: [Any] = []
    private var miniTimer: Timer?
    var micLive: Bool?
    var onChange: (() -> Void)?
    /// Hooks from OLV's page: {"cmd":"clickThrough"|"dim"|"mute"|"proactiveSuppressed"|"callAnswer"|"callDecline", ...}
    var onPageCommand: ((String, [String: Any]) -> Void)?
    /// LOCK1: OLV's page finished loading (the lock screens are rebuilt from the app's state).
    var onPageLoad: (() -> Void)?

    override init() {
        let frame = CompanionController.defaultFrame()
        window = CompanionWindow(contentRect: frame, styleMask: [.borderless, .resizable], backing: .buffered, defer: false)
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .default()                 // persistent: OLV's localStorage survives restarts
        cfg.mediaTypesRequiringUserActionForPlayback = [] // TTS audio may autoplay
        // (allowsInlineMediaPlayback is iOS-only; macOS WKWebView always plays inline)
        webView = WKWebView(frame: NSRect(origin: .zero, size: frame.size), configuration: cfg)
        super.init()

        cfg.userContentController.add(WeakScriptHandler(self), name: "amadeus")
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.isInspectable = true
        webView.autoresizingMask = [.width, .height]
        webView.setValue(false, forKey: "drawsBackground")
        webView.underPageBackgroundColor = .clear

        window.isReleasedWhenClosed = false
        window.contentView = webView
        window.minSize = NSSize(width: 200, height: 260)
        window.setFrame(frame, display: false)

        applyMode(dev: Settings.shared.devMode)
        installIdleScript()

        // Ctrl+Opt+drag anywhere moves the borderless window (the page itself eats normal drags).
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
        let frame = window.frame
        if dev {
            window.styleMask = [.titled, .closable, .miniaturizable, .resizable]
            window.title = "Amadeus — companion (dev mode)"
            window.isOpaque = true
            window.backgroundColor = .windowBackgroundColor
            window.hasShadow = true
            webView.setValue(true, forKey: "drawsBackground")
        } else {
            window.styleMask = [.borderless, .resizable]
            window.isOpaque = false
            window.backgroundColor = .clear
            window.hasShadow = false
            webView.setValue(false, forKey: "drawsBackground")
            webView.underPageBackgroundColor = .clear
        }
        window.setFrame(frame, display: true)
        window.invalidateShadow()
    }

    func applyLevel(onTop: Bool, dimOn: Bool) {
        if dimOn {
            // above the dim overlay (mainMenu - 1) so she glows above the dim
            window.level = NSWindow.Level(rawValue: NSWindow.Level.mainMenu.rawValue)
        } else {
            window.level = onTop ? .floating : .normal
        }
        window.collectionBehavior = onTop || dimOn ? [.canJoinAllSpaces, .fullScreenAuxiliary] : [.fullScreenAuxiliary]
    }

    var isVisible: Bool { window.isVisible }

    func show() {
        window.orderFrontRegardless()
        if !clickThrough { window.makeKey() }
        onChange?()
    }
    func hide() { window.orderOut(nil); onChange?() }
    func toggleVisible() { isVisible ? hide() : show() }

    /// Grow or shrink around `anchor`, clamped to the visible screen (same rules as hands).
    /// The window fills the screen at launch, so grow is a no-op until you shrink first.
    func scale(by k: CGFloat, anchor: String = "center") {
        let vf = window.screen?.visibleFrame ?? CompanionController.defaultFrame()
        applyFrame(Self.computeFrame(current: window.frame, scale: k, anchor: anchor, screen: vf))
    }

    func resetSize() {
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
            let up = Supervisor.probe(port: 12393)
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    if up { self.loadOLV() } else { self.showPlaceholder(); self.scheduleRetry() }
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
        attempt += 1
        if !showingPlaceholder {
            showingPlaceholder = true
            webView.loadFileURL(UI.page("connecting.html"), allowingReadAccessTo: UI.dir)
        } else {
            webView.evaluateJavaScript("window.amadeusAttempt && window.amadeusAttempt(\(attempt))", completionHandler: nil)
        }
    }

    private func loadOLV() {
        Log.info("OLV is up, loading \(CompanionController.olvURL.absoluteString)")
        showingPlaceholder = false
        attempt = 0
        // MINIFIX: OLV serves its files without Cache-Control, so WebKit kept reusing old copies of the page scripts
        // (OLV's log showed no request for amadeus.js / amadeus-call-app.js on reload). Drop the HTTP caches (not
        // localStorage) and load the page from the server, so a changed script always runs.
        let types: Set<String> = [WKWebsiteDataTypeDiskCache, WKWebsiteDataTypeMemoryCache]
        WKWebsiteDataStore.default().removeData(ofTypes: types, modifiedSince: .distantPast) { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.webView.load(URLRequest(url: CompanionController.olvURL, cachePolicy: .reloadIgnoringLocalCacheData))
            }
        }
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
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        Log.warn("companion navigation failed: \(error.localizedDescription)")
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        Log.warn("companion web content process terminated; reconnecting")
        miniGate.pageStarted()
        setMini(false)
        showingPlaceholder = false
        connect()
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard isOLV(webView.url) else { return }
        applyIdleNow()
        refreshMicState()
        setCallPresence(away: callAway)
        // CALLFIX4: is OLV's login overlay up? (amadeus-ui adds body.amd-locked while it shows)
        webView.evaluateJavaScript("!!(document.body && document.body.classList.contains('amd-locked'))") { [weak self] r, _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                let shown = (r as? Bool) ?? false
                Log.info("companion page loaded (login page \(shown ? "shown" : "not shown"))")
                self.perform(self.miniGate.pageFinished(loginShown: shown), why: "page loaded")
                self.onPageLoad?()
            }
        }
    }

    /// MINIFIX: what the page shows now: (mini layout, login overlay up).
    private func readPage(_ done: @escaping @MainActor (_ mini: Bool, _ locked: Bool) -> Void) {
        webView.evaluateJavaScript("""
        (function(){ var b = document.body; return b ? [b.classList.contains('amd-mini'), b.classList.contains('amd-locked')] : [false, false]; })()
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
        if url.isFileURL || isLocal(url) || url.scheme == "about" || url.scheme == "blob" || url.scheme == "data" {
            decisionHandler(.allow)
        } else {
            if action.targetFrame?.isMainFrame ?? true, url.scheme == "http" || url.scheme == "https" {
                NSWorkspace.shared.open(url)
                decisionHandler(.cancel)
            } else {
                decisionHandler(.allow) // sub-frames / resources of the OLV page
            }
        }
    }

    // window.open / target=_blank -> default browser
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        return nil
    }

    // MARK: microphone permission (localhost only)

    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType, decisionHandler: @escaping @MainActor @Sendable (WKPermissionDecision) -> Void) {
        let local = origin.host == "localhost" || origin.host == "127.0.0.1"
        // Camera is denied on purpose: no camera usage description / entitlement in v1.
        let ok = local && type == .microphone
        Log.info("media capture request from \(origin.protocol)://\(origin.host):\(origin.port) type \(type.rawValue) -> \(ok ? "grant" : "deny")")
        decisionHandler(ok ? .grant : .deny)
    }

    private func isLocal(_ url: URL?) -> Bool {
        guard let h = url?.host else { return false }
        return h == "localhost" || h == "127.0.0.1"
    }
    private func isOLV(_ url: URL?) -> Bool { isLocal(url) && url?.port == 12393 }

    // MARK: JS bridge from OLV's page

    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        let o = message.frameInfo.securityOrigin
        guard o.host == "localhost" || o.host == "127.0.0.1" else { return }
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
        case "miniRects":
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
        } else {
            miniRects = []
        }
        updateMouse()
        onChange?()   // AMA-23: mini counts as "away" for calls
    }

    // MARK: AMA-23 calls (page side: amadeus-ui/phone/amadeus-call-app.js)

    private var callAway = false

    /// away = hold back OLV's idle lines (the page also treats its own mini mode as away).
    func setCallPresence(away: Bool) {
        callAway = away
        guard !showingPlaceholder else { return }
        webView.evaluateJavaScript("window.__amdCallPresence && window.__amdCallPresence({away: \(away)})", completionHandler: nil)
    }

    /// Release the held idle line (or a fresh ai-speak-signal) so OLV generates and speaks it.
    /// CALLFIX4: `call` (reason) and `answeredAt` (epoch ms) tag the released signal for the bridge's greeting.
    func callSpeak(fresh: Bool = false, call: String? = nil, answeredAt: Int? = nil) {
        let safe = (call ?? "").filter { $0.isLetter || $0.isNumber || $0 == "_" }
        let info = call == nil ? "null" : "{call: '\(safe)', answered_at: \(answeredAt ?? 0)}"
        webView.evaluateJavaScript("window.__amdCallSpeak ? window.__amdCallSpeak(\(fresh), \(info)) : 'no-script'") { r, e in
            Log.info("calls: speak -> \(r as? String ?? "nil")\(e.map { " err=\($0.localizedDescription)" } ?? "")")
        }
    }

    /// AMA-23 (t308u): drive the incoming-call look on the existing small phone (page: window.__amdCallUi).
    func callUI(_ action: String, borrow: Bool = false) {
        webView.evaluateJavaScript("window.__amdCallUi ? window.__amdCallUi('\(action)', {borrow: \(borrow)}) : 'no-script'") { r, e in
            Log.info("calls: phone ui \(action) -> \(r as? String ?? "nil")\(e.map { " err=\($0.localizedDescription)" } ?? "")")
        }
    }

    /// Bring the companion window up without taking keyboard focus (it shows only the small phone while a call rings).
    func showPhoneOnly() {
        window.orderFrontRegardless()
    }

    func callDrop() {
        webView.evaluateJavaScript("window.__amdCallDrop && window.__amdCallDrop()", completionHandler: nil)
    }

    /// Leave mini mode (MINIFIX: through the page's amadeus.restoreBig(); the restore bar is gone).
    func exitMini() {
        miniGate.cancel()
        pageExitMini()
    }

    private func pageExitMini() {
        webView.evaluateJavaScript("""
        (function(){ if (!document.body || !document.body.classList.contains('amd-mini')) return 0;
          if (window.amadeus && window.amadeus.restoreBig) { window.amadeus.restoreBig(); return 1; }
          if (window.AmadeusPhone && window.AmadeusPhone.mode) { window.AmadeusPhone.mode('large'); return 2; }
          return -1; })()
        """) { r, _ in
            if let n = (r as? NSNumber)?.intValue, n != 0 { Log.info("mini: leave mini -> \(n)") }
        }
    }

    /// LOCK1: switch the page to mini (the small phone) the way the M key does; no-op if already mini.
    /// CALLFIX4: waits until the page has loaded and the login page is gone (MiniGate).
    func enterMini() {
        let a = miniGate.requestMini()
        if a == .none { Log.info("mini: requested; waiting for the page to load and the login to finish"); return }
        perform(a, why: "requested")
    }

    private func pageEnterMini() {
        webView.evaluateJavaScript("""
        (function(){ if (document.body.classList.contains('amd-mini')) return 0;
          if (window.amadeus && window.amadeus.miniToggle) { window.amadeus.miniToggle(); return 1; } return -1; })()
        """) { r, _ in Log.info("lock: enter mini -> \((r as? NSNumber)?.intValue ?? -2)") }
    }

    /// LOCK1: drive the study lock screens in the page (amadeus-ui/phone/amadeus-lock-app.js).
    /// action: card | list | countdown | error | locked | close | end
    func lockUI(_ action: String, _ data: [String: Any] = [:]) {
        guard !showingPlaceholder else { return }
        let json = (try? JSONSerialization.data(withJSONObject: data)).flatMap { String(data: $0, encoding: .utf8) } ?? "{}"
        let safe = action.filter { $0.isLetter }
        webView.evaluateJavaScript("window.__amdLockUi ? window.__amdLockUi('\(safe)', \(json)) : 'no-script'") { r, e in
            if safe != "locked" || e != nil {
                Log.info("lock: page ui \(safe) -> \(r as? String ?? "nil")\(e.map { " err=\($0.localizedDescription)" } ?? "")")
            }
        }
    }

    /// Is the cursor over something the page reported as interactive?
    private func cursorOverMiniRect() -> Bool {
        guard window.isVisible, !miniRects.isEmpty else { return false }
        let pw = window.convertPoint(fromScreen: NSEvent.mouseLocation)
        let p = webView.convert(pw, from: nil)
        let top = webView.isFlipped ? p.y : webView.bounds.height - p.y   // top-left origin like CSS
        let k = max(0.01, webView.pageZoom * webView.magnification)         // points -> CSS px (Retina-independent)
        let css = CGPoint(x: p.x / k, y: top / k)
        return miniRects.contains { $0.contains(css) }
    }

    private func updateMouse() {
        let ignore: Bool
        if clickThrough {
            ignore = true
        } else if miniOn {
            // keep interactive while a button is held after pressing on the phone (dragging it around)
            let held = (NSEvent.pressedMouseButtons & 1) != 0 && !window.ignoresMouseEvents
            ignore = !(held || cursorOverMiniRect())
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

    // MARK: mic (OLV has no native mic API: drive its mic button)

    /// Finds OLV's mic button (tagged by amadeus.js as data-amd-btn="mic"; falls back to the SVG signature).
    private static let micFinder = """
    (function(){
      var b = document.querySelector('button[data-amd-btn="mic"]');
      function sig(x){ var s = x.querySelector('svg'); return s ? s.innerHTML : ''; }
      if (!b) { b = Array.prototype.slice.call(document.querySelectorAll('footer button, button')).find(function(x){
        var s = sig(x); return s.indexOf('M5 3a3') >= 0 || s.indexOf('M9.486') >= 0 || s.indexOf('M13 8c0') >= 0; }); }
      if (!b) return null;
      var on = b.dataset.on ? b.dataset.on === '1' : sig(b).indexOf('M5 3a3') >= 0;
      return { b: b, on: on };
    })()
    """

    /// want: nil = toggle. Calls back with the new state (nil = mic button not found).
    func setMic(_ want: Bool?, completion: ((Bool?) -> Void)? = nil) {
        let w = want.map { $0 ? "true" : "false" } ?? "null"
        let js = """
        (function(want){ var m = \(CompanionController.micFinder); if (!m) return 'none';
          if (want === null || want !== m.on) { m.b.click(); return m.on ? 'off' : 'on'; }
          return m.on ? 'on' : 'off'; })(\(w))
        """
        webView.evaluateJavaScript(js) { [weak self] r, _ in
            MainActor.assumeIsolated {
                let s = r as? String
                let v: Bool? = s == "on" ? true : (s == "off" ? false : nil)
                if s == "none" || s == nil { Log.warn("mic toggle: OLV mic button not found") }
                self?.micLive = v
                self?.onChange?()
                completion?(v)
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { MainActor.assumeIsolated { self?.refreshMicState() } }
            }
        }
    }

    func refreshMicState() {
        guard !showingPlaceholder else { micLive = nil; return }
        let js = "(function(){ var m = \(CompanionController.micFinder); return m ? (m.on ? 'on' : 'off') : 'none'; })()"
        webView.evaluateJavaScript(js) { [weak self] r, _ in
            MainActor.assumeIsolated {
                let s = r as? String
                let v: Bool? = s == "on" ? true : (s == "off" ? false : nil)
                if self?.micLive != v { self?.micLive = v; self?.onChange?() }
            }
        }
    }

    // MARK: proactive idle interval (OLV frontend localStorage)

    /// OLV keeps "AI speaks proactively" in localStorage["proactiveSpeakSettings"] =
    /// {allowProactiveSpeak, idleSecondsToSpeak (default 5), allowButtonTrigger}, read once when React mounts.
    /// A document-start user script writes our value before the app reads it.
    private func idleScriptSource() -> String {
        let secs = Settings.shared.idleIntervalSeconds
        let allow = Settings.shared.proactiveSpeak ? "true" : "false"
        return """
        (function(){ try {
          if (!/^(localhost|127\\.0\\.0\\.1)$/.test(location.hostname) || location.port !== '12393') return;
          var k = 'proactiveSpeakSettings', s = {};
          try { s = JSON.parse(localStorage.getItem(k) || '{}') || {}; } catch (e) { s = {}; }
          if (typeof s.allowButtonTrigger !== 'boolean') s.allowButtonTrigger = false;
          s.allowProactiveSpeak = \(allow);
          s.idleSecondsToSpeak = \(secs);
          localStorage.setItem(k, JSON.stringify(s));
        } catch (e) {} })();
        """
    }

    func installIdleScript() {
        let ucc = webView.configuration.userContentController
        ucc.removeAllUserScripts()
        ucc.addUserScript(WKUserScript(source: idleScriptSource(), injectionTime: .atDocumentStart, forMainFrameOnly: true))
    }

    /// Re-applies after each load and when the setting changes (takes effect on OLV's next mount/reload).
    /// Debug: logs page facts relevant to the runtime test (idle setting, mic button, transparency).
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
        installIdleScript()
        if !showingPlaceholder { webView.evaluateJavaScript(idleScriptSource(), completionHandler: nil) }
    }
}
