/* Drag a box on something that is drawn, and cut it out. It knows nothing of PDFs or curricula, so any canvas or image can use it.
 *
 *   const sel = AnagnoCrop.create(stage, { onChange(rect | null, dragging) });   // stage: a positioned element, as large as the picture in it
 *   sel.rect; sel.clear(); sel.destroy();
 *   AnagnoCrop.cut(source, rect)     // a canvas or a loaded image -> a new canvas with only that part, at the source's own resolution
 *
 * A rect is {x, y, w, h} in fractions of the stage: it stays right when the picture is enlarged or drawn again more sharply.
 * The box has the class cs-box; its look is in the CSS of the page that uses it.
 */
(() => {
  'use strict';
  const SMALL = 6;   // CSS pixels: less than this is a click, not a box
  const inside = v => Math.min(1, Math.max(0, v));
  function between(a, b) { return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), w: Math.abs(a.x - b.x), h: Math.abs(a.y - b.y) }; }
  function pixels(rect, width, height) {   // whole pixels, never outside and never empty
    const x = Math.min(width - 1, Math.floor(inside(rect.x) * width)), y = Math.min(height - 1, Math.floor(inside(rect.y) * height));
    return { x, y, w: Math.max(1, Math.min(width, Math.ceil(inside(rect.x + rect.w) * width)) - x), h: Math.max(1, Math.min(height, Math.ceil(inside(rect.y + rect.h) * height)) - y) };
  }
  function cut(source, rect) {
    const p = pixels(rect, source.naturalWidth || source.width, source.naturalHeight || source.height), c = document.createElement('canvas');
    c.width = p.w; c.height = p.h; c.getContext('2d').drawImage(source, p.x, p.y, p.w, p.h, 0, 0, p.w, p.h); return c;
  }
  function create(stage, { onChange = () => {} } = {}) {
    const box = document.createElement('div'); box.className = 'cs-box'; box.hidden = true; stage.appendChild(box);
    let rect = null, from = null;
    const at = e => { const r = stage.getBoundingClientRect(); return { x: inside((e.clientX - r.left) / r.width), y: inside((e.clientY - r.top) / r.height) }; };
    const show = () => { box.hidden = !rect; if (rect) for (const [k, v] of [['left', rect.x], ['top', rect.y], ['width', rect.w], ['height', rect.h]]) box.style[k] = v * 100 + '%'; };
    const set = (r, dragging) => { rect = r; show(); onChange(rect, !!dragging); };
    const down = e => { if (e.button) return; e.preventDefault(); from = at(e); stage.setPointerCapture(e.pointerId); set(null, true); };
    const move = e => { if (from) set(between(from, at(e)), true); };
    const up = () => { if (!from) return; from = null; const s = stage.getBoundingClientRect(); set(rect && rect.w * s.width >= SMALL && rect.h * s.height >= SMALL ? rect : null); };
    const all = [['pointerdown', down], ['pointermove', move], ['pointerup', up], ['pointercancel', up]]; for (const [n, f] of all) stage.addEventListener(n, f);
    return { get rect() { return rect; }, clear: () => set(null), destroy() { for (const [n, f] of all) stage.removeEventListener(n, f); box.remove(); } };
  }
  const api = { create, cut, between, pixels };
  if (typeof window !== 'undefined') window.AnagnoCrop = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
