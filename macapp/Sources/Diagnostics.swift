import AppKit

/// BETA-PACK: "Export diagnostics" (status menu, Settings ▸ DEVELOPER, app menu). Collects the logs and versions a
/// tester can send back, scrubs keys and tokens (DiagScrub), zips them to the Desktop and reveals the zip in Finder.
@MainActor
enum Diagnostics {
    static let maxBytes = 2 * 1024 * 1024   // last 2 MB of each log

    static func export() {
        let fm = FileManager.default
        let stamp: String = { let f = DateFormatter(); f.dateFormat = "yyyyMMdd-HHmmss"; return f.string(from: Date()) }()
        let name = "Amadeus-diagnostics-\(stamp)"
        let tmp = fm.temporaryDirectory.appendingPathComponent(name, isDirectory: true)
        try? fm.removeItem(at: tmp)
        try? fm.createDirectory(at: tmp, withIntermediateDirectories: true)
        let paths = AppPaths.current
        // key values to remove verbatim, read from the beta keys file if there is one (never logged)
        var secrets: [String] = []
        if let k = paths.keysFile, let t = try? String(contentsOfFile: k, encoding: .utf8) {
            for line in t.split(separator: "\n") {
                if let eq = line.firstIndex(of: "=") {
                    secrets.append(String(line[line.index(after: eq)...]).trimmingCharacters(in: CharacterSet(charactersIn: " \"'")))
                }
            }
        }
        func add(_ src: String, as dst: String, lastLines: Int? = nil) {
            guard let h = FileHandle(forReadingAtPath: src) else { return }
            defer { try? h.close() }
            let size = (try? h.seekToEnd()) ?? 0
            try? h.seek(toOffset: size > UInt64(maxBytes) ? size - UInt64(maxBytes) : 0)
            guard let d = try? h.readToEnd() else { return }
            var text = String(decoding: d, as: UTF8.self)
            if let n = lastLines {
                text = text.split(separator: "\n", omittingEmptySubsequences: false).suffix(n).joined(separator: "\n")
            }
            try? DiagScrub.scrub(text, secrets: secrets).write(to: tmp.appendingPathComponent(dst), atomically: true, encoding: .utf8)
        }
        let logs = RotatingLog.directory.path
        add(logs + "/app.log", as: "app.log")
        add(logs + "/core-supervised.log", as: "core-supervised.log")
        add(logs + "/start-all.log", as: "launcher.log")
        add(paths.coreDir + "/data/logs/core.log", as: "core.log")
        add(paths.logDir + "/olv.log", as: "olv.log")
        add(paths.logDir + "/core.log", as: "core-launcher.log")
        add("/Library/Logs/AmadeusLock/helper.log", as: "helper.log")
        add(paths.coreDir + "/data/audit/actions.jsonl", as: "audit-last200.jsonl", lastLines: 200)

        let info = Bundle.main.infoDictionary ?? [:]
        let os = ProcessInfo.processInfo.operatingSystemVersionString
        var v = "Amadeus \(info["CFBundleShortVersionString"] ?? "?") (\(info["CFBundleVersion"] ?? "?"))\n"
        v += "macOS \(os), \(Self.arch())\n"
        v += "layout: \(paths.beta ? "beta" : "developer")\n"
        if let r = paths.root, let b = try? String(contentsOfFile: r + "/VERSION", encoding: .utf8) { v += "beta package: \(b)" }
        if let olv = try? String(contentsOfFile: paths.olvDir + "/pyproject.toml", encoding: .utf8),
           let line = olv.split(separator: "\n").first(where: { $0.hasPrefix("version") }) { v += "OLV \(line)\n" }
        if let core = try? String(contentsOfFile: paths.coreDir + "/pyproject.toml", encoding: .utf8),
           let line = core.split(separator: "\n").first(where: { $0.hasPrefix("version") }) { v += "core \(line)\n" }
        try? v.write(to: tmp.appendingPathComponent("versions.txt"), atomically: true, encoding: .utf8)

        // settings without anything key-like
        let dom = UserDefaults.standard.persistentDomain(forName: "com.kimi.amadeus") ?? [:]
        let lines = dom.keys.sorted().compactMap { k -> String? in
            let low = k.lowercased()
            if ["key", "token", "secret", "password"].contains(where: { low.contains($0) }) && !low.hasPrefix("hotkey") { return nil }
            return "\(k) = \(dom[k].map { "\($0)" } ?? "")"
        }
        try? DiagScrub.scrub(lines.joined(separator: "\n"), secrets: secrets)
            .write(to: tmp.appendingPathComponent("settings.txt"), atomically: true, encoding: .utf8)

        let desktop = fm.urls(for: .desktopDirectory, in: .userDomainMask).first ?? fm.homeDirectoryForCurrentUser
        let zip = desktop.appendingPathComponent(name + ".zip")
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/ditto")
        p.arguments = ["-c", "-k", "--sequesterRsrc", "--keepParent", tmp.path, zip.path]
        do { try p.run(); p.waitUntilExit() } catch { Log.error("diagnostics: zip failed: \(error.localizedDescription)") }
        try? fm.removeItem(at: tmp)
        if fm.fileExists(atPath: zip.path) {
            Log.info("diagnostics: saved \(zip.path)")
            NSWorkspace.shared.activateFileViewerSelecting([zip])
        } else {
            Log.error("diagnostics: no zip written")
        }
    }

    static func arch() -> String {
        var s = utsname(); uname(&s)
        return withUnsafePointer(to: &s.machine) { $0.withMemoryRebound(to: CChar.self, capacity: 256) { String(cString: $0) } }
    }
}
