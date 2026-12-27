/* Submit solution: a menu with the three ways to hand in work (the board, a file, a photo), a look at the file or photo before it goes, and
 * the camera. Loaded with the Curriculum tab or the board (app.js submitWork). The core checks every file again (core/curriculum/submission.py).
 *
 *   AnagnoSubmit.choose(button, { send: async work => '' or why not, board: async send => {} })
 */
(() => {
  'use strict';
  const TYPES = { pdf: 'application/pdf', png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg' }, ACCEPT = '.pdf,.png,.jpg,.jpeg', MAX_MB = 15, LONGEST = 2200;
  const typeOf = name => TYPES[(/\.(\w+)$/.exec(name || '') || [])[1]?.toLowerCase()] || '';
  const refused = f => (!typeOf(f.name) ? 'PDF, PNG or JPG only.' : f.size > MAX_MB * 1e6 ? `This file is larger than ${MAX_MB} MB.` : !f.size ? 'The file is empty.' : '');
  // A phone or a tablet has its own camera page behind a file field; elsewhere the page shows the camera, if the browser gives one.
  const wayOf = env => (env.touch ? 'field' : env.camera ? 'live' : 'none');

  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text) n.textContent = text; return n; };
  const btn = (cls, text, fn) => { const b = mk('button', cls || 'b util'); b.type = 'button'; b.append(mk('span', 'f', text)); b.addEventListener('click', fn); return b; };
  const field = (accept, camera, take) => { const i = mk('input'); i.type = 'file'; i.accept = accept; if (camera) i.setAttribute('capture', 'environment'); i.hidden = true; i.addEventListener('change', () => { const f = i.files[0]; i.remove(); if (f) take(f); }); i.addEventListener('cancel', () => i.remove()); document.body.append(i); i.click(); };
  const dataOf = f => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(String(r.result)); r.onerror = () => no(new Error('This file could not be read.')); r.readAsDataURL(f); });

  function dialog(name, content) {
    const d = mk('dialog', 'sub-d'); d.setAttribute('aria-label', name); d.append(...content); document.body.append(d);
    d.addEventListener('keydown', e => e.stopPropagation()); d.addEventListener('close', () => d.remove()); d.showModal(); return d;
  }
  const row = (...b) => { const r = mk('div', 'acts'); r.append(...b); return r; };

  function upload(way, say) { field(ACCEPT, false, f => look(f, way, say)); }
  async function look(f, way) {   // what is about to be handed in
    const err = mk('p', 'sub-e', refused(f)), go = btn('b pri', 'Submit', async () => {
      go.disabled = true; err.textContent = ''; const why = await way.send({ file: { name: f.name, type: typeOf(f.name), data: data.split(',')[1] || '' } }); if (why) { err.textContent = why; go.disabled = false; } else d.close();
    });
    err.setAttribute('role', 'alert'); let data = ''; go.disabled = true; const d = dialog('Submit solution', [mk('p', '', f.name), err, row(go, btn('b card', 'Cancel', () => d.close()))]); if (err.textContent) return;
    try { data = await dataOf(f); } catch (x) { err.textContent = x.message; return; }
    if (typeOf(f.name).startsWith('image/')) { const i = mk('img'); i.alt = f.name; i.src = data; d.prepend(i); } go.disabled = false; go.focus();
  }

  function photo(way) {
    const env = { touch: matchMedia('(pointer: coarse)').matches, camera: !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia) }, by = wayOf(env);
    if (by === 'field') { field('image/*', true, f => shrink(f).then(g => look(g, way), () => look(f, way))); return; }
    const says = mk('p', '', by === 'live' ? 'Opening the camera.' : 'No camera here.'), video = mk('video'); says.setAttribute('role', 'status'); video.muted = video.playsInline = true; video.hidden = true; let stream = null, gone = false;
    const stop = () => { gone = true; if (stream) stream.getTracks().forEach(t => t.stop()); }, take = btn('b pri', 'Take photo', async () => { const f = await still(video, video.videoWidth, video.videoHeight); d.close(); look(f, way); }), other = btn('b card', 'Upload file', () => { d.close(); upload(way); }); take.hidden = true; other.hidden = by === 'live';
    const d = dialog('Take photo', [video, says, row(take, other, btn('b card', 'Cancel', () => d.close()))]); d.addEventListener('close', stop); if (by !== 'live') return;
    navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' }, width: { ideal: 1920 } }, audio: false }).then(async s => {
      stream = s; if (gone) { stop(); return; } video.srcObject = s; await video.play(); says.textContent = ''; video.hidden = take.hidden = false; take.focus();
    }).catch(x => { if (stream) stream.getTracks().forEach(t => t.stop()); says.textContent = x && x.name === 'NotAllowedError' ? 'The camera is not allowed here.' : 'No camera here.'; other.hidden = false; other.focus(); });
  }
  function still(from, w, h) {   // a JPEG of a video frame or a picture
    const k = Math.min(1, LONGEST / Math.max(w, h)), c = mk('canvas'); c.width = Math.round(w * k); c.height = Math.round(h * k); c.getContext('2d').drawImage(from, 0, 0, c.width, c.height);
    return new Promise((ok, no) => c.toBlob(b => (b ? ok(new File([b], 'photo.jpg', { type: 'image/jpeg' })) : no(new Error('no picture'))), 'image/jpeg', .88));
  }
  async function shrink(f) { const i = new Image(); i.src = await dataOf(f); await i.decode(); return still(i, i.naturalWidth, i.naturalHeight); }

  let menu = null;
  function shut() { if (!menu) return; const m = menu; menu = null; m.el.remove(); m.by.setAttribute('aria-expanded', 'false'); document.removeEventListener('pointerdown', m.out, true); }
  function choose(by, way) {
    if (menu) { const same = menu.by === by; shut(); if (same) return; }
    const el = mk('div', 'sub-m'), pick = fn => () => { shut(); fn(); }; el.setAttribute('role', 'menu'); el.setAttribute('aria-label', 'Submit solution');
    el.append(btn('', 'Board', pick(() => way.board(way.send))), btn('', 'Upload file', pick(() => upload(way))), btn('', 'Take photo', pick(() => photo(way)))); for (const b of el.children) b.setAttribute('role', 'menuitem');
    el.addEventListener('keydown', e => { const a = [...el.children], step = { ArrowDown: 1, ArrowUp: -1 }[e.key]; if (step) { e.preventDefault(); a[(a.indexOf(document.activeElement) + step + a.length) % a.length].focus(); } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); shut(); by.focus(); } else if (e.key === 'Tab') shut(); });
    const out = e => { if (!el.contains(e.target) && !by.contains(e.target)) shut(); }; menu = { el, by, out }; document.addEventListener('pointerdown', out, true); document.body.append(el); by.setAttribute('aria-haspopup', 'menu'); by.setAttribute('aria-expanded', 'true');
    const r = by.getBoundingClientRect(), m = el.getBoundingClientRect(); el.style.left = Math.max(8, Math.min(innerWidth - m.width - 8, r.right - m.width)) + 'px'; el.style.top = (r.bottom + 6 + m.height < innerHeight ? r.bottom + 6 : r.top - m.height - 6) + 'px'; el.firstChild.focus({ preventScroll: true });
  }

  const api = { choose, shut, typeOf, refused, wayOf };
  if (typeof window !== 'undefined') window.AnagnoSubmit = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
