import Foundation

/// AMA-143: which app this is. Two apps are built from these sources (build.sh, BRAND=...), and everything one of them
/// could take from the other comes from here: name, defaults domain, Application Support folder, hub port, URL scheme.
/// The values are read from Info.plist; a plist without them is Amadeus.app. The root lock helper (its socket, state and
/// log) is shared on purpose: there is one block list for the Mac.
/// Pure (Foundation only), like AppPaths.
struct Brand: Equatable, Sendable {
    let name: String            // shown to the user
    let bundleID: String
    let defaultsDomain: String
    let supportFolder: String   // under ~/Library/Application Support
    let hubPort: UInt16
    let urlScheme: String

    static let amadeus = Brand(name: "Amadeus", bundleID: "com.kimi.amadeus", defaultsDomain: "com.kimi.amadeus",
                               supportFolder: "Amadeus", hubPort: 12394, urlScheme: "amadeus")
    /// The port of an app that is not Amadeus and does not name one: never the port of Amadeus.
    static let otherPort: UInt16 = 12494

    static func from(info: [String: Any]) -> Brand {
        let a = Brand.amadeus
        func text(_ key: String) -> String? {
            (info[key] as? String).map { $0.trimmingCharacters(in: .whitespaces) }.flatMap { $0.isEmpty ? nil : $0 }
        }
        let id = text("CFBundleIdentifier") ?? a.bundleID
        if id == a.bundleID { return a }
        let name = text("CFBundleDisplayName") ?? text("CFBundleName") ?? id
        let types = info["CFBundleURLTypes"] as? [[String: Any]]
        let scheme = (types?.first?["CFBundleURLSchemes"] as? [String])?.first
        let asked = (info["BrandHubPort"] as? Int).flatMap { UInt16(exactly: $0) } ?? 0
        return Brand(name: name, bundleID: id, defaultsDomain: text("BrandDefaultsDomain") ?? id,
                     supportFolder: text("BrandSupportFolder") ?? name,
                     hubPort: asked >= 1024 && asked != a.hubPort ? asked : otherPort,
                     urlScheme: scheme ?? name.lowercased())
    }

    static let current = Brand.from(info: Bundle.main.infoDictionary ?? [:])

    var isAmadeus: Bool { bundleID == Brand.amadeus.bundleID }
    var hubBase: String { "http://127.0.0.1:\(hubPort)" }
    func supportDir(home: String = NSHomeDirectory()) -> String { home + "/Library/Application Support/" + supportFolder }
    /// Amadeus: ~/Library/Logs/Amadeus. Any other app keeps its logs with its data.
    func logDir(home: String = NSHomeDirectory()) -> String {
        isAmadeus ? home + "/Library/Logs/Amadeus" : supportDir(home: home) + "/logs"
    }
}
