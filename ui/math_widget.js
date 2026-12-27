/* The results of a ```widget math block: SymPy code that the core really runs. It works inside the sealed frame (widget.html), and is
 * read by widgets.js, with the page's own KaTeX, only when an answer has such a block. The frame has no network: the code goes to
 * the page as { w: 'trace', id, code }, the page asks POST /api/teaching/math and answers { w: 'trace', id, result }.
 *
 *   MathWidget.start(element, code)      MathWidget.parts = the pure part (tests)
 */
(() => {
  'use strict';
  const WAIT_MS = 15000;
  const KX = { throwOnError: false, trust: false, strict: 'ignore', maxSize: 12, maxExpand: 200, output: 'html' };   // as in app.js
  const TEXTS = { '\\mbox': '\\text', '\\textsc': '\\text', '\\textsl': '\\textit' };   // as in app.js
  const CSS = `
.mx{display:grid;grid-template-columns:minmax(0,1fr);gap:10px}
.mx [hidden]{display:none}
.mx .res{display:grid;grid-template-columns:minmax(0,1fr)}
.mx .res.old{opacity:.45}
.mx .r{padding:9px 0;border-bottom:1px solid var(--line)}
.mx .r:first-child{padding-top:2px}
.mx .lb{font-size:13px;line-height:20px;color:var(--muted);overflow-wrap:anywhere}
.mx .ex{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 18px}
.mx .tx{min-width:0;max-width:100%;overflow-x:auto;overflow-y:hidden;padding:4px 0;scrollbar-width:thin}
.mx .katex{font-size:1.14em;color:inherit}
.mx .katex-display,.mx .katex-display>.katex{margin:0;text-align:left}
.mx .katex svg{max-width:none}
.mx .words{overflow-wrap:anywhere;white-space:pre-wrap}
.mx .nu{color:var(--muted);font-size:13px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.mx .out{margin:0;max-height:120px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-size:12.5px;line-height:18px;scrollbar-width:thin}
.mx .err{margin:0;color:var(--accent);font-size:13px;overflow-wrap:anywhere}
.mx .bar{display:flex;align-items:center;gap:8px}
.mx .by{flex:1;font-size:12.5px;color:var(--muted)}
.mx .bar button{padding:3px 10px}
.mx textarea{display:block;width:100%;height:230px;resize:vertical;font:12.5px/20px ui-monospace,"SF Mono",Menlo,monospace;color:var(--ink);background:transparent;border:1px solid var(--line);border-radius:6px;padding:6px 12px;tab-size:4;white-space:pre;outline:none}
.mx textarea:focus{border-color:var(--ink)}
`;

  function parts(label) {   // "y at \(t=0\)" -> [{ text }, { tex }]; a label may have formulas in it
    const out = [], re = /\\\(((?:[^\\]|\\(?:text[a-z]*|[mh]box)\s*\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S])*\})*\}|\\(?!(?:text[a-z]*|[mh]box)\s*\{))+?)\\\)|\$((?:\\(?:text[a-z]*|[mh]box)\s*\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S])*\})*\}|\\(?!(?:text[a-z]*|[mh]box)\s*\{)|[^\\$\n])+?)\$/g, s = String(label); let last = 0, m;
    while ((m = re.exec(s))) { if (m.index > last) out.push({ text: s.slice(last, m.index) }); out.push({ tex: m[1] || m[2] }); last = m.index + m[0].length; }
    if (last < s.length) out.push({ text: s.slice(last) });
    return out;
  }

  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  function tex(el, source, displayMode) { try { window.katex.render(source, el, { ...KX, displayMode, macros: { ...TEXTS } }); } catch (_) { el.textContent = source; } return el; }
  function row(r) {
    const box = mk('div', 'r'), line = mk('div', 'ex');
    if (r.label) { const l = mk('div', 'lb'); l.append(...parts(r.label).map(p => (p.tex ? tex(mk('span'), p.tex, false) : p.text))); box.appendChild(l); }
    if (r.latex) { const t = tex(mk('div', 'tx'), r.latex, true); t.setAttribute('role', 'math'); t.setAttribute('aria-label', r.text); line.appendChild(t); } else line.appendChild(mk('div', 'words', r.text));
    if (r.numeric) line.appendChild(mk('span', 'nu', '≈ ' + r.numeric));
    box.appendChild(line); return box;
  }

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
    const first = source.replace(/\s+$/, ''); let busy = false, shown = null;
    const box = mk('div', 'mx'), res = mk('div', 'res'), out = mk('pre', 'out'), err = mk('p', 'err'), bar = mk('div', 'bar'), by = mk('span', 'by'), area = mk('textarea');
    const btn = (text, fn) => { const b = mk('button', '', text); b.type = 'button'; b.addEventListener('click', fn); bar.appendChild(b); return b; };
    bar.appendChild(by);
    const reset = btn('Reset', () => { area.value = first; run(); }), go = btn('Run', () => run()), code = btn('Code', () => open(area.hidden));
    area.value = first; area.hidden = true; area.spellcheck = false; area.setAttribute('aria-label', 'SymPy code'); area.setAttribute('autocapitalize', 'off');
    box.append(res, out, err, bar, area); root.appendChild(box);

    function open(on) { area.hidden = !on; code.setAttribute('aria-expanded', String(on)); draw(); if (on) { area.focus({ preventScroll: true }); see(bar.offsetTop - 8); } }
    function see(top) { setTimeout(() => { document.documentElement.scrollTop = top; }, 80); }   // a tall frame scrolls inside, once it has its new height
    function draw() {
      const r = shown, any = !!(r && r.results && r.results.length), bad = r && r.error;
      code.textContent = area.hidden ? 'Code' : 'Hide code'; go.hidden = area.hidden; go.disabled = reset.disabled = busy; reset.hidden = area.hidden || area.value === first;
      res.classList.toggle('old', busy); res.hidden = !any; out.hidden = !(r && r.stdout); err.hidden = busy || !r || (!bad && (any || !!r.stdout));
      if (!err.hidden) err.textContent = bad ? (bad.line ? `Line ${bad.line}: ` : '') + bad.message : 'The code shows no result';
      by.textContent = busy ? 'Computing' : r && r.ok && any ? 'Computed by SymPy' : '';
    }
    async function run() {
      if (busy || !area.value.trim()) return;
      busy = true; draw(); const r = await ask(area.value); busy = false;
      shown = r || { ok: false, results: [], error: { message: 'The code could not be run' } };
      res.replaceChildren(...(shown.results || []).map(row)); out.textContent = shown.stdout || ''; draw(); see(0);
    }
    area.addEventListener('input', draw);
    area.addEventListener('keydown', e => {
      if (e.isComposing) return;
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); run(); }
      else if (e.key === 'Escape') { e.preventDefault(); open(false); code.focus(); }
      else if (e.key === 'Tab' && !e.shiftKey) { e.preventDefault(); area.setRangeText('    ', area.selectionStart, area.selectionEnd, 'end'); }
    });
    open(false); run();
  }
  window.MathWidget = { start, parts };
})();
