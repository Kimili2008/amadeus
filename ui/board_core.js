/* OPEN-BOARD: the parts of the board that need no page: pen and pointer rules, typed text to TeX, plots, which strokes are one line, when
   a pause is a pause, where a hint fits, and the steps of Footprints. Used by board.js and board_hand.js, tested in tests/test_board_ui.py. */
(function () {
  'use strict';

  // ---- pen ------------------------------------------------------------------------------------------------
  const PEN = 2.3;
  function widthOf(e) {   // a pen that reports pressure: subtly thinner or thicker; mouse, trackpad and pens without it: one even line
    const p = e.pressure; if (e.pointerType !== 'pen' || !(p > 0) || p === 0.5) return PEN;
    return Math.round(PEN * (0.62 + 0.76 * Math.min(1, p)) * 100) / 100;
  }
  const erases = e => e.pointerType === 'pen' && (e.button === 5 || (e.buttons & 32) === 32);
  function pointerGate() {   // one stroke belongs to one pointer; a hand resting on the glass draws nothing
    let id = null, pen = false;
    return {
      get active() { return id !== null; },
      down(e) {
        if (e.pointerType === 'pen') pen = true;
        if (id !== null || e.isPrimary === false || (pen && e.pointerType === 'touch')) return false;
        if (e.button !== 0 && !erases(e)) return false;
        id = e.pointerId; return true;
      },
      owns: e => id !== null && e.pointerId === id,
      up(e) { if (id === null || e.pointerId !== id) return false; id = null; return true; },
    };
  }
  const samples = e => { const a = typeof e.getCoalescedEvents === 'function' ? e.getCoalescedEvents() : null; return a && a.length ? a : [e]; };
  const r1 = v => Math.round(v * 10) / 10;
  function addPoint(pts, x, y, w) {   // points closer than 1.2 px add nothing but size
    const l = pts[pts.length - 1]; if (l && Math.hypot(x - l[0], y - l[1]) < 1.2) return false;
    pts.push([r1(x), r1(y), l ? Math.round((l[2] * .6 + w * .4) * 100) / 100 : w]); return true;
  }
  function strokePaths(pts) {   // -> [{d, w}]: stretches of nearly the same width, each a smooth line with round ends
    if (!pts.length) return []; if (pts.length === 1) return [{ d: `M${pts[0][0]} ${pts[0][1]}l.1 .1`, w: r1(pts[0][2] * 1.5) }];
    const mid = (a, b) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], p = v => r1(v[0]) + ' ' + r1(v[1]), out = []; let d = 'M' + p(pts[0]), w = pts[0][2], at = pts[0];
    for (let i = 1; i < pts.length; i++) {
      const m = i === pts.length - 1 ? pts[i] : mid(pts[i], pts[i + 1]); d += `Q${p(pts[i])} ${p(m)}`; at = m;
      if (i < pts.length - 1 && Math.abs(pts[i + 1][2] - w) > .14) { out.push({ d, w }); d = 'M' + p(at); w = pts[i + 1][2]; }
    }
    out.push({ d, w }); return out.filter(x => x.d.includes('Q'));
  }
  const boxOf = pts => pts.reduce((b, q) => [Math.min(b[0], q[0]), Math.min(b[1], q[1]), Math.max(b[2], q[0]), Math.max(b[3], q[1])], [1e9, 1e9, -1e9, -1e9]).map(r1);
  const join = boxes => boxes.reduce((b, q) => [Math.min(b[0], q[0]), Math.min(b[1], q[1]), Math.max(b[2], q[2]), Math.max(b[3], q[3])], [1e9, 1e9, -1e9, -1e9]);
  const meets = (a, b, gap = 0) => a[0] < b[2] + gap && a[2] > b[0] - gap && a[1] < b[3] + gap && a[3] > b[1] - gap;
  function touches(item, x, y, r) {   // is this under the eraser?
    if (!meets(item.box, [x - r, y - r, x + r, y + r])) return false; if (item.type !== 'ink' && item.type !== 'loop') return true;
    const p = item.pts; if (p.length === 1) return true;
    for (let i = 1; i < p.length; i++) { const [a, b] = [p[i - 1], p[i]], dx = b[0] - a[0], dy = b[1] - a[1], t = Math.max(0, Math.min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy || 1))); if (Math.hypot(a[0] + t * dx - x, a[1] + t * dy - y) <= r) return true; }
    return false;
  }

  // ---- select: an item never changes, so a moved one is a new item -----------------------------------------
  function moved(it, dx, dy, id) {
    const x = Math.round(dx), y = Math.round(dy), out = { ...it, id, box: [it.box[0] + x, it.box[1] + y, it.box[2] + x, it.box[3] + y] };
    if (it.pts) out.pts = it.pts.map(p => [r1(p[0] + x), r1(p[1] + y), ...p.slice(2)]); if (typeof it.x === 'number') { out.x = it.x + x; out.y = it.y + y; } return out;
  }
  const pickable = it => it.type !== 'loop' && it.type !== 'q';
  function family(items, ids) { const rid = new Set(items.filter(i => ids.has(i.id) && i.rid).map(i => i.rid)); return items.filter(i => pickable(i) && (ids.has(i.id) || (i.rid && rid.has(i.rid)))).map(i => i.id); }   // a note of the tutor goes as one, with its arrow
  function pickAt(items, x, y, r) { for (let i = items.length - 1; i >= 0; i--) if (pickable(items[i]) && items[i].type !== 'arrow' && touches(items[i], x, y, r)) return family(items, new Set([items[i].id])); return []; }
  const pickIn = (items, box) => family(items, new Set(items.filter(i => i.type !== 'arrow' && meets(i.box, box)).map(i => i.id)));

  // ---- pages: each step of Footprints belongs to the page it was made on (p, none = the first) ----------------
  const onPage = (steps, p) => steps.filter(s => (s.p || 0) === p);
  const pageAt = (steps, n) => (steps[n] ? boardAt(onPage(steps.slice(0, n + 1), steps[n].p || 0), n) : []);
  function pagesOf(doc) {   // -> {pages, page}: the items of each page that are there; a board from before has one page
    const has = i => doc.items && doc.items[i] && pickable(doc.items[i]), pages = (Array.isArray(doc.pages) && doc.pages.length ? doc.pages : [doc.now || []]).map(p => p.filter(has));
    return { pages, page: Math.max(0, Math.min(pages.length - 1, doc.page || 0)) };
  }
  function taskOf(key) {   // the curriculum task a board belongs to, from its key; null: a board of its own, or of a match
    const p = String(key || '').split('/'); if (p.length !== 3 || p.some(x => !x) || /^match/.test(p[0])) return null; const kind = ['tutorial', 'feynman', 'problem_set'].includes(p[2]);
    return { curriculum_id: p[0], topic_id: p[1], task_kind: kind ? p[2] : 'problem_set', ...(!kind && { problem_id: p[2] }) };
  }

  // ---- typed lines ----------------------------------------------------------------------------------------
  const FUNCS = 'sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh exp ln log lim max min sup inf det dim ker gcd'.split(' '), GREEK = 'alpha beta gamma delta epsilon zeta eta theta kappa lambda mu nu xi pi rho sigma tau phi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Phi Psi Omega'.split(' ');
  const WORDS2 = new Set('is so we of to if in at by it as an or be no on do am my he up us go'.split(' ')), BIG = { int: '\\int', sum: '\\sum', prod: '\\prod', sqrt: '\\sqrt', infinity: '\\infty', inf: '\\infty', partial: '\\partial', nabla: '\\nabla' };
  const ops = [['<=>', '\\iff '], ['=>', '\\Rightarrow '], ['->', '\\to '], ['<=', '\\le '], ['>=', '\\ge '], ['!=', '\\ne '], ['+-', '\\pm '], ['~=', '\\approx '], ['*', '\\cdot ']];
  function closing(s, i) { const o = s[i], c = { '(': ')', '{': '}', '[': ']' }[o]; let d = 0; for (let k = i; k < s.length; k++) { if (s[k] === o) d++; else if (s[k] === c && !--d) return k; } return -1; }
  function math(s) {   // plain keyboard notation: f_xx, x^2, e^(-t/2), sqrt(x), a/b, int_0^t, ->
    const out = []; let i = 0;
    const script = () => {   // what belongs to _ or ^
      const c = s[i]; if (c === '{' || c === '(') { const e = closing(s, i); if (e > 0) { const b = s.slice(i + 1, e); i = e + 1; return math(b); } }
      const sign = c === '-' || c === '+' ? s[i++] : '', rest = s.slice(i), n = /^\d+(?:\.\d+)?/.exec(rest), w = /^[A-Za-z]+/.exec(rest);
      if (n) { i += n[0].length; return sign + n[0]; }
      if (w) { const g = GREEK.find(x => rest.startsWith(x)) || (rest.startsWith('infinity') ? 'infty' : rest.startsWith('inf') ? 'inf' : ''); if (g) { i += rest.startsWith('infinity') ? 8 : g.length; return sign + (g === 'inf' || g === 'infty' ? '\\infty ' : '\\' + g + ' '); }
        const t = w[0].length <= 2 && !/^d/.test(w[0].slice(1)) || /^(.)\1+$/.test(w[0]) ? w[0] : w[0][0]; i += t.length; return sign + t; }
      i++; return sign + (c === undefined ? '' : sign ? s[i - 1] || '' : c);
    };
    while (i < s.length) {
      const rest = s.slice(i), op = ops.find(x => rest.startsWith(x[0])); let m;
      if (op) { out.push(op[1]); i += op[0].length; }
      else if (s[i] === '_' || s[i] === '^') { const k = s[i++], b = script(); out.push({ add: k + '{' + b + '}' }); }
      else if (s[i] === ',' && s[i + 1] === ' ') { out.push(',\\quad '); i += 2; }
      else if ((m = /^\d+(?:\.\d+)?/.exec(rest))) { out.push({ atom: m[0] }); i += m[0].length; }
      else if ((m = /^[A-Za-z]+/.exec(rest))) {
        const w = m[0]; i += w.length;
        if (w === 'sqrt' && s[i] === '(') { const e = closing(s, i); if (e > 0) { out.push({ atom: '\\sqrt{' + math(s.slice(i + 1, e)) + '}' }); i = e + 1; continue; } }
        if (FUNCS.includes(w)) out.push('\\' + w + ' '); else if (GREEK.includes(w)) out.push({ atom: '\\' + w + ' ' }); else if (BIG[w] && w !== 'sqrt') out.push(BIG[w] + ' ');
        else if (/^d[A-Za-z]$/.test(w)) out.push({ atom: (out.length && !/[=(+\-/]\s*$/.test(s.slice(0, i - 2)) ? '\\,' : '') + 'd' + w[1] });
        else if (WORDS2.has(w) || w.length > 2) out.push('\\text{' + (out.length ? ' ' : '') + w + (s[i] === ' ' ? ' ' : '') + '}');
        else { for (const c of w.slice(0, -1)) out.push({ atom: c }); out.push({ atom: w[w.length - 1] }); }
      } else if (s[i] === '(') { const e = closing(s, i); if (e > 0) { out.push({ atom: '(' + math(s.slice(i + 1, e)) + ')', inner: math(s.slice(i + 1, e)) }); i = e + 1; } else { out.push('('); i++; } }
      else if (s[i] === '/') { out.push({ over: 1 }); i++; }
      else { out.push({ '%': '\\%', '#': '\\#', '&': '\\&', '{': '\\{', '}': '\\}', '~': '\\sim ' }[s[i]] || s[i]); i++; }
    }
    const done = [];   // scripts join their atom, then a/b with atoms on both sides becomes a fraction
    for (const x of out) { const l = done[done.length - 1]; if (x && x.add) { if (l && l.atom !== undefined) { l.atom += x.add; l.inner = undefined; } else if (typeof l === 'string') done[done.length - 1] = l.trimEnd() + x.add; else done.push({ atom: '{}' + x.add }); } else done.push(x); }
    for (let k = 1; k < done.length - 1; k++) if (done[k].over && done[k - 1].atom !== undefined && done[k + 1].atom !== undefined) { const a = done[k - 1], b = done[k + 1]; done.splice(k - 1, 3, { atom: `\\frac{${a.inner ?? a.atom}}{${b.inner ?? b.atom}}` }); k--; }
    return done.map(x => (typeof x === 'string' ? x : x.over ? '/' : x.atom)).join('');
  }
  function toTeX(raw) {   // what a typed line looks like; the raw text itself is kept as it was typed
    const s = String(raw).trim(); if (/\\[A-Za-z]/.test(s)) return s.replace(/^\$+|\$+$/g, '');
    return math(s.replace(/^\$+|\$+$/g, '').replace(/\s+/g, ' '));
  }
  const isProse = raw => { const s = String(raw); if (/\$[^$]+\$/.test(s)) return true; if (/[\u3040-\u30ff\u4e00-\u9fff]/.test(s)) return true; const w = s.match(/[A-Za-z]{3,}/g) || []; return w.filter(x => !FUNCS.includes(x) && !GREEK.includes(x) && !BIG[x]).length >= 2 && !/[\\^_]/.test(s); };

  // ---- plots ----------------------------------------------------------------------------------------------
  const FN = { sin: Math.sin, cos: Math.cos, tan: Math.tan, asin: Math.asin, acos: Math.acos, atan: Math.atan, sinh: Math.sinh, cosh: Math.cosh, tanh: Math.tanh, exp: Math.exp, ln: Math.log, log: Math.log, sqrt: Math.sqrt, abs: Math.abs, sign: Math.sign, floor: Math.floor, step: x => (x >= 0 ? 1 : 0), min: Math.min, max: Math.max };
  function compile(text) {   // a formula of numbers, x or t, e, pi, the functions above and + - * / ^ ( ): read here, never run as code. null = not one
    if (typeof text !== 'string' || !text.trim() || text.length > 120) return null;
    const t = text.match(/\d+(?:\.\d*)?|\.\d+|[A-Za-z]+|\S/g) || []; let at = 0;
    const need = c => { if (t[at] !== c) throw new Error('formula'); at++; };
    const sum = d => { let a = product(d); while (t[at] === '+' || t[at] === '-') { const m = t[at++] === '-', l = a, r = product(d); a = m ? x => l(x) - r(x) : x => l(x) + r(x); } return a; };
    const product = d => { let a = signed(d); for (;;) { const c = t[at]; if (c === '*' || c === '/') { at++; const l = a, r = signed(d); a = c === '/' ? x => l(x) / r(x) : x => l(x) * r(x); } else if (c !== undefined && /^[\d.A-Za-z(]/.test(c)) { const l = a, r = signed(d); a = x => l(x) * r(x); } else return a; } };
    const signed = d => { let neg = false; while (t[at] === '+' || t[at] === '-') { if (t[at] === '-') neg = !neg; at++; } let a = atom(d); if (t[at] === '^') { at++; const l = a, r = signed(d); a = x => Math.pow(l(x), r(x)); } const b = a; return neg ? x => -b(x) : b; };
    const atom = d => {
      const c = t[at++]; if (c === undefined || d > 20) throw new Error('formula');
      if (/^[\d.]/.test(c)) { const n = Number(c); if (!Number.isFinite(n)) throw new Error('formula'); return () => n; }
      if (Object.prototype.hasOwnProperty.call(FN, c)) { need('('); const f = FN[c], a = sum(d + 1); if (f.length === 2) { need(','); const b = sum(d + 1); need(')'); return x => f(a(x), b(x)); } need(')'); return x => f(a(x)); }
      if (c === '(') { const a = sum(d + 1); need(')'); return a; }
      if (c === 'x' || c === 't') return x => x; if (c === 'e') return () => Math.E; if (c === 'pi') return () => Math.PI;
      throw new Error('formula');
    };
    try { const f = sum(0); return at === t.length ? f : null; } catch (_) { return null; }
  }
  const PROCESS = ['brownian', 'quadratic_variation', 'random_walk', 'poisson'], STYLE = ['solid', 'dashed', 'faint'];
  function checkPlot(s) {   // the core has checked it; the page draws nothing it has not checked itself
    if (!s || typeof s !== 'object') return null; const label = v => (typeof v === 'string' ? v.slice(0, 24) : ''), num = v => typeof v === 'number' && Number.isFinite(v), range = r => Array.isArray(r) && r.length === 2 && r.every(num) && r[0] < r[1];
    if (s.kind === 'diagram') {
      if (!Array.isArray(s.nodes) || !s.nodes.length || s.nodes.length > 12 || !Array.isArray(s.edges) || s.edges.length > 20) return null;
      if (!s.nodes.every(n => n && typeof n.id === 'string' && num(n.x) && num(n.y) && n.x >= 0 && n.x <= 1 && n.y >= 0 && n.y <= 1)) return null;
      return { kind: 'diagram', nodes: s.nodes.map(n => ({ id: n.id, x: n.x, y: n.y, label: label(n.label), shape: ['circle', 'box', 'dot'].includes(n.shape) ? n.shape : 'none' })), edges: s.edges.filter(e => e && typeof e.from === 'string' && typeof e.to === 'string').map(e => ({ from: e.from, to: e.to, label: label(e.label), arrow: e.arrow !== false })) };
    }
    if (s.kind !== 'graph' || !range(s.x) || !Array.isArray(s.series) || !s.series.length || s.series.length > 4 || (s.y !== undefined && !range(s.y))) return null;
    const series = [];
    for (const a of s.series) {
      if (!a || typeof a !== 'object') return null; const base = { label: label(a.label), style: STYLE.includes(a.style) ? a.style : 'solid' };
      if (a.expr !== undefined) { if (!compile(a.expr)) return null; series.push({ ...base, expr: a.expr }); }
      else if (PROCESS.includes(a.process)) series.push({ ...base, process: a.process });
      else if (Array.isArray(a.points) && a.points.length && a.points.length <= 200 && a.points.every(p => Array.isArray(p) && p.length === 2 && p.every(num))) series.push({ ...base, points: a.points, dots: a.dots === true });
      else return null;
    }
    return { kind: 'graph', x: s.x, ...(s.y !== undefined && { y: s.y }), xlabel: label(s.xlabel), ylabel: label(s.ylabel), series };
  }
  function noise(seed) { let s = (seed | 0) + 7; return () => { s = (s + 0x6D2B79F5) | 0; let t = Math.imul(s ^ (s >>> 15), 1 | s); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }
  function process(name, T, seed) {   // one sample path on [0, T]; the quadratic variation is that of the same Brownian path
    const u = noise(seed); let a = 0;
    if (name === 'random_walk') { const n = Math.min(60, Math.max(8, Number.isInteger(T) ? T : 40)), p = [[0, 0]]; for (let i = 1; i <= n; i++) { a += u() < .5 ? -1 : 1; p.push([i / n * T, a]); } return p; }
    if (name === 'poisson') { const p = [[0, 0]]; let t = 0; for (;;) { t += -Math.log(1 - u()) * T / 6; if (t >= T || a > 30) break; p.push([t, a]); p.push([t, ++a]); } p.push([T, a]); return p; }
    const n = 240, B = [[0, 0]], Q = [[0, 0]]; let q = 0;
    for (let i = 1; i <= n; i++) { const d = Math.sqrt(-2 * Math.log(1 - u())) * Math.cos(2 * Math.PI * u()) * Math.sqrt(T / n); a += d; Q.push([i / n * T, q]); q += d * d; Q.push([i / n * T, q]); B.push([i / n * T, a]); }
    return name === 'brownian' ? B : Q;
  }
  function series(spec, seed) {
    const [a, b] = spec.x;
    return spec.series.map(s => {
      let pts = s.points; if (s.process) pts = process(s.process, b, seed || 1);
      if (s.expr) { const f = compile(s.expr), n = 320; pts = []; for (let i = 0; i <= n; i++) { const x = a + (b - a) * i / n; pts.push([x, f(x)]); } }
      return { style: s.style, label: s.label, dots: !!s.dots, pts };
    });
  }
  function pieces(pts, lo, hi) {   // the parts inside the picture; a jump or a pole breaks the line
    const out = []; let cur = []; const end = () => { if (cur.length) out.push(cur); cur = []; };
    for (let i = 0; i < pts.length; i++) {
      const [x, y] = pts[i], l = pts[i - 1]; if (!Number.isFinite(y)) { end(); continue; }
      const inside = y >= lo && y <= hi, was = l && Number.isFinite(l[1]) && l[1] >= lo && l[1] <= hi, cut = (p, q) => { const v = p[1] > hi || q[1] > hi ? hi : lo, k = (v - p[1]) / (q[1] - p[1]); return [p[0] + (q[0] - p[0]) * k, v]; };
      if (inside && !was && l && Number.isFinite(l[1])) cur.push(cut(l, pts[i])); if (inside) cur.push(pts[i]); else if (was) { cur.push(cut(l, pts[i])); end(); }
    }
    end(); return out;
  }
  function dashes(p, on, off) {
    const out = []; let cur = [p[0]], draw = true, left = on;
    for (let i = 1; i < p.length; i++) { let [x, y] = p[i - 1], len = Math.hypot(p[i][0] - x, p[i][1] - y); while (len > left) { const k = left / len; x += (p[i][0] - x) * k; y += (p[i][1] - y) * k; len -= left; if (draw) { cur.push([x, y]); out.push(cur); } draw = !draw; left = draw ? on : off; cur = [[x, y]]; } left -= len; if (draw) cur.push(p[i]); }
    if (draw && cur.length > 1) out.push(cur); return out;
  }

  // ---- lines ----------------------------------------------------------------------------------------------
  function together(a, b) {   // two strokes of one line of handwriting
    const gx = Math.max(a[0], b[0]) - Math.min(a[2], b[2]), over = Math.min(a[3], b[3]) - Math.max(a[1], b[1]) + 12, low = Math.min(a[3] - a[1], b[3] - b[1]) + 12;
    return (gx <= 48 && over >= .4 * low) || (-gx >= .6 * Math.min(a[2] - a[0], b[2] - b[0]) && over >= -2);
  }
  function linesOf(items) {   // items in the order they were made -> [{key, ids, box, raw}] from top to bottom
    const groups = [];
    for (const it of items) {
      if (it.type === 'typed') { groups.push({ ids: [it.id], boxes: [it.box], raw: it.raw }); continue; } if (it.type !== 'ink') continue;
      const mine = groups.filter(g => !g.raw && g.boxes.some(b => together(b, it.box))), g = mine[0];
      if (!g) { groups.push({ ids: [it.id], boxes: [it.box], raw: '' }); continue; }
      g.ids.push(it.id); g.boxes.push(it.box);
      for (const x of mine.slice(1)) { g.ids.push(...x.ids); g.boxes.push(...x.boxes); groups.splice(groups.indexOf(x), 1); }
    }
    return groups.map(g => ({ key: g.ids[0], ids: g.ids, box: join(g.boxes), raw: g.raw })).sort((a, b) => a.box[1] - b.box[1] || a.box[0] - b.box[0]);
  }
  function wasHinted(line, hinted) {   // one unasked hint for a line, until it is written again: a part of it is gone, or at least three strokes are new
    return hinted.some(h => { const kept = h.ids.filter(i => line.ids.includes(i)); return kept.length === h.ids.length && line.ids.length - kept.length < 3; });
  }
  const circled = (box, lines) => lines.filter(l => { const w = Math.min(box[2], l.box[2]) - Math.max(box[0], l.box[0]), h = Math.min(box[3], l.box[3]) - Math.max(box[1], l.box[1]); return w > 0 && h > 0 && w * h >= .3 * Math.min((l.box[2] - l.box[0]) * (l.box[3] - l.box[1]) || 1, (box[2] - box[0]) * (box[3] - box[1])); });

  const writing = f => !!f && (!f.commit || !!f.el.value.trim());   // an open question or an unfinished line; the empty line that waits after Enter is a pause like any other

  /* A pause. Nothing is asked before the first change of the board; then once for each state of it: `ask` runs `prepare` seconds before the
     pause is over, `show` when it is. Any input starts the time again and drops what was asked for. busy: typing, a question, speech.
     done(true): there was no answer at all (not the answer "nothing to say"): it is asked for once more. */
  function pauseGate({ pause, prepare, now, ask, show, drop }) {
    let last = now(), rev = 0, asked = 0, open = false, shown = false, again = true;
    return {
      get released() { return shown; },
      input(changed) { last = now(); if (changed) { rev++; again = true; } if (open) { open = false; if (!changed && !shown) asked = -1; drop(); } shown = false; },
      done(failed) { if (failed && open && again) { again = false; asked = -1; } open = false; },
      tick(ready, busy) {
        if (busy) { if (open || now() - last > 500) this.input(false); return; } const idle = (now() - last) / 1000;
        if (!open && asked !== rev && ready && idle >= Math.max(0, pause - prepare)) { asked = rev; open = true; shown = false; ask(); }
        if (open && !shown && idle >= pause) { shown = true; show(); }
      },
    };
  }

  /* The first free place for a w x h block: x from `xs` in order, y downwards from y0. taken: boxes; area: {w} of the sheet. */
  function freePlace(w, h, xs, y0, taken, area, most = 1600) {
    for (let y = y0; y <= y0 + most; y += 10) for (const x of xs) { if (x < 20 || x + w > area.w - 16) continue; const b = [x, y, x + w, y + h]; if (!taken.some(t => meets(b, t, 8))) return { x, y }; }
    return { x: Math.max(20, Math.min(xs[0], area.w - w - 16)), y: Math.max(y0, ...taken.map(t => t[3] + 16)) };
  }
  /* Where the marking of a solution goes: beside the work when there is a free column, else under everything that is written. `work`: the box of
     what the student wrote; `prev`: the part before this one, which it follows. It never covers a box of `taken`. */
  function besidePlace(work, w, h, taken, area, prev) {
    const free = (x, y) => x >= 20 && x + w <= area.w - 16 && !taken.some(t => meets([x, y, x + w, y + h], t, 8));
    if (prev && free(prev[0], prev[3] + 18)) return { x: prev[0], y: prev[3] + 18 };
    if (work && !prev) for (let y = Math.max(8, work[1]); y <= work[3]; y += 10) if (free(work[2] + 56, y)) return { x: work[2] + 56, y };
    const x = Math.max(20, Math.min(prev ? prev[0] : work ? work[0] : 44, area.w - w - 16)), low = Math.max(0, ...taken.filter(t => t[0] < x + w + 8 && t[2] > x - 8).map(t => t[3]));
    return { x, y: Math.max(low + 26, prev ? prev[3] + 18 : 0) };
  }
  const speaks = (kind, task) => task === 'tutorial' || kind === 'ask' || kind === 'grade';   // the board has key points, the voice explains them. Only the hint nobody asked for is silent; the switch for spoken replies is asked where it is said (app.js)
  /* Where a light mark goes. termBox: the part of a line from u to v (0 its left end, 1 its right end), as large as the strokes or signs that stand
     there (`pieces`: their boxes). penPlace: beside the line for a tick, a cross and an arrow to its end, after what stands there already. */
  function termBox(line, pieces, [u, v]) {
    const w = line[2] - line[0], x0 = line[0] + u * w, x1 = line[0] + v * w, hit = pieces.filter(p => { const c = (p[0] + p[2]) / 2; return c >= x0 - 2 && c <= x1 + 2 && p[2] - p[0] <= (x1 - x0) * 1.6 + 12; });
    return hit.length ? join(hit) : [x0, line[1], x1, line[3]];
  }
  function penPlace(line, w, h, taken) {
    const y = (line[1] + line[3]) / 2 - h / 2; let x = line[2] + 16; for (let n = 0; n < 12; n++) { const hit = taken.filter(t => meets([x, y, x + w, y + h], t, 4)); if (!hit.length) break; x = Math.max(...hit.map(t => t[2])) + 10; } return [x, y, x + w, y + h];
  }
  function checkRender(v) {   // a figure from the core (core/board/render.py); null = not one. An svg is only ever shown as an image
    if (!v || typeof v !== 'object' || typeof v.kind !== 'string') return null; const size = n => typeof n === 'number' && n > 0 && n <= 4000, base = { kind: v.kind, ...(v.again === true && { again: true }) };
    if (typeof v.svg === 'string') return v.svg.startsWith('<svg') && size(v.w) && size(v.h) ? { ...base, svg: v.svg, w: v.w, h: v.h } : null;
    if (typeof v.tex === 'string') return v.tex.trim() && v.tex.length <= 1500 ? { ...base, tex: v.tex } : null;
    if (!Array.isArray(v.rows) || !v.rows.length || v.rows.length > 60 || !v.rows.every(r => Array.isArray(r) && r.every(p => Array.isArray(p) && p.length === 2 && p.every(q => typeof q === 'string')))) return null;
    return { ...base, lang: typeof v.lang === 'string' ? v.lang.slice(0, 24) : '', rows: v.rows.map(r => r.map(([c, t]) => [/^[a-z]$/.test(c) ? c : '', t])) };
  }
  function hintPlace(line, w, h, taken, area) {   // beside the line it is about; under it when there is no room
    const mid = (line[1] + line[3]) / 2, x = line[2] + 92;
    for (const dy of [0, 14, -14, 28, -28, 44]) { const b = [x, mid - 32 + dy, x + w, mid - 32 + dy + h]; if (b[2] <= area.w - 40 && b[1] > 4 && !taken.some(t => meets(b, t, 8))) return { x, y: b[1], side: true }; }
    return { ...freePlace(w, h, [line[0] + 56, line[0], 40, 20], line[3] + 34, taken, area), side: false };
  }

  // ---- Footprints -----------------------------------------------------------------------------------------
  function boardAt(steps, n) { const on = []; const set = new Set(); for (const s of steps.slice(0, n + 1)) { for (const i of s.del) set.delete(i); for (const i of s.add) { set.add(i); on.push(i); } } return on.filter((i, k) => set.has(i) && on.indexOf(i) === k); }
  function difference(was, now) { const a = new Set(was), b = new Set(now); return { add: now.filter(i => !a.has(i)), del: was.filter(i => !b.has(i)) }; }
  function stagesOf(steps) {   // a stage ends with a reply of the tutor -> [{n, from, to}] (step indexes)
    const out = []; let from = 0; steps.forEach((s, i) => { if (s.end) { out.push({ n: out.length + 1, from, to: i }); from = i + 1; } });
    if (from < steps.length) out.push({ n: out.length + 1, from, to: steps.length - 1 }); return out;
  }
  function repeats(steps, get) {   // which steps would only show the hint of the thumbnail before them once more (a dismissed hint is drawn again, faint)
    let was = ''; return steps.map(s => {
      const seen = ids => ids.map(get).filter(i => i && !['loop', 'q', 'arrow'].includes(i.type)), own = seen(s.add), show = own.length ? own : seen(s.del);
      const now = s.kind !== 'ask' && show.length && show.every(i => i.type === 'mark') ? show.map(i => i.rows.join(' ')).join('\n') : '', same = !!now && now === was; was = now; return same;
    });
  }
  function phrases(text) {   // what is said, in subtitles of at most two short lines
    const out = []; for (const s of String(text).match(/[^.!?;:\u3002\uff01\uff1f\uff1b]+[.!?;:\u3002\uff01\uff1f\uff1b]*["\u201d']?\s*/g) || [text]) {
      const cjk = /[\u3040-\u30ff\u4e00-\u9fff]/.test(s), most = cjk ? 24 : 60; let rest = s.trim();
      while (rest.length > most) { const head = rest.slice(0, most + 1); let c = Math.max(head.lastIndexOf(', '), head.lastIndexOf('\uff0c'), head.lastIndexOf('\u3001')); if (c < most * .4) c = cjk ? most - 1 : head.lastIndexOf(' '); if (c <= 0) c = most - 1; out.push(rest.slice(0, c + 1).trim()); rest = rest.slice(c + 1).trim(); }
      const l = out[out.length - 1]; if (rest && l && (l + ' ' + rest).length <= most) out[out.length - 1] = l + ' ' + rest; else if (rest) out.push(rest);
    }
    return out;
  }

  const typeset = text => String(text).split(/(\$\$[^]+?\$\$|\$[^$]+\$)/).map((part, i) => (i % 2 ? part : part.replace(/(?<![$\w\\])[A-Za-z]{1,2}(?:[_^](?:\{[^{}]*\}|\w{1,3}))+(?![\w$])/g, m => '$' + math(m) + '$'))).join('');   // a stray f_xx among words, never one in a formula

  const rowText = text => (/[$\\]/.test(text) || !/[=^_<>]/.test(text) || /[A-Za-z]{4}/.test(text) || isProse(text) ? typeset(text) : '$' + toTeX(text) + '$');   // a row of a note that is one formula, written without its $ signs

  const api = { moved, family, pickAt, pickIn, pageAt, onPage, pagesOf, taskOf, typeset, rowText, PEN, besidePlace, termBox, penPlace, speaks, checkRender, widthOf, erases, pointerGate, samples, addPoint, strokePaths, boxOf, join, meets, touches, toTeX, isProse, compile, checkPlot, process, series, pieces, dashes, linesOf, wasHinted, circled, writing, pauseGate, freePlace, hintPlace, boardAt, difference, stagesOf, repeats, phrases };
  if (typeof window !== 'undefined') window.AnagnoBoardCore = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
