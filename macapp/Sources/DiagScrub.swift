import Foundation

/// BETA-PACK: removes keys and anything that looks like a token from text before it goes into a diagnostics zip.
/// Pure (Foundation only): build/betapack-check tests it.
enum DiagScrub {
    private static let rules: [(NSRegularExpression, String)] = {
        func re(_ p: String) -> NSRegularExpression { try! NSRegularExpression(pattern: p, options: [.caseInsensitive]) }
        return [
            // first: "Authorization: Bearer <token>" (the KEY rule below would only take the word "Bearer")
            (re(#"(\bBearer\s+)[A-Za-z0-9._~+/=-]+"#), "$1<removed>"),
            // KEY=value / "api_key": "value" / token: value  (the name is kept, the value goes)
            (re(#"(\b[A-Z0-9_]*(?:API[_-]?KEY|TOKEN|SECRET|PASSWORD|PASSWD|AUTH)[A-Z0-9_]*\b["']?\s*[:=]\s*["']?)[^\s"',}]+"#), "$1<removed>"),
            (re(#"\bsk-or-v1-[A-Za-z0-9]{16,}"#), "<key removed>"),
            (re(#"\bsk-ant-[A-Za-z0-9_-]{16,}"#), "<key removed>"),
            (re(#"\bsk-[A-Za-z0-9_-]{20,}"#), "<key removed>"),
            (re(#"\bAIza[0-9A-Za-z_-]{30,}"#), "<key removed>"),
            // long opaque strings: hex >= 32, or base64/url-safe >= 40 (Fish keys, session tokens)
            (re(#"\b[A-Fa-f0-9]{32,}\b"#), "<token removed>"),
            (re(#"\b[A-Za-z0-9_-]{40,}\b"#), "<token removed>"),
        ]
    }()

    static func scrub(_ text: String, secrets: [String] = []) -> String {
        var s = text
        for v in secrets where v.count >= 8 { s = s.replacingOccurrences(of: v, with: "<key removed>") }
        for (r, t) in rules {
            s = r.stringByReplacingMatches(in: s, range: NSRange(s.startIndex..., in: s), withTemplate: t)
        }
        return s
    }
}
