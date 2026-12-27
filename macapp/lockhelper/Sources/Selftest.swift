// Pure-logic checks. No root, no files, no network.

import Foundation

enum Selftest {
    private static var failures = 0
    private static var total = 0

    private static func check(_ name: String, _ cond: Bool, _ detail: @autoclosure () -> String = "") {
        total += 1
        if cond {
            print("PASS  \(name)")
        } else {
            failures += 1
            let d = detail()
            print("FAIL  \(name)" + (d.isEmpty ? "" : "  (\(d))"))
        }
    }

    private static func code<T>(_ r: Result<T, ProtoError>) -> String {
        switch r {
        case .success: return "ok"
        case .failure(let e): return e.code
        }
    }

    private static func local(_ s: String, _ tz: TimeZone) -> Date {
        // s = "yyyy-MM-dd HH:mm:ss" in tz
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = tz
        f.dateFormat = "yyyy-MM-dd HH:mm:ss"
        return f.date(from: s)!
    }

    private static func req(_ kind: String, _ end: Date, sites: [String] = ["example.com"], apps: [String] = []) -> StartRequest {
        StartRequest(kind: kind, end: formatISO(end), sites: sites, apps: apps)
    }

    static func run() -> Bool {
        Log.enabled = false
        let tz = TimeZone(identifier: "Europe/London")!

        // MARK: caps: test
        let now = local("2026-12-04 23:00:00", tz)
        let v = { (r: StartRequest, n: Date) in code(validateStart(r, now: n, timeZone: tz)) }
        check("cap test: 1 min accepted", v(req("test", now + 60), now) == "ok")
        check("cap test: 10 min accepted", v(req("test", now + 600), now) == "ok")
        check("cap test: 10 min + 1 s rejected", v(req("test", now + 601), now) == "cap_exceeded")
        check("cap test: 30 min rejected", v(req("test", now + 1800), now) == "cap_exceeded")
        check("cap test: end in the past rejected", v(req("test", now - 1), now) == "end_in_past")
        check("cap test: end == now rejected", v(req("test", now), now) == "end_in_past")

        // MARK: caps: study
        check("cap study: 2 h accepted", v(req("study", now + 7200), now) == "ok")
        check("cap study: 2 h + 1 s rejected", v(req("study", now + 7201), now) == "cap_exceeded")
        check("cap study: end in the past rejected", v(req("study", now - 3600), now) == "end_in_past")

        // MARK: caps: sleep
        check("cap sleep: 23:00 -> 05:59 accepted",
              v(req("sleep", local("2026-12-05 05:59:00", tz)), now) == "ok")
        check("cap sleep: 23:00 -> 06:00 accepted",
              v(req("sleep", local("2026-12-05 06:00:00", tz)), now) == "ok")
        check("cap sleep: 23:00 -> 06:01 rejected",
              v(req("sleep", local("2026-12-05 06:01:00", tz)), now) == "cap_exceeded")
        let early = local("2026-12-05 02:00:00", tz)
        check("cap sleep: 02:00 -> 05:59 accepted",
              v(req("sleep", local("2026-12-05 05:59:00", tz)), early) == "ok")
        check("cap sleep: 02:00 -> 06:01 rejected",
              v(req("sleep", local("2026-12-05 06:01:00", tz)), early) == "cap_exceeded")
        let evening = local("2026-12-04 21:00:00", tz)
        check("cap sleep: 21:00 -> 05:00 (8 h) accepted",
              v(req("sleep", local("2026-12-05 05:00:00", tz)), evening) == "ok")
        check("cap sleep: 21:00 -> 05:30 (8.5 h) rejected",
              v(req("sleep", local("2026-12-05 05:30:00", tz)), evening) == "cap_exceeded")
        check("cap sleep: end in the past rejected", v(req("sleep", now - 60), now) == "end_in_past")
        check("bad kind rejected", v(req("forever", now + 60), now) == "bad_kind")
        check("bad end rejected",
              code(validateStart(StartRequest(kind: "test", end: "tomorrow", sites: ["a.com"], apps: []), now: now, timeZone: tz)) == "bad_end")

        // MARK: allow-list
        let r = validateStart(req("test", now + 60,
                                  sites: ["canvas.university", "mail.icloud.com", "bilibili.com"],
                                  apps: ["com.apple.finder", "com.apple.Chess", "com.kimi.amadeus"]),
                              now: now, timeZone: tz)
        if case .success(let plan) = r {
            check("allow-list: canvas.university dropped", plan.droppedSites.contains("canvas.university") && !plan.sites.contains("canvas.university"))
            check("allow-list: mail.icloud.com dropped", plan.droppedSites.contains("mail.icloud.com") && !plan.sites.contains("mail.icloud.com"))
            check("allow-list: bilibili.com kept", plan.sites == ["bilibili.com"], "\(plan.sites)")
            check("allow-list: com.apple.finder and com.kimi.amadeus dropped",
                  plan.droppedApps == ["com.apple.finder", "com.kimi.amadeus"], "\(plan.droppedApps)")
            check("allow-list: com.apple.Chess kept", plan.apps == ["com.apple.Chess"], "\(plan.apps)")
        } else {
            check("allow-list request validates", false, code(r))
        }
        check("allow-list: localhost and 127.0.0.1 dropped (nothing left -> rejected)",
              v(req("test", now + 60, sites: ["localhost", "127.0.0.1"]), now) == "nothing_to_block")
        check("allow-list: notapple.com is not a subdomain of apple.com", !AllowList.siteAllowed("notapple.com"))

        // MARK: domain and bundle-ID validation
        check("domain: bbc.co.uk/news rejected", v(req("test", now + 60, sites: ["bbc.co.uk/news"]), now) == "invalid_site")
        check("domain: 'a b.com' rejected", v(req("test", now + 60, sites: ["a b.com"]), now) == "invalid_site")
        check("domain: uppercase rejected", v(req("test", now + 60, sites: ["Example.com"]), now) == "invalid_site")
        check("domain: empty label rejected", v(req("test", now + 60, sites: ["a..com"]), now) == "invalid_site")
        let many = (0...500).map { "s\($0).example.com" }
        check("domain: 501-item list rejected", v(req("test", now + 60, sites: many), now) == "too_many_sites")
        check("domain: 500-item list accepted", v(req("test", now + 60, sites: Array(many.prefix(500))), now) == "ok")
        check("bundle: 'com.foo/bar' rejected", v(req("test", now + 60, apps: ["com.foo/bar"]), now) == "invalid_app")
        check("bundle: 'com foo' rejected", v(req("test", now + 60, apps: ["com foo"]), now) == "invalid_app")
        let manyApps = (0...100).map { "com.example.app\($0)" }
        check("bundle: 101-item list rejected", v(req("test", now + 60, apps: manyApps), now) == "too_many_apps")

        // MARK: hosts section
        let sample = "##\n# Host Database\n##\n127.0.0.1\tlocalhost\n255.255.255.255\tbroadcasthost\n::1             localhost\n"
        let added = HostsSection.add(to: sample, sites: ["example.com", "bilibili.com"])
        check("hosts: section added after user lines", added.hasPrefix(sample) && added.contains("0.0.0.0 www.example.com\n")
              && added.contains(":: bilibili.com\n") && added.hasSuffix(HostsSection.end + "\n"))
        check("hosts: add then remove is byte-identical", HostsSection.remove(from: added) == sample)
        check("hosts: remove without section is a no-op", HostsSection.remove(from: sample) == sample)
        let above = "127.0.0.1 localhost\n10.0.0.5 nas.local\n"
        let below = "192.168.1.10 printer.local\n# user comment\n"
        let middle = above + HostsSection.begin + "\n" + HostsSection.header + "\n0.0.0.0 example.com\n:: example.com\n"
            + HostsSection.end + "\n" + below
        check("hosts: section between user lines removed, lines above and below kept",
              HostsSection.remove(from: middle) == above + below)
        let noEOL = "127.0.0.1 localhost\n10.0.0.5 nas.local"
        check("hosts: round trip for a file without trailing newline",
              HostsSection.remove(from: HostsSection.add(to: noEOL, sites: ["example.com"])) == noEOL)
        check("hosts: round trip for an empty file",
              HostsSection.remove(from: HostsSection.add(to: "", sites: ["example.com"])) == "")
        let twice = HostsSection.add(to: added, sites: ["example.com", "bilibili.com"])
        check("hosts: re-adding replaces the section (no duplicate)", twice == added)
        let crlf = "127.0.0.1 localhost\r\n::1 localhost\r\n"
        check("hosts: CRLF file round trip", HostsSection.remove(from: HostsSection.add(to: crlf, sites: ["a.com"])) == crlf)
        let broken = above + HostsSection.begin + "\n0.0.0.0 example.com\n:: example.com\n" + below
        check("hosts: BEGIN without END removes only managed lines", HostsSection.remove(from: broken) == above + below)

        // MARK: protocol
        check("protocol: cmd 'stop' rejected", code(parseRequest("{\"cmd\":\"stop\"}")) == "unknown_cmd")
        check("protocol: cmd 'unlock' rejected", code(parseRequest("{\"cmd\":\"unlock\"}")) == "unknown_cmd")
        check("protocol: status accepted", (try? parseRequest("{\"cmd\":\"status\"}").get()) == .status)
        check("protocol: status with extra field rejected", code(parseRequest("{\"cmd\":\"status\",\"x\":1}")) == "unknown_field")
        let goodStart = "{\"cmd\":\"start\",\"kind\":\"test\",\"end\":\"2026-12-04T23:05:00Z\",\"sites\":[\"example.com\"],\"apps\":[]}"
        check("protocol: start accepted", code(parseRequest(goodStart)) == "ok")
        let extraStart = "{\"cmd\":\"start\",\"kind\":\"test\",\"end\":\"2026-12-04T23:05:00Z\",\"sites\":[],\"apps\":[],\"force\":true}"
        check("protocol: start with unknown field rejected", code(parseRequest(extraStart)) == "unknown_field")
        check("protocol: start missing field rejected",
              code(parseRequest("{\"cmd\":\"start\",\"kind\":\"test\",\"end\":\"2026-12-04T23:05:00Z\",\"sites\":[]}")) == "missing_field")
        check("protocol: non-string site rejected",
              code(parseRequest("{\"cmd\":\"start\",\"kind\":\"test\",\"end\":\"x\",\"sites\":[1],\"apps\":[]}")) == "bad_field")
        check("protocol: bad JSON rejected", code(parseRequest("{cmd:status")) == "bad_json")
        check("protocol: JSON array rejected", code(parseRequest("[\"status\"]")) == "bad_json")
        check("protocol: missing cmd rejected", code(parseRequest("{}")) == "missing_field")

        // MARK: pf rules text
        let rules = renderPFRules(blockIPs: ["93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"], dohIPs: ["1.1.1.1"])
        check("pf: rules contain block table and quick drop",
              rules.contains("table <amadeus_block> persist { 93.184.215.14, 2606:2800:21f:cb07:6820:80da:af6b:8b2c }")
              && rules.contains("block drop out quick to <amadeus_block>"))
        check("pf: empty table renders without braces",
              renderPFRules(blockIPs: [], dohIPs: []).contains("table <amadeus_block> persist\n"))

        // MARK: LOCK0B: state file with resolved_ips
        var st = LockState(kind: "test", start: "2026-12-04T18:28:13Z", end: "2026-12-04T18:33:13Z",
                           sites: ["example.com"], apps: ["com.apple.Chess"], pfToken: "123", ended: false, endedAt: nil)
        st.resolvedIPs = ["93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"]
        let enc = JSONEncoder()
        enc.outputFormatting = [.prettyPrinted, .sortedKeys]
        let stData = (try? enc.encode(st)) ?? Data()
        let stBack = try? JSONDecoder().decode(LockState.self, from: stData)
        check("state: round trip keeps resolved_ips", stBack?.resolvedIPs == st.resolvedIPs
              && stBack?.pfToken == "123" && stBack?.end == st.end && stBack?.ended == false)
        check("state: JSON key is resolved_ips", String(decoding: stData, as: UTF8.self).contains("\"resolved_ips\""))
        let oldState = "{\"version\":1,\"kind\":\"test\",\"start\":\"2026-12-04T18:28:13Z\",\"end\":\"2026-12-04T18:33:13Z\",\"sites\":[\"example.com\"],\"apps\":[],\"ended\":false}"
        let oldBack = try? JSONDecoder().decode(LockState.self, from: Data(oldState.utf8))
        check("state: old file without resolved_ips still decodes", oldBack != nil && oldBack?.resolvedIPs == nil)
        check("state: saved IPs are sanitized (garbage, 0.0.0.0, duplicates dropped)",
              sanitizeIPs(["1.2.3.4", "1.2.3.4", "0.0.0.0", "evil; pass all", "2001:db8::1", "127.0.0.1"]) == ["1.2.3.4", "2001:db8::1"])
        check("state: saved IPs are capped", sanitizeIPs((0..<300).map { "10.0.\($0 / 256).\($0 % 256)" }, cap: 100).count == 100)

        // MARK: LOCK0B: merging never drops known IPs
        let known: Set<String> = ["1.1.1.10", "2.2.2.2", "2001:db8::5"]
        check("merge: new IPs are added", mergeIPs(known, ["3.3.3.3"]) == known.union(["3.3.3.3"]))
        check("merge: failed lookup (empty) keeps every known IP", mergeIPs(known, []) == known)
        check("merge: partial lookup keeps IPs missing from the new answer", mergeIPs(known, ["2.2.2.2"]) == known)
        let full = Set((0..<8192).map { "10.\($0 / 65536).\(($0 / 256) % 256).\($0 % 256)" })
        let mergedFull = mergeIPs(full, ["9.9.9.1", "9.9.9.2"])
        check("merge: at the cap nothing is added and nothing is dropped", mergedFull == full && mergedFull.count == 8192)
        let nearFull = Set(full.sorted().prefix(8191))
        check("merge: cap is respected when one slot is left", mergeIPs(nearFull, ["9.9.9.1", "9.9.9.2"]).count == 8192
              && mergeIPs(nearFull, ["9.9.9.1", "9.9.9.2"]).isSuperset(of: nearFull))

        // MARK: LOCK0B: retry schedule
        check("schedule: 10 s when one site is unresolved", nextResolveDelay(unresolvedSites: 1) == 10)
        check("schedule: 10 s when many sites are unresolved", nextResolveDelay(unresolvedSites: 37) == 10)
        check("schedule: 300 s when every site resolved", nextResolveDelay(unresolvedSites: 0) == 300)
        check("schedule: retry round asks only unresolved sites",
              planResolveRound(allSites: ["a.com", "b.com", "c.com"], unresolved: ["c.com", "a.com"]) == ["a.com", "c.com"])
        check("schedule: normal round asks all sites",
              planResolveRound(allSites: ["a.com", "b.com"], unresolved: []) == ["a.com", "b.com"])

        // MARK: LOCK0B: dig answer parsing and unresolved detection
        let digOut = """
        example.com.\t\t300\tIN\tA\t93.184.215.14
        example.com.\t\t300\tIN\tAAAA\t2606:2800:21f:cb07:6820:80da:af6b:8b2c
        www.bilibili.com.\t60\tIN\tCNAME\ta.w.bilicdn1.com.
        a.w.bilicdn1.com.\t60\tIN\tA\t110.43.34.66
        blocked.test.\t60\tIN\tA\t0.0.0.0
        ;; communications error to 192.168.1.1#53: timed out
        """
        let ans = parseDigAnswers(digOut)
        check("dig: A and AAAA parsed", ans.addresses(for: "example.com") == ["93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"])
        check("dig: CNAME chain followed", ans.addresses(for: "www.bilibili.com") == ["110.43.34.66"])
        check("dig: 0.0.0.0 and comment lines ignored", ans.addresses(for: "blocked.test").isEmpty)
        check("dig: empty output (dig failed) gives no addresses", parseDigAnswers("").addresses(for: "example.com").isEmpty)
        var loop = DigAnswers()
        loop.cnames = ["a.test": ["b.test"], "b.test": ["a.test"]]
        check("dig: CNAME loop terminates", loop.addresses(for: "a.test").isEmpty)
        check("unresolved: site resolved via www only counts as resolved",
              unresolvedSites(["bilibili.com", "example.com", "dead.test"], ans) == ["dead.test"])
        check("unresolved: every site unresolved when dig failed",
              unresolvedSites(["example.com", "bilibili.com"], DigAnswers()) == ["example.com", "bilibili.com"])

        // MARK: LOCK0B: resolver choice
        let scutil = """
        DNS configuration

        resolver #1
          search domain[0] : lan
          nameserver[0] : 127.0.0.1
          nameserver[1] : 192.168.1.1
          nameserver[2] : fe80::1%en0
          if_index : 12 (en0)

        resolver #2
          domain   : local
          options  : mdns

        DNS configuration (for scoped queries)

        resolver #1
          nameserver[0] : 192.168.1.1
          nameserver[1] : ::1
        """
        check("resolvers: loopback dropped, upstreams kept in order, no duplicates",
              parseNameservers(scutil) == ["192.168.1.1", "fe80::1%en0"], "\(parseNameservers(scutil))")
        check("resolvers: resolv.conf format parsed",
              parseNameservers("# comment\nnameserver 10.0.0.1\nnameserver 127.0.0.53\n") == ["10.0.0.1"])
        check("resolvers: nothing configured yet gives an empty list", parseNameservers("No DNS configuration available\n").isEmpty)
        check("resolvers: fallbacks are 1.1.1.1 then 8.8.8.8", Consts.fallbackResolvers == ["1.1.1.1", "8.8.8.8"])
        let rules2 = renderPFRules(blockIPs: [], dohIPs: DoHList.ips)
        check("resolvers: DoH block stays on 443/853 only, so port 53 to fallbacks is open",
              rules2.contains("to <amadeus_doh> port { 443 853 }") && !rules2.contains("port 53")
              && Consts.fallbackResolvers.allSatisfy { DoHList.ips.contains($0) })

        // LOCK1: blocked_count in status (read-only; no new command)
        check("blocked_count: one launch with three processes counts once",
              countBlockedLaunches(hits: ["com.apple.chess", "com.apple.chess", "com.apple.chess"], pending: []) == 1)
        check("blocked_count: two different apps in one scan count twice",
              countBlockedLaunches(hits: ["com.apple.chess", "com.valvesoftware.steam"], pending: []) == 2)
        check("blocked_count: a kill still pending for that app does not count again",
              countBlockedLaunches(hits: ["com.apple.chess"], pending: ["com.apple.chess"]) == 0)
        check("blocked_count: case-insensitive bundle IDs",
              countBlockedLaunches(hits: ["COM.Apple.Chess"], pending: ["com.apple.chess"]) == 0)
        check("blocked_count: empty scan adds nothing", countBlockedLaunches(hits: [], pending: []) == 0)
        check("protocol: status still takes no fields (blocked_count is output only)",
              code(parseRequest("{\"cmd\":\"status\",\"blocked_count\":1}")) == "unknown_field")

        lock3(tz)

        print("")
        print(failures == 0 ? "ALL \(total) CHECKS PASSED" : "\(failures) OF \(total) CHECKS FAILED")
        return failures == 0
    }

