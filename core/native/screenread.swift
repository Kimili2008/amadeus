// BRIEF-B: read-only macOS screen reader helper (accessibility tree, element under the cursor, Vision OCR).
// One short-lived process per call; prints one JSON object. Never clicks, types, or changes any app.
//
//   screenread status
//   screenread front  [--exclude b1,b2] [--max-chars N] [--max-nodes N] [--budget-ms N] [--no-ax]
//   screenread cursor [--exclude b1,b2] [--max-chars N] [--budget-ms N] [--point x,y] [--no-ax]
//   screenread ocr PATH [--level accurate|fast] [--langs zh-Hans,zh-Hant,en-US] [--max-chars N]
//
// Built on first use by core/screen_read.py (swiftc). The caller also enforces a hard process timeout.

import AppKit
import ApplicationServices
import Foundation
import Vision

let argv = Array(CommandLine.arguments.dropFirst())

func opt(_ name: String) -> String? {
    guard let i = argv.firstIndex(of: name), i + 1 < argv.count else { return nil }
    return argv[i + 1]
}

func intOpt(_ name: String, _ fallback: Int) -> Int { Int(opt(name) ?? "") ?? fallback }

func emit(_ d: [String: Any]) -> Never {
    let data = (try? JSONSerialization.data(withJSONObject: d)) ?? Data("{\"ok\":false,\"error\":\"json\"}".utf8)
    FileHandle.standardOutput.write(data)
    exit(0)
}

let excluded = Set((opt("--exclude") ?? "").split(separator: ",").map { $0.lowercased() })
let maxChars = max(100, intOpt("--max-chars", 4000))
let maxNodes = max(10, intOpt("--max-nodes", 1500))
let deadline = Date().addingTimeInterval(Double(max(100, intOpt("--budget-ms", 1200))) / 1000)
let trusted = AXIsProcessTrusted() && !argv.contains("--no-ax")

// --- accessibility helpers ---------------------------------------------------------------------------------

func attr(_ e: AXUIElement, _ name: String) -> CFTypeRef? {
    var v: CFTypeRef?
    return AXUIElementCopyAttributeValue(e, name as CFString, &v) == .success ? v : nil
}

func asElement(_ v: CFTypeRef?) -> AXUIElement? {
    guard let v, CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
    return (v as! AXUIElement)
}

func asText(_ v: Any?) -> String {
    if let s = v as? String { return s.trimmingCharacters(in: .whitespacesAndNewlines) }
    if let s = v as? NSAttributedString { return s.string.trimmingCharacters(in: .whitespacesAndNewlines) }
    if let n = v as? NSNumber { return n.stringValue }
    return ""
}

func str(_ e: AXUIElement, _ name: String) -> String { asText(attr(e, name)) }

func rect(_ pos: CFTypeRef?, _ size: CFTypeRef?) -> CGRect? {
    guard let pos, let size, CFGetTypeID(pos) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID()
    else { return nil }
    var p = CGPoint.zero
    var s = CGSize.zero
    guard AXValueGetValue(pos as! AXValue, .cgPoint, &p), AXValueGetValue(size as! AXValue, .cgSize, &s)
    else { return nil }
    return CGRect(origin: p, size: s)
}

func frame(_ e: AXUIElement) -> CGRect? { rect(attr(e, kAXPositionAttribute), attr(e, kAXSizeAttribute)) }

func isSecure(_ e: AXUIElement) -> Bool { str(e, kAXSubroleAttribute) == (kAXSecureTextFieldSubrole as String) }

/// The part of a long text element that is on the screen (a whole document may sit in one AXTextArea).
func visibleValue(_ e: AXUIElement) -> String {
    if let r = attr(e, kAXVisibleCharacterRangeAttribute) {
        var out: CFTypeRef?
        if AXUIElementCopyParameterizedAttributeValue(e, kAXStringForRangeParameterizedAttribute as CFString, r, &out)
            == .success, let s = out as? String, !s.isEmpty {
            return s.trimmingCharacters(in: .whitespacesAndNewlines)
        }
    }
    return str(e, kAXValueAttribute)
}

func clip(_ s: String, _ n: Int) -> String { s.count <= n ? s : String(s.prefix(n)) + "..." }

// --- windows (no permission needed for owner, bounds and id) -------------------------------------------------

struct Win {
    let id: Int
    let pid: pid_t
    let bounds: CGRect
}

