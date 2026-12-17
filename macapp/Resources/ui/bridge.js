/* Amadeus local UI bridge.
   Inside the app:  window.webkit.messageHandlers.amadeus exists; we post {cmd, ...} and the app
                    pushes state by calling window.amadeusUpdate(state).
   Outside the app: (plain browser / headless Chrome screenshots) a demo state is used. */
(function () {
  "use strict";
  const handler = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.amadeus;
  const winHost = !!(
    window.__AMADEUS_WIN__ ||
    window.pywebview ||
    new URLSearchParams(location.search).get("host") === "win11"
  );
  const inApp = !!handler || winHost;
  if (inApp) document.documentElement.classList.add("inapp");

  const pendingWinQueue = [];
  function flushWinQueue() {
    if (!(window.pywebview && window.pywebview.api && window.pywebview.api.send)) return false;
    while (pendingWinQueue.length > 0) {
      const m = pendingWinQueue.shift();
      try { window.pywebview.api.send(m); } catch (e) { /* ignore */ }
    }
    return true;
  }
  window.addEventListener("pywebviewready", flushWinQueue);

  // Public builds ship without amadeus-logo.png: swap a failed logo <img> for a CSS text wordmark.
  window.AM_logoFallback = function (img) {
    const w = document.createElement("span");
    w.className = "wordmark";
    w.textContent = img.alt || "Amadeus";
    img.replaceWith(w);
  };

  const listeners = [];
  const AM = {
    inApp,
    state: null,
    send(cmd, extra) {
      const msg = Object.assign({ cmd }, extra || {});
      if (handler) { try { handler.postMessage(msg); } catch (e) { /* ignore */ } }
      else if (winHost) {
        if (!flushWinQueue() || !(window.pywebview && window.pywebview.api && window.pywebview.api.send)) {
          pendingWinQueue.push(msg);
        } else {
          try { window.pywebview.api.send(msg); } catch (e) { /* ignore */ }
        }
      } else { AM.demoCommand(msg); }
    },
    onState(fn) { listeners.push(fn); if (AM.state) fn(AM.state); },
    param(name) { return new URLSearchParams(location.search).get(name); },
    esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); },
    pad2(n) { return (n < 10 ? "0" : "") + n; },
    clock() { const d = new Date(); return AM.pad2(d.getHours()) + ":" + AM.pad2(d.getMinutes()); },
    uptime(sec) {
      if (sec == null || sec < 0) return "";
      sec = Math.floor(sec);
      if (sec < 60) return sec + "s";
      const m = Math.floor(sec / 60), h = Math.floor(m / 60), d = Math.floor(h / 24);
      if (d > 0) return d + "d" + (h % 24) + "h";
      if (h > 0) return h + "h" + AM.pad2(m % 60) + "m";
      return m + "m";
    },
    unitsUp(s) { return (s.services || []).filter((u) => u.state === "running" || u.state === "attached").length; },
    anyError(s) { return (s.services || []).some((u) => u.state === "error"); },
    /* status row: signal bars = units up, battery = units up */
    statusRow(s, label) {
      const up = AM.unitsUp(s), n = (s.services || []).length || 3;
      const bars = [0, 1, 2, 3].map((i) => `<i class="${i < Math.round(up / n * 4) ? "" : "o"}"></i>`).join("");
      const bat = [0, 1, 2].map((i) => `<i class="${i < up ? "" : "o"}"></i>`).join("");
      return `<span class="sig">${bars}</span><span class="d">${AM.esc(label)}</span><span class="clk">${AM.clock()}</span><span class="bat">${bat}</span>`;
    },
    stateWord(u) {
      switch (u.state) {
        case "running": return { cls: "", word: "RUN" };
        case "attached": return { cls: "", word: "RUN" };
        case "starting": return { cls: "wait", word: "START" };
        case "restarting": return { cls: "wait", word: "RST" };
        case "hung": return { cls: "err", word: "HUNG" };   // COREHEALTH: listening, /health unanswered
        case "error": return { cls: "err", word: "ERR" };
        default: return { cls: "stop", word: "STOP" };
      }
    },
    keyChips(h) {
      if (!h || !h.keys || !h.keys.length) return `<span class="d" style="font-size:12px">— unassigned —</span>`;
      return h.keys.map((k) => `<span class="ck"${k.wide ? ' style="min-width:88px"' : ""}>${AM.esc(k.glyph)}<small>${AM.esc(k.label)}</small></span>`).join('<span class="plus">+</span>');
    },
    keyShort(h) { return h && h.short ? h.short : ""; },
  };
  window.AM = AM;

  window.amadeusUpdate = function (s) {
    AM.state = s;
    for (const fn of listeners) { try { fn(s); } catch (e) { console.error(e); } }
  };

  /* ---------------- demo data (browser only) ---------------- */
  function hk(mods, glyph, label, short, wide) {
    const keys = [];
    if (mods.includes("ctrl")) keys.push({ glyph: "⌃", label: "CTRL" });
    if (mods.includes("opt")) keys.push({ glyph: "⌥", label: "OPT" });
    if (mods.includes("shift")) keys.push({ glyph: "⇧", label: "SHIFT" });
    if (mods.includes("cmd")) keys.push({ glyph: "⌘", label: "CMD" });
    keys.push({ glyph, label, wide: !!wide });
    return { keys, short };
  }
  AM.demoState = function () {
    const err = AM.param("demo") === "fault";
    return {
      demo: true,
      version: "1.0.0", build: "2026.12.03", bundleId: "com.kimi.amadeus",
      logDir: "~/Library/Logs/Amadeus",
      services: [
        { id: "olv", name: "OLV", port: 12393, state: "running", owned: true, pid: 48211, uptime: 8040, restarts: 0, supervise: true, detail: "" },
        err ? { id: "core", name: "CORE", port: 12394, state: "error", owned: true, pid: null, uptime: null, restarts: 3, supervise: true, detail: "exit 1", errText: "piper_tts not found.\nRestarted 3× in 10 min, then gave up." }
            : { id: "core", name: "CORE", port: 12394, state: "running", owned: true, pid: 48207, uptime: 8040, restarts: 0, supervise: true, detail: "" },
        { id: "hands", name: "HANDS", port: 12396, state: "attached", owned: false, pid: 901, uptime: 2460, restarts: 0, supervise: true, detail: "Hammerspoon" },
      ],
      launcher: { pid: 48190, running: true, script: "~/Developer/kurisu-tts/start-all.sh" },
      mic: { live: true, known: true },
      dim: { on: true, level: 40 },
      clickThrough: false, onTop: false, visible: true,
      devMode: false, idleSeconds: 60, proactive: true, startClickThrough: false,
      launchAtLogin: { on: false, status: "not registered" },
      hotkeys: {
        showHide: hk(["ctrl", "opt"], "A", "KEY", "⌃⌥A"),
        mute: hk(["ctrl", "opt"], "M", "KEY", "⌃⌥M"),
        dim: hk(["ctrl", "opt"], "D", "KEY", "⌃⌥D"),
        talk: hk(["ctrl", "opt"], "␣", "SPACE", "⌃⌥SPACE", true),
        clickThrough: hk(["ctrl", "opt"], "T", "KEY", "⌃⌥T"),
        sizeUp: hk(["ctrl", "opt"], "=", "KEY", "⌃⌥="),
        sizeDown: hk(["ctrl", "opt"], "−", "KEY", "⌃⌥−"),
        sizeReset: hk(["ctrl", "opt"], "0", "KEY", "⌃⌥0"),
      },
      recording: AM.param("rec") || null,
      calendar: {
        status: "granted",
        calendars: [
          { id: "c1", title: "University", color: "#ffb43c", on: true },
          { id: "c2", title: "Personal", color: "#c2551d", on: true },
          { id: "c3", title: "Holidays in UK", color: "#9a6a2c", on: false },
        ],
        today: [
          { time: "09:00", end: "10:00", title: "Tutorial", cal: "University", allDay: false },
          { time: "14:30", end: "16:00", title: "Lab session", cal: "University", allDay: false },
          { time: "19:00", end: "20:00", title: "Call home", cal: "Personal", allDay: false },
        ],
      },
      calls: { // AMA-23
        enabled: true, when: { hidden: true, mini: true, locked: true }, cooldownMin: 10, ringSeconds: 37,
        ringtone: "gate-of-steiner.mp3", previewing: AM.param("preview") === "1", phase: "idle", deferred: false, lastRing: "23:41",
        dir: "~/Developer/amadeus-app/private/ringtones", dirOk: true,
        ringtones: [
          { id: "beginning-of-fight.mp3", name: "beginning-of-fight.mp3", dur: "0:37" },
          { id: "gate-of-steiner.mp3", name: "gate-of-steiner.mp3", dur: "0:38" },
        ],
      },
      perms: { mic: AM.param("mic") || "granted", ax: AM.param("ax") || "needed", cal: AM.param("cal") || "notDetermined" },
    };
  };
  AM.demoCommand = function (msg) {
    const s = AM.state; if (!s) return;
    switch (msg.cmd) {
      case "mic": s.mic.live = !s.mic.live; break;
      case "dim": if (msg.level != null) { s.dim.level = msg.level; s.dim.on = msg.level > 0; } else s.dim.on = !s.dim.on; break;
      case "clickThrough": s.clickThrough = !s.clickThrough; break;
      case "onTop": s.onTop = !s.onTop; break;
      case "showHide": s.visible = !s.visible; break;
      case "devMode": s.devMode = !s.devMode; break;
      case "proactive": s.proactive = !s.proactive; break;
      case "startClickThrough": s.startClickThrough = !s.startClickThrough; break;
      case "launchAtLogin": s.launchAtLogin.on = !s.launchAtLogin.on; break;
      case "idle": s.idleSeconds = msg.seconds; break;
      case "supervise": { const u = s.services.find((x) => x.id === msg.unit); if (u) u.supervise = !u.supervise; break; }
      case "hotkeyRecord": s.recording = msg.action; break;
      case "hotkeyCancel": s.recording = null; break;
      case "hotkeyClear": s.hotkeys[msg.action] = { keys: [], short: "" }; break;
      case "calToggle": { const c = s.calendar.calendars.find((x) => x.id === msg.id); if (c) c.on = !c.on; break; }
      case "callsEnabled": s.calls.enabled = !s.calls.enabled; break;
      case "callWhen": s.calls.when[msg.which] = !s.calls.when[msg.which]; break;
      case "callCooldown": s.calls.cooldownMin = msg.minutes; break;
      case "ringSet": s.calls.ringtone = msg.id; break;
      case "ringStep": { const t = s.calls.ringtones, i = t.findIndex((x) => x.id === s.calls.ringtone); s.calls.ringtone = t[(i + msg.by + t.length) % t.length].id; break; }
      case "ringPreview": s.calls.previewing = !s.calls.previewing; break;
      default: return;
    }
    window.amadeusUpdate(s);
  };

  document.addEventListener("DOMContentLoaded", () => {
    if (inApp) AM.send("ready", { page: document.body.dataset.page || "" });
    else window.amadeusUpdate(AM.demoState());
    setInterval(() => { for (const el of document.querySelectorAll(".clk")) el.textContent = AM.clock(); }, 10000);
  });
})();
