// SELECT-ASK: drag a box on the screen, get it as a PNG. One short-lived process per call; prints one JSON object.
//
//   regionselect --out FILE.png [--timeout-ms N]          crosshair overlay on every screen; Esc cancels
//   regionselect --out FILE.png --rect x,y,w,h            no overlay: that screen rectangle (points, top-left origin)
//   regionselect --out FILE.png --image SOURCE            no overlay: an existing picture, written as PNG
//
// {"ok":true,"status":"captured","path","rect","width","height","screen_recording"}
// {"ok":true,"status":"cancelled","reason":"esc|small|timeout"}
// {"ok":false,"error"}
//
// Built on first use by core/select_ask.py (swiftc). The overlay never activates this process, so the app in front stays
// in front.

import AppKit
import Foundation
import ImageIO

let argv = Array(CommandLine.arguments.dropFirst())
let minSide = 10.0

func opt(_ name: String) -> String? {
    guard let i = argv.firstIndex(of: name), i + 1 < argv.count else { return nil }
    return argv[i + 1]
}

func emit(_ d: [String: Any]) -> Never {
    let data = (try? JSONSerialization.data(withJSONObject: d)) ?? Data("{\"ok\":false,\"error\":\"json\"}".utf8)
    FileHandle.standardOutput.write(data)
    exit(0)
}

func fail(_ why: String) -> Never { emit(["ok": false, "error": why]) }
func cancelled(_ reason: String) -> Never { emit(["ok": true, "status": "cancelled", "reason": reason]) }

guard let out = opt("--out") else { fail("usage: --out FILE.png [--rect x,y,w,h | --image SOURCE | --timeout-ms N]") }
let outURL = URL(fileURLWithPath: out)

func image(at url: URL) -> CGImage? {
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
    return CGImageSourceCreateImageAtIndex(src, 0, nil)
}

/// `r`: global screen points, origin at the top left of the primary screen (as in screencapture -R).
func capture(_ r: CGRect) -> Never {
    if r.width < minSide || r.height < minSide { cancelled("small") }
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    p.arguments = ["-x", "-t", "png", "-R\(Int(r.minX)),\(Int(r.minY)),\(Int(r.width)),\(Int(r.height))", out]
    p.standardOutput = FileHandle.nullDevice
    p.standardError = FileHandle.nullDevice
    do { try p.run() } catch { fail("screencapture did not start") }
    p.waitUntilExit()
    guard let img = image(at: outURL) else { fail("capture failed") }
    emit(["ok": true, "status": "captured", "path": out, "width": img.width, "height": img.height,
          "rect": [Int(r.minX), Int(r.minY), Int(r.width), Int(r.height)],
          "screen_recording": CGPreflightScreenCaptureAccess()])
}

if let source = opt("--image") {
    guard let img = image(at: URL(fileURLWithPath: source)) else { fail("not a readable image") }
    guard let dst = CGImageDestinationCreateWithURL(outURL as CFURL, "public.png" as CFString, 1, nil)
    else { fail("cannot write the picture") }
    CGImageDestinationAddImage(dst, img, nil)
    guard CGImageDestinationFinalize(dst) else { fail("cannot write the picture") }
    emit(["ok": true, "status": "captured", "path": out, "width": img.width, "height": img.height])
}

if let text = opt("--rect") {
    let v = text.split(separator: ",").compactMap { Double($0) }
    guard v.count == 4, v.allSatisfy({ $0.isFinite && abs($0) < 100_000 }) else { fail("--rect needs x,y,w,h") }
    capture(CGRect(x: v[0], y: v[1], width: v[2], height: v[3]))
}

// --- interactive overlay -------------------------------------------------------------------------------------------

final class OverlayPanel: NSPanel {
    override var canBecomeKey: Bool { true }
}

