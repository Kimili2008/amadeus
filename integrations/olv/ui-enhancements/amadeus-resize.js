/* Amadeus 3-pane resizable layout controller (Lab Terminal | AM-06 Phone | Stage).
 * Attaches window.amadeus.resize and cooperates with amadeus-phone.js layout().
 */
(function () {
  "use strict";
  const A = (window.amadeus = window.amadeus || {});
  const STORE_KEY = "amadeus.paneLayout.v1";

  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const easeOut = (u) => 1 - (1 - u) * (1 - u);

  function loadPrefs() {
    try {
      const raw = localStorage.getItem(STORE_KEY);
      if (!raw) return { sideFrac: null, phoneFrac: null };
      const j = JSON.parse(raw);
      return {
        sideFrac: typeof j.sideFrac === "number" && isFinite(j.sideFrac) ? j.sideFrac : null,
        phoneFrac: typeof j.phoneFrac === "number" && isFinite(j.phoneFrac) ? j.phoneFrac : null,
      };
    } catch (e) {
      return { sideFrac: null, phoneFrac: null };
    }
  }

  function savePrefs() {
    try {
      localStorage.setItem(STORE_KEY, JSON.stringify({ sideFrac: prefs.sideFrac, phoneFrac: prefs.phoneFrac }));
    } catch (e) { /* ignore */ }
  }

  const prefs = loadPrefs();
  let cur = null;
  let drag = null;

  // Build splitter handles + HUD
  const hSide = document.createElement("div");
  hSide.id = "amd-resizer-side";
  hSide.className = "amd-resizer";
  hSide.title = "Drag to resize Lab Terminal (double-click to reset)";
  hSide.setAttribute("role", "separator");
  hSide.setAttribute("aria-orientation", "vertical");

  const hPhone = document.createElement("div");
  hPhone.id = "amd-resizer-phone";
  hPhone.className = "amd-resizer";
  hPhone.title = "Drag to resize AM-06 Phone & Stage (double-click to reset)";
  hPhone.setAttribute("role", "separator");
  hPhone.setAttribute("aria-orientation", "vertical");

  const hud = document.createElement("div");
  hud.id = "amd-resize-hud";
  hud.setAttribute("aria-hidden", "true");

  document.body.append(hSide, hPhone, hud);

  function solve(W, H, labOpen, PW, PH, desiredSide, desiredPhone) {
    W = Math.max(240, Math.round(W || window.innerWidth));
    H = Math.max(200, Math.round(H || window.innerHeight));
    const sMaxH = clamp((H - 20) / (PH + 10), 0.24, 1.0);
    const naturalMaxPhone = Math.round(PW * sMaxH + Math.max(8, 16 * sMaxH));

    let minSide, minPhone, minStage;
    if (labOpen) {
      minSide = Math.min(180, Math.max(88, Math.floor(W * 0.20)));
      minPhone = Math.min(128, Math.max(84, Math.floor(W * 0.20)));
      minStage = Math.min(240, Math.max(130, Math.floor(W * 0.32)));
    } else {
      minSide = 0;
      minPhone = Math.min(128, Math.max(84, Math.floor(W * 0.22)));
      minStage = Math.min(240, Math.max(140, Math.floor(W * 0.44)));
    }

    const minSum = minSide + minPhone + minStage;
    if (minSum > W && minSum > 0) {
      const k = W / minSum;
      minSide = Math.floor(minSide * k);
      minPhone = Math.floor(minPhone * k);
      minStage = Math.max(60, W - minSide - minPhone);
    }

    const maxPhone = labOpen
      ? Math.max(minPhone, Math.min(naturalMaxPhone, W - minSide - minStage))
      : Math.max(minPhone, W - minStage);

    let phoneW;
    if (desiredPhone != null && isFinite(desiredPhone)) {
      phoneW = Math.round(clamp(desiredPhone, minPhone, maxPhone));
    } else {
      const defPhone = Math.min(naturalMaxPhone, Math.round(W * (labOpen ? 0.28 : 0.34)));
      phoneW = Math.round(clamp(defPhone, minPhone, maxPhone));
    }

    let sideW = 0;
    if (labOpen) {
      const maxSide = Math.max(minSide, W - phoneW - minStage);
      if (desiredSide != null && isFinite(desiredSide)) {
        sideW = Math.round(clamp(desiredSide, minSide, maxSide));
      } else {
        const defSide = Math.min(380, Math.round(W * 0.28));
        sideW = Math.round(clamp(defSide, minSide, maxSide));
      }
      // Proportional compression if side + phone still leave less than minStage
      const excess = sideW + phoneW + minStage - W;
      if (excess > 0) {
        const spareSide = Math.max(0, sideW - minSide);
        const sparePhone = Math.max(0, phoneW - minPhone);
        const spareTotal = spareSide + sparePhone;
        if (spareTotal > 0) {
          const cutSide = Math.min(spareSide, Math.round(excess * (spareSide / spareTotal)));
          const cutPhone = Math.min(sparePhone, excess - cutSide);
          sideW -= cutSide;
          phoneW -= cutPhone;
        }
      }
    }

    const stageW = Math.max(0, W - sideW - phoneW);
    const s = clamp((phoneW - 6) / (PW + 10), 0.22, sMaxH);

    return { sideW, phoneW, stageW, s, minSide, minPhone, maxPhone, naturalMaxPhone, minStage, labOpen, W, H };
  }

  function applyClasses(st) {
    const rootEl = document.documentElement;
    rootEl.classList.toggle("amd-side-compact", st.labOpen && st.sideW < 360);
    rootEl.classList.toggle("amd-side-tight", st.labOpen && st.sideW < 260);
    rootEl.classList.toggle("amd-side-xs", st.labOpen && st.sideW < 220);
    rootEl.classList.toggle("amd-stage-narrow", st.stageW < 360);
    rootEl.classList.toggle("amd-stage-xs", st.stageW < 250);
    rootEl.classList.remove("amd-solo-compact");
  }

  // Popped-out stage: below this size the dialogue box has no room for its lines, so only the character stays.
  function soloFit(W, H) {
    const c = document.documentElement.classList;
    const k = c.contains("amd-solo-compact") ? 20 : 0; // no flicker at the limit
    const compact = W < 340 + k || H < 520 + k;
    c.toggle("amd-stage-narrow", W < 360);
    c.toggle("amd-stage-xs", W < 250);
    if (compact && !c.contains("amd-solo-compact")) {
      const f = document.activeElement;
      if (f && f.closest && f.closest('[data-amd="footer"]')) f.blur();
    }
    c.toggle("amd-solo-compact", compact);
  }

  function sync(W, H, PW, PH, isMini) {
    const labOpen = document.body.classList.contains("amd-lab-open");
    const desiredSide = labOpen && prefs.sideFrac != null ? prefs.sideFrac * W : null;
    const desiredPhone = prefs.phoneFrac != null ? prefs.phoneFrac * W : null;
    cur = solve(W, H, labOpen, PW, PH, desiredSide, desiredPhone);

    if (!isMini) {
      document.documentElement.style.setProperty("--amd-side-w", cur.sideW + "px");
      applyClasses(cur);
    }
    return cur;
  }

  function afterLayout(stageRect, isMini) {
    if (!cur) return;
    const show = !isMini && !document.body.classList.contains("amd-locked");
    if (cur.labOpen && show) {
      hSide.style.display = "";
      hSide.style.left = cur.sideW + "px";
    } else {
      hSide.style.display = "none";
    }

    if (show && stageRect) {
      hPhone.style.display = "";
      hPhone.style.left = Math.round(stageRect.left) + "px";
    } else {
      hPhone.style.display = "none";
    }
  }

  function updateHud() {
    if (!cur) return;
    const parts = [];
    if (cur.labOpen) parts.push("LAB " + cur.sideW + "PX");
    parts.push("PHONE " + cur.phoneW + "PX");
    parts.push("STAGE " + cur.stageW + "PX");
    hud.innerHTML = parts.join(" &middot; ") + '<span class="hint">DOUBLE-CLICK HANDLE TO RESET</span>';
  }

  function relayout() {
    const stageEl = document.querySelector('[data-amd="stage"]');
    if (stageEl) {
      if (stageEl.scrollLeft) stageEl.scrollLeft = 0;
      if (stageEl.parentElement && stageEl.parentElement.scrollLeft) stageEl.parentElement.scrollLeft = 0;
    }
    if (A.phone && typeof A.phone.relayout === "function") {
      A.phone.relayout();
    }
  }

  function reset() {
    prefs.sideFrac = null;
    prefs.phoneFrac = null;
    savePrefs();
    relayout();
    setTimeout(() => window.dispatchEvent(new Event("resize")), 40);
  }

  function onDown(which, handle, e) {
    if (e.button !== 0 || !cur) return;
    if (document.body.classList.contains("amd-mini") || document.body.classList.contains("amd-locked")) return;
    e.preventDefault();
    e.stopPropagation();
    handle.setPointerCapture(e.pointerId);
    handle.classList.add("active");
    document.body.classList.add("amd-resizing");
    drag = {
      which,
      handle,
      id: e.pointerId,
      startX: e.clientX,
      side0: cur.sideW,
      phone0: cur.phoneW,
      stage0: cur.stageW,
      W: cur.W,
    };
    updateHud();
  }

  function onMove(e) {
    if (!drag || e.pointerId !== drag.id || !cur) return;
    const dx = e.clientX - drag.startX;
    const W = cur.W;
    const { minSide, minPhone, maxPhone, minStage, labOpen } = cur;

    let nextSide = drag.side0;
    let nextPhone = drag.phone0;

    if (drag.which === "side" && labOpen) {
      const maxTotalSide = Math.max(minSide, W - minPhone - minStage);
      nextSide = clamp(drag.side0 + dx, minSide, maxTotalSide);
      // Growing side shrinks stage first down to minStage, then spills over into phone down to minPhone
      const maxPhoneForSide = Math.max(minPhone, W - nextSide - minStage);
      nextPhone = clamp(drag.phone0, minPhone, Math.min(maxPhone, maxPhoneForSide));
    } else if (drag.which === "phone") {
      if (labOpen) {
        // Right boundary of phone moves by dx; left boundary stays at side0 unless spilling over
        const total0 = drag.side0 + drag.phone0;
        const targetTotal = clamp(total0 + dx, minSide + minPhone, W - minStage);
        const delta = targetTotal - total0;
        // First absorb delta into phoneW within [minPhone, maxPhone]
        nextPhone = clamp(drag.phone0 + delta, minPhone, maxPhone);
        const rem = delta - (nextPhone - drag.phone0);
        // Spill remaining delta into sideW within [minSide, ...]
        nextSide = clamp(drag.side0 + rem, minSide, Math.max(minSide, W - nextPhone - minStage));
      } else {
        nextPhone = clamp(drag.phone0 + dx, minPhone, maxPhone);
        nextSide = 0;
      }
    }

    if (labOpen) prefs.sideFrac = nextSide / W;
    prefs.phoneFrac = nextPhone / W;

    relayout();
    updateHud();
  }

  function onUp(e) {
    if (!drag || (e && e.pointerId !== drag.id)) return;
    drag.handle.classList.remove("active");
    try {
      if (drag.handle.hasPointerCapture(drag.id)) drag.handle.releasePointerCapture(drag.id);
    } catch (err) { /* ignore */ }
    drag = null;
    document.body.classList.remove("amd-resizing");
    savePrefs();
    relayout();
    setTimeout(() => window.dispatchEvent(new Event("resize")), 30);
  }

  hSide.addEventListener("pointerdown", (e) => onDown("side", hSide, e));
  hPhone.addEventListener("pointerdown", (e) => onDown("phone", hPhone, e));
  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
  window.addEventListener("pointercancel", onUp);

  [hSide, hPhone].forEach((h) => {
    h.addEventListener("dblclick", (e) => {
      e.stopPropagation();
      e.preventDefault();
      reset();
    });
  });

  // React immediately when layout-affecting classes change on body
  const getBodyLayoutKey = () => {
    const cl = document.body.classList;
    return [
      cl.contains("amd-lab-open") ? 1 : 0,
      cl.contains("amd-mini") ? 1 : 0,
      cl.contains("amd-locked") ? 1 : 0,
      cl.contains("amd-stage-solo") ? 1 : 0,
    ].join("");
  };
  let lastBodyKey = getBodyLayoutKey();
  new MutationObserver(() => {
    const nextKey = getBodyLayoutKey();
    if (nextKey === lastBodyKey) return;
    lastBodyKey = nextKey;
    if (soloBusy) return;
    relayout();
    setTimeout(() => window.dispatchEvent(new Event("resize")), 40);
  }).observe(document.body, { attributes: true, attributeFilter: ["class"] });

  /* Giving the canvas a new size clears it, and OLV does that twice per resize event, also in frames its frame limit
     skips: while a window was dragged she was blank most of the time. So the sizes OLV sets are only noted. The picture
     is stretched by CSS and drawn with the proportions it has on the screen; the new size is taken when the window
     has been still for a moment, right before a draw, so no frame is empty. */
  const SETTLE_MS = 140;
  const canvasHold = { el: null, want: null, at: 0 };
  function holdCanvas(cvs) {
    if (canvasHold.el === cvs) return;
    canvasHold.el = cvs; canvasHold.want = null;
    ["width", "height"].forEach((k) => {
      const d = Object.getOwnPropertyDescriptor(HTMLCanvasElement.prototype, k);
      Object.defineProperty(cvs, k, {
        configurable: true,
        get() { return d.get.call(this); },
        set(v) {
          v = Math.round(v);
          const h = canvasHold, want = h.want || { width: this.width, height: this.height };
          if (Math.abs(want[k] - v) > 1) { want[k] = v; h.want = want; h.at = performance.now(); }
        },
      });
    });
  }
  function settleCanvas(cvs) {
    const h = canvasHold, w = h.want;
    if (!w || w.width < 1 || w.height < 1) return;
    if (performance.now() - h.at < SETTLE_MS && !document.documentElement.classList.contains("amd-win-swap")) return;
    h.want = null;
    const P = HTMLCanvasElement.prototype;
    if (Math.abs(cvs.width - w.width) <= 1 && Math.abs(cvs.height - w.height) <= 1) return;
    Object.getOwnPropertyDescriptor(P, "width").set.call(cvs, w.width);
    Object.getOwnPropertyDescriptor(P, "height").set.call(cvs, w.height);
    const gl = cvs.getContext("webgl2") || cvs.getContext("webgl");
    if (gl) gl.viewport(0, 0, gl.drawingBufferWidth, gl.drawingBufferHeight);
    setTimeout(() => window.dispatchEvent(new Event("resize")), 0); // OLV maps the mouse with the canvas size
  }

  // Prevent OLV's LAppLive2DManager.onUpdate() from calling _modelMatrix.setWidth(2)
  // when the stage is narrower than tall (o < s), and maintain consistent subject area
  // across narrow, normal, and wide stage aspect ratios.
  function patchLive2DFraming() {
    let mgr = null;
    try {
      mgr = window.getLive2DManager && window.getLive2DManager();
    } catch (e) { return false; }
    if (!mgr || typeof mgr.onUpdate !== "function") return false;
    const proto = Object.getPrototypeOf(mgr);
    const target = proto && typeof proto.onUpdate === "function" ? proto : mgr;
    if (target.__amdPortraitPatched) return true;
    const origUpdate = target.onUpdate;
    const BASE_ZOOM = 1.06;

    target.onUpdate = function () {
      const cvs = document.getElementById("canvas");
      const models = this._models;
      if (!cvs || !models || typeof models.getSize !== "function" || cvs.width <= 0 || cvs.height <= 0) {
        return origUpdate.apply(this, arguments);
      }
      holdCanvas(cvs);
      settleCanvas(cvs);
      const o = cvs.clientWidth || cvs.width, s = cvs.clientHeight || cvs.height, a = o / s;
      const n = models.getSize();
      for (let i = 0; i < n; i++) {
        const m = this.getModel(i);
        if (!m) continue;
        const mm = m.getModelMatrix && m.getModelMatrix();
        const mdl = m.getModel && m.getModel();
        if (mdl && mm) {
          // Recovery guard if setWidth(2) ever mutated _modelMatrix before patch attached
          if (m._state === 22 && mm._tr && window.LAppDefine && window.LAppDefine.CurrentKScale) {
            const cw = mdl.getCanvasWidth ? mdl.getCanvasWidth() : 0;
            const ch = mdl.getCanvasHeight ? mdl.getCanvasHeight() : 0;
            if (cw > 1 && ch > 0) {
              const expScale = (2 / ch) * Number(window.LAppDefine.CurrentKScale);
              if (Math.abs(mm._tr[0] - 2 / cw) < 0.01 && Math.abs(expScale - mm._tr[0]) > 0.05) {
                mm.scale(expScale, expScale);
                if (m._modelSetting && m._modelSetting.getLayoutMap && window.csmMap) {
                  try {
                    const lm = new window.csmMap();
                    m._modelSetting.getLayoutMap(lm);
                    mm.setupFromLayout(lm);
                  } catch (err) { /* ignore */ }
                }
              }
            }
          }

          const proj = mm.clone ? mm.clone() : null;
          if (proj && proj.loadIdentity) {
            proj.loadIdentity();
            let k = 1.0;
            if (a < 0.78) {
              k = clamp(Math.pow(a / 0.78, 0.38), 0.74, 1.0);
            } else if (a > 1.05) {
              k = clamp(1.0 + (a - 1.05) * 0.18, 1.0, 1.24);
            }
            const Z = BASE_ZOOM * k;
            // Keep head safely below title bar on wide stages and boots above dialogue bar on narrow stages
            const ty = Z <= 1.06 ? (Z - 1.06) * 0.32 + 0.02 : 0.02 - (Z - 1.06) * 0.48;
            // kurisu_nc's character center sits slightly right of model origin; compensate proportionally
            const isKurisuNc = /kurisu_nc/.test(m._modelHomeDir || "");
            const tx = isKurisuNc ? clamp(-(s / o) * Z * 0.15, -0.32, -0.10) : 0;
            proj.scale((s / o) * Z, Z);
            proj.translate(tx, ty);
            if (this._viewMatrix != null && proj.multiplyByMatrix) {
              proj.multiplyByMatrix(this._viewMatrix);
            }
            m.update();
            m.draw(proj);
            continue;
          }
        }
        m.update();
      }
    };
    target.__amdPortraitPatched = true;
    return true;
  }

  (function waitForL2D(frames) {
    if (patchLive2DFraming() || frames > 600) return;
    requestAnimationFrame(() => waitForL2D(frames + 1));
  })(0);

  /* ============================================================================
   * Standalone Stage Pop-Out + 3-Clasp Joint Choreography
   * ========================================================================== */
  const ICON_POPOUT =
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="square">' +
    '<rect x="2.2" y="4.2" width="8.6" height="9.6"/>' +
    '<path d="M6.5 2.2h7.3v7.3"/><path d="M8.5 7.5L13.8 2.2"/></svg>';
  const ICON_DOCKBACK =
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="square">' +
    '<rect x="1.8" y="3.2" width="4.4" height="9.6"/>' +
    '<rect x="7.8" y="3.2" width="6.4" height="9.6"/>' +
    '<path d="M6.2 8h2.2"/></svg>';

  const ICON_FULL =
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="square">' +
    '<path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10"/></svg>';
  const ICON_UNFULL =
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="square">' +
    '<path d="M6 2.5V6H2.5M13.5 6H10V2.5M10 13.5V10h3.5M2.5 10H6v3.5"/></svg>';

  let fullBtn = null;
  let isSolo = false;
  let soloBusy = false;
  let wasLabOpen = false;
  let soloBtn = null;

  function updateSoloBtn() {
    if (!soloBtn) return;
    const key = String(isSolo);
    if (soloBtn.dataset.soloState === key) return;
    soloBtn.dataset.soloState = key;
    soloBtn.innerHTML = isSolo ? ICON_DOCKBACK : ICON_POPOUT;
    soloBtn.title = isSolo ? "Dock phone & terminal back" : "Pop out character stage (standalone window)";
    soloBtn.setAttribute("aria-pressed", key);
  }

  function ensureSoloBtn() {
    if (soloBtn && soloBtn.isConnected) {
      updateSoloBtn();
      return;
    }
    const ctl = document.querySelector(".amd-title .ctl");
    if (!ctl) return;
    let btn = ctl.querySelector(".amd-solo-btn");
    if (!btn) {
      btn = document.createElement("button");
      btn.type = "button";
      btn.className = "amd-solo-btn";
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        btn.blur();
        setStageSolo(!isSolo);
      });
      const minBtn = ctl.querySelector(".min");
      if (minBtn) ctl.insertBefore(btn, minBtn);
      else ctl.prepend(btn);
    }
    soloBtn = btn;
    updateSoloBtn();
    if (!ctl.querySelector(".amd-full-btn")) {
      fullBtn = document.createElement("button");
      fullBtn.type = "button";
      fullBtn.className = "amd-full-btn";
      fullBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        fullBtn.blur();
        if (A.soloWin && !soloBusy) A.soloWin.toggleFull();
      });
      ctl.insertBefore(fullBtn, ctl.querySelector(".x"));
      showSize({ full: false });
    }
  }

  function showSize(v) {
    if (!fullBtn) return;
    const key = String(!!v.full);
    if (fullBtn.dataset.full === key) return;
    fullBtn.dataset.full = key;
    fullBtn.innerHTML = v.full ? ICON_UNFULL : ICON_FULL;
    fullBtn.title = v.full ? "Leave full screen (Esc)" : "Full screen (F11)";
    fullBtn.setAttribute("aria-pressed", key);
  }

  new MutationObserver(ensureSoloBtn).observe(document.getElementById("root") || document.body, {
    childList: true,
    subtree: true,
  });
  ensureSoloBtn();

  function spawnClaspGlints(stageEl, phonePos, s, reverse) {
    if (!stageEl || !phonePos) return;
    const sr = stageEl.getBoundingClientRect();
    const x = Math.max(0, Math.round(sr.left + 8));
    const claspTops = [96, 428, 668];
    claspTops.forEach((topPx, i) => {
      setTimeout(() => {
        const g = document.createElement("div");
        g.className = "amd-clasp-glint" + (reverse ? " rev" : "");
        g.style.left = x + "px";
        g.style.top = Math.round(phonePos.y + (topPx + 14) * s) + "px";
        document.body.appendChild(g);
        setTimeout(() => g.remove(), 350);
      }, i * 50);
    });
  }

  function exitInstant() {
    if (!isSolo && !soloBusy) return;
    isSolo = false;
    soloBusy = false;
    document.body.classList.remove("amd-stage-solo", "amd-solo-anim", "amd-solo-recoil");
    const sideEl = document.querySelector('[data-amd="side"]');
    if (sideEl) { sideEl.style.opacity = ""; sideEl.style.transform = ""; }
    const phoneEl = document.getElementById("amadeus-phone");
    if (phoneEl) phoneEl.style.opacity = "";
    if (wasLabOpen) document.body.classList.add("amd-lab-open");
    if (A.phone) {
      A.phone.setMoving(false);
      A.phone.setClasps("R", true);
    }
    updateSoloBtn();
    relayout();
  }

  /* Windows shell: the stage does not move on the screen. The phone and the terminal leave, the window closes to the
     stage and becomes a window of exactly that size; docking back is the reverse. */
  const swap = (on) => document.documentElement.classList.toggle("amd-win-swap", on);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  // Run `apply` in the frame in which the page gets its new size, so no frame shows the wrong layout.
  function onNextSize(apply) {
    let done = false;
    const run = () => { if (done) return; done = true; window.removeEventListener("resize", run, true); apply(); };
    window.addEventListener("resize", run, true);
    return run;
  }
  function soloLayout() {
    isSolo = true;
    document.body.classList.add("amd-stage-solo");
    document.body.classList.remove("amd-lab-open", "amd-solo-anim");
    updateSoloBtn();
    relayout();
  }
  function dockedLayout() {
    isSolo = false;
    document.body.classList.remove("amd-stage-solo");
    if (wasLabOpen) document.body.classList.add("amd-lab-open");
    updateSoloBtn();
    relayout();
  }

  async function hostEnter(stageEl, phoneEl, sideEl, P, m) {
    soloBusy = true;
    P.setMoving(true);
    wasLabOpen = document.body.classList.contains("amd-lab-open");
    document.body.classList.add("amd-solo-anim");
    spawnClaspGlints(stageEl, m.pos, m.pos.s, false);
    P.unlatch("R");
    await sleep(110);
    if (wasLabOpen && sideEl) { sideEl.style.opacity = "0"; sideEl.style.transform = "translateX(-24px)"; }
    phoneEl.style.opacity = "0";
    P.tween({ ...m.pos }, { x: m.pos.x - 70, y: m.pos.y, s: m.pos.s }, 240);
    await sleep(250);
    const r = stageEl.getBoundingClientRect();
    const apply = onNextSize(soloLayout);
    swap(true);
    await A.soloWin.enter({ x: r.left, y: r.top, w: r.width, h: r.height });
    apply();
    if (sideEl) { sideEl.style.opacity = ""; sideEl.style.transform = ""; }
    phoneEl.style.opacity = "";
    window.dispatchEvent(new Event("resize"));
    await A.soloWin.reveal();
    swap(false);
    P.setMoving(false);
    soloBusy = false;
  }

  async function hostExit(stageEl, phoneEl, P, m) {
    soloBusy = true;
    P.setMoving(true);
    phoneEl.style.opacity = "0";
    P.setClasps("R", false);
    const apply = onNextSize(dockedLayout);
    swap(true);
    await A.soloWin.exit(false);
    apply();
    relayout();
    window.dispatchEvent(new Event("resize"));
    await A.soloWin.reveal();
    swap(false);
    const L = P.getMetrics().LARGE;
    P.place(L.x - 70, L.y, L.s);
    document.body.classList.add("amd-solo-anim");
    await A.soloWin.frame();
    phoneEl.style.opacity = "1";
    await new Promise((done) => P.tween({ x: L.x - 70, y: L.y, s: L.s }, { ...L }, 260, easeOut, done));
    P.latch("R");
    spawnClaspGlints(stageEl, L, L.s, true);
    await sleep(300);
    document.body.classList.remove("amd-solo-anim");
    phoneEl.style.opacity = "";
    P.setMoving(false);
    soloBusy = false;
    relayout();
    window.dispatchEvent(new Event("resize"));
  }

  // Stage window -> phone on the desktop: the window is not shown while the page goes back to the docked layout.
  async function leaveForPhone() {
    if (!(A.soloWin && A.soloWin.available())) { exitInstant(); return; }
    soloBusy = true;
    const apply = onNextSize(dockedLayout);
    swap(true);
    await A.soloWin.exit(true);
    for (let i = 0; i < 4; i++) await A.soloWin.frame();
    apply();
    relayout();
    A.phone.setClasps("R", true);
    swap(false);
    soloBusy = false;
  }

  function setStageSolo(on) {
    on = !!on;
    if (soloBusy || isSolo === on) return;
    if (document.body.classList.contains("amd-mini")) return;
    const stageEl = document.querySelector('[data-amd="stage"]');
    const phoneEl = document.getElementById("amadeus-phone");
    const sideEl = document.querySelector('[data-amd="side"]');
    const P = A.phone;
    if (!stageEl || !P || typeof P.getMetrics !== "function") return;
    const m = P.getMetrics();
    if (m.moving) return;
    if (A.soloWin && A.soloWin.available()) {
      (on ? hostEnter(stageEl, phoneEl, sideEl, P, m) : hostExit(stageEl, phoneEl, P, m)).catch((e) => {
        console.warn("[amadeus] stage window", e);
        swap(false); P.setMoving(false); soloBusy = false; relayout();
      });
      return;
    }

    if (on) {
      soloBusy = true;
      P.setMoving(true);
      wasLabOpen = document.body.classList.contains("amd-lab-open");

      document.body.classList.add("amd-solo-anim");
      spawnClaspGlints(stageEl, m.pos, m.pos.s, false);
      P.unlatch("R");

      setTimeout(() => {
        document.body.classList.add("amd-solo-recoil");
        setTimeout(() => document.body.classList.remove("amd-solo-recoil"), 140);

        if (wasLabOpen && sideEl) {
          sideEl.style.opacity = "0";
          sideEl.style.transform = "translateX(-24px)";
        }
        if (phoneEl) phoneEl.style.opacity = "0";

        const offX = -(m.PW * m.pos.s + 48);
        P.tween(
          { x: m.pos.x, y: m.pos.y, s: m.pos.s },
          { x: offX, y: m.pos.y, s: m.pos.s },
          360
        );

        document.documentElement.style.setProperty("--amdph-gut", "0px");
        document.documentElement.style.setProperty("--amdph-stage-left", "0px");
      }, 150);

      setTimeout(() => {
        isSolo = true;
        document.body.classList.add("amd-stage-solo");
        document.body.classList.remove("amd-lab-open", "amd-solo-anim", "amd-solo-recoil");
        if (sideEl) { sideEl.style.opacity = ""; sideEl.style.transform = ""; }
        if (phoneEl) phoneEl.style.opacity = "";
        P.setMoving(false);
        soloBusy = false;
        updateSoloBtn();
        relayout();
        window.dispatchEvent(new Event("resize"));
      }, 580);
    } else {
      soloBusy = true;
      P.setMoving(true);

      setTimeout(() => {
        isSolo = false;
        document.body.classList.remove("amd-stage-solo");
        if (wasLabOpen) document.body.classList.add("amd-lab-open");
        document.body.classList.add("amd-solo-anim");
        document.documentElement.style.setProperty("--amdph-gut", "0px");
        document.documentElement.style.setProperty("--amdph-stage-left", "0px");
        updateSoloBtn();

        const W = window.innerWidth;
        const H = window.innerHeight;
        const target = sync(W, H, m.PW, m.PH, false);
        const targetStageLeft = target.sideW + target.phoneW;
        const largeX = Math.round(targetStageLeft - m.PW * target.s + 2 * target.s);
        const largeY = Math.round(Math.max(8, (H - m.PH * target.s) / 2 - 4 * target.s));
        const offX = -(m.PW * target.s + 48);

        const dockEl = document.getElementById("amdph-dock");
        if (dockEl) dockEl.style.display = "";
        P.setClasps("R", false);
        if (phoneEl) phoneEl.style.opacity = "0";
        P.place(offX, largeY, target.s);

        requestAnimationFrame(() => {
          document.documentElement.style.setProperty("--amdph-gut", target.phoneW + "px");
          document.documentElement.style.setProperty("--amdph-stage-left", targetStageLeft + "px");
          if (phoneEl) phoneEl.style.opacity = "1";

          P.tween(
            { x: offX, y: largeY, s: target.s },
            { x: largeX + 10, y: largeY, s: target.s },
            320,
            easeOut,
            () => {
              P.tween(
                { x: largeX + 10, y: largeY, s: target.s },
                { x: largeX, y: largeY, s: target.s },
                100
              );
            }
          );

          setTimeout(() => {
            P.latch("R");
            spawnClaspGlints(stageEl, { x: largeX, y: largeY }, target.s, true);
          }, 340);

          setTimeout(() => {
            document.body.classList.remove("amd-solo-anim");
            if (phoneEl) phoneEl.style.opacity = "";
            P.setMoving(false);
            soloBusy = false;
            relayout();
            window.dispatchEvent(new Event("resize"));
          }, 660);
        });
      }, 0);
    }
  }

  A.stageSolo = {
    toggle: () => setStageSolo(!isSolo),
    enter: () => setStageSolo(true),
    exit: () => setStageSolo(false),
    exitInstant,
    leaveForPhone,
    showSize,
    isSolo: () => isSolo,
  };

  A.resize = {
    sync,
    afterLayout,
    soloFit,
    reset,
    getState: () => (cur ? Object.assign({}, cur) : null),
  };

  // Trigger initial layout pass once loaded after amadeus-phone.js
  requestAnimationFrame(relayout);
})();
