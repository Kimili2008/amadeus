/* AMADEUS desktop windows (Windows shell only; desktop/amadeus_desktop/float_window.py does the window work).
   - Mini mode = the phone alone on the desktop: the shell cuts the window to the parts of the page reported here.
   - Stage pop-out = a window without the Windows frame: the page's title bar moves it (the system does the moving,
     so it snaps like any window), its edges resize it, double-click maximizes, F11 / the button = full screen.
   In a plain browser available() is false and nothing changes. Revert: remove its <script> tag. */
(function () {
  "use strict";
  const A = (window.amadeus = window.amadeus || {});
  const api = () => window.pywebview && window.pywebview.api && window.pywebview.api.send;
  const root = document.documentElement, has = (c) => document.body.classList.contains(c);
  const dpr = () => window.devicePixelRatio || 1;

  const css = document.createElement("style");
  css.textContent =
    "html.amd-float #amadeus-phone .ph-shadow,html.amd-float #amdph-hint-tog,html.amd-float #amdph-hint,html.amd-float #snap-hint{display:none !important}" +
    "html.amd-float #amdph-mini-bg,html.amd-float #root{transition:none !important}" +
    ["n", "s"].map((e) => "html.amd-edge-" + e + " *{cursor:ns-resize !important}").join("") +
    ["e", "w"].map((e) => "html.amd-edge-" + e + " *{cursor:ew-resize !important}").join("") +
    ["nw", "se"].map((e) => "html.amd-edge-" + e + " *{cursor:nwse-resize !important}").join("") +
    ["ne", "sw"].map((e) => "html.amd-edge-" + e + " *{cursor:nesw-resize !important}").join("") +
    "body.amd-stage-solo .amd-title{cursor:move}" +
    // the window changes size: no stock slide of the stage towards its new place
    'html.amd-win-swap body [data-amd="stage"],html.amd-win-swap body [data-amd="side"],html.amd-win-swap body #root > div:has(> #live2d-internal-wrapper){transition:none !important}';
  document.head.appendChild(css);

  // The shell runs every call on its own thread: send one at a time so they arrive in order.
  let chain = Promise.resolve();
  function post(make) {
    const p = chain.then(() => {
      const msg = typeof make === "function" ? make() : make;
      if (!msg || !api()) return null;
      return Promise.race([window.pywebview.api.send(msg), new Promise((r) => setTimeout(r, 1500))]);
    }).catch(() => null);
    chain = p;
    return p;
  }
  // next frame; a window that is not being drawn gets no frames, so never wait long for one
  const frame = () => new Promise((r) => { requestAnimationFrame(r); setTimeout(r, 60); });

  /* ---------------------------------------------------------------- phone on the desktop */
  let on = false, leaving = false, last = "", changedAt = 0, loopId = 0;

  function shape(n, s) {
    const r = n.getBoundingClientRect(), cs = getComputedStyle(n);
    if (cs.display === "none" || r.width < 1 || r.height < 1) return null;
    const k = (v) => (parseFloat(v) || 0) * s;
    return {
      x: r.left, y: r.top, w: r.width, h: r.height,
      r: [k(cs.borderTopLeftRadius), k(cs.borderTopRightRadius), k(cs.borderBottomRightRadius), k(cs.borderBottomLeftRadius)],
    };
  }
  function collect() {
    const ph = document.getElementById("amadeus-phone");
    if (!ph) return null;
    const s = ph.getBoundingClientRect().width / (ph.offsetWidth || 1);
    const face = ph.classList.contains("closed") ? ".lid-back" : ".lid-front";
    const shapes = [...ph.querySelectorAll(face + ",.ph-hinge,.ph-base,.ph-sidek,.ph-openk,.clasp .seat")]
      .map((n) => shape(n, s)).filter(Boolean);
    const cap = document.getElementById("ph-cap");
    const extra = cap && cap.classList.contains("show") ? [shape(cap, 1)].filter(Boolean) : [];
    return { shapes, extra, dpr: dpr() };
  }
  // Report the outline: every frame while it changes (lid, scaling), otherwise every 60 ms; only changes are sent.
  async function loop() {
    const id = ++loopId;
    while (on && id === loopId) {
      await post(() => {
        const c = on && collect(), key = JSON.stringify(c);
        if (!c || key === last) return null;
        last = key; changedAt = performance.now();
        return Object.assign({ cmd: "floatShape" }, c);
      });
      if (performance.now() - changedAt < 300) await frame();
      else await new Promise((r) => setTimeout(r, 60));
    }
  }
  /** Cut the window to the phone. opts: {gx, gy} = follow the cursor with that page point; {wipe} = animate. */
  async function start(opts) {
    if (on) { post(Object.assign({ cmd: "floatDrag", dpr: dpr() }, opts)); return true; }
    on = true; leaving = false; last = "";
    if (!opts.wipe) root.classList.add("amd-float");
    // two frames: the phone must be drawn in its new place before the window is cut around it
    await frame(); await frame();
    const ok = await post(() => {
      const c = on && collect();
      if (!c) return null;
      last = JSON.stringify(c); changedAt = performance.now();
      return Object.assign({ cmd: "floatStart" }, opts, c);
    });
    if (!ok) { on = false; root.classList.remove("amd-float"); return false; }
    root.classList.add("amd-float");
    if (on) loop();
    return true;
  }
  /** The page is about to show the big layout again: keep the outline until finish(). */
  function leave(ms) { leaving = true; post({ cmd: "floatHome", ms }); }
  async function finish(wipe) {
    if (!on) return;
    on = false; loopId++;
    root.classList.remove("amd-float");
    if (wipe) { await frame(); await frame(); }
    await post({ cmd: "floatEnd", wipe: !!wipe });
    leaving = false;
  }
  new MutationObserver(() => { if (root.classList.contains("amd-float") && on && !leaving && !has("amd-mini")) finish(false); })
    .observe(document.body, { attributes: true, attributeFilter: ["class"] });

  A.float = { available: () => !!api() && !has("amd-locked"), isOn: () => on, start, leave, finish };

  /* ---------------------------------------------------------------- stage window without a frame */
  const EDGE = 8, CORNER = 18;
  let edgeCls = "", frameless = false, size = { full: false, max: false }, press = { t: 0, x: 0, y: 0 };
  function edgeAt(e) {
    if (size.full || size.max) return "";
    const x = e.clientX, y = e.clientY, W = window.innerWidth, H = window.innerHeight;
    if (x >= EDGE && y >= EDGE && x < W - EDGE && y < H - EDGE) return "";
    return (y < CORNER ? "n" : y >= H - CORNER ? "s" : "") + (x < CORNER ? "w" : x >= W - CORNER ? "e" : "");
  }
  function setEdge(v) {
    const c = v ? "amd-edge-" + v : "";
    if (c === edgeCls) return;
    if (edgeCls) root.classList.remove(edgeCls);
    if (c) root.classList.add(c);
    edgeCls = c;
  }
  const movable = (t) => !!t.closest(".amd-title") && !t.closest("button")
    || has("amd-locked") && !t.closest("button,input,a,label"); // the login screen covers the title bar
  window.addEventListener("pointermove", (e) => { if (frameless && !e.buttons) setEdge(edgeAt(e)); }, true);
  window.addEventListener("pointerdown", (e) => {
    if (!frameless || e.button !== 0 || !e.target.closest) return;
    const edge = edgeAt(e) || (movable(e.target) ? "move" : "");
    if (!edge) return;
    e.preventDefault(); e.stopPropagation();
    if (edge === "move") { // the system takes the mouse while it moves the window: no dblclick event reaches the page
      const twice = e.timeStamp - press.t < 450 && Math.hypot(e.clientX - press.x, e.clientY - press.y) < 6;
      press = { t: twice ? 0 : e.timeStamp, x: e.clientX, y: e.clientY };
      if (twice) { setSize("max"); return; }
      if (size.full) return;
    }
    post({ cmd: "soloDrag", edge, dpr: dpr() });
  }, true);
  function showSize(v) {
    size = v && frameless ? { full: !!v.full, max: !!v.max } : { full: false, max: false };
    if (size.full || size.max) setEdge("");
    if (A.stageSolo && A.stageSolo.showSize) A.stageSolo.showSize(size);
  }
  const setSize = (to) => post({ cmd: "soloSize", to }).then(showSize);
  let asked = 0;
  window.addEventListener("resize", () => { // snapped or maximized by the system: ask
    if (!frameless) return;
    clearTimeout(asked); asked = setTimeout(() => { if (frameless) setSize(); }, 150);
  });
  window.addEventListener("keydown", (e) => {
    if (!frameless || e.altKey || e.ctrlKey || e.metaKey || e.repeat) return;
    if (e.key === "F11") setSize("full");
    else if (e.key === "Escape" && size.full) setSize("normal");
    else return;
    e.preventDefault(); e.stopPropagation();
  }, true);

  A.soloWin = {
    available: () => !!api(),
    /** The window shrinks to `rect` (the stage, page px) and loses its frame. */
    async enter(rect) {
      const ok = await post({ cmd: "setStageSolo", solo: true, rect, dpr: dpr() });
      frameless = !!ok; showSize(null);
      return !!ok;
    },
    /** hide: nothing is shown until the phone floats */
    async exit(hide) {
      frameless = false; setEdge(""); showSize(null);
      return !!(await post({ cmd: "setStageSolo", solo: false, hide: !!hide }));
    },
    /** The page has its new layout: draw it, then let the shell show it. */
    async reveal() { await frame(); await frame(); await frame(); await post({ cmd: "soloReveal" }); },
    toggleFull: () => { if (frameless) setSize("full"); },
    frame,
  };
})();
