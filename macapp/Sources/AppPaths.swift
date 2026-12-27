import Foundation

/// BETA-PACK: where the core, fillers and logs live. In this order:
///   1. env `AMADEUS_HOME`, or the defaults key `amadeusHome` (the beta installer writes it), = a beta root
///      (`~/Library/Application Support/AmadeusBeta`): root/core, root/fillers, root/keys.env, root/logs.
///   2. AMA-143: a runtime inside the app (Contents/Resources/python and core): that Python runs that core. Everything
///      written goes to ~/Library/Application Support/<app>: config, data, plugins, logs, keys.env.
///   3. Neither = the developer layout under ~/Developer (Amadeus only; another app never looks there).
/// Pure (Foundation only) so build/betapack-check can test it with a tiny main.
struct AppPaths: Equatable {
    /// The runtime inside the app: read-only, and at a new place whenever the user moves the app.
    struct Bundled: Equatable {
        let resources: String
        var python: String { resources + "/python/bin/python3" }
        var core: String { resources + "/core" }
        var webUI: String { resources + "/webui" }
        var defaults: String { resources + "/defaults" }   // files copied to the root when they are missing there

        static func find(resources: String?, fm: FileManager = .default) -> Bundled? {
            guard let r = resources else { return nil }
            let b = Bundled(resources: r)
            return fm.isExecutableFile(atPath: b.python) && fm.fileExists(atPath: b.core + "/__main__.py") ? b : nil
        }
    }

    let beta: Bool
    let root: String?          // beta or bundled root, nil in the developer layout
    let coreDir: String        // the folder with config/ and data/ (bundled: the root, the code itself is in the app)
    let fillerDir: String
    let logDir: String         // core / launcher logs
    let launcherScript: String? // start-all.sh (developer layout only)
    let keysFile: String?      // keys.env (beta and bundled)
    var bundled: Bundled? = nil

    var layout: String { bundled != nil ? "bundled" : beta ? "beta" : "developer" }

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

    static func resolve(env: [String: String], defaultsValue: String?, home: String,
                        brand: Brand = .amadeus, bundled: Bundled? = nil) -> AppPaths {
        func expand(_ p: String) -> String { p.hasPrefix("~/") ? home + String(p.dropFirst()) : p }
        let raw = [env["AMADEUS_HOME"], defaultsValue].compactMap { $0?.trimmingCharacters(in: .whitespaces) }
            .first { !$0.isEmpty }
        func betaRoot(_ root: String) -> AppPaths {
            AppPaths(beta: true, root: root, coreDir: root + "/core",
                     fillerDir: root + "/fillers", logDir: root + "/logs", launcherScript: nil,
                     keysFile: root + "/keys.env")
        }
        if let r = raw {
            var root = expand(r)
            while root.count > 1 && root.hasSuffix("/") { root.removeLast() }
            return betaRoot(root)
        }
        if let b = bundled {
            let root = brand.supportDir(home: home)
            return AppPaths(beta: false, root: root, coreDir: root, fillerDir: root + "/fillers", logDir: root + "/logs",
                            launcherScript: nil, keysFile: root + "/keys.env", bundled: b)
        }
        #if STANDALONE
        return betaRoot(brand.supportDir(home: home))
        #else
        if !brand.isAmadeus { return betaRoot(brand.supportDir(home: home)) }
        let dev = home + "/Developer"
        return AppPaths(beta: false, root: nil, coreDir: dev + "/amadeus",
                        fillerDir: dev + "/kurisu-tts/fillers-fish", logDir: dev + "/kurisu-tts/logs",
                        launcherScript: dev + "/kurisu-tts/start-all.sh", keysFile: nil)
        #endif
    }

    /// Bundled layout: makes the folders of the root and copies each default file that is not there yet. An existing file
    /// is never changed. Returns what it could not do (nil = all there).
    func seed(fm: FileManager = .default) -> String? {
        guard let b = bundled, let root else { return nil }
        do {
            try fm.createDirectory(atPath: root, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            for d in ["config", "data", "logs", "plugins", "ringtones"] {
                try fm.createDirectory(atPath: root + "/" + d, withIntermediateDirectories: true)
            }
            for f in ["config/amadeus.yaml", "config/llm.yaml", "config/today.example.json", "blocklist.yaml", "keys.env"] {
                let to = root + "/" + f
                if fm.fileExists(atPath: to) { continue }
                try fm.copyItem(atPath: b.defaults + "/" + f, toPath: to)
                try fm.setAttributes([.posixPermissions: f == "keys.env" ? 0o600 : 0o644], ofItemAtPath: to)
            }
            return nil
        } catch {
            return error.localizedDescription
        }
    }

    /// The app's own setting (process environment + its defaults domain).
    static let current: AppPaths = {
        let brand = Brand.current
        let d = (brand.isAmadeus ? UserDefaults(suiteName: brand.defaultsDomain)?.string(forKey: defaultsKey) : nil)
            ?? UserDefaults.standard.string(forKey: defaultsKey)
        return resolve(env: ProcessInfo.processInfo.environment, defaultsValue: d, home: NSHomeDirectory(),
                       brand: brand, bundled: Bundled.find(resources: Bundle.main.resourcePath))
    }()
}