@MainActor
final class SelectView: NSView {
    static let border = NSColor(srgbRed: 0xC2 / 255, green: 0x59 / 255, blue: 0x3F / 255, alpha: 1)
    var start: NSPoint?
    var end: NSPoint?
    var mouse: NSPoint?
    var done: ((CGRect) -> Void)?

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func resetCursorRects() { addCursorRect(bounds, cursor: .crosshair) }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.activeAlways, .mouseMoved, .mouseEnteredAndExited],
                                       owner: self))
    }

    var selection: NSRect? {
        guard let a = start, let b = end else { return nil }
        return NSRect(x: min(a.x, b.x), y: min(a.y, b.y), width: abs(a.x - b.x), height: abs(a.y - b.y))
            .intersection(bounds)
    }

    override func draw(_ dirty: NSRect) {
        NSColor.black.withAlphaComponent(0.22).setFill()
        bounds.fill()
        SelectView.border.set()
        if let s = selection, !s.isEmpty {
            NSColor.clear.setFill()
            s.fill(using: .copy)
            let p = NSBezierPath(rect: s.insetBy(dx: -0.75, dy: -0.75))
            p.lineWidth = 1.5
            p.stroke()
        } else if let m = mouse {   // the system may keep another app's cursor shape: draw the crosshair too
            NSRect(x: m.x - 12, y: m.y - 0.5, width: 24, height: 1).fill()
            NSRect(x: m.x - 0.5, y: m.y - 12, width: 1, height: 24).fill()
        }
    }

    private func at(_ e: NSEvent) -> NSPoint { convert(e.locationInWindow, from: nil) }
    override func mouseEntered(with e: NSEvent) { NSCursor.crosshair.set() }
    override func mouseMoved(with e: NSEvent) { NSCursor.crosshair.set(); mouse = at(e); needsDisplay = true }
    override func mouseExited(with e: NSEvent) { mouse = nil; needsDisplay = true }
    override func mouseDown(with e: NSEvent) { start = at(e); end = start; needsDisplay = true }
    override func mouseDragged(with e: NSEvent) { end = at(e); needsDisplay = true }
    override func mouseUp(with e: NSEvent) {
        guard start != nil else { return }
        end = at(e)
        done?(selection ?? .zero)
    }
    override func keyDown(with e: NSEvent) { if e.keyCode == 53 { cancelled("esc") } }
    override func cancelOperation(_ sender: Any?) { cancelled("esc") }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    guard let primary = NSScreen.screens.first else { fail("no screen") }
    let top = primary.frame.maxY
    var panels: [OverlayPanel] = []
    for screen in NSScreen.screens {
        let f = screen.frame
        let panel = OverlayPanel(contentRect: f, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered,
                                 defer: false)
        panel.level = .screenSaver
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.hidesOnDeactivate = false
        panel.animationBehavior = .none
        let view = SelectView(frame: NSRect(origin: .zero, size: f.size))
        view.done = { r in
            for p in panels { p.orderOut(nil) }
            let global = CGRect(x: f.minX + r.minX, y: top - f.maxY + r.minY, width: r.width, height: r.height)
            // the overlay must be off the screen before the picture is taken
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { capture(global.integral) }
        }
        panel.contentView = view
        panel.setFrame(f, display: true)
        panels.append(panel)
    }
    for p in panels { p.orderFrontRegardless() }
    let mouse = NSEvent.mouseLocation
    let active = panels.first { $0.frame.contains(mouse) } ?? panels[0]
    active.makeKey()
    active.makeFirstResponder(active.contentView)
    NSCursor.crosshair.set()
    // Esc also works when another app kept the keyboard
    let keys = Timer(timeInterval: 0.03, repeats: true) { _ in
        if CGEventSource.keyState(.combinedSessionState, key: 53) { cancelled("esc") }
    }
    RunLoop.main.add(keys, forMode: .common)
    let limit = Double(opt("--timeout-ms") ?? "") ?? 50_000
    let stop = Timer(timeInterval: max(100, limit) / 1000, repeats: false) { _ in cancelled("timeout") }
    RunLoop.main.add(stop, forMode: .common)
    app.run()
}
