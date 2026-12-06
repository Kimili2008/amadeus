import Foundation

/// CALLFIX4: when the transparent mini phone may be shown. Pure (Foundation only) so build/callfix4-check can
/// test it with a tiny main.
///
/// The mini layout has a transparent page background. If the page switches to mini while OLV's login overlay
/// (amadeus-ui `#amd-login`, `body.amd-locked`) is up, the login form floats in a transparent window. So mini is
/// allowed only when the companion page has finished loading AND the login is done. A mini request made earlier
/// (lock running at launch, a call borrowing the window) is kept and carried out as soon as both hold.
/// A remembered session (no login overlay at load) is ready at once: behaviour unchanged.
struct MiniGate: Equatable {
    private(set) var pageLoaded = false
    private(set) var loginShown = false   // known from the page at load and from its "login" messages
    private(set) var pending = false      // mini was asked for while not ready

    var ready: Bool { pageLoaded && !loginShown }

    enum Action: Equatable {
        case none
        case enterMini       // switch the page to mini now
        case leaveMini       // the page went mini on its own too early: put it back to the big layout
        case acceptMini      // MINIFIX: the page is mini and may stay so: the app's state follows it now
    }

    /// A (re)load starts: the page drops mini itself; nothing is pending any more.
    mutating func pageStarted() { pageLoaded = false; loginShown = false; pending = false }

    /// The page finished loading; `loginShown` read from the page (`body.amd-locked`).
    mutating func pageFinished(loginShown shown: Bool) -> Action {
        pageLoaded = true
        loginShown = shown
        return flush()
    }

    /// The page reports its login overlay shown (true) or dismissed (false).
    mutating func login(shown: Bool) -> Action {
        loginShown = shown
        return flush()
    }

    /// The app wants mini (LockController: a lock is running).
    mutating func requestMini() -> Action {
        if ready { pending = false; return .enterMini }
        pending = true
        return .none
    }

    /// The page reports it switched to mini by itself (e.g. a call borrowing the hidden window at launch).
    mutating func pageEnteredMini() -> Action {
        if ready { return .none }
        pending = true
        return .leaveMini
    }

    /// MINIFIX: the page says mini while the gate is not ready. `overlayUp` is `body.amd-locked` read from the page
    /// right now: the login message can be missing (an old cached page script, or a path that never posts it), so
    /// the cached flag is not trusted alone. Overlay gone = the login is done.
    mutating func pageEnteredMini(overlayUp: Bool) -> Action {
        if pageLoaded && !overlayUp {
            loginShown = false
            pending = false
            return .acceptMini
        }
        return pageEnteredMini()
    }

    /// MINIFIX invariant: the app's mini state must follow the page. nil = already in step; otherwise the value the
    /// app must take (e.g. it asked the page to leave mini and the page stayed mini).
    static func follow(appMini: Bool, pageMini: Bool) -> Bool? {
        appMini == pageMini ? nil : pageMini
    }

    /// The app leaves mini on purpose: forget a pending request.
    mutating func cancel() { pending = false }

    private mutating func flush() -> Action {
        guard ready, pending else { return .none }
        pending = false
        return .enterMini
    }
}
