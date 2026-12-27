/* The dependency map of a curriculum: a layered layout (prerequisites on the left) and the SVG view on it.
 *
 *   AnagnoMap.layout(topics, measure)  -> {pos, edges, ...}   no DOM; also used by the Node tests
 *   AnagnoMap.create(host, opts)       -> {show, mark, select, filter}
 *
 * How a line stays off the words: every topic is a dot with its label underneath, in a column. A line that passes a column
 * has a slot of its own there, between two topics, and runs level through it; it bends only in the gap between two columns,
 * where no label can be. Positions the user drags are kept per curriculum in localStorage.
 */
(() => {
  'use strict';
  const COL = 116, GAP = 48, PITCH = COL + GAP, R = 8;            // column of labels, gap for the bends, dot radius
  const FONT = 14, LINE = 17, LABEL = 15, ROW = 16, SLOT = 12;     // label text; dot centre to label top; space between rows / passing lines
  const MIN = 0.25, MAX = 3.5, MOVE = 4;                          // zoom limits; pixels before a press is a drag

  // ---- layout ---------------------------------------------------------------------------------------------
  function wrap(text, width, measure) {
    const lines = [];
    for (const w of String(text).split(/\s+/).filter(Boolean)) {
      const last = lines.length - 1, both = last >= 0 ? lines[last] + ' ' + w : w;
      if (last >= 0 && measure(both) <= width) lines[last] = both; else lines.push(w);
    }
    return lines;
  }
  function ranksOf(ids, up, down) {   // longest path from the start; then a topic moves right, next to what needs it, when that shortens lines
    const rank = new Map(), left = new Map(ids.map(i => [i, up.get(i).length])), order = ids.filter(i => !left.get(i));
    for (let n = 0; n < order.length; n++) {
      const i = order[n]; rank.set(i, Math.max(0, ...up.get(i).map(p => rank.get(p) + 1)));
      for (const d of down.get(i)) { left.set(d, left.get(d) - 1); if (!left.get(d)) order.push(d); }
    }
    for (const i of [...order].reverse()) if (down.get(i).length > up.get(i).length) rank.set(i, Math.min(...down.get(i).map(d => rank.get(d))) - 1);
    return rank;
  }
  function crossings(layers, at) {
    let n = 0;
    for (const layer of layers) {
      const e = []; for (const v of layer) for (const d of v.down) e.push([at.get(v), at.get(d)]);
      for (let i = 0; i < e.length; i++) for (let j = i + 1; j < e.length; j++) if ((e[i][0] - e[j][0]) * (e[i][1] - e[j][1]) < 0) n++;
    }
    return n;
  }
  const middle = a => { const m = a.length >> 1; return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2; };
  function order(layers) {   // sweeps left and right with the mean, then the median, of the neighbours; neighbours swap while that helps
    const at = new Map(), index = () => { for (const l of layers) l.forEach((v, i) => at.set(v, i)); };
    index(); let best = crossings(layers, at), kept = layers.map(l => [...l]);
    const pair = (a, b, side) => { let n = 0; for (const x of a[side]) for (const y of b[side]) { const d = at.get(x) - at.get(y); n += d > 0 ? 1 : d < 0 ? -1 : 0; } return n; };   // > 0: b belongs above a
    for (let s = 0; s < 32 && best; s++) {
      const right = s % 2 === 0, side = right ? 'up' : 'down', seq = layers.map((_, i) => i); if (!right) seq.reverse();
      for (const i of seq) {
        const want = new Map(layers[i].map(v => { const a = v[side].map(x => at.get(x)).sort((x, y) => x - y); return [v, a.length ? (s % 4 < 2 ? a.reduce((x, y) => x + y, 0) / a.length : middle(a)) : at.get(v)]; }));
        layers[i].sort((a, b) => want.get(a) - want.get(b) || at.get(a) - at.get(b)); layers[i].forEach((v, k) => at.set(v, k));
      }
      for (let again = true, n = 0; again && n < 12; n++) {
        again = false;
        for (const l of layers) for (let k = 0; k + 1 < l.length; k++) if (pair(l[k], l[k + 1], 'up') + pair(l[k], l[k + 1], 'down') > 0) {
          [l[k], l[k + 1]] = [l[k + 1], l[k]]; at.set(l[k], k); at.set(l[k + 1], k + 1); again = true;
        }
      }
      const c = crossings(layers, at); if (c < best) { best = c; kept = layers.map(l => [...l]); }
    }
    return { layers: kept, crossings: best };
  }
  function untangle(layers) {   // the sweeps end in a local best, so they start from several fixed orders
    let best = order(layers), seed = 7; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
    for (let n = 0; n < 24 && best.crossings; n++) {
      const got = order(layers.map(l => l.map(v => [rnd(), v]).sort((a, b) => a[0] - b[0]).map(x => x[1]))); if (got.crossings < best.crossings) best = got;
    }
    return best;
  }
  const room = (a, b) => a.below + (a.pass && b.pass ? SLOT : a.pass || b.pass ? SLOT : ROW) + b.above;
  function settle(layer, want, weight) {   // the places closest to `want` that keep the order and the room between neighbours (isotonic regression)
    const off = [0]; for (let i = 1; i < layer.length; i++) off.push(off[i - 1] + room(layer[i - 1], layer[i]));
    const blocks = [];
    layer.forEach((v, i) => {
      let b = { sum: (want(v) - off[i]) * weight(v), w: weight(v), n: 1 };
      while (blocks.length && blocks[blocks.length - 1].sum / blocks[blocks.length - 1].w >= b.sum / b.w) { const p = blocks.pop(); b = { sum: p.sum + b.sum, w: p.w + b.w, n: p.n + b.n }; }
      blocks.push(b);
    });
    let i = 0; for (const b of blocks) for (let k = 0; k < b.n; k++, i++) layer[i].y = b.sum / b.w + off[i];
  }
  function layout(topics, measure) {
    const known = new Set(topics.map(t => t.id)), ids = topics.map(t => t.id);
    const up = new Map(topics.map(t => [t.id, [...new Set(t.prereqs || [])].filter(p => known.has(p) && p !== t.id)])), down = new Map(ids.map(i => [i, []]));
    for (const i of ids) for (const p of up.get(i)) down.get(p).push(i);
    const rank = ranksOf(ids, up, down);   // a topic on a cycle (the core repairs those) gets no rank and stands with the unconnected ones
    const node = new Map(topics.map(t => { const lines = wrap(t.title, COL - 6, measure); return [t.id, { id: t.id, lines, above: R + 4, below: LABEL + lines.length * LINE, up: [], down: [] }]; }));
    const joined = i => rank.has(i) && (up.get(i).some(p => rank.has(p)) || down.get(i).some(d => rank.has(d)));
    const layers = [], put = (r, v) => { while (layers.length <= r) layers.push([]); layers[r].push(v); v.r = r; };
    const low = Math.min(0, ...ids.filter(joined).map(i => rank.get(i)));
    for (const i of ids) if (joined(i)) put(rank.get(i) - low, node.get(i));
    const edges = [];
    for (const i of ids) for (const p of up.get(i)) {
      if (!rank.has(i) || !rank.has(p)) continue;
      const a = node.get(p), b = node.get(i), via = []; let last = a;
      for (let r = a.r + 1; r < b.r; r++) { const v = { pass: true, above: 3, below: 3, up: [last], down: [] }; last.down.push(v); put(r, v); via.push(v); last = v; }
      last.down.push(b); b.up.push(last); edges.push({ from: p, to: i, via });
    }
    const done = untangle(layers), sorted = done.layers;
    for (const l of sorted) { let y = 0; l.forEach((v, i) => { if (i) y += room(l[i - 1], v); v.y = y; }); for (const v of l) v.y -= y / 2; }
    const pull = (a, b) => (a.pass && b.pass ? 6 : a.pass || b.pass ? 2 : 1);   // a long line is straight first, its ends follow
    for (let s = 0; s < 60; s++) for (const l of s % 2 ? [...sorted].reverse() : sorted) {
      const mean = new Map(l.map(v => { let sum = 0, w = 0; for (const x of [...v.up, ...v.down]) { const k = pull(v, x); sum += x.y * k; w += k; } return [v, w ? [sum / w, w] : [v.y, 0.1]]; }));
      settle(l, v => mean.get(v)[0], v => mean.get(v)[1]);
    }
    const pos = new Map(); for (const l of sorted) for (const v of l) { v.x = v.r * PITCH; if (!v.pass) pos.set(v.id, v); }
    // topics with no prerequisites that nothing builds on stand under the shortest columns, where no line passes
    const rest = ids.filter(i => !pos.has(i)), floor = Array.from({ length: Math.max(layers.length, 5) }, (_, r) => (sorted[r] && sorted[r].length ? Math.max(...sorted[r].map(v => v.y + v.below)) : 0));
    for (const i of rest) { const v = node.get(i), r = floor.indexOf(Math.min(...floor)); v.x = r * PITCH; v.y = floor[r] + 2 * ROW + v.above; floor[r] = v.y + v.below; }
    for (const i of rest) pos.set(i, node.get(i));
    return { pos: new Map(ids.map(i => { const v = pos.get(i); return [i, { x: v.x, y: v.y, lines: v.lines, below: v.below }]; })),
      edges: edges.map(e => ({ from: e.from, to: e.to, via: e.via.map(v => ({ x: v.x, y: v.y })) })), columns: layers.length, crossings: done.crossings };
  }

  /* A label around its dot: x0 .. x1 is its background, `star` the corner of the 14 x 14 box of the star. The title stays centred under
     the dot, and the star follows its last line, on the middle of that line. */
  function label(lines, measure, starred) {
    const w = lines.map(measure), half = Math.max(0, ...w) / 2, end = (w[w.length - 1] || 0) / 2 + 4;   // 4: from the title to the star
    return { x0: -half - 4, x1: Math.max(half, starred ? end + 12 : 0) + 4, star: { x: end - 1, y: LABEL + Math.max(0, lines.length - 1) * LINE } };
  }
  // ---- categories ---------------------------------------------------------------------------------------------
  /* With the categories in the set `on` highlighted: a topic is 'in' or 'out'; a line is 'in' with both ends in them, 'edge' with one,
     else 'out'. Nothing highlighted: ''. */
  const nodeState = (on, cat) => (!on.size ? '' : on.has(cat) ? 'in' : 'out');
  const edgeState = (on, a, b) => (!on.size ? '' : ['out', 'edge', 'in'][on.has(a) + on.has(b)]);

  // ---- lines ------------------------------------------------------------------------------------------------
  const n1 = v => Math.round(v * 10) / 10;
  /* From the right edge of one dot to the left edge of the other, through its slots. `a0`, `b0`: where the layout had the two
     ends; the slots in between follow when an end is dragged. `tip`: space for the arrowhead. */
  function path(a, b, via, a0, b0, tip = 0) {
    const n = via.length + 1, da = [a.x - a0.x, a.y - a0.y], db = [b.x - b0.x, b.y - b0.y];
    const pts = [a, ...via.map((v, i) => { const f = (i + 1) / n; return { x: v.x + da[0] * (1 - f) + db[0] * f, y: v.y + da[1] * (1 - f) + db[1] * f }; }), b];
    let d = `M${n1(a.x + R)} ${n1(a.y)}`;
    for (let i = 0; i < n; i++) {
      const p = pts[i], q = pts[i + 1], half = Math.max(R, Math.min(COL / 2, (q.x - p.x - GAP) / 2));
      const x1 = p.x + half, x2 = q.x - Math.max(half, i === n - 1 ? R + tip : R), c = Math.max(GAP * 0.55, Math.abs(x2 - x1) * 0.5);
      d += `L${n1(x1)} ${n1(p.y)}C${n1(x1 + c)} ${n1(p.y)} ${n1(x2 - c)} ${n1(q.y)} ${n1(x2)} ${n1(q.y)}`;
    }
    return d + `L${n1(b.x - R - tip)} ${n1(b.y)}`;
  }

  // ---- the view ---------------------------------------------------------------------------------------------
  const NS = 'http://www.w3.org/2000/svg';
  const mk = (tag, attrs, parent) => { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (parent) parent.appendChild(e); return e; };
  const store = { get: k => { try { return JSON.parse(localStorage.getItem(k)); } catch (_) { return null; } }, set: (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch (_) { /* private mode */ } } };

  function create(host, opts) {   // opts: onSelect(id), calm(), note(id): the first line of the tooltip, star: the path of a star in a 14 x 14 box
    const svg = mk('svg', { class: 'cm', role: 'img', 'aria-label': 'Topic map' }, host), defs = mk('defs', {}, svg);
    for (const k of ['up', 'down']) {
      const m = mk('marker', { id: 'cm-' + k, class: 'cm-a ' + k, viewBox: '0 0 8 8', refX: 1, refY: 4, markerWidth: 8, markerHeight: 8, markerUnits: 'userSpaceOnUse', orient: 'auto' }, defs);
      mk('path', { d: 'M0 .6 8 4 0 7.4z' }, m);
    }
    const view = mk('g', { class: 'cm-v' }, svg), lines = mk('g', {}, view), dots = mk('g', {}, view);
    const pen = document.createElement('canvas').getContext('2d');
    let key = null, G = null, nodes = new Map(), edges = [], cam = { k: 1, x: 0, y: 0 }, framed = false, selected = null, locked = false, hover = null;
    let cats = new Set(), peek = false; const width = s => pen.measureText(s).width;   // cats: the highlighted categories; peek: one of them is only under the pointer

    // camera
    let raf = 0, goal = null;
    const paint = () => view.setAttribute('transform', `matrix(${cam.k.toFixed(4)} 0 0 ${cam.k.toFixed(4)} ${cam.x.toFixed(2)} ${cam.y.toFixed(2)})`);
    const about = (k, at) => { cam.x = at.sx - at.wx * k; cam.y = at.sy - at.wy * k; cam.k = k; };
    const clamp = k => Math.max(MIN, Math.min(MAX, k));
    function step() {
      raf = 0; if (!goal) { paint(); return; }
      if (goal.at) { const d = Math.log(goal.k / cam.k), done = Math.abs(d) < 0.002; about(done ? goal.k : cam.k * Math.exp(d * 0.34), goal.at); if (done) goal = null; }
      else { const dx = goal.x - cam.x, dy = goal.y - cam.y, done = Math.hypot(dx, dy) < 0.5; cam.x += done ? dx : dx * 0.2; cam.y += done ? dy : dy * 0.2; if (done) goal = null; }
      paint(); if (goal) raf = requestAnimationFrame(step);
    }
    const kick = () => { if (opts.calm() && goal) { if (goal.at) about(goal.k, goal.at); else { cam.x = goal.x; cam.y = goal.y; } goal = null; } if (!raf) raf = requestAnimationFrame(step); };
    function zoom(factor, e) {   // the point under the cursor stays under the cursor
      const r = svg.getBoundingClientRect(), sx = e.clientX - r.left, sy = e.clientY - r.top;
      goal = { k: clamp((goal && goal.at ? goal.k : cam.k) * factor), at: { sx, sy, wx: (sx - cam.x) / cam.k, wy: (sy - cam.y) / cam.k } }; kick();
    }
    function frame() {   // once per curriculum
      const w = svg.clientWidth, h = svg.clientHeight; if (!w || !h || !nodes.size) return;
      let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      for (const n of nodes.values()) { x0 = Math.min(x0, n.x - COL / 2, n.x + n.box.x0); x1 = Math.max(x1, n.x + COL / 2, n.x + n.box.x1); y0 = Math.min(y0, n.y - R); y1 = Math.max(y1, n.y + n.below); }
      const k = clamp(Math.min(1.1, (w - 40) / (x1 - x0), (h - 40) / (y1 - y0)));
      cam = { k, x: w / 2 - (x0 + x1) / 2 * k, y: h / 2 - (y0 + y1) / 2 * k }; framed = true; goal = null; paint();
    }
    function reveal(id) {   // a topic chosen elsewhere: move the map only when it is out of sight
      const n = nodes.get(id), w = svg.clientWidth, h = svg.clientHeight; if (!n || !w) return;
      const x = n.x * cam.k + cam.x, y = n.y * cam.k + cam.y;
      if (x > 50 && x < w - 50 && y > 30 && y < h - 60) return;
      goal = { x: w / 2 - n.x * cam.k, y: h / 2 - n.y * cam.k }; kick();
    }

    // drawing
    const place = n => n.g.setAttribute('transform', `translate(${n1(n.x)} ${n1(n.y)})`);
    const draw = e => e.el.setAttribute('d', path(nodes.get(e.from), nodes.get(e.to), e.via, G.pos.get(e.from), G.pos.get(e.to), e.lit ? 8 : 0));
    function fit(n) {   // the background and the star, to the words and to whether there is a star
      const b = n.box = label(n.lines, width, n.starred), w = n1(b.x1 - b.x0);
      for (const r of [n.hit, n.bg]) { r.setAttribute('x', n1(b.x0)); r.setAttribute('width', w); } n.star.setAttribute('transform', `translate(${n1(b.star.x)} ${n1(b.star.y)})`);
    }
    if (document.fonts && document.fonts.addEventListener) document.fonts.addEventListener('loadingdone', () => { for (const n of nodes.values()) fit(n); });   // a font that came late has other widths
    /* What is highlighted, the first that is there: the category under the pointer (with the checked ones), the topic under the pointer, the
       topic that was clicked, the checked categories. For a topic: what it builds on, what it unlocks. The rest steps back. */
    function light() {
      const id = peek ? null : hover || (locked ? selected : null), up = new Set(), down = new Set(), on = id ? new Set() : cats, cat = i => nodes.get(i).cat; let turned = false;
      for (const e of edges) {
        const side = id && e.to === id ? 'up' : id && e.from === id ? 'down' : '';
        if (side === 'up') up.add(e.from); if (side === 'down') down.add(e.to);
        if (e.lit !== side) { e.lit = side; draw(e); if (side) e.el.setAttribute('marker-end', `url(#cm-${side})`); else e.el.removeAttribute('marker-end'); }
        const f = edgeState(on, cat(e.from), cat(e.to)); if (f !== e.f) { e.f = f; turned = true; }
        e.el.setAttribute('class', 'cm-e' + (side ? ' ' + side : id ? ' dim' : f ? ' c-' + f : ''));
      }
      if (turned && on.size) for (const f of ['edge', 'in']) lines.append(...edges.filter(e => e.f === f).map(e => e.el));   // over the faded lines
      for (const [i, n] of nodes) n.g.setAttribute('class', `cm-n ${n.mastery}` + (n.starred ? ' starred' : '') + (i === selected ? ' sel' : '') + (!id ? (on.size ? ' c-' + nodeState(on, n.cat) : '') : i === id ? ' at' : up.has(i) ? ' up' : down.has(i) ? ' down' : ' dim'));
    }
    function show(doc) {
      if (key !== doc.id) {
        key = doc.id; framed = false; hover = null; locked = false; goal = null; cats = new Set(); peek = false; lines.textContent = ''; dots.textContent = ''; nodes = new Map();
        pen.font = `${FONT}px ${getComputedStyle(host).fontFamily}`;
        G = layout(doc.topics, width);
        const kept = store.get('anagno.curriculum.map.' + key) || {};
        edges = G.edges.map(e => ({ ...e, lit: '', f: '', el: mk('path', { 'data-from': e.from, 'data-to': e.to }, lines) }));
        for (const t of doc.topics) {
          const p = G.pos.get(t.id), own = kept[t.id], moved = Array.isArray(own) && own.every(Number.isFinite) && own.length === 2;
          const g = mk('g', { 'data-id': t.id }, dots), h = p.lines.length * LINE + 2;
          const hit = mk('rect', { class: 'hit', y: -R - 4, height: p.below + R + 6 }, g), bg = mk('rect', { class: 'bg', y: LABEL - 2, height: h, rx: 4 }, g);
          mk('circle', { class: 'halo', r: R + 4 }, g); mk('circle', { class: 'dot', r: R - 1 }, g);
          const text = mk('text', { 'text-anchor': 'middle' }, g);
          p.lines.forEach((s, i) => { mk('tspan', { x: 0, y: LABEL + 12 + i * LINE }, text).textContent = s; });
          const star = mk('path', { class: 'star', d: opts.star }, g);
          const n = { g, hit, bg, star, x: moved ? own[0] : p.x, y: moved ? own[1] : p.y, lines: p.lines, below: p.below, mastery: 'todo', starred: !!t.starred }; nodes.set(t.id, n); fit(n); place(n);
        }
        edges.forEach(draw);
      }
      mark(doc); if (!framed) frame();
    }
    function mark(doc) { if (doc.id !== key) return; for (const t of doc.topics) { const n = nodes.get(t.id); if (n) { n.mastery = t.mastery; n.cat = t.category_id; if (n.starred !== !!t.starred) { n.starred = !!t.starred; fit(n); } const says = [opts.note && opts.note(t.id), t.starred && t.star_reason].filter(Boolean).join('\n'); if (says) n.g.setAttribute('data-tip', says); else n.g.removeAttribute('data-tip'); } } light(); }
    function select(id, lock) { selected = id; if (lock) locked = true; light(); if (lock && framed) reveal(id); }
    function filter(ids, how) {   // the highlighted categories. how: 'peek' while the pointer is on one; 'pin' after a click on one: then they come before the clicked topic
      cats = new Set(ids); peek = how === 'peek' && !!cats.size; if (how === 'pin' && cats.size) locked = false; light();
    }

    // pointer: a press on a topic moves it or, without movement, selects it; a press on the paper moves the map
    let press = null; const idAt = e => { const g = e.target.closest && e.target.closest('[data-id]'); return g ? g.getAttribute('data-id') : null; };
    svg.addEventListener('pointerdown', e => {
      if (e.button !== 0 || press) return; const id = idAt(e), n = id && nodes.get(id); goal = null; svg.setPointerCapture(e.pointerId);
      press = { p: e.pointerId, id, sx: e.clientX, sy: e.clientY, x: n ? n.x : cam.x, y: n ? n.y : cam.y, on: false };
    });
    svg.addEventListener('pointermove', e => {
      if (!press || e.pointerId !== press.p) return;
      const dx = e.clientX - press.sx, dy = e.clientY - press.sy; if (!press.on && Math.hypot(dx, dy) < MOVE) return;
      if (!press.on) { press.on = true; svg.classList.add('drag'); if (press.id) dots.appendChild(nodes.get(press.id).g); }
      if (press.id) { const n = nodes.get(press.id); n.x = press.x + dx / cam.k; n.y = press.y + dy / cam.k; if (!press.raf) press.raf = requestAnimationFrame(() => follow(press && press.id)); }
      else { cam.x = press.x + dx; cam.y = press.y + dy; kick(); }
    });
    function follow(id) { if (!id) return; if (press) press.raf = 0; place(nodes.get(id)); for (const e of edges) if (e.from === id || e.to === id) draw(e); }
    function release(e) {
      if (!press || e.pointerId !== press.p) return; const p = press; if (p.raf) cancelAnimationFrame(p.raf); press = null; svg.classList.remove('drag');
      if (p.on) {
        if (!p.id) return; follow(p.id); const kept = store.get('anagno.curriculum.map.' + key) || {}, n = nodes.get(p.id);
        kept[p.id] = [n1(n.x), n1(n.y)]; store.set('anagno.curriculum.map.' + key, kept); return;
      }
      if (e.type === 'pointercancel') return;
      if (p.id) { locked = true; opts.onSelect(p.id); } else { locked = false; hover = null; light(); }
    }
    svg.addEventListener('pointerup', release); svg.addEventListener('pointercancel', release);
    svg.addEventListener('pointerover', e => { if (press || e.pointerType === 'touch') return; const id = idAt(e); if (id !== hover) { hover = id; light(); } });
    svg.addEventListener('pointerleave', () => { if (!press && hover) { hover = null; light(); } });
    svg.addEventListener('wheel', e => { e.preventDefault(); const d = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1); zoom(Math.exp(-Math.max(-240, Math.min(240, d)) * (e.ctrlKey ? 0.01 : 0.0022)), e); }, { passive: false });
    let pinch = 1;   // WebKit reports a trackpad pinch as gesture events
    svg.addEventListener('gesturestart', e => { e.preventDefault(); pinch = 1; });
    svg.addEventListener('gesturechange', e => { e.preventDefault(); zoom(e.scale / pinch, e); pinch = e.scale; });
    svg.addEventListener('gestureend', e => e.preventDefault());
    return { show, mark, select, filter };
  }

  const api = { layout, path, wrap, label, nodeState, edgeState, create, COL, GAP, R };
  if (typeof window !== 'undefined') window.AnagnoMap = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
