import AppKit

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = AppController()
    app.delegate = delegate
    app.setActivationPolicy(.accessory)   // LSUIElement: no Dock icon
    withExtendedLifetime(delegate) { app.run() }
}
