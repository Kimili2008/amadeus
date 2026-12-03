import AppKit
import AVFoundation
import EventKit
import ApplicationServices

@MainActor
final class CalendarService {
    let store = EKEventStore()
    var onChange: (() -> Void)?

    private var exportTimer: Timer?

    init() {
        NotificationCenter.default.addObserver(forName: .EKEventStoreChanged, object: store, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.exportSnapshot(); self?.onChange?() }
        }
    }

    // MARK: snapshot for the Amadeus core (AMA-20)
    // The core never touches EventKit (no TCC for Python); it only reads this file.

    static let snapshotURL: URL = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/Amadeus/calendar.json")

    /// Export now and every 60 s (also on EKEventStoreChanged, selection change, access change).
    func startExporting() {
        exportSnapshot()
        exportTimer?.invalidate()
        exportTimer = Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.exportSnapshot() }
        }
    }

    /// Events of the SELECTED calendars, today 00:00 .. +8 days, written atomically. Never prompts.
    func exportSnapshot() {
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime]
        iso.timeZone = TimeZone.current
        let day = DateFormatter(); day.dateFormat = "yyyy-MM-dd"; day.timeZone = TimeZone.current
        let cal = Calendar.current
        let start = cal.startOfDay(for: Date())
        let end = cal.date(byAdding: .day, value: 8, to: start)!
        var d: [String: Any] = [
            "version": 1, "generated_at": iso.string(from: Date()), "status": status,
            "timezone": TimeZone.current.identifier,
            "range": ["start": iso.string(from: start), "end": iso.string(from: end)],
            "calendars": [], "events": [],
        ]
        if status == "granted" {
            let off = Settings.shared.disabledCalendars
            let cals = store.calendars(for: .event)
            d["calendars"] = cals.map { c -> [String: Any] in
                ["id": c.calendarIdentifier, "title": c.title, "on": !off.contains(c.calendarIdentifier)]
            }
            let on = cals.filter { !off.contains($0.calendarIdentifier) }
            if !on.isEmpty {
                let pred = store.predicateForEvents(withStart: start, end: end, calendars: on)
                d["events"] = store.events(matching: pred).sorted { $0.startDate < $1.startDate }.map { e -> [String: Any] in
                    let id = "\(e.calendarItemExternalIdentifier ?? e.eventIdentifier ?? UUID().uuidString)@\(Int(e.startDate.timeIntervalSince1970))"
                    var item: [String: Any] = [
                        "id": id, "title": e.title ?? "(no title)",
                        "start": iso.string(from: e.startDate), "end": iso.string(from: e.endDate),
                        "all_day": e.isAllDay, "calendar": e.calendar?.title ?? "",
                        "calendar_id": e.calendar?.calendarIdentifier ?? "",
                    ]
                    if e.isAllDay { item["date"] = day.string(from: e.startDate) }
                    if let loc = e.location, !loc.isEmpty { item["location"] = loc }
                    return item
                }
            }
        }
        do {
            let url = Self.snapshotURL
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            let data = try JSONSerialization.data(withJSONObject: d, options: [.prettyPrinted, .sortedKeys])
            let tmp = url.deletingLastPathComponent().appendingPathComponent(".calendar.json.tmp")
            try data.write(to: tmp)
            if rename(tmp.path, url.path) != 0 { throw POSIXError(.EIO) }  // atomic replace
        } catch {
            Log.info("calendar: snapshot write failed (\(error.localizedDescription))")
        }
    }

    var status: String {
        switch EKEventStore.authorizationStatus(for: .event) {
        case .notDetermined: return "notDetermined"
        case .restricted: return "restricted"
        case .denied: return "denied"
        case .fullAccess: return "granted"
        case .writeOnly: return "writeOnly"
        @unknown default: return "unknown"
        }
    }

    func request() {
        Log.info("calendar: requesting full access to events")
        store.requestFullAccessToEvents { granted, error in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    Log.info("calendar: access \(granted ? "granted" : "not granted")\(error.map { " (\($0.localizedDescription))" } ?? "")")
                    self.store.reset()
                    self.exportSnapshot()
                    self.onChange?()
                }
            }
        }
    }

    func toggle(_ id: String) {
        var off = Settings.shared.disabledCalendars
        if off.contains(id) { off.remove(id) } else { off.insert(id) }
        Settings.shared.disabledCalendars = off
        exportSnapshot()
        onChange?()
    }

    func json() -> [String: Any] {
        var d: [String: Any] = ["status": status, "calendars": [], "today": []]
        guard status == "granted" else { return d }
        let off = Settings.shared.disabledCalendars
        let cals = store.calendars(for: .event).sorted { $0.title.localizedCaseInsensitiveCompare($1.title) == .orderedAscending }
        d["calendars"] = cals.map { c -> [String: Any] in
            ["id": c.calendarIdentifier, "title": c.title, "color": Self.hex(c.color), "on": !off.contains(c.calendarIdentifier),
             "source": c.source?.title ?? ""]
        }
        let on = cals.filter { !off.contains($0.calendarIdentifier) }
        if !on.isEmpty {
            let cal = Calendar.current
            let start = cal.startOfDay(for: Date())
            let end = cal.date(byAdding: .day, value: 1, to: start)!
            let pred = store.predicateForEvents(withStart: start, end: end, calendars: on)
            let f = DateFormatter(); f.dateFormat = "HH:mm"
            d["today"] = store.events(matching: pred).sorted { $0.startDate < $1.startDate }.prefix(12).map { e -> [String: Any] in
                ["time": f.string(from: e.startDate), "end": f.string(from: e.endDate), "title": e.title ?? "(no title)",
                 "cal": e.calendar?.title ?? "", "allDay": e.isAllDay]
            }
        }
        return d
    }

    private static func hex(_ c: NSColor?) -> String {
        guard let c = c?.usingColorSpace(.sRGB) else { return "#ffb43c" }
        return String(format: "#%02x%02x%02x", Int(c.redComponent * 255), Int(c.greenComponent * 255), Int(c.blueComponent * 255))
    }
}

@MainActor
enum Permissions {
    static var mic: String {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: return "granted"
        case .denied: return "denied"
        case .restricted: return "restricted"
        case .notDetermined: return "notDetermined"
        @unknown default: return "notDetermined"
        }
    }

    static var accessibility: String { AXIsProcessTrusted() ? "granted" : "needed" }

    static func requestMic(_ done: @escaping () -> Void) {
        if mic == "denied" || mic == "restricted" { openPane("Privacy_Microphone"); return }
        Log.info("permissions: requesting microphone")
        AVCaptureDevice.requestAccess(for: .audio) { ok in
            DispatchQueue.main.async {
                MainActor.assumeIsolated { Log.info("permissions: microphone \(ok ? "granted" : "denied")"); done() }
            }
        }
    }

    static func requestAccessibility() {
        Log.info("permissions: accessibility prompt")
        let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
        let trusted = AXIsProcessTrustedWithOptions([key: true] as CFDictionary)
        if !trusted { openPane("Privacy_Accessibility") }
    }

    static func openPane(_ anchor: String) {
        if let u = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(anchor)") {
            NSWorkspace.shared.open(u)
        }
    }
}