func windows() -> [Win] {
    let raw = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
    return ((raw as? [[String: Any]]) ?? []).compactMap { w in
        guard (w[kCGWindowLayer as String] as? Int) == 0, let id = w[kCGWindowNumber as String] as? Int,
              let pid = w[kCGWindowOwnerPID as String] as? Int,
              let b = w[kCGWindowBounds as String] as? NSDictionary,
              let r = CGRect(dictionaryRepresentation: b), r.width > 60, r.height > 40,
              (w[kCGWindowAlpha as String] as? Double ?? 1) > 0.01 else { return nil }
        return Win(id: id, pid: pid_t(pid), bounds: r)
    }
}

func bundle(_ pid: pid_t) -> String { NSRunningApplication(processIdentifier: pid)?.bundleIdentifier ?? "" }

func isExcluded(_ pid: pid_t) -> Bool { excluded.contains(bundle(pid).lowercased()) }

func bounds(_ r: CGRect) -> [Double] { [r.minX, r.minY, r.width, r.height].map { Double($0) } }

// --- front window --------------------------------------------------------------------------------------------

/// Content text in reading order, control labels apart, all inside a node, character and time budget.
final class Walker {
    var text: [String] = []
    var controls: [String] = []
    var chars = 0
    var controlChars = 0
    var nodes = 0
    var truncated = false
    var opaque = 0.0  // area of the largest text-free leaf (image, canvas, video) / window area
    let window: CGRect?
    var last = ""

    init(_ w: CGRect?) { window = w }

    static let names = [kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute,
                        kAXPositionAttribute, kAXSizeAttribute] as [String]
    static let controlRoles: Set<String> = ["AXButton", "AXMenuButton", "AXPopUpButton", "AXCheckBox", "AXRadioButton",
                                            "AXSlider", "AXTab", "AXDisclosureTriangle", "AXIncrementor"]
    static let textRoles: Set<String> = ["AXStaticText", "AXTextArea", "AXTextField", "AXComboBox", "AXHeading"]

    func add(_ s: String) {
        let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty || t == last { return }
        last = t
        let room = maxChars - chars
        if room <= 0 { truncated = true; return }
        if t.count > room { truncated = true }
        let part = String(t.prefix(room))
        text.append(part)
        chars += part.count + 1
    }

    func control(_ s: String) {
        if s.isEmpty || controlChars > maxChars / 4 || controls.contains(s) { return }
        let part = clip(s, 60)
        controls.append(part)
        controlChars += part.count + 2
    }

    func walk(_ e: AXUIElement, _ depth: Int) {
        if nodes >= maxNodes || chars >= maxChars || Date() > deadline { truncated = true; return }
        nodes += 1
        var raw: CFArray?
        guard AXUIElementCopyMultipleAttributeValues(e, Walker.names as CFArray, AXCopyMultipleAttributeOptions(), &raw)
            == .success, let v = raw as? [AnyObject], v.count == Walker.names.count else { return }
        let role = asText(v[0])
        let box = rect(v[4], v[5])
        if let box, let window, depth > 0, box.width > 1, box.height > 1, !box.intersects(window) { return }
        let label = [asText(v[2]), asText(v[3])].first { !$0.isEmpty } ?? ""
        var leafText = false
        if asText(v[1]) == (kAXSecureTextFieldSubrole as String) {
            control("password field")
            return
        }
        if Walker.textRoles.contains(role) {
            let s = visibleValue(e)
            add(s.isEmpty ? label : s)
            if role != "AXStaticText" || !s.isEmpty { return }
            leafText = !label.isEmpty
        } else if Walker.controlRoles.contains(role) {
            control(label)
            return
        } else if role == "AXMenuBar" || role == "AXMenu" || role == "AXScrollBar" {
            return
        }
        let listed = ["AXTable", "AXOutline", "AXList"].contains(role)
            ? (attr(e, kAXVisibleRowsAttribute) ?? attr(e, kAXVisibleChildrenAttribute)) : nil
        let kids = ((listed ?? attr(e, kAXChildrenAttribute)) as? [AXUIElement]) ?? []
        if kids.isEmpty {
            if role == "AXImage" || role == "AXLink" { control(label) }
            if !leafText, let box, let window, window.width * window.height > 0 {
                let seen = box.intersection(window)
                if !seen.isNull {
                    opaque = max(opaque, Double(seen.width * seen.height / (window.width * window.height)))
                }
            }
            return
        }
        if depth < 60 { for k in kids { walk(k, depth + 1) } } else { truncated = true }
    }
}

