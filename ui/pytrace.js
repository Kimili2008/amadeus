/* The Python stepper of a ```widget pytrace block. It runs inside the sealed frame (widget.html), and is read by widgets.js only
 * when an answer has such a block. The frame has no network: the code goes to the page as { w: 'trace', id, code }, the page asks
 * POST /api/teaching/trace and answers { w: 'trace', id, result }. All that is shown comes from that real run.
 *
 *   PyTrace.start(element, code)      PyTrace.inline / changes = the pure parts (tests)
 */
(() => {
  'use strict';
  const PLAY_MS = 800, WAIT_MS = 15000;
  const CSS = `
.pt{display:grid;grid-template-columns:minmax(0,1fr);gap:10px}
.pt [hidden]{display:none}
.pt .code{font:12.5px/20px ui-monospace,"SF Mono",Menlo,monospace;max-height:230px;overflow:auto;position:relative;border:1px solid var(--line);border-radius:6px;padding:6px 0;scrollbar-width:thin}
.pt .ln{display:flex;width:max-content;min-width:100%;white-space:pre;padding-right:12px}
.pt .ln i{flex:none;width:34px;padding-right:12px;text-align:right;font-style:normal;color:var(--muted);opacity:.7;user-select:none}
.pt .ln.on{background:color-mix(in srgb,var(--accent) 11%,transparent);box-shadow:inset 2px 0 var(--accent)}
.pt .ln.on i{color:var(--accent);opacity:1}
.pt textarea{width:100%;height:230px;resize:vertical;font:12.5px/20px ui-monospace,"SF Mono",Menlo,monospace;color:var(--ink);background:transparent;border:1px solid var(--line);border-radius:6px;padding:6px 12px;tab-size:4;white-space:pre;outline:none}
.pt textarea:focus{border-color:var(--ink)}
.pt .row{margin:0;flex-wrap:nowrap}
.pt .row button{padding:3px 10px;flex:none}
.pt .row input{flex:1 1 60px;min-width:40px}
.pt .row output{flex:none;color:var(--muted);font-size:12.5px;font-variant-numeric:tabular-nums}
.pt .state{max-height:236px;overflow:auto;scrollbar-width:thin}
.pt .fr+.fr{margin-top:5px;padding-top:5px;border-top:1px solid var(--line)}
.pt .fn{font:12.5px/20px ui-monospace,"SF Mono",Menlo,monospace;color:var(--muted)}
.pt .fr.top .fn{color:var(--ink);font-weight:600}
.pt .vars{display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 14px;align-items:start;font:12.5px/20px ui-monospace,"SF Mono",Menlo,monospace}
.pt .flow{display:flex;flex-wrap:wrap;gap:2px 16px;font:12.5px/20px ui-monospace,"SF Mono",Menlo,monospace}
.pt .flow+.vars{margin-top:6px}
.pt .pr{display:inline-flex;gap:10px;min-width:0}
.pt .nm{color:var(--muted);padding:1px 0}
.pt .vl{padding:1px 4px;margin-left:-4px;border-radius:3px;overflow-wrap:anywhere;justify-self:start}
.pt .ch{color:var(--accent);background:color-mix(in srgb,var(--accent) 12%,transparent)}
.pt .nm.ch{background:none}
.pt .arr{display:flex;flex-wrap:wrap;gap:4px 0;padding-left:1px}
.pt .arr div{margin-left:-1px;text-align:center}
.pt .arr b,.pt td{display:block;font-weight:400;min-width:30px;padding:2px 7px;border:1px solid var(--line);line-height:20px}
.pt .arr s{display:block;text-decoration:none;font-size:10.5px;line-height:14px;color:var(--muted)}
.pt .tb{overflow-x:auto;scrollbar-width:thin}
.pt td{display:table-cell;text-align:center}
.pt th{border:0;padding:0 7px;font-size:10.5px;line-height:14px;font-weight:400;color:var(--muted);text-align:center}
.pt .out{margin:0;max-height:64px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;border-top:1px solid var(--line);padding-top:8px;font-size:12.5px;line-height:18px}
.pt .err{margin:0;color:var(--accent);font-size:13px;overflow-wrap:anywhere}
@media (min-width:620px){.pt.has{grid-template-columns:minmax(0,1.1fr) minmax(0,1fr);column-gap:18px}.pt.has>:not(.code,.state){grid-column:1/-1}.pt.has .code,.pt.has .state{max-height:320px}}
`;

  // ---- the pure parts -----------------------------------------------------------------------------------------
  const PAIR = { list: ['[', ']'], tuple: ['(', ')'], deque: ['deque([', '])'] };
  function inline(v) {   // any value in one line, as Python writes it
    const more = v.n ? [`… ${v.n} items`] : [];
    if (v.t === 'v') return v.v;
    if (v.t === 'list') { const [a, b] = PAIR[v.k] || PAIR.list; return a + [...v.v.map(inline), ...more].join(', ') + (v.k === 'tuple' && v.v.length === 1 ? ',' : '') + b; }
    if (v.t === 'dict') return '{' + [...v.v.map(([k, x]) => inline(k) + ': ' + inline(x)), ...more].join(', ') + '}';
    if (v.t === 'set') return v.v.length ? '{' + [...v.v.map(inline), ...more].join(', ') + '}' : 'set()';
    if (v.t === 'obj') return v.k + '(' + v.v.map(([k, x]) => k + '=' + inline(x)).join(', ') + ')';
    return '…';
  }
  const flat = v => v.t === 'v' || v.t === 'ref' || v.t === 'more';
  const short = v => flat(v) || inline(v).length <= 12;
  const table = v => v.t === 'list' && v.v.length > 0 && v.v.every(r => r.t === 'list' && r.k !== 'tuple' && r.v.length > 0 && r.v.every(short)) && v.v.some(r => r.v.length > 1);
  function changes(step) {   // -> (frame, name) => null | { whole } | { cells: Set of "i" and "i,j" }
    const m = new Map();
    for (const c of step.changed_vars) m.set(c.frame + ' ' + c.name, c.cells ? { cells: new Set(c.cells.map(String)) } : { whole: true });
    return (frame, name) => m.get(frame + ' ' + name) || null;
  }

  // ---- drawing ------------------------------------------------------------------------------------------------
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  function value(v, ch) {
    const hit = (...at) => (ch && ch.cells && ch.cells.has(at.join()) ? 'ch' : '');
    if (table(v)) {
      const box = mk('div', 'tb'), t = mk('table'), head = mk('tr'), wide = Math.max(...v.v.map(r => r.v.length));
      head.appendChild(mk('th')); for (let j = 0; j < wide; j++) head.appendChild(mk('th', '', j)); t.appendChild(head);
      v.v.forEach((r, i) => { const tr = mk('tr'); tr.appendChild(mk('th', '', i)); r.v.forEach((x, j) => tr.appendChild(mk('td', hit(i, j) || hit(i), inline(x)))); t.appendChild(tr); });
      box.appendChild(t); return box;
    }
    const pairs = v.t === 'dict' ? v.v : v.t === 'list' ? v.v.map((x, i) => [{ t: 'v', v: String(i) }, x]) : [];
    if (!pairs.length || (v.t === 'list' && v.k === 'tuple')) return mk('span', 'vl' + (ch ? ' ch' : ''), inline(v));
    if (pairs.every(([, x]) => short(x))) {
      const box = mk('div', 'arr');
      pairs.forEach(([k, x], i) => { const c = mk('div'); c.appendChild(mk('b', hit(i), inline(x))); c.appendChild(mk('s', '', inline(k))); box.appendChild(c); });
      if (v.n) { const c = mk('div'); c.appendChild(mk('b', '', '…')); c.appendChild(mk('s', '', v.n)); box.appendChild(c); }
      return box;
    }
    const box = mk('div', 'vars');   // longer items, one to a line
    pairs.forEach(([k, x], i) => { box.appendChild(mk('span', 'nm', inline(k))); box.appendChild(mk('span', 'vl ' + hit(i), inline(x))); });
    if (v.n) { box.appendChild(mk('span', 'nm', '…')); box.appendChild(mk('span', 'vl', v.n + ' items')); }
    return box;
  }
  function frames(step) {
    const out = [], of = changes(step), all = step.call_stack;
    all.forEach((f, i) => {
      const last = i === all.length - 1, box = mk('div', 'fr' + (last ? ' top' : '')), line = mk('div', 'flow'), vars = mk('div', 'vars');
      const single = (name, node, hot) => { const p = mk('span', 'pr'); p.append(mk('span', 'nm' + (hot ? ' ch' : ''), name), node); line.appendChild(p); };
      if (f.func || (all.length > 1 && f.locals.length)) line.appendChild(mk('span', 'fn', f.func ? f.func + '()' : 'globals'));
      for (const [name, v] of f.locals) {
        const ch = of(i, name);
        const node = value(v, ch);
        if (node.tagName === 'SPAN') single(name, node, ch); else vars.append(mk('span', 'nm' + (ch ? ' ch' : ''), name), node);
      }
      if (last && step.event === 'return' && step.value) single('return', mk('span', 'vl ch', inline(step.value)), true);
      if (line.childNodes.length) box.appendChild(line);
      if (vars.childNodes.length) box.appendChild(vars);
      if (last && step.event === 'exception') box.appendChild(mk('p', 'err', step.value.v));
      if (box.childNodes.length) out.push(box);
      if (i === 0 && step.hidden_frames) out.push(mk('div', 'fr fn', `… ${step.hidden_frames} more calls`));
    });
    return out.reverse();   // the running function is what one looks at
  }

  // ---- the stepper ---------------------------------------------------------------------------------------------
  let asked = 0; const waiting = new Map();
  window.addEventListener('message', e => {
    if (e.source !== window.parent || !e.data || e.data.w !== 'trace' || !waiting.has(e.data.id)) return;
    const done = waiting.get(e.data.id); waiting.delete(e.data.id); done(e.data.result);
  });
  const ask = code => new Promise(ok => {
    const id = ++asked; waiting.set(id, ok); window.parent.postMessage({ w: 'trace', id, code }, '*');
    setTimeout(() => { if (waiting.delete(id)) ok(null); }, WAIT_MS);
  });

  function start(root, source) {
    const style = mk('style'); style.textContent = CSS; document.head.appendChild(style);
    let code = source.replace(/\s+$/, ''), steps = [], at = 0, timer = 0, note = null, busy = false, editing = false;
    const box = mk('div', 'pt'), pane = mk('div', 'code'), area = mk('textarea'), bar = mk('div', 'row'), state = mk('div', 'state'), out = mk('pre', 'out'), err = mk('p', 'err');
    const btn = (text, fn) => { const b = mk('button', '', text); b.type = 'button'; b.addEventListener('click', fn); bar.appendChild(b); return b; };
    const prev = btn('Prev', () => { stop(); go(at - 1); }), next = btn('Next', () => { stop(); go(at + 1); }), play = btn('Play', () => (timer ? stop() : run()));
    const slide = mk('input'), count = mk('output'); slide.type = 'range'; slide.min = 1; slide.setAttribute('aria-label', 'Step'); slide.addEventListener('input', () => { stop(); go(slide.value - 1); });
    bar.append(slide, count);
    const reset = btn('Reset', () => { stop(); go(0); }), edit = btn('Edit', () => open(true)), cancel = btn('Cancel', () => open(false)), again = btn('Run', () => load(area.value));
    area.spellcheck = false; area.setAttribute('aria-label', 'Python code'); area.setAttribute('autocapitalize', 'off');
    box.append(pane, area, bar, state, out, err); root.appendChild(box);

    function lines() { pane.replaceChildren(...code.split('\n').map((t, i) => { const n = mk('div', 'ln'); n.append(mk('i', '', i + 1), mk('span', '', t || ' ')); return n; })); }
    function light(line) {
      for (const n of pane.querySelectorAll('.on')) n.classList.remove('on');
      const n = pane.children[line - 1]; if (!n) return;
      n.classList.add('on');
      if (n.offsetTop < pane.scrollTop + 20) pane.scrollTop = n.offsetTop - 40;   // scrollIntoView would move the page too
      else if (n.offsetTop + 40 > pane.scrollTop + pane.clientHeight) pane.scrollTop = n.offsetTop + 60 - pane.clientHeight;
    }
    function open(on) {
      stop(); editing = on; if (on) area.value = code;
      draw(); if (on) area.focus({ preventScroll: true });
    }
    function draw() {
      const has = steps.length > 0, s = steps[at], end = at >= steps.length - 1;
      box.classList.toggle('has', has && !editing);
      pane.hidden = editing; area.hidden = !editing; state.hidden = editing || !has;
      for (const n of [prev, next, play, slide, count, reset]) n.hidden = editing || !has;
      edit.hidden = editing || busy; cancel.hidden = again.hidden = !editing; again.disabled = busy;
      prev.disabled = reset.disabled = at === 0; next.disabled = end; play.textContent = timer ? 'Pause' : 'Play'; play.disabled = steps.length < 2;
      if (has) {
        slide.max = steps.length; slide.value = at + 1; count.textContent = `Step ${at + 1} / ${steps.length}`;
        state.replaceChildren(...frames(s));
        if (!editing) { state.style.minHeight = Math.max(parseFloat(state.style.minHeight) || 0, Math.min(236, state.scrollHeight)) + 'px'; light(s.line); }   // the page does not jump as it grows
      } else { state.replaceChildren(); light(note && note.line); }
      const text = has ? s.stdout : ''; out.hidden = editing || !text; out.textContent = text; out.scrollTop = out.scrollHeight;
      const show = note && (!has || end) && !(has && !editing && s.event === 'exception'); err.hidden = !show; err.textContent = show ? (note.line && !has ? `Line ${note.line}: ` : '') + note.message : '';
    }
    function go(i) { if (!steps.length) return; at = Math.min(steps.length - 1, Math.max(0, i)); if (timer && at === steps.length - 1) stop(); else draw(); }
    function stop() { if (timer) { clearInterval(timer); timer = 0; draw(); } }
    function run() { if (steps.length < 2) return; if (at >= steps.length - 1) at = 0; timer = setInterval(() => go(at + 1), PLAY_MS); draw(); }
    async function load(text) {
      if (busy || !text.trim()) return;
      busy = true; draw(); const r = await ask(text); busy = false;
      code = text.replace(/\s+$/, ''); at = 0; steps = (r && r.steps) || []; editing = false; state.style.minHeight = '';
      note = !r ? { message: 'The program could not be run' } : r.error || (r.truncated ? { message: `Stopped after ${steps.length} steps` } : null);
      lines(); draw();
    }
    area.addEventListener('keydown', e => {
      if (e.isComposing) return;
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); load(area.value); }
      else if (e.key === 'Escape') { e.preventDefault(); open(false); edit.focus(); }
      else if (e.key === 'Tab' && !e.shiftKey) { e.preventDefault(); area.setRangeText('    ', area.selectionStart, area.selectionEnd, 'end'); }
    });
    window.addEventListener('keydown', e => {
      if (editing || e.target === slide || e.metaKey || e.ctrlKey || e.altKey || !/^Arrow(?:Left|Right)$/.test(e.key)) return;
      e.preventDefault(); stop(); go(at + (e.key === 'ArrowRight' ? 1 : -1));
    });
    lines(); load(code);
  }
  window.PyTrace = { start, inline, changes };
})();
