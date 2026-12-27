import AppKit
import WebKit
import Carbon.HIToolbox
import ServiceManagement

@MainActor
final class AppController: NSObject, NSApplicationDelegate, WKScriptMessageHandler {
    let settings = Settings.shared
    var companion: CompanionController!
    var status: StatusMenuController!
    var settingsWin: LocalPageWindowController?
    var permsWin: LocalPageWindowController?
    let supervisor = Supervisor()
    let dimmer = Dimmer()
    let calendar = CalendarService()
    let hub = HubClient()
    let call = CallController()   // AMA-23
    let lock = LockController()   // LOCK1 study lock
    let night = NightCalls()      // NIGHT late-night calls

    private var recording: HotkeyAction?
    private var recordMonitor: Any?
    private var hotkeyError: String?
    private var loginError: String?
    private var pushPending = false
    private var refreshTimer: Timer?
    private var permsTimer: Timer?
    private var lookTimer: Timer?

    // MARK: lifecycle

    func applicationDidFinishLaunching(_ n: Notification) {
        let v = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "?"
        let b = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "?"
        Log.info("==== \(Brand.current.name) \(v) (\(b)) launched, pid \(getpid()) ====")
        if let why = AppPaths.current.seed() { Log.error("could not prepare the data folder: \(why)") }
        buildMainMenu()

        companion = CompanionController()
        companion.onChange = { [weak self] in self?.statePush(); self?.call.presenceChanged(); self?.lock.windowChanged(); self?.raiseChrome() }
        companion.onPageCommand = { [weak self] cmd, body in self?.handlePageCommand(cmd, body) }
        companion.onPageLoad = { [weak self] in self?.lock.pageLoaded() }
        companion.clickThrough = settings.startClickThrough
        call.companion = companion
        call.onChange = { [weak self] in self?.statePush() }
        call.lock = lock
        call.start()
        lock.companion = companion
        lock.call = call
        lock.onChange = { [weak self] in self?.statePush() }
        applyLevel()

        dimmer.onChange = { [weak self] in self?.applyLevel(); self?.statePush() }
        status = StatusMenuController(state: { [unowned self] in self.statusMenuState() },
                                      perform: { [weak self] cmd, body in self?.command(cmd, body) })
        // AMA-140: while the menu is open it handles the shortcuts itself, so a hotkey never fires twice.
        // (Hotkey recording has already unregistered them and registers them again when it ends.)
        status.onOpenChange = { [weak self] open in
            guard let self, self.recording == nil else { return }
            if open { HotkeyManager.shared.unregisterAll() } else { HotkeyManager.shared.registerAll() }
        }
        supervisor.onChange = { [weak self] in
            guard let self else { return }
            self.status.setError(self.supervisor.anyError)
            self.statePush()
        }
        calendar.onChange = { [weak self] in self?.statePush() }
        calendar.startExporting()  // AMA-20: ~/Library/Application Support/Amadeus/calendar.json for the core

        HotkeyManager.shared.onFire = { [weak self] a in self?.hotkey(a) }
        HotkeyManager.shared.registerAll()

        supervisor.start()
        companion.start()
        hub.onAction = { [weak self] body in self?.handleHubAction(body) }
        hub.start()
        lock.start()   // LOCK1: polls the root helper every 5 s and reports to the core
        night.call = call
        night.lock = lock
        night.start()  // NIGHT: late-night calls around 00:00
        FocusShortcut.shared.offerOnLaunchIfNeeded()

        if settings.permissionsDone {
            companion.show()
        } else {
            showPermissions()
        }

        refreshTimer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { _ in
            MainActor.assumeIsolated { self.companion.refreshMicState() }
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationWillTerminate(_ n: Notification) {
        Log.info("terminating: stopping owned children (attached units are left running)")
        HotkeyManager.shared.unregisterAll()
        hub.stop()
        supervisor.shutdown()
        Log.info("bye")
        Log.app.sync()
        Log.startAll.sync()
    }

    // Reopen (e.g. `open -a Amadeus` again) shows the companion.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        companion.show(); return true
    }

    // MARK: debug URL hooks (testing only; ignored unless `defaults write com.kimi.amadeus debugHooks -bool true`)
    //   amadeus://menu | amadeus://probe | amadeus://perm | amadeus://miniProbe | amadeus://miniToggle | amadeus://callSim | amadeus://callTest | amadeus://<ui command>?on=1&level=40&section=2&seconds=60&unit=core

    func application(_ application: NSApplication, open urls: [URL]) {
        for url in urls where url.scheme == Brand.current.urlScheme { debugHook(url) }
    }

    private func debugHook(_ url: URL) {
        guard UserDefaults.standard.bool(forKey: "debugHooks") else { Log.warn("debug hook ignored (debugHooks off): \(url.absoluteString)"); return }
        let cmd = url.host ?? ""
        var body: [String: Any] = [:]
        for q in URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? [] {
            guard let v = q.value else { continue }
            switch q.name {
            case "on": body["on"] = (v == "1" || v == "true")
            case "section": body["section"] = Int(v)
            case "level", "seconds": body[q.name] = Double(v)
            default: body[q.name] = v
            }
        }
        Log.info("debug hook: \(cmd) \(body)")
        switch cmd {
        case "menu": status.toggle()
        case "probe": companion.debugProbe(); companion.miniDebug { _ in }
        case "miniProbe": companion.miniDebug { _ in }
        case "miniToggle": // same as pressing M in the page
            // (if the login screen is up, ESC skips it first, as the page itself offers)
            companion.webView.evaluateJavaScript("""
            (function(){ var L = document.body.classList.contains('amd-locked');
              if (L) window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
              setTimeout(function(){ window.dispatchEvent(new KeyboardEvent('keydown',{key:'m'})); }, L ? 1800 : 0); return 1; })()
            """, completionHandler: nil)
        case "callSim": call.proactiveSuppressed(pageMini: false)   // as if the page held back an idle line
        case "perm": Log.info("debug: mic=\(Permissions.mic) ax=\(AXIsProcessTrusted()) cal=\(calendar.status) permissionsDone=\(settings.permissionsDone)")
        case "quit": break // use osascript quit
        default: command(cmd, body)
        }
    }

    // MARK: main menu (invisible for an LSUIElement app, but provides ⌘C/⌘V/⌘, etc. when active)

    private func buildMainMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem(); main.addItem(appItem)
        let app = NSMenu(title: Brand.current.name)
        app.addItem(withTitle: "Settings…", action: #selector(menuSettings), keyEquivalent: ",").target = self
        let logs = app.addItem(withTitle: "Show Logs", action: #selector(menuLogs), keyEquivalent: "l")
        logs.keyEquivalentModifierMask = [.command, .option]; logs.target = self
        app.addItem(withTitle: "Export Diagnostics…", action: #selector(menuDiagnostics), keyEquivalent: "").target = self
        app.addItem(.separator())
        app.addItem(withTitle: "Quit \(Brand.current.name)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = app

        let editItem = NSMenuItem(); main.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit

        let viewItem = NSMenuItem(); main.addItem(viewItem)
        let view = NSMenu(title: "View")
        view.addItem(withTitle: "Reload Companion", action: #selector(menuReload), keyEquivalent: "r").target = self
        viewItem.submenu = view

        let winItem = NSMenuItem(); main.addItem(winItem)
        let win = NSMenu(title: "Window")
        win.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        win.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        winItem.submenu = win
        NSApp.mainMenu = main
    }

    @objc private func menuSettings() { showSettings() }
    @objc private func menuLogs() { showLogs() }
    @objc private func menuDiagnostics() { Diagnostics.export() }
    @objc private func menuReload() { companion.reload() }

    // MARK: state

    func statePush() {
        guard !pushPending else { return }
        pushPending = true
        DispatchQueue.main.async {
            MainActor.assumeIsolated {
                self.pushPending = false
                let s = self.state()
                if let w = self.settingsWin, w.isVisible { w.push(s) }
                if let w = self.permsWin, w.isVisible { w.push(s) }
            }
        }
    }

    private func statusMenuState() -> StatusMenuState {
        StatusMenuState(core: supervisor.core.state, micLive: companion.micLive,
                        windowShown: companion.isVisible && !(companion.miniOn || companion.widget.on),
                        muteKey: settings.hotkey(.mute), showHideKey: settings.hotkey(.showHide))
    }

    func state() -> [String: Any] {
        var hk: [String: Any] = [:]
        for a in HotkeyAction.allCases {
            if let b = settings.hotkey(a) { hk[a.rawValue] = ["keys": b.chips, "short": b.short] }
            else { hk[a.rawValue] = ["keys": [], "short": ""] }
        }
        let failed = HotkeyManager.shared.failed
        var hkErr = hotkeyError
        if hkErr == nil && !failed.isEmpty {
            hkErr = "Could not register: " + failed.map { settings.hotkey($0)?.short ?? $0.rawValue }.joined(separator: ", ") + " (in use elsewhere?)"
        }
        let login = SMAppService.mainApp.status
        let loginText: String
        switch login {
        case .enabled: loginText = "enabled"
        case .requiresApproval: loginText = "needs approval"
        case .notFound: loginText = "not found"
        case .notRegistered: loginText = "off"
        @unknown default: loginText = "?"
        }
        let micKnown = companion.micLive != nil
        return [
            "version": Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "1.0.0",
            "build": Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "",
            "bundleId": Bundle.main.bundleIdentifier ?? Brand.current.bundleID,
            "logDir": (Brand.current.logDir() as NSString).abbreviatingWithTildeInPath,
            "services": supervisor.units.map { $0.json() },
            "mic": ["live": companion.micLive ?? false, "known": micKnown],
            "dim": ["on": dimmer.isOn, "level": dimmer.isOn ? dimmer.level : settings.dimLevel],
            "clickThrough": companion.clickThrough,
            "onTop": settings.alwaysOnTop,
            "visible": companion.isVisible,
            "mini": companion.miniOn || companion.widget.on,   // MINIFIX: the menu's SHOW / HIDE row reads RESTORE WINDOW in mini
            "devMode": settings.devMode,
            "idleSeconds": settings.idleIntervalSeconds,
            "proactive": settings.proactiveSpeak,
            "startClickThrough": settings.startClickThrough,
            "launchAtLogin": ["on": login == .enabled || login == .requiresApproval, "status": loginError ?? loginText],
            "hotkeys": hk,
            "recording": recording?.rawValue ?? NSNull(),
            "hotkeyError": hkErr ?? NSNull(),
            "calendar": calendar.json(),
            "calls": call.json(),
            "locks": lock.json(),
            "timezone": TimeZoneSetting.json(),
            "perms": ["mic": Permissions.mic, "ax": Permissions.accessibility, "cal": calendar.status],
        ]
    }

    /// MINIFIX: show / hide hotkey and status menu row. Visible in mini: back to the big window (the restore bar is
    /// gone). Otherwise show / hide as before.
    private func showHideOrRestore() {
        if companion.isVisible && (companion.miniOn || companion.widget.on) { companion.restoreBigWindow() } else { companion.toggleVisible() }
    }

    // MARK: JS -> native

    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        // only our bundled pages (file://) talk to this handler
        guard message.frameInfo.request.url?.isFileURL == true || message.frameInfo.securityOrigin.protocol == "file" else { return }
        guard let body = message.body as? [String: Any], let cmd = body["cmd"] as? String else { return }
        let wv = message.webView
        if cmd == "ready" {
            if let w = settingsWin, wv === w.webView { w.loaded = true; w.syncLook() }
            if let w = permsWin, wv === w.webView { w.loaded = true }
            statePush()
            return
        }
        if cmd == "closeWindow" || cmd == "minimize" {
            for w in [settingsWin, permsWin].compactMap({ $0 }) where wv === w.webView {
                if cmd == "minimize" { w.window.miniaturize(nil) } else {
                    if w === settingsWin { settingsClosed() }
                    if w === permsWin { permsTimer?.invalidate(); if !settings.permissionsDone && Permissions.mic == "granted" { settings.permissionsDone = true; companion.show() } }
                    w.close()
                }
            }
            return
        }
        command(cmd, body)
    }

    private func flag(_ body: [String: Any], _ current: Bool) -> Bool {
        if let b = body["on"] as? Bool { return b }
        return !current
    }

    func command(_ cmd: String, _ body: [String: Any]) {
        switch cmd {
        case "restart": if let u = body["unit"] as? String { supervisor.restart(u) }
        case "log": if let u = body["unit"] as? String { openLog(u) }
        case "supervise":
            if let u = body["unit"] as? String { supervisor.setSupervise(u, flag(body, settings.supervise(u))) }
        case "mic":
            if let on = body["on"] as? Bool { companion.setMic(on) } else { companion.setMic(nil) }
        case "talk": companion.setMic(nil)
        case "dim":
            if let l = body["level"] as? Double { dimmer.set(level: Int(l)) }
            else if let on = body["on"] as? Bool { dimmer.set(level: on ? settings.dimLevel : 0) }
            else { dimmer.toggle() }
        case "clickThrough": companion.clickThrough = flag(body, companion.clickThrough)
        case "onTop": settings.alwaysOnTop = flag(body, settings.alwaysOnTop); applyLevel()
        case "showHide":
            if let on = body["on"] as? Bool { on ? companion.show() : companion.hide() } else { showHideOrRestore() }
        case "settings": showSettings(section: body["section"] as? Int)
        case "showLogs": showLogs()
        case "revealLogs": showLogs()
        case "quit": NSApp.terminate(nil)
        case "reload": companion.reload()
        case "inspectorHint": inspectorHint()
        case "devMode":
            settings.devMode = flag(body, settings.devMode)
            companion.applyMode(dev: settings.devMode)
            applyLevel()
            Log.info("dev mode = \(settings.devMode)")
        case "idle":
            if let s = body["seconds"] as? Double {
                settings.idleIntervalSeconds = Int(s)
                companion.applyIdleNow()
                Log.info("idle interval = \(settings.idleIntervalSeconds) s")
            }
        case "proactive":
            settings.proactiveSpeak = flag(body, settings.proactiveSpeak)
            companion.applyIdleNow()
        case "startClickThrough": settings.startClickThrough = flag(body, settings.startClickThrough)
        case "launchAtLogin": setLaunchAtLogin(flag(body, SMAppService.mainApp.status == .enabled))
        case "hotkeyRecord":
            if let a = (body["action"] as? String).flatMap(HotkeyAction.init(rawValue:)) { startRecording(a) }
        case "hotkeyCancel": cancelRecording()
        case "hotkeyClear":
            if let a = (body["action"] as? String).flatMap(HotkeyAction.init(rawValue:)) {
                settings.setHotkey(a, nil); HotkeyManager.shared.registerAll(); Log.info("hotkey \(a.rawValue) cleared")
            }
        case "calRequest": calendar.request()
        case "calRefresh": break
        case "calOpenSettings": Permissions.openPane("Privacy_Calendars")
        case "calToggle": if let id = body["id"] as? String { calendar.toggle(id) }
        // AMA-23 calls
        case "callsEnabled": settings.callsEnabled = flag(body, settings.callsEnabled); Log.info("calls enabled = \(settings.callsEnabled)")
        case "callWhen":
            if let w = body["which"] as? String { settings.setCallWhen(w, !settings.callWhen(w)); Log.info("calls: ring when \(w) = \(settings.callWhen(w))") }
        case "callCooldown":
            if let m = body["minutes"] as? NSNumber { settings.callCooldownMinutes = m.intValue; Log.info("calls: cooldown = \(settings.callCooldownMinutes) min") }
        case "ringSet": if let id = body["id"] as? String { call.setRingtone(id) }
        case "ringStep": call.stepRingtone(by: (body["by"] as? NSNumber)?.intValue ?? 1)
        case "ringPreview": call.togglePreview()
        case "ringChoose": call.chooseFile(above: settingsWin?.window)
        case "ringReveal": call.revealFolder()
        case "callTest": call.testCall()
        // LOCK1
        case "proposeLocks":
            settings.proposeLocks = flag(body, settings.proposeLocks)
            Log.info("lock: propose locks = \(settings.proposeLocks)")
            lock.settingsChanged()
        case "sleepLock":   // LOCK3: Settings ▸ SLEEP LOCK (read-only while a lock runs)
            lock.toggleSleepRule()
        case "lateNightCalls":   // NIGHT
            settings.lateNightCalls = flag(body, settings.lateNightCalls)
            Log.info("night: late-night calls = \(settings.lateNightCalls)")
            statePush()
        case "tzSet": if let id = body["id"] as? String { TimeZoneSetting.set(id) }   // TIMEZONE: the core re-reads its config live
        case "tzStep": TimeZoneSetting.step(by: (body["by"] as? NSNumber)?.intValue ?? 1)
        case "exportDiagnostics": Diagnostics.export()   // BETA-PACK
        case "permissions": showPermissions()
        case "permMic": Permissions.requestMic { [weak self] in self?.statePush() }
        case "permAx": Permissions.requestAccessibility()
        case "permCal":
            if calendar.status == "denied" || calendar.status == "restricted" { Permissions.openPane("Privacy_Calendars") } else { calendar.request() }
        case "permContinue":
            guard Permissions.mic == "granted" else { break }
            settings.permissionsDone = true
            permsTimer?.invalidate()
            permsWin?.close()
            companion.show()
        default:
            Log.warn("unknown UI command \(cmd)")
        }
        statePush()
    }

    /// Hooks posted by the companion page via window.webkit.messageHandlers.amadeus.
    private func handlePageCommand(_ cmd: String, _ body: [String: Any]) {
        switch cmd {
        case "clickThrough": companion.clickThrough = flag(body, companion.clickThrough)
        case "dim":
            if var l = body["level"] as? Double { if l <= 1 { l *= 100 }; dimmer.set(level: Int(l)) }
            else if let on = body["on"] as? Bool { dimmer.set(level: on ? settings.dimLevel : 0) }
            else { dimmer.toggle() }
        case "mute":
            // {"on": true} = mute the mic, {"on": false} = unmute, no "on" = toggle
            if let on = body["on"] as? Bool { companion.setMic(!on) } else { companion.setMic(nil) }
        case "callAnswer": call.answer()     // AMA-23: the small phone's lid was opened while a call was on screen
        case "callDecline": if call.phase == .missed { call.dismiss() } else { call.decline() }   // AMA-23: Esc
        case "proactiveSuppressed":   // AMA-23: the page held back an idle line because she is away
            call.proactiveSuppressed(pageMini: body["mini"] as? Bool ?? false)
        case "lockKey":   // LOCK1: CANCEL / OK / LIST on the study lock card
            if let k = body["key"] as? String { lock.pageKey(k) }
        default: break
        }
        statePush()
    }

    // MARK: actions

    private func hotkey(_ a: HotkeyAction) {
        Log.info("hotkey \(a.rawValue)")
        switch a {
        case .showHide: showHideOrRestore()
        case .mute, .talk: companion.setMic(nil)   // v1: push-to-talk toggles (Carbon gives no key-up here)
        case .dim: dimmer.toggle()
        case .clickThrough: companion.clickThrough.toggle()
        case .sizeUp: companion.scale(by: 1.1)
        case .sizeDown: companion.scale(by: 1 / 1.1)
        case .sizeReset: companion.resetSize()
        }
        statePush()
    }

    private func applyLevel() {
        companion.applyLevel(onTop: settings.alwaysOnTop, dimOn: dimmer.isOn)
        raiseChrome()
    }

    /// Settings and Permissions must stay above the companion, even when it is always-on-top or above the dim overlay.
    private func raiseChrome() {
        let level = companion.window.level
        settingsWin?.raise(above: level)
        permsWin?.raise(above: level)
    }

    private func handleHubAction(_ body: [String: Any]) {
        let kind = body["type"] as? String ?? ""
        // LOCK1: study lock hints from the core (core/lock.py); never replayed
        if kind == "lock_card" { lock.openCard(reason: body["reason"] as? String ?? "user", show: body["show"] as? String); return }
        if kind == "lock_voice_confirm" { lock.voiceConfirm(seconds: (body["seconds"] as? NSNumber)?.intValue ?? 5); return }
        if kind == "lock_voice_cancel" { lock.voiceCancel(); return }
        if kind == "idle_held" { call.proactiveSuppressed(pageMini: false); return }
        if kind == "study" {
            if body["replay"] as? Bool == true { return }
            FocusShortcut.shared.offerIfMissing(reason: (body["op"] as? String) ?? "study")
            return
        }
        guard kind == "window_self" else { return }
        if body["replay"] as? Bool == true { return }
        let op = (body["op"] as? String) ?? ""
        let scale: CGFloat?
        if let d = body["scale"] as? Double { scale = CGFloat(d) }
        else if let i = body["scale"] as? Int { scale = CGFloat(i) }
        else { scale = nil }
        let w: CGFloat?
        if let d = body["w"] as? Double { w = CGFloat(d) }
        else if let i = body["w"] as? Int { w = CGFloat(i) }
        else { w = nil }
        let h: CGFloat?
        if let d = body["h"] as? Double { h = CGFloat(d) }
        else if let i = body["h"] as? Int { h = CGFloat(i) }
        else { h = nil }
        let anchor = (body["anchor"] as? String) ?? "center"
        Log.info("hub window_self op=\(op) scale=\(scale.map { "\($0)" } ?? "-")")
        companion.applyWindowSelf(op: op, scale: scale, w: w, h: h, anchor: anchor)
    }

    func showSettings(section: Int? = nil) {
        if settingsWin == nil {
            settingsWin = LocalPageWindowController(page: "settings.html", size: NSSize(width: 900, height: 640), plainSize: NSSize(width: 760, height: 580),
                                                    look: settingsLook(), autosave: "AmadeusSettings", handler: self)
            settingsWin?.onClose = { [weak self] in self?.settingsClosed() }
        }
        settingsWin?.setLook(settingsLook())
        raiseChrome()
        lookTimer?.invalidate()
        lookTimer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.checkSettingsLook() }
        }
        settingsWin?.show()
        if let s = section { settingsWin?.js("window.amadeusSection && window.amadeusSection(\(s))") }
        statePush()
    }

    /// Retro while a plugin interface is in use, whichever plugin it is. Read from disk: the core may be down.
    private func settingsLook() -> PageLook {
        AppPaths.pluginShellInUse(file: AppPaths.current.uiShellFile) ? .retro : .plain
    }

    /// Once a second while Settings is open (the core replaces the file, so a watch on it would go stale).
    private func checkSettingsLook() {
        guard let w = settingsWin, w.isVisible || w.window.isMiniaturized else { return }
        let look = settingsLook()
        // the style of a window in the Dock is left alone until it is back
        guard look != w.look, !w.window.isMiniaturized else { return }
        Log.info("settings: look = \(look.rawValue)")
        w.setLook(look)
        raiseChrome()
    }

    private func settingsClosed() {
        lookTimer?.invalidate(); lookTimer = nil
        cancelRecording()
        call.stopPreview()
    }

    func showPermissions() {
        if permsWin == nil {
            permsWin = LocalPageWindowController(page: "permissions.html", size: NSSize(width: 720, height: 560), autosave: "AmadeusPermissions", handler: self)
        }
        raiseChrome()
        permsWin?.show()
        permsTimer?.invalidate()
        permsTimer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { _ in
            MainActor.assumeIsolated { self.statePush() }   // Accessibility has no change notification
        }
        statePush()
    }

    func showLogs() {
        try? FileManager.default.createDirectory(at: RotatingLog.directory, withIntermediateDirectories: true)
        NSWorkspace.shared.activateFileViewerSelecting([Log.app.url])
    }

    private func openLog(_ unit: String) {
        let url = supervisor.logURL(for: unit)
        if FileManager.default.fileExists(atPath: url.path) {
            NSWorkspace.shared.open(url)
        } else {
            NSWorkspace.shared.activateFileViewerSelecting([url.deletingLastPathComponent()])
        }
    }

    private func inspectorHint() {
        NSApp.activate(ignoringOtherApps: true)
        let a = NSAlert()
        a.messageText = "Web Inspector"
        a.informativeText = "The companion web view is inspectable.\n\nSafari ▸ Settings ▸ Advanced ▸ “Show features for web developers”, then Develop ▸ (this Mac) ▸ \(Brand.current.name) ▸ localhost.\n\nThe settings page is inspectable too."
        a.runModal()
    }

    private func setLaunchAtLogin(_ on: Bool) {
        do {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
            Log.info("launch at login = \(on) -> status \(SMAppService.mainApp.status.rawValue)")
            if SMAppService.mainApp.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
        } catch {
            Log.error("launch at login \(on) failed: \(error.localizedDescription)")
            loginError = "failed: \(error.localizedDescription)"
            return
        }
        loginError = nil
    }

    // MARK: hotkey recording (native capture so the combo is a real virtual key code)

    private func startRecording(_ a: HotkeyAction) {
        cancelRecording()
        recording = a
        hotkeyError = nil
        HotkeyManager.shared.unregisterAll()   // so the current combos reach the recorder
        recordMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] e in
            guard let self, let a = self.recording else { return e }
            if Int(e.keyCode) == kVK_Escape { self.cancelRecording(); self.statePush(); return nil }
            let mods = HotkeyManager.carbonMods(e.modifierFlags)
            if mods & UInt32(controlKey | optionKey | cmdKey) == 0 {
                self.hotkeyError = "Needs at least one of ⌃ ⌥ ⌘ (ESC cancels)."
                self.statePush(); return nil
            }
            let b = HotkeyBinding(keyCode: UInt32(e.keyCode), mods: mods)
            for other in HotkeyAction.allCases where other != a && self.settings.hotkey(other) == b {
                self.settings.setHotkey(other, nil)
                self.hotkeyError = "\(b.short) moved here from \(other.rawValue)."
            }
            self.settings.setHotkey(a, b)
            Log.info("hotkey \(a.rawValue) = \(b.short)")
            self.finishRecording()
            return nil
        }
        statePush()
    }

    private func finishRecording() {
        if let m = recordMonitor { NSEvent.removeMonitor(m); recordMonitor = nil }
        recording = nil
        HotkeyManager.shared.registerAll()
        statePush()
    }

    private func cancelRecording() {
        guard recording != nil || recordMonitor != nil else { return }
        finishRecording()
    }
}