    // MARK: - LOCK3: nightly sleep rule

    private static func ruleReq(_ enabled: Bool, sites: [String]? = ["example.com"], apps: [String]? = [],
                                tw: (String, String)? = nil) -> SleepRuleRequest {
        SleepRuleRequest(enabled: enabled, sites: sites, apps: apps,
                         testWindow: tw.map { TestWindowRequest(start: $0.0, end: $0.1) })
    }

    private static func lock3(_ tz: TimeZone) {
        let iso = { (d: Date) in formatISO(d) }

        // protocol
        let goodRule = "{\"cmd\":\"sleep_rule\",\"enabled\":true,\"sites\":[\"example.com\"],\"apps\":[]}"
        check("sleep_rule: parsed", (try? parseRequest(goodRule).get()) == .sleepRule(ruleReq(true)))
        check("sleep_rule: off needs no lists",
              (try? parseRequest("{\"cmd\":\"sleep_rule\",\"enabled\":false}").get()) == .sleepRule(ruleReq(false, sites: nil, apps: nil)))
        check("sleep_rule: on without lists rejected",
              code(parseRequest("{\"cmd\":\"sleep_rule\",\"enabled\":true}")) == "missing_field")
        check("sleep_rule: missing enabled rejected", code(parseRequest("{\"cmd\":\"sleep_rule\"}")) == "missing_field")
        check("sleep_rule: enabled 1 (not a bool) rejected",
              code(parseRequest("{\"cmd\":\"sleep_rule\",\"enabled\":1,\"sites\":[],\"apps\":[]}")) == "bad_field")
        check("sleep_rule: unknown field rejected",
              code(parseRequest("{\"cmd\":\"sleep_rule\",\"enabled\":false,\"window\":\"00:00-09:00\"}")) == "unknown_field")
        check("sleep_rule: non-string app rejected",
              code(parseRequest("{\"cmd\":\"sleep_rule\",\"enabled\":true,\"sites\":[],\"apps\":[3]}")) == "bad_field")
        let twJSON = "{\"cmd\":\"sleep_rule\",\"enabled\":true,\"sites\":[\"example.com\"],\"apps\":[],\"test_window\":{\"start\":\"14:04\",\"end\":\"14:07\"}}"
        check("sleep_rule: test_window parsed", (try? parseRequest(twJSON).get()) == .sleepRule(ruleReq(true, tw: ("14:04", "14:07"))))
        check("sleep_rule: test_window with extra key rejected",
              code(parseRequest("{\"cmd\":\"sleep_rule\",\"enabled\":true,\"sites\":[],\"apps\":[],\"test_window\":{\"start\":\"14:04\",\"end\":\"14:07\",\"days\":7}}")) == "unknown_field")
        check("sleep_rule: test_window with enabled false rejected",
              code(parseRequest("{\"cmd\":\"sleep_rule\",\"enabled\":false,\"test_window\":{\"start\":\"14:04\",\"end\":\"14:07\"}}")) == "bad_field")
        check("sleep_rule: still no stop command", code(parseRequest("{\"cmd\":\"stop\"}")) == "unknown_cmd")

        // rule validation
        let day = local("2026-12-05 14:00:00", tz)
        let ap = { (r: SleepRuleRequest, cur: SleepRule?, locked: Bool, now: Date) in
            applySleepRule(r, current: cur, lockRunning: locked, now: now, timeZone: tz) }
        if case .success(let r) = ap(ruleReq(true, sites: ["bilibili.com", "canvas.university", "bilibili.com"],
                                             apps: ["com.apple.finder", "com.apple.Chess"]), nil, false, day) {
            check("rule: allow-list and duplicates filtered as in start", r.sites == ["bilibili.com"] && r.apps == ["com.apple.Chess"])
            check("rule: on by day does not skip tonight", r.enabled && r.lastRunStart == nil && r.window == .nightly)
        } else { check("rule: valid rule accepted", false) }
        check("rule: invalid site rejected", code(ap(ruleReq(true, sites: ["bbc.co.uk/news"]), nil, false, day)) == "invalid_site")
        check("rule: nothing left after allow-list rejected",
              code(ap(ruleReq(true, sites: ["canvas.university"], apps: []), nil, false, day)) == "nothing_to_block")
        check("rule: 501 sites rejected",
              code(ap(ruleReq(true, sites: (0..<501).map { "s\($0).com" }), nil, false, day)) == "too_many_sites")

        // refusal while locked
        let onRule = SleepRule(enabled: true, sites: ["example.com"], apps: [])
        check("locked: turning the rule off is refused", code(ap(ruleReq(false, sites: nil, apps: nil), onRule, true, day)) == "locked")
        check("locked: turning the rule on is refused", code(ap(ruleReq(true), nil, true, day)) == "locked")
        check("locked: changing the lists is refused", code(ap(ruleReq(true, sites: ["a.com"]), onRule, true, day)) == "locked")
        if case .success(let off) = ap(ruleReq(false, sites: nil, apps: nil), onRule, false, day) {
            check("rule: off keeps the lists for next time", !off.enabled && off.sites == ["example.com"])
        } else { check("rule: off accepted when unlocked", false) }

        // turning on inside the window applies from the next window
        let night = local("2026-12-06 01:00:00", tz)
        if case .success(let r) = ap(ruleReq(true), nil, false, night) {
            check("rule: on at 01:00 skips the current window", r.lastRunStart == iso(local("2026-12-06 00:00:00", tz)))
            check("decision: skipped window does not start", sleepStartDecision(rule: r, now: night, timeZone: tz, lockRunning: false) == .none("ran_tonight"))
            check("next: skipped window -> next night",
                  sleepRuleNext(rule: r, now: night, timeZone: tz)?.start == local("2026-12-07 00:00:00", tz))
        } else { check("rule: on at 01:00 accepted", false) }
        var keep = onRule; keep.lastRunStart = nil
        if case .success(let r) = ap(ruleReq(true, sites: ["a.com"]), keep, false, night) {
            check("rule: list change inside the window (already on) keeps tonight", r.lastRunStart == nil)
        } else { check("rule: list change accepted", false) }

        // window maths across midnight
        let w = SleepWindow.nightly
        check("window: 00:00-06:00 is 360 min", w.length == 360 && w.text == "00:00-06:00")
        let at2330 = local("2026-12-05 23:30:00", tz)
        check("window: 23:30 is outside", currentSleepOccurrence(at2330, w, timeZone: tz) == nil)
        check("window: next after 23:30 is 00:00-06:00 tomorrow",
              nextSleepOccurrence(after: at2330, w, timeZone: tz) == WindowOccurrence(start: local("2026-12-06 00:00:00", tz), end: local("2026-12-06 06:00:00", tz)))
        check("window: 00:00 exactly is inside", currentSleepOccurrence(local("2026-12-06 00:00:00", tz), w, timeZone: tz)?.start == local("2026-12-06 00:00:00", tz))
        check("window: 05:59:59 is inside", currentSleepOccurrence(local("2026-12-06 05:59:59", tz), w, timeZone: tz) != nil)
        check("window: 06:00 exactly is outside", currentSleepOccurrence(local("2026-12-06 06:00:00", tz), w, timeZone: tz) == nil)
        check("window: next after 06:00 is tomorrow night",
              nextSleepOccurrence(after: local("2026-12-06 06:00:00", tz), w, timeZone: tz)?.start == local("2026-12-07 00:00:00", tz))
        let cross = SleepWindow(start: 23 * 60 + 58, end: 2)
        check("window: 23:58-00:02 test window spans midnight",
              currentSleepOccurrence(local("2026-12-06 00:01:00", tz), cross, timeZone: tz)
                == WindowOccurrence(start: local("2026-12-05 23:58:00", tz), end: local("2026-12-06 00:02:00", tz)))
        check("window: 23:59 inside the midnight test window",
              currentSleepOccurrence(local("2026-12-05 23:59:00", tz), cross, timeZone: tz)?.end == local("2026-12-06 00:02:00", tz))
        // DST (Europe/London): spring forward 2027-03-28 01:00 -> 02:00, fall back 2026-10-25 02:00 -> 01:00
        let spring = currentSleepOccurrence(local("2027-03-28 03:00:00", tz), w, timeZone: tz)
        check("DST spring: window is 5 h and ends 06:00 local",
              spring.map { $0.end.timeIntervalSince($0.start) } == 5 * 3600 && spring?.end == local("2027-03-28 06:00:00", tz))
        let autumn = currentSleepOccurrence(local("2026-10-25 04:00:00", tz), w, timeZone: tz)
        check("DST autumn: window is 7 h and ends 06:00 local",
              autumn.map { $0.end.timeIntervalSince($0.start) } == 7 * 3600 && autumn?.end == local("2026-10-25 06:00:00", tz))
        if let a = autumn {
            check("DST autumn: 7 h sleep lock passes the caps",
                  code(validateStart(sleepStartRequest(a, rule: onRule), now: a.start, timeZone: tz)) == "ok")
        }
        // a zone whose DST change is at midnight (00:00 does not exist): still one window ending 06:00
        let scl = TimeZone(identifier: "America/Santiago")!
        let sclNight = currentSleepOccurrence(local("2026-09-06 03:00:00", scl), w, timeZone: scl)
        let sclHour = sclNight.map { d -> Int in var c = Calendar(identifier: .gregorian); c.timeZone = scl; return c.component(.hour, from: d.end) }
        check("DST at midnight (Santiago): window exists, ends 06:00, at most 6 h",
              sclNight != nil && sclHour == 6 && (sclNight.map { $0.end.timeIntervalSince($0.start) <= 6 * 3600 } ?? false))

        // start decision
        let ruleOn = onRule
        let n0130 = local("2026-12-06 01:30:00", tz)
        check("decision: in window, nothing running -> start",
              sleepStartDecision(rule: ruleOn, now: n0130, timeZone: tz, lockRunning: false)
                == .start(WindowOccurrence(start: local("2026-12-06 00:00:00", tz), end: local("2026-12-06 06:00:00", tz))))
        var ran = ruleOn; ran.lastRunStart = iso(local("2026-12-06 00:00:00", tz))
        check("decision: already ran tonight -> no start", sleepStartDecision(rule: ran, now: n0130, timeZone: tz, lockRunning: false) == .none("ran_tonight"))
        check("decision: ran last night, tonight is new -> start",
              sleepStartDecision(rule: ran, now: local("2026-12-07 00:00:05", tz), timeZone: tz, lockRunning: false) != .none("ran_tonight"))
        check("decision: lock running -> wait", sleepStartDecision(rule: ruleOn, now: n0130, timeZone: tz, lockRunning: true) == .none("lock_running"))
        check("decision: outside window -> none", sleepStartDecision(rule: ruleOn, now: at2330, timeZone: tz, lockRunning: false) == .none("outside_window"))
        check("decision: rule off -> none",
              sleepStartDecision(rule: SleepRule(enabled: false, sites: ["a.com"], apps: []), now: n0130, timeZone: tz, lockRunning: false) == .none("disabled"))
        check("decision: no rule file -> none", sleepStartDecision(rule: nil, now: n0130, timeZone: tz, lockRunning: false) == .none("disabled"))
        check("next: by day -> tonight 00:00-06:00",
              sleepRuleNext(rule: ruleOn, now: day, timeZone: tz)?.start == local("2026-12-06 00:00:00", tz)
              && sleepRuleNext(rule: ruleOn, now: day, timeZone: tz)?.end == local("2026-12-06 06:00:00", tz))
        check("next: study lock running into the window -> tonight's window (pending)",
              sleepRuleNext(rule: ruleOn, now: n0130, timeZone: tz)?.start == local("2026-12-06 00:00:00", tz))
        check("next: rule off -> nil", sleepRuleNext(rule: nil, now: day, timeZone: tz) == nil)

        // gapless hand-over (pure: old state -> new state)
        var study = LockState(kind: "study", start: "2026-12-05T23:10:00Z", end: "2026-12-06T01:10:00Z",
                              sites: ["example.com"], apps: ["com.apple.Chess"], pfToken: "4242", ended: false, endedAt: nil)
        study.resolvedIPs = ["93.184.215.14"]
        let hNow = local("2026-12-06 01:10:00", tz)
        let occ = WindowOccurrence(start: local("2026-12-06 00:00:00", tz), end: local("2026-12-06 06:00:00", tz))
        let bigRule = SleepRule(enabled: true, sites: ["example.com", "bilibili.com"], apps: ["com.apple.Chess"])
        if case .success(let plan) = validateStart(sleepStartRequest(occ, rule: bigRule), now: hNow, timeZone: tz) {
            let h = handOverState(from: study, plan: plan, now: hNow)
            check("handover: new state is a running sleep lock until 06:00",
                  h.kind == "sleep" && !h.ended && h.endedAt == nil && h.end == iso(occ.end) && h.start == iso(hNow))
            check("handover: pf token kept (pf never disabled in between)", h.pfToken == "4242")
            check("handover: sleep lists in force", h.sites == ["example.com", "bilibili.com"] && h.apps == ["com.apple.Chess"])
            check("handover: saved IPs kept when every old site is still blocked", h.resolvedIPs == ["93.184.215.14"])
            check("handover: remembers the study lock it replaced",
                  h.handoverFrom == HandoverFrom(kind: "study", start: study.start, end: study.end))
            let enc2 = JSONEncoder(); enc2.outputFormatting = [.sortedKeys]
            let back = (try? enc2.encode(h)).flatMap { try? JSONDecoder().decode(LockState.self, from: $0) }
            check("handover: state round trip keeps handover_from", back?.handoverFrom == h.handoverFrom
                  && String(decoding: (try? enc2.encode(h)) ?? Data(), as: UTF8.self).contains("\"handover_from\""))
        } else { check("handover: sleep plan validates", false) }
        let small = SleepRule(enabled: true, sites: ["bilibili.com"], apps: [])
        if case .success(let plan) = validateStart(sleepStartRequest(occ, rule: small), now: hNow, timeZone: tz) {
            check("handover: saved IPs dropped when an old site is not in the sleep list",
                  handOverState(from: study, plan: plan, now: hNow).resolvedIPs == nil)
        }
        check("handover: old state files without handover_from still decode",
              (try? JSONDecoder().decode(LockState.self, from: Data("{\"version\":1,\"kind\":\"sleep\",\"start\":\"2026-12-06T00:00:00Z\",\"end\":\"2026-12-06T06:00:00Z\",\"sites\":[],\"apps\":[],\"ended\":false}".utf8)))?.handoverFrom == nil)
        check("cleanup job: waits the grace after the end", !cleanupJobShouldEnd(end: hNow, now: hNow.addingTimeInterval(14)))
        check("cleanup job: ends the lock after the grace", cleanupJobShouldEnd(end: hNow, now: hNow.addingTimeInterval(15)))

        // test window bounds
        let tw = { (a: String, b: String) in code(validateTestWindow(TestWindowRequest(start: a, end: b))) }
        check("test window: 1 min rejected", tw("14:00", "14:01") == "bad_test_window")
        check("test window: 2 min accepted", tw("14:00", "14:02") == "ok")
        check("test window: 3 min accepted", tw("14:04", "14:07") == "ok")
        check("test window: 10 min accepted", tw("14:00", "14:10") == "ok")
        check("test window: 11 min rejected", tw("14:00", "14:11") == "bad_test_window")
        check("test window: equal times rejected", tw("14:00", "14:00") == "bad_test_window")
        check("test window: 23:58-00:02 across midnight accepted", tw("23:58", "00:02") == "ok")
        check("test window: across 06:00 rejected", tw("05:58", "06:01") == "bad_test_window")
        check("test window: starting 06:00 accepted", tw("06:00", "06:03") == "ok")
        check("test window: bad format rejected", tw("7:05", "7:08") == "bad_test_window" && tw("24:00", "00:03") == "bad_test_window")
        if case .success(let r) = ap(ruleReq(true, tw: ("14:04", "14:07")), nil, false, day) {
            check("test window: replaces 00:00-06:00", r.window.text == "14:04-14:07" && r.isTest
                  && sleepRuleNext(rule: r, now: day, timeZone: tz)?.start == local("2026-12-05 14:04:00", tz))
            if case .success(let back) = ap(ruleReq(true), r, false, day) {
                check("test window: cleared by sending enabled again without it", back.window == .nightly && !back.isTest)
            }
            let occT = WindowOccurrence(start: local("2026-12-05 14:04:00", tz), end: local("2026-12-05 14:07:00", tz))
            check("test window: its sleep lock passes the caps",
                  code(validateStart(sleepStartRequest(occT, rule: r), now: occT.start, timeZone: tz)) == "ok")
        } else { check("test window: rule accepted", false) }
        check("test window: out of bounds rule rejected", code(ap(ruleReq(true, tw: ("14:00", "14:30")), nil, false, day)) == "bad_test_window")
        let ruleFile = SleepRule(enabled: true, sites: ["a.com"], apps: [], testStart: "14:04", testEnd: "14:07", lastRunStart: "2026-12-05T14:04:00Z")
        let rf = (try? JSONEncoder().encode(ruleFile)).flatMap { try? JSONDecoder().decode(SleepRule.self, from: $0) }
        check("rule file: round trip", rf == ruleFile)
    }
}
