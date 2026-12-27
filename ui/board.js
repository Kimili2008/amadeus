/* OPEN-BOARD: one page to work on with the tutor, by pen or by keyboard. Loaded when it is first opened (app.js openBoard).
   What is on the board is a list of small items (strokes, typed lines, circles, the tutor's marks); an item never changes, so a step of
   Footprints is only which items came and went. The rules without a page are in board_core.js, the tutor's handwriting in board_hand.js,
   the models and the files in core/board. */
(function () {
  'use strict';
  const C = window.AnagnoBoardCore, H = window.AnagnoHand, NS = 'http://www.w3.org/2000/svg', LEFT = 138, ROW = 62, PLOT = { w: 380, h: 230 };
  const svg = d => `<svg viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;   // own drawings only
  const ICON = {
    pen: svg('<path d="M4.2 19.8l1.1-4.4L16.2 4.5a1.9 1.9 0 0 1 2.7 0l.6.6a1.9 1.9 0 0 1 0 2.7L8.6 18.7z"/><path d="M14.4 6.3l3.3 3.3"/>'),
    eraser: svg('<path d="M8.4 19.4 4 15a1.7 1.7 0 0 1 0-2.4l8.2-8.2a1.7 1.7 0 0 1 2.4 0l5 5a1.7 1.7 0 0 1 0 2.4l-7.6 7.6z"/><path d="M8.6 8l7.4 7.4"/><path d="M8.4 19.4h11"/>'),
    circle: svg('<path d="M18.6 3.2C13 2.6 7.2 4.2 4.7 8.2c-2.6 4.3-.5 9.2 4.3 10.9 5 1.7 10.3-.6 11.5-5.3C21.7 9 17.8 5.2 11.6 5.6"/>'),
    type: svg('<path d="M17.5 7V4.8H6.5l6 7.2-6 7.2h11V17"/>'),
    select: svg('<path d="M5.6 3.8l12.6 7.4-5.6 1.5-2.9 5.2z"/>'),
    prev: svg('<path d="M14.2 6.4 8.6 12l5.6 5.6"/>'),
    next: svg('<path d="M9.8 6.4 15.4 12l-5.6 5.6"/>'),
    x: svg('<path d="M7 7l10 10M17 7L7 17"/>'),
    mic: svg('<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0"/><path d="M12 18v3.2"/>'),
  };
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text) n.textContent = text; return n; };
  const sv = (tag, a) => { const n = document.createElementNS(NS, tag); for (const k in a) n.setAttribute(k, a[k]); return n; };
  const button = (cls, label, icon, fn, word) => { const b = mk('button', cls), f = mk('span', 'f'); b.type = 'button'; b.setAttribute('aria-label', label); b.dataset.tip = label; f.innerHTML = icon; if (word) f.append(mk('span', 'bd-w', word)); b.append(f); b.addEventListener('click', fn); return b; };   // .f: the face of a button (app.css .b)
  const worded = (cls, text) => { const b = mk('button', cls); b.type = 'button'; b.append(mk('span', 'f', text)); return b; };

  function create(o) {   // o: exit(key), submit(button, key), root, postJSON, rich(el, text), tex(el, tex, display), calm(), figure(g, dpr, x, y, w, live), figureK, mic {on, hearing, click}, speaking(), hush(), say(text), rail(name)
    // a match (competitive.js) uses the same sheet: quiet() holds the hints of a pause; bare: the problem stands elsewhere; only: which tools; more: buttons after them; changed()
    const root = o.root, scroll = mk('div', 'bd-scroll'), fit = mk('div', 'bd-fit'), sheet = mk('div', 'bd-sheet'), ink = sv('svg', { class: 'bd-ink', 'aria-hidden': 'true' }), words = mk('div', 'bd-words'), top = mk('div', 'bd-top');
    sheet.append(ink, top, words); fit.append(sheet); scroll.append(fit);
    const tutor = mk('div', 'bd-tutor'), orb = mk('canvas', 'bd-orb'), mic = button('b tool bd-b bd-mic', 'Talk', ICON.mic, () => { o.mic.click(); }), say = mk('div', 'bd-say'), sub = mk('p', 'bd-sub'), type = mk('input', 'bd-in'), past = worded('b util bd-past', 'Past turns'), brief = mk('p', 'bd-brief');
    orb.setAttribute('aria-hidden', 'true'); sub.setAttribute('aria-live', 'polite'); type.type = 'text'; type.maxLength = 1000; type.placeholder = 'Type instead'; type.setAttribute('aria-label', 'Type to the tutor'); past.hidden = true; brief.setAttribute('aria-live', 'polite');
    const keep = worded('b util bd-past bd-keep', ''); keep.hidden = true; keep.addEventListener('click', keepStep);
    say.append(sub, brief, type, past, keep); tutor.append(mic, orb, say);
    const tools = mk('div', 'bd-tools'); tools.setAttribute('role', 'toolbar'); tools.setAttribute('aria-label', 'Board tools');
    const TOOLS = { select: 'Select', pen: 'Pen', eraser: 'Eraser', circle: 'Circle to ask', type: 'Math' }, toolB = {};
    for (const k of o.only || Object.keys(TOOLS)) tools.append(toolB[k] = button('b tool bd-b', TOOLS[k], ICON[k], () => setTool(!o.only && S.tool === k ? 'select' : k, true), TOOLS[k].split(' ')[0])); tools.append(...(o.more || []));   // the tool in use, once more: Select
    const pager = mk('div', 'bd-pages'), prev = button('b tool bd-b', 'Previous page', ICON.prev, () => flip(S.page - 1)), num = mk('span', 'bd-num'), next = button('b tool bd-b', 'Next page', ICON.next, () => flip(S.page + 1)); num.setAttribute('aria-live', 'polite'); pager.append(prev, num, next); if (!o.bare) tools.append(pager);
    const exit = worded('b util bd-exit', 'Exit'), hand = worded('b pri bd-go', 'Submit solution'), pick = mk('div', 'bd-pick'), bin = button('b util bd-x show bd-bin', 'Delete', ICON.x, () => drop()); hand.setAttribute('aria-haspopup', 'menu'); hand.setAttribute('aria-expanded', 'false'); hand.hidden = pick.hidden = true; pick.append(bin); words.append(pick);
    exit.addEventListener('click', () => o.exit(S.doc && S.doc.key)); hand.addEventListener('click', () => o.submit(hand, S.doc.key));    const foot = mk('div', 'bd-foot'), track = mk('div', 'bd-track'), head = mk('i'), strip = mk('div', 'bd-steps'); foot.hidden = true; track.append(head); foot.append(track, strip); strip.setAttribute('role', 'listbox'); strip.setAttribute('aria-label', 'Steps'); strip.tabIndex = 0;
    const x = button('b util bd-x', 'Dismiss hint', ICON.x, () => dismiss(x.dataset.rid)); delete x.dataset.tip; x.hidden = true; words.append(x);
    root.append(scroll, tutor, tools, foot); if (o.exit) root.append(exit); if (o.submit) root.append(hand);   // after the sheet, which would take their clicks

    const S = { doc: null, tool: 'pen', pages: [[]], page: 0, marks: [], sel: new Set(), items: new Map(), now: [], steps: [], briefs: {}, hinted: [], seq: 0, undo: [], redo: [], scale: 1, W: 1388, open: false, foot: false, at: 0, kept: true, pause: 12, prepare: 6, statement: '' };
    const drawn = new Map(), reqs = new Map(), timings = [];
    let gate = null, stroke = null, field = null, wait = null, saveT = null, stepT = null, asking = null, hinting = null, hoverRid = null;
    const id = () => 'i' + (++S.seq), get = i => S.items.get(i), items = ids => ids.map(get).filter(Boolean), mine = () => C.onPage(S.steps, S.page), last = () => { const a = mine(); return a.length ? C.boardAt(a, a.length - 1) : []; };
    let linesFor = null, linesNow = []; const lines = () => { if (linesFor !== S.now) { linesFor = S.now; linesNow = C.linesOf(items(S.now)); } return linesNow; };   // S.now is always a new list when it changes

    // ---- drawing ------------------------------------------------------------------------------------------
    function parts(it, thin) {   // the pen strokes of an item: [{d, c, w?} | {t, x, y, s, c}]
      if (it.type === 'ink' || it.type === 'loop') return C.strokePaths(it.pts).map(p => ({ d: p.d, w: p.w * (thin || 1), c: it.type === 'loop' ? H.LIVE : H.INK }));
      if (it.type === 'mark') { const p = H.create(it.seed), t = H.T(it.s, thin ? 3.5 : 1.95); it.rows.forEach((r, i) => p.write(r, it.x, it.y + i * ROW * it.s / 2.05, t)); return p.out; }
      if (it.type === 'arrow') { const p = H.create(it.seed); p.arrow(it.pts, { w: 1.95, c: H.SLATE }, 10); return p.out; }
      if (it.type === 'pen') { const p = H.create(it.seed), o2 = { w: 2.3, c: H.SLATE, slant: 0 }; for (const s of penOf(it)) p.pen(s, o2); return p.out; }
      if (it.type === 'plot') return H.plot(it.spec, it, C, it.seed, thin ? { bare: true, w: 3 } : {});
      return [];
    }
    function penOf({ shape, at: [a, b, c, d] }) {   // a light mark of the tutor, inside the box `at`
      const w = c - a, h = d - b; if (shape === 'tick') return [[[a, b + h * .55], [a + w * .36, d], [a + w * .36, d], [c, b]]]; if (shape === 'cross') return [[[a, b], [c, d]], [[c, b], [a, d]]];
      if (shape === 'underline') return [[[a, b + h * .4], [a + w * .3, b + h * .7], [a + w * .7, b + h * .3], [c, b + h * .5]]];
      if (shape === 'up' || shape === 'down') { const y = shape === 'up' ? b : d, q = shape === 'up' ? 9 : -9, x = (a + c) / 2; return [[[x, b + d - y], [x + 1, (b + d) / 2], [x, y]], [[a, y + q], [x, y], [x, y], [c, y + q]]]; }
      if (shape === 'arrow') return [[[c, (b + d) / 2], [a, (b + d) / 2]], [[a + 9, b + h * .2], [a, (b + d) / 2], [a, (b + d) / 2], [a + 9, d - h * .2]]];
      const r = []; for (let i = 0; i <= 18; i++) { const u = -2.2 + i / 17 * 2 * Math.PI; r.push([(a + c) / 2 + w / 2 * Math.cos(u), (b + d) / 2 + h / 2 * Math.sin(u)]); } return [r];
    }
    function noteEl(it) { const n = mk('div', it.part === 'solution' ? 'bd-note solution' : 'bd-note'); for (const r of it.rows) { const p = mk('p'); o.rich(p, C.rowText(r)); n.append(p); } n.style.width = it.w + 'px'; return n; }
    const pictures = new Map();   // the images of figures, also for the picture the tutor gets
    function imageOf(spec) { let i = pictures.get(spec.svg); if (!i) { i = new Image(); i.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(spec.svg); i.alt = 'A ' + spec.kind; pictures.set(spec.svg, i); if (pictures.size > 60) pictures.delete(pictures.keys().next().value); } return i; }
    function renderEl(it) {   // a figure of board_render: a picture, a formula or a program
      const s = it.spec, n = mk('div', 'bd-render ' + (s.svg ? 'svg' : s.tex ? 'tex' : 'rows')); if (s.svg) { n.append(imageOf(s).cloneNode()); n.style.width = it.w + 'px'; n.style.height = it.h + 'px'; return n; }
      if (s.tex) { o.tex(n, s.tex, true); return n; } if (s.lang) n.append(mk('small', '', s.lang)); for (const r of s.rows) { const d = mk('div'); for (const [c, t] of r) d.append(mk('span', c && 'bd-c-' + c, t)); n.append(d); } return n;
    }
    function sized(n) { n.style.left = n.style.top = '0'; n.style.visibility = 'hidden'; words.append(n); const r = [n.offsetWidth, n.offsetHeight]; n.remove(); return r; }
    function group(it, thin) {
      const g = sv('g', { 'data-id': it.id, class: 'bd-' + it.type });
      for (const p of parts(it, thin)) {
        if (p.t) { const t = sv('text', { x: p.x, y: p.y, 'font-size': p.s, fill: p.c, class: 'bd-other' }); t.textContent = p.t; g.append(t); }
        else g.append(p.w ? sv('path', { d: p.d, stroke: p.c, 'stroke-width': p.w, fill: 'none' }) : sv('path', { d: p.d, fill: p.c, stroke: 'none' }));
      }
      return g;
    }
    function render(raw, el) {   // a typed line as mathematics, or as words; what cannot be set stays as it was typed
      if (C.isProse(raw)) { el.classList.add('prose'); o.rich(el, raw); return; }
      o.tex(el, C.toTeX(raw), false); if (el.querySelector('.katex-error')) { el.classList.add('prose'); el.textContent = raw; }
    }
    function put(it, fresh) {
      let n;
      if (it.type === 'typed') { n = mk('div', 'bd-typed'); render(it.raw, n); }
      else if (it.type === 'q') n = mk('p', 'bd-q', it.text); else if (it.type === 'note') n = noteEl(it); else if (it.type === 'render') n = renderEl(it);
      else n = group(it);
      if (n instanceof HTMLElement) { n.style.left = it.x + 'px'; n.style.top = it.y + 'px'; n.dataset.id = it.id; if (fresh && it.rid && !o.calm()) n.classList.add('bd-fresh'); words.append(n); }
      else {
        ink.append(n);
        if (fresh && it.rid && !o.calm()) { const each = it.type === 'plot' ? 14 : 26, from = it.type === 'arrow' ? 260 : 0; [...n.children].forEach((c, i) => { c.classList.add('bd-new'); c.style.animationDelay = Math.min(1600, from + i * each) + 'ms'; }); }
      }
      drawn.set(it.id, n);
    }
    const shownIds = () => (S.foot ? C.pageAt(S.steps, S.at).filter(i => get(i) && get(i).type !== 'loop' && get(i).type !== 'q') : S.now);
    function draw(fresh) {
      const want = new Set(shownIds()); for (const [i, n] of drawn) if (!want.has(i)) { n.remove(); drawn.delete(i); }
      for (const i of want) if (!drawn.has(i) && get(i)) put(get(i), fresh); placeX(); placePick(); layout();
    }
    function layout(fresh) {   // the sheet is at least 1100 wide and is made smaller to fit; it grows downwards and scrolls
      const w = root.clientWidth; if (!w || !root.clientHeight) return; root.classList.toggle('narrow', w < 700); root.classList.toggle('tight', w < 980 || !!o.bare); const h = scroll.clientHeight;   // narrow: the sheet ends above the tools (board.css)
      const box = C.join([...items(S.now), ...items(shownIds())].map(i => i.box)); if (fresh) S.beside = w < 700 ? 0 : items(S.now).reduce((m, i) => (i.box[1] < 330 ? Math.max(m, i.box[2]) : m), 0);   // what stands at the height of the orb stays left of it; not while drawing, the sheet would jump
      const k = Math.max(.3, Math.min(1, Math.max(.62, w / 1100), box[2] > 0 ? w / (box[2] + 24) : 1, S.beside ? (w - 262) / S.beside : 1));
      const topH = top.offsetTop + top.offsetHeight, H1 = Math.max(h / k, (box[3] > 0 ? box[3] : 0) + (S.foot ? 220 : 260), topH + 260);
      S.scale = k; S.W = w / k; sheet.style.width = S.W + 'px'; sheet.style.height = H1 + 'px'; sheet.style.transform = k === 1 ? 'none' : `scale(${k})`; fit.style.height = Math.floor(H1 * k) + 'px';
      ink.setAttribute('viewBox', `0 0 ${S.W} ${H1}`); ink.setAttribute('width', S.W); ink.setAttribute('height', H1);
      top.style.left = (S.W > 900 ? LEFT : 44) + 'px'; top.style.width = Math.min(760, S.W - (S.W > 900 ? LEFT : 44) - (w < 700 ? 150 : 270) / k) + 'px'; if (S.foot) placeHead();
    }
    const statementBox = () => [top.offsetLeft, top.offsetTop, top.offsetLeft + top.offsetWidth, top.offsetTop + top.offsetHeight];
    function taken() { const c = scroll.scrollTop / S.scale; return [...items(S.now).map(i => i.box), statementBox(), ...(field && field.commit ? [[field.x, field.y, field.x + 240, field.y + 36]] : []), ...(root.clientWidth < 700 ? [] : [[S.W - 280 / S.scale, c, S.W, c + 210 / S.scale]])]; }

    // ---- the content and its steps ------------------------------------------------------------------------
    function change(add, del, how) {   // the only way the board changes. how: {undo: can be taken back, me: the student did it}
      for (const it of add) S.items.set(it.id, it); const gone = new Set(del), ids = add.map(i => i.id); S.now = S.now.filter(i => !gone.has(i) && !ids.includes(i)).concat(ids);
      if (how.undo) { S.undo.push({ add: ids, del: [...del] }); if (S.undo.length > 200) S.undo.shift(); S.redo = []; }
      if (how.me) { input(true); clearTimeout(stepT); stepT = setTimeout(() => snap('work'), 2500); } draw(!how.me); save();
    }
    function snap(kind, more) {   // one step of Footprints: what came and went since the last one
      clearTimeout(stepT); let d = C.difference(last(), S.now); if (kind === 'work' && !d.add.length && !d.del.length) return null;
      const l = S.steps[S.steps.length - 1];
      if (kind === 'work' && l && (l.p || 0) === S.page && l.kind === 'work' && l.add.length && !d.add.some(i => get(i).type === 'typed')) {   // still the same line: one step
        const g = lines().find(q => l.add.some(i => q.ids.includes(i))); if (g && d.add.every(i => g.ids.includes(i))) { S.steps.pop(); d = C.difference(last(), S.now); }
      }
      const s = { t: Date.now(), kind, add: d.add, del: d.del, ...(S.page && { p: S.page }), ...more }; S.steps.push(s); past.hidden = !S.steps.some(q => q.kind === 'ask' || q.kind === 'hint'); drawKeep(); save(); return s;
    }
    // REVIEW CARDS (o.review): the question or hint that is looked at, or else the last one, becomes a card of Review
    function stuckAt() {
      if (!o.review || !S.kept || !S.doc || !S.doc.id) return null;
      for (let k = S.foot ? S.at : S.steps.length - 1; k >= 0; k--) { const s = S.steps[k]; if (s.kind === 'ask' || s.kind === 'hint') return asking && asking.step === s ? null : s; if (S.foot && s.kind !== 'reply') return null; }
      return null;
    }
    function drawKeep() {
      const s = stuckAt(); keep.hidden = !s; if (!s) return; const has = o.review.has(o.review.boardRef(S.doc.id, s.t)), text = has ? 'In review' : 'Add to review';
      keep.disabled = has; if (keep.firstChild.textContent !== text) keep.firstChild.textContent = text;
    }
    function keepStep() {   // the core reads the step from the saved board, so that is saved first
      const s = stuckAt(), id = S.doc.id; if (!s || keep.disabled) return; keep.disabled = true;
      flush().then(() => o.review.add({ source: 'board', board_id: id, t: s.t })).then(r => { drawKeep(); if (!r.ok) tell(r.error, false); });
    }
    function take(from, to) {   // undo and redo
      const op = from.pop(); if (!op) return; S.sel.clear(); input(true); const back = new Set(op.add); S.now = S.now.filter(i => !back.has(i)).concat(op.del.filter(i => !S.now.includes(i))); to.push({ add: op.del, del: op.add });
      clearTimeout(stepT); stepT = setTimeout(() => snap('work'), 2500); draw(false); save();
    }
    const input = changed => { if (gate) gate.input(changed); };
    function answered() { const old = items(S.now).filter(i => (i.type === 'loop' || i.type === 'q') && i !== wait); if (old.length) { const g = new Set(old.map(i => i.id)); S.now = S.now.filter(i => !g.has(i)); } }   // the circle stays while it is the subject; the next thing the student does lets it go
    function save() { clearTimeout(saveT); saveT = setTimeout(flush, 1200); }
    function flush() {
      clearTimeout(saveT); saveT = null; if (!S.doc || !S.kept) return Promise.resolve(); S.pages[S.page] = S.now; const used = new Set(S.pages.flat()); for (const s of S.steps) for (const i of [...s.add, ...s.del]) used.add(i); const keep = {}; for (const i of used) if (get(i)) keep[i] = get(i);
      return o.postJSON('/api/board/save', { id: S.doc.id, statement: S.statement, items: keep, now: S.now, pages: S.pages, page: S.page, steps: S.steps, briefs: S.briefs, hinted: S.hinted, seq: S.seq }).then(r => { if (r.status !== 200) throw new Error(String(r.status)); root.classList.remove('unsaved'); }).catch(() => { root.classList.add('unsaved'); tell('This board could not be saved.', false); });
    }

    // ---- pages --------------------------------------------------------------------------------------------
    const kept = i => i.type !== 'loop' && i.type !== 'q', MAX_PAGES = 60;   // as many as core/board/store.py keeps
    /* After the last page there is always a new one: what looks written on need not have an item yet (the problem at the top, a line in its field). */
    function flip(n) {   // to another page, or to a new one after the last; what is on this one is kept, and what the tutor was writing for it stops
      if (!S.doc || S.foot || n < 0 || n > S.pages.length || n === S.page) return; if (marking) { tell('Your work is still being marked.', false); return; } if (n >= MAX_PAGES) { tell(`A board has at most ${MAX_PAGES} pages.`, false); return; } closeField(true); dropLoop();
      for (const r of [asking, hinting]) if (r && !r.over) stop(r); hinting = asking = null; gate.done(); snap('work'); S.now = items(S.now).filter(kept).map(i => i.id); S.pages[S.page] = S.now; S.marks[S.page] = [S.undo, S.redo];
      if (n === S.pages.length) S.pages.push([]); S.page = n; S.now = S.pages[n]; [S.undo, S.redo] = S.marks[n] || [[], []]; S.sel.clear(); input(false); drawTop(); draw(false); layout(true); scroll.scrollTop = 0; drawPages(); save(); if (S.tool === 'type') nextLine();
    }
    function drawPages() { drawKeep(); num.textContent = `${S.page + 1}/${S.pages.length}`; prev.disabled = !S.page; const label = S.page === S.pages.length - 1 ? 'New page' : 'Next page'; if (next.dataset.tip !== label) { next.dataset.tip = label; next.setAttribute('aria-label', label); } }

    // ---- select -------------------------------------------------------------------------------------------
    const picked = () => items(S.now).filter(i => S.sel.has(i.id));
    function placePick(dx = 0, dy = 0, band) {   // the frame round what is selected, or the one being drawn
      drawPages(); const a = S.foot ? [] : picked(), b = band || (a.length ? C.join(a.map(i => i.box)) : null); pick.hidden = !b; bin.hidden = !!band || !!dx || !!dy; pick.classList.toggle('band', !!band); if (!b) return;
      pick.style.left = b[0] + dx - 7 + 'px'; pick.style.top = b[1] + dy - 7 + 'px'; pick.style.width = b[2] - b[0] + 14 + 'px'; pick.style.height = b[3] - b[1] + 14 + 'px';
    }
    function select(ids) { S.sel = new Set(ids); placePick(); }
    function shift(dx, dy) { for (const i of S.sel) { const n = drawn.get(i); if (!n) continue; if (n instanceof HTMLElement) n.style.transform = dx || dy ? `translate(${dx}px,${dy}px)` : ''; else n.setAttribute('transform', `translate(${dx} ${dy})`); } placePick(dx, dy); }
    function drop() { const ids = picked().map(i => i.id); S.sel.clear(); if (ids.length) change([], ids, { undo: true, me: true }); placePick(); }
    function move(dx, dy) {
      const old = picked(), box = C.join(old.map(i => i.box)); dx = Math.max(-box[0], dx); dy = Math.max(-box[1], dy); const to = {}, add = old.map(i => C.moved(i, dx, dy, to[i.id] = id()));
      S.hinted = S.hinted.map(h => ({ ...h, key: to[h.key] || h.key, ids: h.ids.map(i => to[i] || i) })); S.sel = new Set(Object.values(to)); change(add, old.map(i => i.id), { undo: true, me: true }); placePick();   // a hint that was given for a line is not given again because it moved
    }

    // ---- pen, eraser, circle ------------------------------------------------------------------------------
    const ptr = C.pointerGate(), at = e => { const r = sheet.getBoundingClientRect(); return [(e.clientX - r.left) / S.scale, (e.clientY - r.top) / S.scale]; };
    function setTool(k, go) { S.tool = k; if (k !== 'select') select([]); for (const n in toolB) { toolB[n].classList.toggle('on', n === k); toolB[n].setAttribute('aria-pressed', String(n === k)); } root.dataset.tool = k; if (k !== 'type') closeField(true); else if (go) nextLine(); }
    let live = null, raf = 0;
    function redrawStroke() { raf = 0; if (!stroke || !stroke.pts) return; if (live) live.remove(); live = group({ id: 'live', type: stroke.tool === 'circle' ? 'loop' : 'ink', pts: stroke.pts }); ink.append(live); }
    function erase(px, py) {
      const r = 9 / S.scale, hit = new Set(); for (const it of items(S.now)) if (C.touches(it, px, py, r)) { if (it.rid) for (const q of items(S.now)) { if (q.rid === it.rid) hit.add(q.id); } else hit.add(it.id); }
      if (!hit.size) return; for (const i of hit) stroke.gone.push(i); S.now = S.now.filter(i => !hit.has(i)); draw(false);
    }
    scroll.addEventListener('pointerdown', e => {
      if (S.foot || e.target.closest('button,input,textarea') || !S.doc) return; const [px, py] = at(e); if (e.offsetX > scroll.clientWidth && e.target === scroll) return;   // the scroll bar
      if (!ptr.down(e)) return; e.preventDefault(); if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur(); try { scroll.setPointerCapture(e.pointerId); } catch (_) { /* a made-up pointer */ }
      const tool = C.erases(e) ? 'eraser' : S.tool; input(false); hideX(); stroke = { tool, x: px, y: py, gone: [] };
      if (tool === 'select') { const at = C.pickAt(items(S.now), px, py, 8 / S.scale), on = at.length > 0 && at.every(i => S.sel.has(i)); if (e.shiftKey && at.length) select(on ? [...S.sel].filter(i => !at.includes(i)) : [...S.sel, ...at]); else if (!on) select(at); stroke.hold = at.length > 0 && S.sel.size > 0; root.classList.toggle('holding', stroke.hold); }
      else if (tool === 'pen' || tool === 'circle') { stroke.pts = []; C.addPoint(stroke.pts, px, py, tool === 'circle' ? 2.1 : C.widthOf(e)); redrawStroke(); } else if (tool === 'eraser') erase(px, py);
    });
    scroll.addEventListener('pointermove', e => {
      if (!stroke) { hover(e); return; } if (!ptr.owns(e)) return; if (stroke.tool === 'select') { const [px, py] = at(e); stroke.dx = px - stroke.x; stroke.dy = py - stroke.y; input(false); if (stroke.hold) shift(stroke.dx, stroke.dy); else placePick(0, 0, stroke.band = [Math.min(px, stroke.x), Math.min(py, stroke.y), Math.max(px, stroke.x), Math.max(py, stroke.y)]); return; }
      for (const q of C.samples(e)) { const [px, py] = at(q); if (stroke.pts) C.addPoint(stroke.pts, px, py, stroke.tool === 'circle' ? 2.1 : C.widthOf(q.pointerType ? q : e)); else if (stroke.tool === 'eraser') { const n = Math.ceil(Math.hypot(px - stroke.x, py - stroke.y) * S.scale / 6) || 1; for (let i = 1; i <= n; i++) erase(stroke.x + (px - stroke.x) * i / n, stroke.y + (py - stroke.y) * i / n); stroke.x = px; stroke.y = py; } }
      input(false); if (stroke.pts && !raf) raf = requestAnimationFrame(redrawStroke);
    });
    const up = e => {
      if (!ptr.up(e) || !stroke) return; const s = stroke; stroke = null; if (live) { live.remove(); live = null; }
      if (s.tool === 'select') {
        root.classList.remove('holding'); if (s.hold) { if (e.type !== 'pointercancel' && Math.hypot(s.dx || 0, s.dy || 0) * S.scale > 3) move(s.dx, s.dy); else shift(0, 0); } else if (s.band && e.type !== 'pointercancel') select([...(e.shiftKey ? S.sel : []), ...C.pickIn(items(S.now), s.band)]); else placePick();
      } else if (s.tool === 'pen') {
        answered(); const it = { id: id(), type: 'ink', pts: s.pts, box: C.boxOf(s.pts) }, before = C.difference(last(), S.now).add.filter(i => get(i).type === 'ink');
        if (before.length) { const g = C.linesOf([...items(S.now), it]).find(q => q.ids.includes(it.id)); if (!before.some(i => g.ids.includes(i))) snap('work'); }   // a new line: the one before is a step of its own
        change([it], [], { undo: true, me: true });
      } else if (s.tool === 'eraser') { if (s.gone.length) { S.undo.push({ add: [], del: s.gone }); S.redo = []; change([], s.gone, { me: true }); } }
      else if (s.tool === 'circle') { const box = C.boxOf(s.pts); if (e.type === 'pointercancel' || box[2] - box[0] < 14 && box[3] - box[1] < 14) return; dropLoop(); answered(); snap('work'); wait = { id: id(), type: 'loop', pts: s.pts, box }; change([wait], [], {}); input(false); question(wait); }
      else if (s.tool === 'type' && e.type !== 'pointercancel') { const it = items(S.now).find(i => i.type === 'typed' && C.meets(i.box, [s.x, s.y, s.x, s.y], 4)); if (it) editLine(it.x, it.y, it); else editLine(Math.min(s.x, S.W - 200), Math.max(8, s.y - 18)); }
    };
    scroll.addEventListener('pointerup', up); scroll.addEventListener('pointercancel', up);
    function dropLoop() { if (!wait) return; const w = wait; wait = null; closeField(); S.now = S.now.filter(i => i !== w.id); draw(false); }
    // the x of a hint: seen while the pointer is over the hint
    const said = i => i.type === 'mark' || i.type === 'note', boxOfRid = rid => { const a = items(S.now).filter(i => i.rid === rid && said(i)); return a.length ? C.join(a.map(i => i.box)) : null; };
    function hideX() { hoverRid = null; x.classList.remove('show'); }
    function placeX() { const m = items(S.now).filter(said), rid = hoverRid || (m.length ? m[m.length - 1].rid : ''), b = rid && !S.foot ? boxOfRid(rid) : null; x.hidden = !b; if (!b) return; x.dataset.rid = rid; x.style.left = Math.min(S.W - 28, m.filter(i => i.rid === rid)[0].box[2] + 8) + 'px'; x.style.top = b[1] - 8 + 'px'; }
    function hover(e) { if (S.foot) return; const [px, py] = at(e); if (S.tool === 'select') root.classList.toggle('over', C.pickAt(items(S.now), px, py, 8 / S.scale).length > 0); const m = items(S.now).find(i => said(i) && C.meets(boxOfRid(i.rid), [px, py, px, py], 34)); if (!m) { hideX(); return; } if (hoverRid !== m.rid) { hoverRid = m.rid; placeX(); } x.classList.add('show'); }
    function dismiss(rid) { if (!rid) return; const ids = items(S.now).filter(i => i.rid === rid).map(i => i.id); if (ids.length) change([], ids, { undo: true, me: true }); hideX(); }

    // ---- typing -------------------------------------------------------------------------------------------
    function closeField(keep) { if (!field) return; const f = field; field = null; if (keep && f.commit) f.commit(false); f.el.remove(); if (f.hidden) f.hidden.style.visibility = ''; input(false); }
    function open(cls, px, py, hint, value, enter, esc, commit) {
      closeField(true); const el = mk('input', cls); el.type = 'text'; el.maxLength = 1000; el.placeholder = hint; el.setAttribute('aria-label', hint); el.value = value; el.spellcheck = false; el.autocomplete = 'off'; el.style.left = px + 'px'; el.style.top = py + 'px'; el.style.width = Math.max(150, S.W - px - 24) + 'px';
      const f = field = { el, commit, x: px, y: py }; words.append(el); el.addEventListener('input', () => input(false));
      el.addEventListener('keydown', e => { if (e.isComposing) return; if (e.key === 'Enter') { e.preventDefault(); enter(el.value.trim()); } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); esc(); } });
      el.addEventListener('blur', () => { if (field === f && document.hasFocus()) { if (commit) closeField(true); else if (!el.value.trim()) esc(); } });
      input(false); el.focus({ preventScroll: true }); el.scrollIntoView({ block: 'nearest', inline: 'nearest' }); return f;
    }
    function measure(raw, px, py) { const n = mk('div', 'bd-typed'); render(raw, n); n.style.left = n.style.top = '0'; n.style.visibility = 'hidden'; words.append(n); const w = n.offsetWidth, h = n.offsetHeight; n.remove(); return [px, py, px + w, py + h]; }
    function editLine(px, py, old) {
      px = Math.round(px); py = Math.round(py); if (old && drawn.get(old.id)) drawn.get(old.id).style.visibility = 'hidden';
      const commit = () => { const raw = f.el.value.trim(); if (raw === (old ? old.raw : '')) return null; answered(); const it = raw ? { id: id(), type: 'typed', raw, x: px, y: py, box: measure(raw, px, py) } : null; change(it ? [it] : [], old ? [old.id] : [], { undo: true, me: true }); snap('work'); return it; };
      const f = open('bd-type', px, py, 'Type a line\u2026', old ? old.raw : '', () => { const had = f.el.value.trim(); f.commit = null; const it = commit(); closeField(false); if (had) nextLine(it || old); }, () => { f.commit = null; closeField(false); }, commit);
      if (old) f.hidden = drawn.get(old.id);
    }
    function nextLine(after) {
      if (!S.doc) return;   // the caret stands under the line just written, or under the work so far
      const w = lines(), a = after ? after.box : w.length ? w[w.length - 1].box : null, px = after ? after.x : a && a[0] < S.W * .5 ? Math.round(a[0]) : S.W > 900 ? LEFT : 44, y0 = Math.max(a ? a[3] + (after ? 16 : 34) : 0, statementBox()[3] + 40);
      const p = C.freePlace(Math.min(300, S.W - px - 20), 36, [px], y0, taken(), { w: S.W }); editLine(px, p.y);
    }
    const under = loop => C.freePlace(240, 28, [loop.box[0] + 52, loop.box[0], loop.box[0] + 160], loop.box[3] + 16, taken().filter(b => b !== loop.box), { w: S.W });   // where a question stands
    function question(loop) { const p = under(loop); loop.at = p; open('bd-ask', p.x, p.y, 'Ask about this', '', t => { if (t) ask(t); else dropLoop(); }, dropLoop, null); }
    type.addEventListener('keydown', e => { if (e.isComposing) return; if (e.key === 'Enter') { const t = type.value.trim(); if (!t) return; e.preventDefault(); type.value = ''; ask(t); } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); type.blur(); } });
    type.addEventListener('input', () => input(false)); past.addEventListener('click', () => { let i = S.steps.length - 1; while (i > 0 && S.steps[i].kind !== 'ask' && S.steps[i].kind !== 'hint') i--; footprints(true, i); });
    document.addEventListener('keydown', e => {
      if (e.isComposing || !S.open) return; if (S.sel.size && !S.foot && !e.target.closest('input,textarea')) { if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); drop(); return; } if (e.key === 'Escape') { select([]); return; } } const z = (e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === 'z';
      if (z && !S.foot && !e.target.closest('input,textarea')) { e.preventDefault(); e.stopPropagation(); if (e.shiftKey) take(S.redo, S.undo); else take(S.undo, S.redo); }
    });

    // ---- the problem at the top ---------------------------------------------------------------------------
    function statement(el, text) {   // words, formulas and tables (md.js reads the tables)
      for (const b of window.AmadeusMd ? window.AmadeusMd.split(text) : [text]) {
        if (typeof b === 'string') { const d = mk('div'); o.rich(d, b); el.append(d); continue; }
        const box = mk('div', 'bd-tb'), t = mk('table'), row = (r, tag) => { const tr = mk('tr'); b.head.forEach((_, i) => { const c = mk(tag); o.rich(c, r[i] || ''); if (b.align[i]) c.style.textAlign = b.align[i]; tr.append(c); }); return tr; };
        const th = mk('thead'), tb = mk('tbody'); th.append(row(b.head, 'th')); for (const r of b.rows) tb.append(row(r, 'td')); t.append(th, tb); box.append(t); el.append(box);
      }
    }
    function drawTop() {
      top.textContent = ''; const p = S.foot ? (S.steps[S.at] || {}).p || 0 : S.page; top.dataset.p = p; if (o.bare || p) return; if (S.statement) { statement(top, S.statement); top.classList.toggle('long', S.statement.length > 260); return; }
      const f = mk('textarea', 'bd-set'); f.rows = 1; f.maxLength = 6000; f.placeholder = 'What is the problem?'; f.setAttribute('aria-label', 'The problem');
      const ok = () => { const t = f.value.trim(); if (!t || S.statement) return; S.statement = t; input(true); save(); drawTop(); layout(); };
      f.addEventListener('keydown', e => { if (e.isComposing) return; if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); ok(); } else if (e.key === 'Escape') { e.stopPropagation(); f.blur(); } }); f.addEventListener('blur', ok); f.addEventListener('input', () => input(false)); top.append(f);
    }

    // ---- what the tutor sees ------------------------------------------------------------------------------
    function picture(W = 1000, H1 = 900, named = true, all = items(S.now), bare = false) {   // a small JPEG of the board; named: for the tutor, each line with its name beside it; else only what the student wrote
      const it = all.filter(i => i.type !== 'q' && (named || !i.rid && i.type !== 'loop')), ls = lines(); if (!it.length) return ''; const b = C.join(it.map(i => i.box)), px = b[0] - 46, py = b[1] - 16, w = b[2] - px + 20, h = b[3] - py + 20, k = Math.min(1, W / w, H1 / h), c = document.createElement('canvas'); c.width = Math.ceil(w * k); c.height = Math.ceil(h * k);
      const g = c.getContext('2d'); g.fillStyle = '#fff'; g.fillRect(0, 0, c.width, c.height); g.setTransform(k, 0, 0, k, -px * k, -py * k); g.lineCap = g.lineJoin = 'round';
      for (const i of it) {
        if (i.type === 'typed') { g.fillStyle = H.INK; g.font = '22px serif'; g.fillText(i.raw, i.x, i.y + 26); continue; }
        if (i.type === 'render') { const im = !bare && i.spec.svg && imageOf(i.spec); if (im && im.complete && im.naturalWidth) g.drawImage(im, i.x, i.y, i.w, i.h); else { g.fillStyle = H.SLATE; g.font = '16px monospace'; (i.spec.tex ? [i.spec.tex] : (i.spec.rows || []).map(r => r.map(p => p[1]).join(''))).forEach((t, k) => g.fillText(t, i.x + 8, i.y + 24 + k * 21)); } continue; }
        if (i.type === 'note') { g.fillStyle = H.SLATE; g.font = '19px ' + H.FAMILY; let y = i.y + 22; for (const r of i.rows) { let row = ''; for (const c of r) { if (g.measureText(row + c).width > i.w) { g.fillText(row, i.x, y); y += 27; row = ''; } row += c; } g.fillText(row, i.x, y); y += 30; } continue; }
        for (const p of parts(i)) { if (p.t) { g.fillStyle = p.c; g.font = p.s + 'px ' + H.FAMILY; g.fillText(p.t, p.x, p.y); } else if (p.w) { g.strokeStyle = p.c; g.lineWidth = p.w; g.stroke(new Path2D(p.d)); } else { g.fillStyle = p.c; g.fill(new Path2D(p.d)); } }
      }
      if (named) { g.fillStyle = '#8A8379'; g.font = Math.round(13 / k) + 'px sans-serif'; ls.forEach((l, i) => g.fillText('@' + (i + 1), l.box[0] - 40, (l.box[1] + l.box[3]) / 2 + 5)); }
      try { return c.toDataURL('image/jpeg', .72).split(',')[1] || ''; } catch (_) { return bare ? '' : picture(W, H1, named, all, true); }   // a browser that lets no svg out of a canvas
    }
    const describe = (s, ls) => {   // a step in words, for the tutor
      const out = [], t = s.add.map(get).filter(Boolean), typed = t.filter(i => i.type === 'typed').map(i => i.raw), hand = [...new Set(t.filter(i => i.type === 'ink').map(i => { const k = ls.findIndex(l => l.ids.includes(i.id)); return (s.p || 0) !== S.page ? 'on page ' + ((s.p || 0) + 1) : k < 0 ? 'something since erased' : '@' + (k + 1); }))];
      if (typed.length) out.push('student typed: ' + typed.join(' ; ')); if (hand.length) out.push('student wrote by hand: ' + hand.join(', ')); if (s.del.some(i => get(i) && !get(i).rid && get(i).type !== 'loop' && get(i).type !== 'q')) out.push('student removed: ' + (s.del.map(get).filter(i => i && i.type === 'typed').map(i => i.raw).join(' ; ') || 'handwriting'));
      if (s.kind === 'ask') out.push('student asked: ' + s.text + (s.say ? ' | you said: ' + s.say : '')); if (s.kind === 'hint' || s.kind === 'reply') out.push('you wrote: ' + t.filter(i => said(i) || i.type === 'render').map(i => (i.type === 'render' ? `(a figure: ${i.spec.kind})` : i.rows.join(' '))).join(' ; ') + (s.kind === 'reply' && s.say ? ' | you said: ' + s.say : '')); return out;
    };
    function request(kind, more) {
      const ls = lines(), rid = Math.random().toString(36).slice(2, 12), r = { rid, kind, lines: ls, held: [], marks: [], n: 0, notes: 0, figs: 0, pens: 0, plot: false, said: false, t0: performance.now(), first: null, line: undefined, off: false }; reqs.set(rid, r); if (reqs.size > 20) reqs.delete(reqs.keys().next().value);
      const name = l => '@' + (ls.indexOf(l) + 1), body = { id: S.doc.id, rid, kind, statement: S.statement, image: picture(), lines: ls.map(l => ({ id: name(l), box: l.box, raw: l.raw })), events: S.steps.slice(-7).flatMap(s => describe(s, ls)).slice(-10), ...more(ls, name) };
      r.ask = o.postJSON(kind === 'grade' ? '/api/board/grade' : '/api/board/tutor', body).then(a => {
        const b = a.body || {}; r.closed = true; if (a.status !== 200 || !b.ok) throw Object.assign(new Error(String(a.status)), { said: [403, 409, 422].includes(a.status) ? b.error : '' }); if (r.off || !b.shown) return b;
        missing(r, b); return b;   // whatever the events did not bring
      });
      return r;
    }
    function missing(r, b) {
      if (r.line === undefined) part(r, 'line', b.line); b.marks.slice(r.n).forEach(m => part(r, 'mark', m)); (b.pens || []).slice(r.pens).forEach(m => part(r, 'pen', m)); (b.notes || []).slice(r.notes).forEach(m => part(r, 'note', m));
      if (b.say && !r.said) part(r, 'say', b.say); if (b.plot && !r.plot) part(r, 'plot', b.plot); (b.renders || []).slice(r.figs).forEach(m => part(r, 'render', m));
    }
    const COUNT = { mark: 'n', note: 'notes', render: 'figs', pen: 'pens' };
    function part(r, kind, value) { if (kind === 'line' && r.line === undefined) r.line = value; if (COUNT[kind]) r[COUNT[kind]]++; if (kind === 'say') r.said = true; if (kind === 'plot') r.plot = true; if (r.kind === 'pause' && !(gate && gate.released)) r.held.push([kind, value]); else show(r, kind, value); }
    function event(d) {   // SSE `board`: the parts of an answer as they are written
      if (!S.doc || d.id !== S.doc.id) return; if (d.kind === 'brief') { takeBrief(d.value); return; } if (d.kind === 'render' && d.rid === 'tool') { if (S.foot) footprints(false); show({ rid: 'tool' + S.seq, kind: 'tool', lines: lines(), marks: [] }, 'render', d.value); snap('reply', { end: true }); return; } const r = reqs.get(d.rid); if (!r || r.off || r.closed) return;
      if ((d.kind === 'say' && r.said) || (d.kind === 'plot' && r.plot)) return; part(r, d.kind, d.value);
    }
    function show(r, kind, value) {
      const line = r.lines[Number(String(r.line || '').slice(1)) - 1] || null, area = { w: S.W }, loop = line && r.loop && r.on.includes(line.key) ? r.loop : null;
      if (kind === 'mark') {
        const s = value.length > 26 ? 1.7 : 2.05, t = H.T(s), room = Math.max(220, Math.min(460, S.W - 60)); let rows = H.wrap(value, room, t); const beside = line && S.W - line.box[2] - 132; if (line && !r.marks.length && beside > 170 && beside < 460) rows = H.wrap(value, beside, t);
        const w = Math.max(...rows.map(q => H.width(q, t))) + 6, h = 56 + (rows.length - 1) * ROW * s / 2.05; let p;
        const anchor = line || r.lines[r.lines.length - 1], prev = r.marks[r.marks.length - 1];
        if (prev) p = C.freePlace(w, h, [prev.x, Math.min(prev.x, S.W - w - 30)], prev.y - 41 + (prev.rows.length * ROW) * prev.s / 2.05, taken().filter(b => b !== prev.box), area);
        else p = anchor ? C.hintPlace(loop ? [anchor.box[0], anchor.box[1], Math.max(anchor.box[2], loop.box[2] - 26), Math.max(anchor.box[3], loop.box[3] - 14)] : anchor.box, w, h, taken(), area) : C.freePlace(w, h, [S.W > 900 ? LEFT : 44], statementBox()[3] + 40, taken(), area);
        const y = p.y + 42, it = { id: id(), type: 'mark', rid: r.rid, rows, s, x: p.x, y, seed: S.seq * 7 + 3, box: [p.x - 2, p.y, p.x + w, p.y + h] }, add = [it];
        if (!r.marks.length && line) {
          const e = loop ? loop.box[2] + 14 : line.box[2] + 20, b = line.box, base = loop ? Math.max(b[3], loop.box[3]) : b[3], tx = Math.max(b[0] + 12, Math.min(b[2] - 12, p.x - 32)), near = p.x - 32 >= b[0];
          const clear = p.y - base > 16 && !items(S.now).some(i => i.type !== 'loop' && C.meets(i.box, [Math.min(tx, p.x), base + 4, Math.max(tx, p.x), p.y - 2]));   // no arrow across other work
          const pts = p.side ? [[p.x - 10, y - 12], [p.x - 24, y - 18], [e, y - 8 - (p.y - (b[1] + b[3]) / 2 + 32) * .8]] : !clear ? null : near ? [[p.x - 8, y - 14], [p.x - 26, y - 24], [tx, base + 10]] : [[p.x + 30, p.y - 2], [p.x + 34, (p.y + base) / 2], [Math.max(p.x + 46, b[0] + 12), base + 8]];
          if (pts) add.push({ id: id(), type: 'arrow', rid: r.rid, pts, seed: S.seq * 5 + 1, box: C.join(pts.map(q => [q[0], q[1], q[0], q[1]])) });
        }
        r.marks.push(it); if (r.first === null) r.first = performance.now(); change(add, [], {});
        if (r.kind === 'pause' && r.marks.length === 1 && line) S.hinted.push({ key: line.key, ids: line.ids }); follow(it.box);
      } else if (kind === 'say') { r.words = value; if (r.kind === 'ask' && r.step) r.step.say = value; const aloud = C.speaks(r.kind, taskKind()) && o.say(value, taskKind()); tell(value, !!aloud); }
      else if (kind === 'pen') {   // a circle goes round the line or the term, an underline under it; everything else stands beside it, never on it
        const l = r.lines[Number(String(value.line).slice(1)) - 1]; if (!l) return; const part = value.span ? C.termBox(l.box, piecesOf(l), value.span) : l.box, [a, b, c, d] = part, others = () => items(S.now).filter(i => i.type !== 'loop' && i.type !== 'q' && !l.ids.includes(i.id)).map(i => i.box), t = H.T(1.5), cw = value.text ? H.width(value.text, t) + 6 : 0;
        let shape = value.shape, at, cue = null;
        if (shape === 'circle') { const p = value.span ? 7 : 12; at = [a - p, b - 8, c + p, d + 8]; } else if (shape === 'underline') at = [a - 2, d + 4, c + 2, d + 11];
        else if (shape === 'arrow' && value.span && value.span[0] < .93) {   // to a place inside the line: from below, or from above; with no room for either, it is as for the end
          const x = l.box[0] + value.span[0] * (l.box[2] - l.box[0]), rest = others(), fits = q => q[1] > 2 && q[0] > 4 && q[2] < S.W - 10 && !rest.some(o2 => C.meets(o2, q, 3));
          for (const [s2, y] of [['up', l.box[3] + 5], ['down', l.box[1] - 39]]) { const arrow = [x - 6, y, x + 6, y + 34], word = cw ? [x + 12, s2 === 'up' ? y + 10 : y - 10, x + 12 + cw, s2 === 'up' ? y + 46 : y + 26] : null; if (fits(arrow) && (!word || fits(word))) { shape = s2; at = arrow; cue = word; break; } }
        }
        if (!at && items(S.now).some(i => i.type === 'pen' && i.shape === shape && i.box[0] > l.box[2] && i.box[1] < l.box[3] && i.box[3] > l.box[1])) return;   // it stands beside this line already
        if (!at) at = C.penPlace(l.box, shape === 'arrow' ? 34 : 22, 22, others());
        if (cw && !cue) { const p = C.freePlace(cw, 36, [at[2] + 8, Math.min(at[2] + 8, S.W - cw - 20)], (at[1] + at[3]) / 2 - 18, [...taken(), at.map((q, i) => (i > 1 ? q - 2 : q + 2))], { w: S.W }); cue = [p.x, p.y, p.x + cw, p.y + 36]; }
        const add = [{ id: id(), type: 'pen', rid: r.rid, shape, at, seed: S.seq * 3 + 1, box: at }]; if (cue) add.push({ id: id(), type: 'mark', rid: r.rid, rows: [value.text], s: 1.5, x: cue[0], y: cue[1] + 26, seed: S.seq * 7 + 3, box: cue });
        change(add, [], {});
      } else if (kind === 'note') {
        const beside = r.kind === 'grade' && work(r), room = beside ? S.W - beside[2] - 76 : 0, w = Math.round(room >= 340 ? Math.min(560, room) : Math.min(660, S.W - (S.W > 900 ? LEFT : 44) - 60)), it = { id: id(), type: 'note', rid: r.rid, part: value.part === 'solution' ? 'solution' : 'note', rows: value.rows, w }, [, h] = sized(noteEl(it));
        settle(r, it, w, h);
      } else if (kind === 'render') {
        const spec = C.checkRender(value); if (!spec) return; const it = { id: id(), type: 'render', rid: r.rid, spec }; let w = spec.w, h = spec.h;
        if (!spec.svg) { const n = renderEl(it); if (n.querySelector('.katex-error')) { repair(r, spec, n.querySelector('.katex-error').title); return; } [w, h] = sized(n); }
        else { const k = Math.min(1, (S.W - 80) / w); w = Math.round(w * k); h = Math.round(h * k); it.w = w; it.h = h; } settle(r, it, w, h);
      }
      else if (kind === 'plot') {
        const spec = C.checkPlot(value); if (!spec) return; const m = r.marks[r.marks.length - 1], w = Math.min(PLOT.w, S.W - 190), hx = m ? m.x : line ? line.box[2] + 92 : LEFT, y0 = (m ? m.box[3] : line ? line.box[1] : statementBox()[3]) + 14;
        const p = C.freePlace(w + 130, PLOT.h + 34, [hx + 42, hx - 30, hx - 120, S.W - w - 160, S.W > 900 ? LEFT - 20 : 24], y0, taken(), area), it = { id: id(), type: 'plot', rid: r.rid, spec, x: p.x + 30, y: p.y + 6, w, h: PLOT.h, seed: 7, box: [p.x, p.y, p.x + w + 130, p.y + PLOT.h + 34] };
        r.marks.length || (r.first = r.first ?? performance.now()); change([it], [], {}); follow(it.box);
      }
    }
    function piecesOf(l) {   // the boxes of the strokes of a line, or of the signs of a typed one
      const out = [], o0 = sheet.getBoundingClientRect(); for (const i of l.ids) { const it = get(i), n = drawn.get(i); if (it && it.type === 'ink') out.push(it.box); else if (n instanceof HTMLElement) { const all = n.querySelectorAll('.katex-html span'); for (const e of all) if (!e.firstElementChild && e.textContent.trim()) { const q = e.getBoundingClientRect(); if (q.width) out.push([q.left - o0.left, q.top - o0.top, q.right - o0.left, q.bottom - o0.top].map(v => v / S.scale)); } } }
      return out;
    }
    const taskKind = () => { const t = S.doc && C.taskOf(S.doc.key); return t ? t.task_kind : ''; };
    function work(r) { const a = items(S.now).filter(i => !i.rid && kept(i)); return a.length ? C.join(a.map(i => i.box)) : null; }   // all that the student wrote on this page
    function settle(r, it, w, h) {   // a note or a figure: after the part before it; the marking beside the work, everything else under what it is about
      const last = r.last && get(r.last.id) && S.now.includes(r.last.id) ? r.last.box : null, area = { w: S.W }, x0 = S.W > 900 ? LEFT : 44; let p;
      if (r.kind === 'grade') p = C.besidePlace(work(r), w, h, taken(), area, last);
      else { const line = r.lines[Number(String(r.line || '').slice(1)) - 1], m = r.marks[r.marks.length - 1], low = taskKind() === 'tutorial' || r.kind === 'tool' ? Math.max(statementBox()[3], ...items(S.now).map(i => i.box[3])) + 26 : 0, y0 = low || (m ? m.box[3] : line ? line.box[3] : statementBox()[3]) + 18; p = C.freePlace(w, h, [m && !low ? m.x : x0, x0, 24], last ? last[3] + 14 : y0, taken(), area); }
      Object.assign(it, { x: Math.round(p.x), y: Math.round(p.y), box: [p.x, p.y, p.x + w, p.y + h].map(Math.round) }); r.last = it; if (r.first === null) r.first = performance.now(); change([it], [], {}); follow(it.box);
    }
    function repair(r, spec, error) {   // KaTeX refused it: one more try by the core, without a word; then it is left out
      if (spec.again) return; const doc = S.doc; o.postJSON('/api/board/render', { id: doc.id, source: JSON.stringify({ kind: spec.kind, source: spec.tex }), error: String(error || '').slice(0, 300) }).then(a => { if (S.doc === doc && !r.off && a.status === 200 && a.body.render) show(r, 'render', { ...a.body.render, again: true }); }).catch(() => {});
    }
    /* Submit solution: marked here, beside the work. `sent`: {file} or {pages}. -> '' or why it was not sent */
    let marking = null;
    async function grade(sent) {
      if (!S.doc || !S.kept) return 'This board is not saved, so it cannot be marked.'; if (marking) return 'This work is being marked already.'; if (S.foot) footprints(false); closeField(true); dropLoop(); pauseDrop(); snap('work'); clearTimeout(saveT); await flush();
      const page = S.page, r = marking = request('grade', () => sent); hand.disabled = true; clearTimeout(subT); sub.textContent = 'Marking your work.'; sub.classList.add('on');
      r.ask.then(b => { note(r, b); r.over = true; if (r.off) return; if (!b.shown) tell('No answer this time. Submit again?', false); else if (b.verdict && b.verdict.result === 'pass' && !r.said) tell('Passed.', false); })
        .catch(e => { r.over = true; if (!r.off) tell(e.said || 'It could not be marked. Submit again?', false); })
        .finally(() => { marking = null; hand.disabled = false; seenAll(r.lines); input(false); if (S.page === page && C.difference(last(), S.now).add.some(i => get(i).rid === r.rid)) snap('reply', spoken(r)); });
      return '';
    }
    const spoken = r => ({ end: true, ...(r.words && { say: r.words }) });   // the board has only the key points, so a step keeps what was said with them
    const seenAll = ls => { for (const l of ls) if (!C.wasHinted(l, S.hinted)) S.hinted.push({ key: l.key, ids: l.ids }); };
    function follow(b) { const y = b[3] * S.scale + 90 - scroll.scrollTop - scroll.clientHeight; if (y > 0) scroll.scrollBy({ top: Math.min(y, b[1] * S.scale - scroll.scrollTop - 40), behavior: o.calm() ? 'auto' : 'smooth' }); }
    const note = (r, b) => { timings.push({ kind: r.kind, first: r.first === null ? null : Math.round(r.first - r.t0), total: Math.round(performance.now() - r.t0), core: b && { first_s: b.first_s, total_s: b.total_s, warm: b.warm, model: b.model, shown: b.shown } }); if (timings.length > 40) timings.shift(); };
    function stop(r) { if (!r || r.off) return; r.off = true; o.postJSON('/api/board/cancel', { id: S.doc.id, rid: r.rid }).catch(() => {}); }

    function pauseAsk() {
      snap('work');
      const tutorial = taskKind() === 'tutorial', r = hinting = request('pause', (ls, name) => (tutorial ? { kind: 'turn', phase: 'answer' } : { blocked: ls.filter(l => C.wasHinted(l, S.hinted)).map(name) })); r.turn = tutorial;
      r.ask.then(b => { note(r, b); r.over = true; if (!r.off && (!b.shown || gate.released)) endPause(r); }).catch(() => { r.over = true; if (hinting !== r) return; hinting = null; gate.done(!r.marks.length); });   // an old one that fails late does not end the pause of now
    }
    function endPause(r) { if (hinting === r) hinting = null; gate.done(); if (r.turn && r.last) { seenAll(r.lines); snap('reply', spoken(r)); } else if (r.marks.length) snap('hint', { end: true }); }
    function begin() {   // a tutorial that has just been opened: the tutor asks first
      const r = asking = request('ask', () => ({ kind: 'turn', phase: 'begin' })); root.classList.add('waiting');
      r.ask.then(b => { note(r, b); if (!r.off && !b.shown) tell('No question this time. Write or ask something.', false); }).catch(() => { if (!r.off) tell('The tutor could not be reached.', false); })
        .finally(() => { r.over = true; if (asking === r) asking = null; root.classList.remove('waiting'); input(false); if (r.last) snap('reply', spoken(r)); });
    }
    function pauseShow() { const r = hinting; if (!r) return; for (const [k, v] of r.held.splice(0)) show(r, k, v); if (r.over) endPause(r); }
    function pauseDrop() { const r = hinting; if (!r) return; if (r.marks.length || r.last) return; hinting = null; stop(r); }   // a hint already on the board stays

    function ask(text) {   // typed, spoken, or about a circle
      text = String(text).trim().slice(0, 1000); if (!text || !S.doc) return; if (S.foot) footprints(false); input(false); pauseDrop(); if (asking && !asking.over) stop(asking); o.hush();
      const loop = wait; wait = loop; answered(); wait = null; if (field && !field.commit) closeField(false); else closeField(true); if (!loop) snap('work');
      if (loop) { const p = loop.at || under(loop), px = p.x, py = p.y + 4; change([{ id: id(), type: 'q', text, x: px, y: py, box: [px, py, px + Math.min(420, text.length * 7.6), py + 20] }], [], {}); }
      const ls0 = lines(), on = loop ? C.circled(loop.box, ls0).map(l => l.key) : [], step = snap('ask', { text });
      const r = asking = request('ask', (ls, name) => ({ question: text, circled: ls.filter(l => on.includes(l.key)).map(name), ...(taskKind() === 'tutorial' && { kind: 'turn', phase: 'said' }) })); r.loop = loop; r.on = on; r.step = step; tell('', false);
      r.ask.then(b => { note(r, b); if (r.off) return; if (!b.shown) tell('No answer this time. Ask again?', false); })
        .catch(() => { if (!r.off) tell('The tutor could not be reached.', false); })
        .finally(() => { r.over = true; if (asking === r) asking = null; drawKeep(); input(false); if (r.off && !r.marks.length && !r.last) return; if (taskKind() === 'tutorial') seenAll(r.lines); if (C.difference(last(), S.now).add.some(i => get(i).rid === r.rid)) snap('reply', { end: true }); else { step.end = true; save(); } });
    }

    // ---- the words under the orb --------------------------------------------------------------------------
    let subT = null;
    function tell(text, aloud) {   // one or two short lines at a time; they fade when they have been said
      clearTimeout(subT); if (!text) { sub.classList.remove('on'); return; } const list = C.phrases(text); let i = 0; root.classList.toggle('aloud', aloud);
      const next = () => { o.rich(sub, C.typeset(list[i])); sub.classList.add('on'); const ms = 1100 + list[i].length * 62; i++; subT = setTimeout(i < list.length ? next : end, ms); };
      const end = () => { if (aloud && o.speaking()) { subT = setTimeout(end, 300); return; } subT = setTimeout(() => { sub.classList.remove('on'); root.classList.remove('aloud'); }, 2000); };
      next();
    }

    // ---- Footprints ---------------------------------------------------------------------------------------
    const clock = t => new Date(t).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    function thumb(s) {   // only what this step added; what it took away is shown faint
      const b = mk('button', 'bd-step'); b.type = 'button'; b.tabIndex = -1; b.setAttribute('role', 'option'); const mine = s.add.map(get).filter(i => i && i.type !== 'loop' && i.type !== 'q' && i.type !== 'arrow'), gone = mine.length ? [] : s.del.map(get).filter(i => i && i.type !== 'loop' && i.type !== 'q' && i.type !== 'arrow');
      if (s.kind === 'ask') { b.append(mk('span', '', `\u201c${s.text}\u201d`)); if (s.say) { const a = mk('b'); o.rich(a, `\u201c${C.typeset(s.say)}\u201d`); b.append(a); } b.classList.add('says'); b.setAttribute('aria-label', `${clock(s.t)}, you asked: ${s.text}${s.say ? '. ' + s.say : ''}`); return b; }
      const show = mine.length ? mine : gone, hand = show.filter(i => !['typed', 'note', 'render', 'pen'].includes(i.type)); if (!mine.length) b.classList.add('gone');
      for (const i of show) if (i.type === 'typed') { const n = mk('span', 'bd-t'); render(i.raw, n); b.append(n); } else if (i.type === 'note' && i === show.find(q => q.type === 'note')) { const n = mk('b'); o.rich(n, C.typeset(i.rows[0])); b.append(n); } else if (i.type === 'render') b.append(mk('span', 'bd-t', { math: 'Formula', code: 'Code', plot: 'Plot', circuit: 'Circuit' }[i.spec.kind] || 'Figure'));
      if (hand.length) { const q = C.join(hand.map(i => i.box)), w = q[2] - q[0] + 12, h = q[3] - q[1] + 12, k = Math.min(.3, 170 / w, 74 / h), g = sv('svg', { viewBox: `${q[0] - 6} ${q[1] - 6} ${w} ${h}`, width: (w * k).toFixed(1), height: (h * k).toFixed(1), 'aria-hidden': 'true' }); for (const i of hand) g.append(group(i, 1.6)); b.append(g); }
      b.setAttribute('aria-label', `${clock(s.t)}, ${{ hint: 'a hint', reply: 'the tutor\u2019s answer' }[s.kind] || (mine.length ? 'your work' : 'removed')}${show.some(i => i.type === 'typed') ? ': ' + show.filter(i => i.type === 'typed').map(i => i.raw).join('; ') : ''}`); return b;
    }
    function footprints(on, i) {
      if (on === S.foot || !S.doc) return; if (on) { closeField(true); dropLoop(); pauseDrop(); snap('work'); tell('', false); if (!S.steps.length) { tell('Your steps will be kept here.', false); return; } }
      S.sel.clear(); S.foot = on; root.classList.toggle('foot', on); tools.hidden = on; hand.hidden = on || !o.submit || !C.taskOf(S.doc.key); foot.hidden = !on; o.rail(on ? 'points' : 'home'); input(false); brief.textContent = ''; layout(true);
      if (on) { const twice = C.repeats(S.steps, get); strip.textContent = ''; S.steps.forEach((s, k) => { const b = thumb(s); b.hidden = twice[k]; b.addEventListener('click', () => choose(k)); strip.append(b); }); choose(i ?? S.steps.length - 1); strip.focus({ preventScroll: true }); briefs(); } else { drawTop(); draw(false); }
    }
    const seen = k => { while (k > 0 && strip.children[k] && strip.children[k].hidden) k--; return k; };   // the thumbnail that stands for a step (C.repeats)
    function choose(k) {
      S.at = Math.max(0, Math.min(S.steps.length - 1, k)); const mark = seen(S.at); [...strip.children].forEach((b, i) => { b.classList.toggle('later', i > S.at); b.setAttribute('aria-selected', String(i === mark)); }); const b = strip.children[mark]; if (b) b.scrollIntoView({ block: 'nearest', inline: 'nearest' }); if (top.dataset.p !== String(S.steps[S.at].p || 0)) drawTop(); draw(false); drawBrief();
    }
    function placeHead() {
      strip.classList.toggle('l', strip.scrollLeft > 2); strip.classList.toggle('r', strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 2); const b = strip.children[seen(S.at)]; if (!b) return; const a = b.getBoundingClientRect(), t = track.getBoundingClientRect(); head.style.left = Math.max(0, Math.min(t.width, a.left + a.width / 2 - t.left)) + 'px'; }
    strip.addEventListener('scroll', placeHead); strip.addEventListener('keydown', e => { const by = { ArrowRight: 1, ArrowLeft: -1, Home: -1e6, End: 1e6 }[e.key]; if (!by) return; e.preventDefault(); let k = Math.abs(by) > 1 ? S.at + by : seen(S.at) + by; while (by === 1 && strip.children[k] && strip.children[k].hidden) k++; choose(by === -1 ? seen(Math.max(0, k)) : k); });
    const scrub = e => { let best = 0, d = 1e9; [...strip.children].forEach((b, i) => { if (b.hidden) return; const r = b.getBoundingClientRect(), q = Math.abs(r.left + r.width / 2 - e.clientX); if (q < d) { d = q; best = i; } }); if (best !== S.at) choose(best); };
    track.addEventListener('pointerdown', e => { track.setPointerCapture(e.pointerId); scrub(e); }); track.addEventListener('pointermove', e => { if (track.hasPointerCapture(e.pointerId)) scrub(e); });
    const span = g => `${g.from}-${g.to}`;
    function drawBrief() { const g = C.stagesOf(S.steps).find(q => S.at >= q.from && S.at <= q.to), b = g && S.briefs[g.n], t = b && b.of === span(g) ? b.text : ''; if (brief.dataset.t === t && brief.textContent) return; brief.dataset.t = t; if (t) o.rich(brief, t); else brief.textContent = ''; }
    function takeBrief(v) { const g = C.stagesOf(S.steps).find(q => q.n === v.n); if (!g || typeof v.text !== 'string') return; S.briefs[g.n] = { of: span(g), text: v.text.slice(0, 400) }; if (S.foot) drawBrief(); save(); }
    function briefs() {   // written once for a stage, when Footprints is first opened after it
      const ls = lines(), want = C.stagesOf(S.steps).filter(g => !(S.briefs[g.n] && S.briefs[g.n].of === span(g))).map(g => ({ n: g.n, steps: S.steps.slice(g.from, g.to + 1).flatMap(s => describe(s, ls)) })).filter(g => g.steps.length).slice(-12); if (!want.length) return;
      const t0 = performance.now(); o.postJSON('/api/board/briefs', { id: S.doc.id, stages: want, image: picture() }).then(r => { const b = r.body || {}; if (r.status !== 200) return; for (const n in b.briefs) takeBrief({ n: Number(n), text: b.briefs[n] }); timings.push({ kind: 'brief', total: Math.round(performance.now() - t0), core: { first_s: b.first_s, total_s: b.total_s, warm: b.warm, model: b.model } }); }).catch(() => {});
    }

    // ---- open, close, each frame --------------------------------------------------------------------------
    function load(doc) {
      Object.assign(S, { doc, items: new Map(Object.entries(doc.items || {})), now: (doc.now || []).filter(i => (doc.items || {})[i]), steps: doc.steps || [], briefs: doc.briefs || {}, hinted: doc.hinted || [], seq: doc.seq || 0, statement: doc.statement || '', undo: [], redo: [], foot: false, marks: [], sel: new Set(), ...C.pagesOf(doc) });
      S.now = S.pages[S.page]; hand.hidden = !o.submit || !S.kept || !C.taskOf(doc.key); drawPages(); for (const n of drawn.values()) n.remove(); drawn.clear(); past.hidden = !S.steps.some(q => q.kind === 'ask' || q.kind === 'hint'); wait = asking = hinting = null; reqs.clear();
      gate = C.pauseGate({ pause: S.pause, prepare: S.prepare, now: () => performance.now(), ask: pauseAsk, show: pauseShow, drop: pauseDrop }); drawTop(); layout(true); draw(false); scroll.scrollTop = 0; document.fonts.ready.then(() => layout(true));
      if (S.kept && S.open && !S.steps.length && !S.now.length && taskKind() === 'tutorial') begin();
    }
    if (document.fonts.load) for (const t of ['a', '\u4e2d']) document.fonts.load('21px ' + H.FAMILY, t).catch(() => {});   // the hand is there before it is needed
    async function start(what) {   // {key, statement, title, fresh}: a problem or a task; nothing = the last board
      const old = S.doc; what = what || {}; if (old && saveT) await flush(); if (what.id ? old && old.id === what.id : what.key ? old && !what.fresh && old.key === what.key : old) { if (S.foot) footprints(false); o.postJSON('/api/board/open', { id: old.id }).catch(() => {}); layout(); return; }
      let had = null; try { had = o.bare ? null : localStorage.getItem('anagno.board'); } catch (_) { /* private mode */ } const body = what.key ? what : { ...(/^[0-9a-f]{12}$/.test(had || '') && { id: had }), key: 'free' }; if (old && S.kept) o.postJSON('/api/board/close', { id: old.id }).catch(() => {});
      try { const r = await o.postJSON('/api/board/open', body); if (r.status !== 200 || !r.body.board) throw new Error(String(r.status)); if (r.body.pause_s > 0) S.pause = r.body.pause_s; if (r.body.prepare_s >= 0) S.prepare = r.body.prepare_s; S.kept = true; if (!o.bare) try { localStorage.setItem('anagno.board', r.body.board.id); } catch (_) { /* private mode */ } load(r.body.board);
        if (what.later && !S.statement) { const mine = S.doc; tell('Reading the problem.', false); what.later.then(t => { if (S.doc !== mine || S.statement || !t) return; S.statement = t; drawTop(); layout(); save(); }); } }
      catch (_) { S.kept = false; load({ id: '', key: what.key || 'free', statement: what.statement || '' }); tell('The tutor is not available, and this board is not saved. Restart the core.', false); }
    }
    setInterval(() => {
      if (!gate || !S.open || !S.kept || (o.quiet && o.quiet())) return; const busy = !!(C.writing(field) || stroke || asking || marking || S.foot || document.hidden || o.mic.hearing() || o.speaking() || top.contains(document.activeElement) || document.activeElement === type);
      gate.tick(!busy && lines().some(l => !C.wasHinted(l, S.hinted)), busy);
    }, 200);
    function frame() {
      const dpr = Math.min(3, devicePixelRatio || 1), fig = 76, w = fig + 24, h = Math.ceil(fig * o.figureK) + 24; if (orb.width !== Math.round(w * dpr)) { orb.width = Math.round(w * dpr); orb.height = Math.round(h * dpr); orb.style.width = w + 'px'; orb.style.height = h + 'px'; }
      const g = orb.getContext('2d'); g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, orb.width, orb.height); const live = o.mic.on(); o.figure(g, dpr, w / 2, h / 2, fig, live); if (mic.classList.contains('live') !== live) { mic.classList.toggle('live', live); mic.setAttribute('aria-pressed', String(live)); mic.dataset.tip = live ? 'Mute' : 'Talk'; mic.setAttribute('aria-label', mic.dataset.tip); }
    }
    new ResizeObserver(() => { if (S.open) layout(true); }).observe(root); setTool('pen');
    return {
      open: what => { S.open = true; return start(what); }, leave: () => { S.open = false; closeField(true); dropLoop(); if (S.foot) footprints(false); pauseDrop(); if (gate) gate.input(false); snap('work'); return flush(); },
      event, ask, frame, grade, work: () => { closeField(true); const it = items(S.now).filter(i => !i.rid && i.type !== 'q' && i.type !== 'loop'); return { lines: lines().map(l => l.raw).filter(Boolean), picture: it.some(i => i.type === 'ink') ? picture(1600, 2400, false) : '' }; },   // to hand in
      pages: () => { closeField(true); S.pages[S.page] = S.now; return S.pages.map(p => { const it = items(p).filter(i => !i.rid && kept(i)); return { lines: C.linesOf(it).map(l => l.raw).filter(Boolean), picture: it.some(i => i.type === 'ink') ? picture(1600, 2400, false, it) : '' }; }); },   // all of it, to be marked
      tell: t => tell(t, false), get key() { return S.doc && S.doc.key; }, get title() { return (S.doc && S.doc.title) || ''; }, footprints: () => footprints(!S.foot), step: t => { const i = S.steps.findIndex(s => s.t === t); if (i < 0) return; if (S.foot) choose(i); else footprints(true, i); }, get busy() { return !!(asking || hinting || marking); }, get steps() { return S.foot; },
      info: () => ({ page: S.page, pages: S.pages.map(p => p.length), picked: [...S.sel], id: S.doc && S.doc.id, scale: S.scale, items: items(S.now).map(({ pts, ...i }) => i), lines: lines(), steps: S.steps, briefs: S.briefs, hinted: S.hinted, timings, tool: S.tool, foot: S.foot, at: S.at, pause: S.pause }),
    };
  }
  window.AnagnoBoard = { create };
})();
