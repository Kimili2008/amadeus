import AppKit

/// The page asks for the whole window to become a small widget that floats on the desktop, and back:
///   {"type":"compact","on":true,"w":210,"h":415,"x":300,"y":400,"hit":[{"x","y","w","h"}, ...]}
///       w, h = the size of the widget; x, y = where its centre is in the page now;
///       hit  = the parts of the widget that take clicks (from its top left corner). None = all of it.
///   {"type":"orbMove","phase":"start"|"move"|"end","dx","dy"}   the widget is dragged (screen distances)
///   {"type":"compact","on":false}
/// The page draws the widget at that place first (`morph` seconds); then the window shrinks around it.
@MainActor
final class CompactWidget {
    static let level = NSWindow.Level.statusBar
    static let behavior: NSWindow.CollectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
    static let morph: TimeInterval = 0.45
    static let sizes: ClosedRange<CGFloat> = 80...800

    private let window: NSWindow
    /// Asked for. `small`: the window has the widget's size.
    private(set) var on = false
    private(set) var small = false
    private(set) var hit: [CGRect] = []
    /// Asked for, shrunk, or back: the owner sets the frame style and the level of the window from `on` and `small`.
    var onChange: (() -> Void)?

    private var fullFrame = NSRect.zero
    private var fullMinSize = NSSize.zero
    private var startOrigin = NSPoint.zero   // of the small window, before it was dragged
    private var dragOrigin: NSPoint?
    private var generation = 0               // a newer request cancels a shrink that still waits

    init(window: NSWindow) { self.window = window }

    private static func number(_ body: [String: Any], _ key: String) -> CGFloat? {
        guard let v = (body[key] as? NSNumber).map({ CGFloat(truncating: $0) }), v.isFinite else { return nil }
        return v
    }

    func enter(_ body: [String: Any]) {
        guard !on else { return }
        guard let w = Self.number(body, "w"), let h = Self.number(body, "h"),
              Self.sizes.contains(w), Self.sizes.contains(h) else {
            Log.info("compact: refused (a bad size)"); return
        }
        on = true
        generation += 1
        let mine = generation
        let f = window.frame
        fullFrame = f
        hit = (body["hit"] as? [[String: Any]] ?? []).compactMap { d in
            guard let x = Self.number(d, "x"), let y = Self.number(d, "y"), let w = Self.number(d, "w"), let h = Self.number(d, "h") else { return nil }
            return CGRect(x: x, y: y, width: w, height: h)
        }
        let centre = NSPoint(x: f.minX + (Self.number(body, "x") ?? f.width / 2), y: f.maxY - (Self.number(body, "y") ?? f.height / 2))
        onChange?()
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.morph) { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.on, self.generation == mine else { return }
                self.shrink(to: NSSize(width: w, height: h), around: centre)
            }
        }
    }

    private func shrink(to size: NSSize, around c: NSPoint) {
        small = true
        dragOrigin = nil
        fullMinSize = window.minSize
        window.minSize = size
        let frame = Self.clamp(NSRect(x: c.x - size.width / 2, y: c.y - size.height / 2, width: size.width, height: size.height), near: c)
        window.setFrame(frame, display: true)
        startOrigin = window.frame.origin
        window.invalidateShadow()
        Log.info("compact: on, \(Int(size.width))x\(Int(size.height)) at (\(Int(frame.minX)),\(Int(frame.minY)))")
        onChange?()
    }

    func exit() {
        guard on else { return }
        on = false
        generation += 1
        hit = []
        dragOrigin = nil
        guard small else { onChange?(); return }   // the window had not shrunk yet
        small = false
        let now = window.frame
        let dx = now.minX - startOrigin.x, dy = now.minY - startOrigin.y
        window.minSize = fullMinSize
        // it comes back where the widget was left, but always whole on that screen
        let back = dx == 0 && dy == 0 ? fullFrame
            : Self.clamp(fullFrame.offsetBy(dx: dx, dy: dy), near: NSPoint(x: now.midX, y: now.midY))
        window.setFrame(back, display: true)
        window.invalidateShadow()
        Log.info("compact: off, \(Int(back.width))x\(Int(back.height)) at (\(Int(back.minX)),\(Int(back.minY)))")
        onChange?()
    }

    func move(_ body: [String: Any]) {
        guard small else { return }
        let phase = body["phase"] as? String ?? "move"
        if phase == "start" || dragOrigin == nil { dragOrigin = window.frame.origin }
        guard let o = dragOrigin else { return }
        window.setFrameOrigin(NSPoint(x: o.x + (Self.number(body, "dx") ?? 0), y: o.y - (Self.number(body, "dy") ?? 0)))
        if phase == "end" { dragOrigin = nil }
    }

    private static func clamp(_ f: NSRect, near p: NSPoint) -> NSRect {
        guard let vf = (NSScreen.screens.first { $0.frame.contains(p) } ?? NSScreen.main)?.visibleFrame else { return f }
        let w = min(f.width, vf.width), h = min(f.height, vf.height)
        return NSRect(x: max(vf.minX, min(vf.maxX - w, f.minX)), y: max(vf.minY, min(vf.maxY - h, f.minY)), width: w, height: h)
    }
}
