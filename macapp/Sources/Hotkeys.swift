import AppKit
import Carbon.HIToolbox

/// Global hotkeys via Carbon RegisterEventHotKey (no Accessibility permission needed).
@MainActor
final class HotkeyManager {
    static let shared = HotkeyManager()

    var onFire: ((HotkeyAction) -> Void)?
    /// Actions whose combo failed to register (taken by another app / the system).
    private(set) var failed: [HotkeyAction] = []

    private var refs: [HotkeyAction: EventHotKeyRef] = [:]
    private var handlerInstalled = false
    private static let signature: OSType = 0x414D4453 // 'AMDS'

    private init() {}

    func installHandler() {
        guard !handlerInstalled else { return }
        handlerInstalled = true
        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let status = InstallEventHandler(GetApplicationEventTarget(), { _, event, _ -> OSStatus in
            guard let event else { return OSStatus(eventNotHandledErr) }
            var hk = EventHotKeyID()
            let err = GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID),
                                        nil, MemoryLayout<EventHotKeyID>.size, nil, &hk)
            guard err == noErr, hk.signature == HotkeyManager.signature else { return OSStatus(eventNotHandledErr) }
            let id = hk.id
            DispatchQueue.main.async {
                MainActor.assumeIsolated { HotkeyManager.shared.fire(id) }
            }
            return noErr
        }, 1, &spec, nil, nil)
        if status != noErr { Log.error("InstallEventHandler failed: \(status)") }
    }

    private func fire(_ id: UInt32) {
        guard let a = HotkeyAction.from(carbonID: id) else { return }
        onFire?(a)
    }

    func unregisterAll() {
        for (_, ref) in refs { UnregisterEventHotKey(ref) }
        refs.removeAll()
    }

    /// (Re)register every binding from Settings.
    func registerAll() {
        installHandler()
        unregisterAll()
        failed = []
        for a in HotkeyAction.allCases {
            guard let b = Settings.shared.hotkey(a) else { continue }
            var ref: EventHotKeyRef?
            let id = EventHotKeyID(signature: HotkeyManager.signature, id: a.carbonID)
            let st = RegisterEventHotKey(b.keyCode, b.mods, id, GetApplicationEventTarget(), 0, &ref)
            if st == noErr, let ref {
                refs[a] = ref
            } else {
                failed.append(a)
                Log.warn("hotkey \(a.rawValue) (\(b.short)) failed to register: \(st)")
            }
        }
        Log.info("hotkey registered: \(refs.count) ok, \(failed.count) failed (\(refs.keys.map { $0.rawValue }.sorted().joined(separator: ",")))")
    }

    /// Converts AppKit modifier flags to the Carbon mask.
    static func carbonMods(_ f: NSEvent.ModifierFlags) -> UInt32 {
        var m: UInt32 = 0
        if f.contains(.control) { m |= UInt32(controlKey) }
        if f.contains(.option) { m |= UInt32(optionKey) }
        if f.contains(.command) { m |= UInt32(cmdKey) }
        if f.contains(.shift) { m |= UInt32(shiftKey) }
        return m
    }
}
