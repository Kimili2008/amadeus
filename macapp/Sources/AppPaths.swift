import Foundation

/// BETA-PACK: where the core, fillers and logs live. One setting decides it:
///   env `AMADEUS_HOME`, or the defaults key `amadeusHome` (the beta installer writes it), = a beta root
///   (`~/Library/Application Support/AmadeusBeta`): root/core, root/fillers, root/keys.env, root/logs.
///   Neither set = the developer layout under ~/Developer (the user's own setup, unchanged).
/// Pure (Foundation only) so build/betapack-check can test it with a tiny main.
struct AppPaths: Equatable {
    let beta: Bool
    let root: String?          // beta root, nil in the developer layout
    let coreDir: String
    let fillerDir: String
    let logDir: String         // core / launcher logs
    let launcherScript: String? // start-all.sh (developer layout only)
    let keysFile: String?      // keys.env (beta only)

    /// Which plugin interface is in use; written by core/plugins/shell.py.
    var uiShellFile: String { coreDir + "/data/state/ui_shell.json" }

    /// True while a plugin draws the interface: "shell" holds its id. No file, null or "" = the built-in interface.
    static func pluginShellInUse(file: String) -> Bool {
        guard let d = FileManager.default.contents(atPath: file),
              let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              let id = o["shell"] as? String else { return false }
        return !id.isEmpty
    }

    static let defaultsKey = "amadeusHome"
    static let betaFolder = "Library/Application Support/AmadeusBeta"

    static func resolve(env: [String: String], defaultsValue: String?, home: String) -> AppPaths {
        func expand(_ p: String) -> String { p.hasPrefix("~/") ? home + String(p.dropFirst()) : p }
        let raw = [env["AMADEUS_HOME"], defaultsValue].compactMap { $0?.trimmingCharacters(in: .whitespaces) }
            .first { !$0.isEmpty }
        if let r = raw {
            var root = expand(r)
            while root.count > 1 && root.hasSuffix("/") { root.removeLast() }
            return AppPaths(beta: true, root: root, coreDir: root + "/core",
                            fillerDir: root + "/fillers", logDir: root + "/logs", launcherScript: nil,
                            keysFile: root + "/keys.env")
        }
        let dev = home + "/Developer"
        return AppPaths(beta: false, root: nil, coreDir: dev + "/amadeus",
                        fillerDir: dev + "/kurisu-tts/fillers-fish", logDir: dev + "/kurisu-tts/logs",
                        launcherScript: dev + "/kurisu-tts/start-all.sh", keysFile: nil)
    }

    /// The app's own setting (process environment + defaults domain com.kimi.amadeus).
    static let current: AppPaths = {
        let d = UserDefaults(suiteName: "com.kimi.amadeus")?.string(forKey: defaultsKey)
            ?? UserDefaults.standard.string(forKey: defaultsKey)
        return resolve(env: ProcessInfo.processInfo.environment, defaultsValue: d, home: NSHomeDirectory())
    }()
}
