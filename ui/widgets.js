/* The parts of an answer one can use: ```widget (a sealed frame), ```widget-button (made on a click) and ```mermaid.
 *
 *   const live = AmadeusWidgets.create({ make: body => Promise<{ ok, widget }> });     make = POST /api/widget
 *     ... trace: body => Promise<{ ok, steps, error }>                                     trace = POST /api/teaching/trace
 *     ... math: body => Promise<{ ok, results, error }>                                    math = POST /api/teaching/math
 *   AmadeusMd.create({ ..., live });      live(block, asCode, before) -> the element
 *   AmadeusWidgets.libs / button / block  the pure parts (tests)
 *
 * A widget's code never runs in this page. It goes to ui/widget.html in an <iframe sandbox="allow-scripts">: no origin, no
 * network, and all that comes back is its height or that it failed. The libraries it needs are read here once, when the first
 * widget asks for them, and handed over as text. Mermaid is loaded with the first diagram. Nothing comes from the network.
 *
 * ```widget pytrace and ```widget math hold a Python program: the same frame gets the stepper (pytrace.js) or the SymPy results
 * (math_widget.js, with the page's KaTeX), and only such a frame may ask this page to run code, which the core does in a sandbox of
 * its own (core/teaching/py_tracer.py, math_solver.py).
 *
 * ui/vendor, unchanged npm builds: jsxgraph 1.14.4 (distrib/jsxgraphcore.js, jsxgraph.css; MIT or LGPL-3.0-or-later),
 * matter-js 0.20.0 (build/matter.min.js; MIT), plotly.js-dist-min 4.4.0 (plotly.min.js; MIT; the one change: the Chinese
 * characters in two regular expressions of its lunar calendar are written as \u escapes).
 */
