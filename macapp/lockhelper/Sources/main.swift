// amadeus-lockhelper: Amadeus Lock phase 0 spike.
//
//   amadeus-lockhelper daemon                      (launchd, root)  socket server + enforcement
//   amadeus-lockhelper cleanup                     (launchd, root)  remove rules if the lock has ended
//   amadeus-lockhelper status                      (any user)
//   amadeus-lockhelper start-test --minutes N --site D --app BUNDLE_ID   (any user, N = 1-10)
//   amadeus-lockhelper selftest                    (any user, no root)
//
// There is deliberately no stop command.

import Foundation
import Darwin

func usage() -> Never {
    let text = """
    usage:
      amadeus-lockhelper daemon
      amadeus-lockhelper cleanup
      amadeus-lockhelper status
      amadeus-lockhelper start-test --minutes N [--site DOMAIN ...] [--app BUNDLE_ID ...]   (N = 1-10)
      amadeus-lockhelper selftest
    """
    FileHandle.standardError.write(Data((text + "\n").utf8))
    exit(2)
}

func requireRoot(_ mode: String) {
    if geteuid() != 0 {
        FileHandle.standardError.write(Data("amadeus-lockhelper \(mode): must run as root (launchd)\n".utf8))
        exit(1)
    }
}

let args = Array(CommandLine.arguments.dropFirst())
guard let mode = args.first else { usage() }

switch mode {
case "daemon":
    requireRoot(mode)
    Daemon().run()

case "cleanup":
    requireRoot(mode)
    exit(runCleanupJob())

case "status":
    if args.count != 1 { usage() }
    let (reply, ok) = sendRequest(["cmd": "status"])
    print(reply)
    exit(ok ? 0 : 1)

case "start-test":
    var minutes: Int? = nil
    var sites: [String] = [], apps: [String] = []
    var i = 1
    while i < args.count {
        guard i + 1 < args.count else { usage() }
        let value = args[i + 1]
        switch args[i] {
        case "--minutes": minutes = Int(value)
        case "--site": sites.append(value.lowercased())
        case "--app": apps.append(value)
        default: usage()
        }
        i += 2
    }
    guard let m = minutes, (1...10).contains(m) else {
        FileHandle.standardError.write(Data("--minutes must be an integer from 1 to 10\n".utf8))
        exit(2)
    }
    if sites.isEmpty && apps.isEmpty {
        FileHandle.standardError.write(Data("give at least one --site or --app\n".utf8))
        exit(2)
    }
    let end = formatISO(Date().addingTimeInterval(TimeInterval(m * 60)))
    let (reply, ok) = sendRequest(["cmd": "start", "kind": "test", "end": end, "sites": sites, "apps": apps])
    print(reply)
    exit(ok ? 0 : 1)

case "selftest":
    exit(Selftest.run() ? 0 : 1)

default:
    usage()
}