func front() -> Never {
    let wins = windows()
    var pid: pid_t? = NSWorkspace.shared.frontmostApplication?.processIdentifier
    if let p = pid, isExcluded(p) { pid = wins.first { !isExcluded($0.pid) }?.pid }
    guard let pid else { emit(["ok": false, "error": "no front app", "trusted": trusted]) }
    let app = NSRunningApplication(processIdentifier: pid)
    var out: [String: Any] = ["ok": true, "trusted": trusted, "pid": Int(pid), "app": app?.localizedName ?? "",
                              "bundle": app?.bundleIdentifier ?? ""]
    var win = wins.first { $0.pid == pid }
    if trusted {
        let ax = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(ax, 0.4)
        let w = asElement(attr(ax, kAXFocusedWindowAttribute)) ?? asElement(attr(ax, kAXMainWindowAttribute))
            ?? (attr(ax, kAXWindowsAttribute) as? [AXUIElement])?.first
        if let w {
            let box = frame(w)
            if let box, let hit = wins.first(where: {
                $0.pid == pid && abs($0.bounds.minX - box.minX) < 3 && abs($0.bounds.minY - box.minY) < 3
                    && abs($0.bounds.width - box.width) < 3
            }) { win = hit }
            out["title"] = clip(str(w, kAXTitleAttribute), 200)
            out["document"] = clip(str(w, kAXDocumentAttribute), 500)
            if let f = asElement(attr(ax, kAXFocusedUIElementAttribute)) {
                let secure = isSecure(f)
                out["secure"] = secure
                out["focused"] = ["role": str(f, kAXRoleAttribute),
                                  "title": clip([str(f, kAXTitleAttribute), str(f, kAXDescriptionAttribute)]
                                      .first { !$0.isEmpty } ?? "", 200),
                                  "value": secure ? "" : clip(visibleValue(f), 500)]
                if !secure { out["selected"] = clip(str(f, kAXSelectedTextAttribute), maxChars / 2) }
            }
            let walker = Walker(box)
            walker.walk(w, 0)
            out["text"] = walker.text.joined(separator: "\n")
            out["controls"] = walker.controls
            out["nodes"] = walker.nodes
            out["truncated"] = walker.truncated
            out["opaque"] = walker.opaque
        }
    }
    if let win {
        out["window_id"] = win.id
        out["bounds"] = bounds(win.bounds)
    }
    emit(out)
}

// --- element under the cursor -----------------------------------------------------------------------------------

func texts(under e: AXUIElement, _ left: inout Int, _ out: inout [String]) {
    if left <= 0 || Date() > deadline { return }
    left -= 1
    if isSecure(e) { return }
    let role = str(e, kAXRoleAttribute)
    let own = Walker.textRoles.contains(role) ? visibleValue(e) : ""
    let s = own.isEmpty ? [str(e, kAXTitleAttribute), str(e, kAXDescriptionAttribute)].first { !$0.isEmpty } ?? "" : own
    if !s.isEmpty, !out.contains(s) { out.append(clip(s, 200)) }
    for k in (attr(e, kAXChildrenAttribute) as? [AXUIElement]) ?? [] { texts(under: k, &left, &out) }
}

func urlText(_ v: CFTypeRef?) -> (url: String, path: String) {
    guard let v else { return ("", "") }
    let u = (v as? URL) ?? URL(string: asText(v))
    guard let u else { return ("", "") }
    if u.isFileURL {
        let p = ((u as NSURL).filePathURL ?? u).path  // Finder may hand out file-reference URLs
        return ("", p)
    }
    return (clip(u.absoluteString, 500), "")
}