(() => {
  'use strict';
  const FILES = {
    d3: ['d3.min.js'], three: ['three.min.js', 'OrbitControls.global.js'], anime: ['anime.min.js'],
    jsxgraph: ['jsxgraph.css', 'jsxgraphcore.js'], matter: ['matter.min.js'], plotly: ['plotly.min.js'],
  };
  const USES = { d3: /\bd3\s*\./, three: /\bTHREE\s*\./, anime: /\banime\s*[.(]/, jsxgraph: /\bJXG\s*\./, matter: /\bMatter\.\w|=\s*Matter\b/, plotly: /\bPlotly\s*\./ };
  const MIN = 160, MAX = 560, START_MS = 10000, RELOADS = 3;

  // ---- the pure parts -----------------------------------------------------------------------------------------
  function libs(info, code) {   // named after ```widget, or simply used
    const named = String(info || '').toLowerCase().split(/[^a-z0-9]+/);
    return Object.keys(FILES).filter(k => named.includes(k) || USES[k].test(code));
  }
  // blocks whose program the core runs: what draws them, and which of create's functions has it run
  const PROGRAMS = {
    pytrace: { files: ['pytrace.js'], start: 'PyTrace.start', run: 'trace' },
    math: { files: ['katex/katex.min.css', 'katex/katex.min.js', 'math_widget.js'], start: 'MathWidget.start', run: 'math' },
  };
  function program(info, code) {   // -> one of PROGRAMS, or null for an ordinary widget
    const named = String(info || '').toLowerCase().split(/[^a-z0-9]+/);
    return named.includes('pytrace') ? PROGRAMS.pytrace : named.includes('math') && !/^\s*</.test(code) ? PROGRAMS.math : null;
  }
  const starter = (p, code) => '<div id="pt"></div><script>' + p.start + '(document.getElementById("pt"), ' + JSON.stringify(code).replace(/</g, '\\u003c') + ')</script>';
  function faces(css) {   // KaTeX's style sheet names its fonts by address, and a frame can load nothing: they are sent along instead
    const out = [], of = (rule, name) => ((new RegExp(name + ':\\s*"?([^;"}]+)').exec(rule) || [])[1] || '').trim();
    const rest = css.replace(/@font-face\s*\{[^}]*\}/g, rule => {
      const file = /url\(["']?([^"')]+\.woff2)/.exec(rule); if (file) out.push({ family: of(rule, 'font-family'), style: of(rule, 'font-style'), weight: of(rule, 'font-weight'), file: 'katex/' + file[1] });
      return '';
    });
    return { css: rest, faces: out };
  }
  function button(text) {   // {"label", "spec"}, also with the slips models make; null = no button
    const s = String(text).trim(), tries = [s, s.replace(/\\(?!["\\/bfnrtu])/g, '\\\\').replace(/\s*\n\s*/g, ' ').replace(/,\s*}$/, '}')];
    for (const t of tries) {
      let d; try { d = JSON.parse(t); } catch (_) { continue; }
      if (!d || typeof d.label !== 'string' || !d.label.trim()) return null;
      const spec = typeof d.spec === 'string' ? d.spec : d.spec ? JSON.stringify(d.spec) : '';
      return { label: d.label.trim().slice(0, 160), spec: spec.trim() || d.label.trim() };
    }
    return null;
  }
  function block(text) {   // "```widget d3\n...\n```" -> { info, text }
    const m = /^\s*```widget\b([^\n`]*)\n([\s\S]*?)\n?```\s*$/.exec(String(text || '')); return m && m[2].trim() ? { info: m[1].trim(), text: m[2] } : null;
  }

  // ---- the page --------------------------------------------------------------------------------------------------
  // md.js keeps the element it was given, so whatever happens later happens inside that element
  const once = new Map();
  function load(key, get) {   // kept when it worked, tried again when it did not
    if (!once.has(key)) once.set(key, get().catch(e => { once.delete(key); throw e; }));
    return once.get(key);
  }
  const read = (url, as) => load(url, async () => { const r = await fetch(url); if (!r.ok) throw new Error(url); return r[as](); });
  const mk = (tag, cls) => { const n = document.createElement(tag); if (cls) n.className = cls; return n; };
  function theme() {
    const css = getComputedStyle(document.documentElement), out = {};
    for (const [k, own] of [['paper', '--paper'], ['ink', '--ink'], ['accent', '--live'], ['muted', '--gray'], ['line', '--line']]) out[k] = css.getPropertyValue(own).trim();
    return out;
  }

  function frame(info, code, asCode, opts) {
    const py = program(info, code), run = py && opts[py.run];
    const box = mk('div', 'wg'), f = mk('iframe'); let timer = 0, loads = 0, over = false;
    const end = () => { if (over) return; over = true; clearTimeout(timer); window.removeEventListener('message', hear); };
    const fail = why => { if (over) return; end(); console.info('widget: shown as code:', why); box.className = ''; box.replaceChildren(asCode(code, py ? 'python' : 'html')); };
    async function hello() {
      if (++loads > RELOADS) { fail('it keeps loading again'); return; }
      clearTimeout(timer); timer = setTimeout(() => fail('it did not start'), START_MS);
      try {
        const files = py ? py.files : libs(info, code).flatMap(k => FILES[k]), font = await read('fonts/plex-sans-subset.woff2', 'arrayBuffer').catch(() => null);
        const text = await Promise.all(files.map(n => read(py ? n : 'vendor/' + n, 'text')));
        const css = text.filter((_t, i) => files[i].endsWith('.css')), sent = {};
        if (py && css.length) {
          const got = css.map(faces); css.splice(0, css.length, ...got.map(g => g.css));
          sent.faces = (await Promise.all(got.flatMap(g => g.faces).map(async x => ({ ...x, data: await read(x.file, 'arrayBuffer').catch(() => null) })))).filter(x => x.data);
        }
        const said = f.closest && f.closest('[lang]');   // the language of the answer picks the Chinese or Japanese glyphs
        if (!over && f.contentWindow) f.contentWindow.postMessage({ code: py ? starter(py, code) : code, libs: text.filter((_t, i) => !files[i].endsWith('.css')), css, font, ...sent, theme: theme(), lang: said ? said.lang : '' }, '*');   // it has no origin to name
      } catch (e) { fail(e.message); }
    }
    async function answer({ id, code: text }) {
      let result = null; try { result = await run({ code: text }); } catch (_) { /* the frame says so */ }
      if (!over && f.contentWindow) f.contentWindow.postMessage({ w: 'trace', id, result }, '*');
    }
    function hear(e) {
      if (!f.contentWindow || e.source !== f.contentWindow || !e.data) { if (loads && !f.isConnected) end(); return; }
      const d = e.data;
      if (d.w === 'hello') hello();
      else if (d.w === 'ready') { clearTimeout(timer); box.classList.add('on'); }
      else if (d.w === 'size' && Number.isFinite(d.h)) f.style.height = Math.min(MAX, Math.max(MIN, Math.ceil(d.h))) + 'px';
      else if (d.w === 'used') box.dispatchEvent(new Event('pointerdown', { bubbles: true }));   // the chat stops following
      else if (d.w === 'error') fail(d.why);
      else if (d.w === 'trace' && run && typeof d.code === 'string') answer(d);
    }
    window.addEventListener('message', hear);
    f.setAttribute('sandbox', 'allow-scripts'); f.setAttribute('loading', 'lazy'); f.setAttribute('referrerpolicy', 'no-referrer');
    f.title = 'Interactive figure'; f.style.height = MIN + 'px'; f.src = 'widget.html';
    box.appendChild(f); return box;
  }

  const NS = 'http://www.w3.org/2000/svg';
  const ICONS = { play: 'M4 2.5v9l7.5-4.5z', again: 'M11.5 7A4.5 4.5 0 1 1 10 3.7M10.2 1.4v2.6H7.6' };
  function icon(name) {
    const s = document.createElementNS(NS, 'svg'), p = document.createElementNS(NS, 'path');
    s.setAttribute('viewBox', '0 0 14 14'); s.setAttribute('class', name); s.setAttribute('aria-hidden', 'true'); p.setAttribute('d', ICONS[name]); s.appendChild(p); return s;
  }
  function ask(text, asCode, before, opts) {
    const d = button(text), box = mk('div', 'wgb'); if (!d) return box;
    const b = mk('button'), words = mk('span'); b.type = 'button'; words.textContent = d.label; b.append(icon('play'), words); box.appendChild(b);
    b.addEventListener('click', async () => {
      if (b.disabled) return;
      b.disabled = true; b.className = 'busy'; b.setAttribute('aria-busy', 'true'); b.replaceChild(icon('play'), b.firstChild);
      let got = null;
      try { const r = await opts.make({ label: d.label, spec: d.spec, context: before().slice(-5000) }); got = r && r.ok ? block(r.widget) : null; } catch (_) { /* below */ }
      if (got) { box.className = ''; box.replaceChildren(frame(got.info, got.text, asCode, opts)); return; }
      b.disabled = false; b.className = 'fail'; b.removeAttribute('aria-busy'); b.title = 'That did not work. Click to try again.'; b.replaceChild(icon('again'), b.firstChild);
    });
    return box;
  }

  const mermaid = () => load('mermaid', () => new Promise((ok, no) => {
    const s = mk('script'); s.src = 'vendor/mermaid.min.js'; s.onerror = () => { s.remove(); no(new Error('mermaid')); };
    s.onload = () => {
      const c = theme(), card = getComputedStyle(document.documentElement).getPropertyValue('--card').trim() || c.paper;
      const face = getComputedStyle(document.body).fontFamily;
      window.mermaid.initialize({
        startOnLoad: false, securityLevel: 'strict', suppressErrorRendering: true, theme: 'base', fontFamily: face, htmlLabels: false,
        secure: ['secure', 'securityLevel', 'startOnLoad', 'maxTextSize', 'suppressErrorRendering', 'maxEdges', 'theme', 'themeCSS', 'themeVariables', 'fontFamily', 'htmlLabels', 'look'],
        flowchart: { htmlLabels: false, useMaxWidth: true, curve: 'basis' }, sequence: { useMaxWidth: true }, state: { useMaxWidth: true },
        themeVariables: {
          fontFamily: face, fontSize: '14px', background: c.paper, primaryColor: card, primaryTextColor: c.ink, primaryBorderColor: c.ink,
          secondaryColor: c.paper, secondaryTextColor: c.ink, secondaryBorderColor: c.line, tertiaryColor: c.paper, tertiaryTextColor: c.ink, tertiaryBorderColor: c.line,
          lineColor: c.muted, textColor: c.ink, mainBkg: card, nodeBorder: c.ink, clusterBkg: c.paper, clusterBorder: c.line, edgeLabelBackground: c.paper, titleColor: c.ink,
          actorBkg: card, actorBorder: c.ink, actorTextColor: c.ink, actorLineColor: c.line, signalColor: c.ink, signalTextColor: c.ink, activationBkgColor: c.line, activationBorderColor: c.muted,
          labelBoxBkgColor: card, labelBoxBorderColor: c.line, noteBkgColor: c.paper, noteBorderColor: c.accent, noteTextColor: c.ink,
          pie1: c.accent, pie2: c.muted, pie3: c.line, pie4: c.ink,
        },
      });
      ok(window.mermaid);
    };
    document.head.appendChild(s);
  }));
  let drawn = 0;
  function diagram(text, asCode) {
    const box = mk('div', 'dia wait'), id = `mm${++drawn}`;
    mermaid().then(m => m.render(id, text)).then(({ svg }) => {
      const s = new DOMParser().parseFromString(svg, 'text/html').querySelector('svg'); if (!s) throw new Error('no drawing');
      s.classList.add('dg', 'mm'); s.setAttribute('role', 'img'); box.className = 'dia'; box.appendChild(document.importNode(s, true));
    }).catch(e => {
      for (const n of [id, 'd' + id]) { const x = document.getElementById(n); if (x) x.remove(); }
      console.info('mermaid: shown as code:', String(e && e.message).slice(0, 200)); box.className = ''; box.replaceChildren(asCode(text, 'mermaid'));
    });
    return box;
  }

  function create(opts) {
    return (b, asCode, before) => (b.lang === 'mermaid' ? diagram(b.text, asCode) : b.lang === 'widget' ? frame(b.info, b.text, asCode, opts) : ask(b.text, asCode, before, opts));
  }
  window.AmadeusWidgets = { create, libs, button, block, faces };
})();