func cursor() -> Never {
    var at = CGEvent(source: nil)?.location ?? .zero
    if let p = opt("--point")?.split(separator: ",").compactMap({ Double($0) }), p.count == 2 {
        at = CGPoint(x: p[0], y: p[1])
    }
    var out: [String: Any] = ["ok": true, "trusted": trusted, "x": Double(at.x), "y": Double(at.y)]
    let win = windows().first { $0.bounds.contains(at) && !isExcluded($0.pid) }
    if let win {
        out["window_id"] = win.id
        out["bounds"] = bounds(win.bounds)
        out["bundle"] = bundle(win.pid)
        out["app"] = NSRunningApplication(processIdentifier: win.pid)?.localizedName ?? ""
    }
    guard trusted else { emit(out) }
    let system = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(system, 0.5)
    var hit: AXUIElement?
    _ = AXUIElementCopyElementAtPosition(system, Float(at.x), Float(at.y), &hit)
    var pid: pid_t = 0
    if let h = hit { AXUIElementGetPid(h, &pid) }
    if hit == nil || isExcluded(pid) {  // our own floating window is on top: ask the app below it
        hit = nil
        if let win {
            let app = AXUIElementCreateApplication(win.pid)
            AXUIElementSetMessagingTimeout(app, 0.5)
            _ = AXUIElementCopyElementAtPosition(app, Float(at.x), Float(at.y), &hit)
            pid = win.pid
        }
    }
    guard let e = hit else { emit(out) }
    AXUIElementSetMessagingTimeout(e, 0.4)
    let app = NSRunningApplication(processIdentifier: pid)
    out["app"] = app?.localizedName ?? ""
    out["bundle"] = app?.bundleIdentifier ?? ""
    let secure = isSecure(e)
    out["secure"] = secure
    out["role"] = str(e, kAXRoleAttribute)
    out["role_name"] = str(e, kAXRoleDescriptionAttribute)
    out["title"] = clip(str(e, kAXTitleAttribute), 300)
    out["description"] = clip(str(e, kAXDescriptionAttribute), 300)
    out["value"] = secure ? "" : clip(visibleValue(e), maxChars)
    var url = "", path = "", file = ""
    var node: AXUIElement? = e
    var row: AXUIElement?
    for _ in 0..<12 {  // the item's own link / file, from the element up to its window
        guard let n = node, Date() < deadline else { break }
        let role = str(n, kAXRoleAttribute)
        if role == "AXWindow" || role == "AXSheet" || role == "AXApplication" { break }
        if ["AXRow", "AXCell", "AXGroup", "AXLink"].contains(role), row == nil || role == "AXRow" { row = n }
        if role != "AXWebArea", url.isEmpty, path.isEmpty { (url, path) = urlText(attr(n, kAXURLAttribute)) }
        if file.isEmpty { file = str(n, kAXFilenameAttribute) }
        node = asElement(attr(n, kAXParentAttribute))
    }
    var near: [String] = []
    if !secure {
        var left = 40
        texts(under: row ?? e, &left, &near)
    }
    out["url"] = url
    out["path"] = path
    out["filename"] = file.isEmpty && !path.isEmpty ? (path as NSString).lastPathComponent : file
    out["nearby"] = clip(near.joined(separator: " | "), 500)
    if let w = asElement(attr(e, kAXWindowAttribute)) {
        out["window"] = clip(str(w, kAXTitleAttribute), 200)
        out["document"] = clip(str(w, kAXDocumentAttribute), 500)
    }
    emit(out)
}

// --- Vision OCR ------------------------------------------------------------------------------------------------

func ocr() -> Never {
    guard argv.count > 1, let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: argv[1]) as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(src, 0, nil) else { emit(["ok": false, "error": "no image"]) }
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = opt("--level") == "fast" ? .fast : .accurate
    req.usesLanguageCorrection = true
    let want = (opt("--langs") ?? "zh-Hans,zh-Hant,en-US").split(separator: ",").map(String.init)
    let have = Set((try? req.supportedRecognitionLanguages()) ?? [])
    let langs = want.filter { have.contains($0) }  // the fast level has no Chinese on some macOS versions
    if !langs.isEmpty { req.recognitionLanguages = langs }
    do { try VNImageRequestHandler(cgImage: image, options: [:]).perform([req]) } catch {
        emit(["ok": false, "error": "vision: \(error.localizedDescription)"])
    }
    var lines: [[String: Any]] = []
    var chars = 0
    var weight = 0.0
    var truncated = false
    for o in req.results ?? [] {
        guard let c = o.topCandidates(1).first, !c.string.isEmpty else { continue }
        if chars >= maxChars { truncated = true; break }
        let s = String(c.string.prefix(maxChars - chars))
        let b = o.boundingBox  // normalised, origin bottom-left -> top-left
        lines.append(["text": s, "conf": Double(c.confidence),
                      "box": [b.minX, 1 - b.maxY, b.width, b.height].map { Double($0) }])
        chars += s.count + 1
        weight += Double(c.confidence) * Double(s.count)
    }
    let total = lines.reduce(0) { $0 + (($1["text"] as? String)?.count ?? 0) }
    emit(["ok": true, "lines": lines, "confidence": total > 0 ? weight / Double(total) : 0, "langs": langs,
          "truncated": truncated, "width": image.width, "height": image.height])
}

switch argv.first {
case "status": emit(["ok": true, "trusted": AXIsProcessTrusted(), "screen_recording": CGPreflightScreenCaptureAccess()])
case "front": front()
case "cursor": cursor()
case "ocr": ocr()
default: emit(["ok": false, "error": "usage: status | front | cursor | ocr PATH"])
}
