/* Markdown for the conversation: headings, lists, tables, code, LaTeX (the vendored KaTeX) and drawings.
 *
 *   const MD = AmadeusMd.create({ tex: (el, tex, display) => {}, lang: text => 'en' });
 *   MD.render(el, text, partial)   draws `text` into `el`; called again with more text it only redraws the blocks that
 *                                  changed. partial = more is coming: what is still open at the end is held back.
 *   AmadeusMd.plain(text)          the sentences only (the orb's subtitle)
 *   AmadeusMd.parse / inline / drawing   the pure parts, without a DOM (tests)
 *
 * Nothing from the text is ever parsed as HTML: every element is made with createElement and every word is a text node. A
 * ```svg block is read by the small reader below and built anew from a list of allowed elements and attributes, so
 * scripts, event handlers, styles, foreignObject, links, images and anything outside the page cannot get in.
 *
 * ```widget, ```widget-button and ```mermaid blocks go to opts.live(block, asCode, before) (widgets.js), which returns their
 * element; asCode(text, lang) = a code block, before = the text above. They are made once, when the closing fence is there
 * and nothing around them is still being written. Without opts.live they are shown as code.
 */
(() => {
  'use strict';
  const FENCE = /^(\s*)(`{3,}|~{3,})\s*([^`]*)$/, HEAD = /^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$/, HR = /^ {0,3}(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})$/;
  const ITEM = /^(\s*)([-*+]|\d{1,3}[.)])(\s+)(\S.*)$/, QUOTE = /^ {0,3}>\s?/, SVG = /^\s*<svg[\s>]/i;
  const DELIM = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;
  const isTable = (a, b) => a.includes('|') && b !== undefined && b.includes('|') && DELIM.test(b);
  const openMath = s => (/^\s*\\\[/.test(s) ? ['\\[', '\\]'] : /^\s*\$\$/.test(s) ? ['$$', '$$'] : null);
  const starts = (l, next) => HEAD.test(l) || FENCE.test(l) || HR.test(l) || ITEM.test(l) || QUOTE.test(l) || SVG.test(l) || !!openMath(l) || isTable(l, next);

  // ---- blocks: text -> [{t, ...}] ------------------------------------------------------------------------
  function parse(text, partial) {
    const out = blocks(String(text || '').replace(/\r\n?/g, '\n').replace(/\t/g, '    ').split('\n'), !!partial, 0);
    return out;
  }
  function blocks(L, partial, depth) {
    const out = []; let i = 0;
    const add = (b, from) => { b.src = L.slice(from, i).join('\n'); b.last = i >= L.length; out.push(b); };
    while (i < L.length) {
      const l = L[i], from = i; let m;
      if (!l.trim()) { i++; continue; }
      if ((m = FENCE.exec(l))) {
        const pad = m[1].length, end = new RegExp('^\\s*' + m[2][0] + '{' + m[2].length + ',}\\s*$'), body = []; let open = true;
        for (i++; i < L.length; i++) { if (end.test(L[i])) { open = false; i++; break; } body.push(L[i].slice(Math.min(pad, L[i].search(/\S|$/)))); }
        add({ t: 'code', lang: m[3].trim().split(/\s+/)[0].toLowerCase().slice(0, 20), info: m[3].trim(), text: body.join('\n'), open: open && partial, cut: open }, from); continue;
      }
      if (SVG.test(l)) {
        const body = []; let open = true;
        for (; i < L.length && open; i++) { body.push(L[i]); if (/<\/svg\s*>/i.test(L[i])) open = false; }
        add({ t: 'code', lang: 'svg', text: body.join('\n'), open: open && partial }, from); continue;
      }
      if ((m = HEAD.exec(l))) { i++; add({ t: 'h', n: m[1].length, text: m[2] }, from); continue; }
      if (HR.test(l)) { i++; add({ t: 'hr' }, from); continue; }
      const om = openMath(l);
      if (om) {
        const all = L.slice(i).join('\n'), a = all.indexOf(om[0]) + 2, b = all.indexOf(om[1], a);
        if (b > a) {
          i += all.slice(0, b).split('\n').length - 1;
          const rest = L[i].slice(L[i].indexOf(om[1], i === from ? L[i].indexOf(om[0]) + 2 : 0) + 2).trim();
          i++; add({ t: 'math', tex: all.slice(a, b).trim(), end: /^[.,;:\u3002\uff0c\uff1b]$/.test(rest) ? rest : '' }, from);
          if (rest && !/^[.,;:\u3002\uff0c\uff1b]$/.test(rest)) { L = L.slice(); L.splice(i, 0, rest); }
          continue;
        }
        if (partial && b < 0) { i = L.length; continue; }   // the formula is still being written
      }
      if (isTable(l, L[i + 1])) {
        const head = cells(l), align = cells(L[i + 1]).map(c => (/^:-+:$/.test(c) ? 'center' : /-:$/.test(c) ? 'right' : '')), rows = [];
        for (i += 2; i < L.length && L[i].includes('|') && L[i].trim(); i++) rows.push(cells(L[i]));
        add({ t: 'table', head, align, rows }, from); continue;
      }
      if (QUOTE.test(l) && depth < 6) {
        const body = []; for (; i < L.length && QUOTE.test(L[i]); i++) body.push(L[i].replace(QUOTE, ''));
        add({ t: 'q', c: blocks(body, partial && i >= L.length, depth + 1) }, from); continue;
      }
      if ((m = ITEM.exec(l)) && depth < 6) {
        const base = m[1].length, ord = /\d/.test(m[2]), items = [];
        while (i < L.length && (m = ITEM.exec(L[i])) && m[1].length <= base + 1 && m[1].length >= base - 1 && /\d/.test(m[2]) === ord && !HR.test(L[i])) {
          const inner = m[1].length + m[2].length + Math.min(m[3].length, 4), body = [m[4]];
          for (i++; i < L.length; i++) {
            const s = L[i], ind = s.search(/\S/);
            if (ind < 0) { const k = L.slice(i).findIndex(x => x.trim()); if (k < 0 || L[i + k].search(/\S/) <= base) break; body.push(''); continue; }
            if (ind > base) body.push(s.slice(Math.min(ind, inner)));
            else if (body[body.length - 1] && !starts(s, L[i + 1])) body.push(s); else break;   // a line of the item that is not indented
          }
          items.push(body); while (i < L.length && !L[i].trim()) i++;
        }
        const end = i >= L.length;
        add({ t: ord ? 'ol' : 'ul', from: ord ? parseInt(/\d+/.exec(l)[0], 10) : 1, items: items.map((b, k) => blocks(b, partial && end && k === items.length - 1, depth + 1)) }, from);
        continue;
      }
      const p = [l.trim()]; const hard = [/ {2,}$/.test(l)];
      for (i++; i < L.length && L[i].trim() && !starts(L[i], L[i + 1]); i++) { p.push(L[i].trim()); hard.push(/ {2,}$/.test(L[i])); }
      let t = p.map((x, k) => x + (hard[k] && k < p.length - 1 ? '  ' : '')).join('\n');
      if (partial && (i >= L.length || (i === L.length - 1 && !L[i]))) { t = closed(t); if (/^\|/.test(t) || /^(?:[-*+#>`~]+|\d{1,3}[.)]?)$/.test(t)) t = ''; }   // a table or list about to begin
      if (t) add({ t: 'p', text: t }, from);
    }
    return out;
  }
  function closed(t) {   // the end of a text still being written: an open formula is left out, an open ** or ` is dropped
    for (const [a, b] of [['\\(', '\\)'], ['\\[', '\\]'], ['$$', '$$']]) { const i = t.lastIndexOf(a); if (a === b ? t.split(a).length % 2 === 0 : i >= 0 && t.indexOf(b, i) < 0) t = t.slice(0, i); }
    if ((t.match(/`/g) || []).length % 2) t = t.replace(/`([^`]*)$/, '$1');
    if ((t.match(/\*\*/g) || []).length % 2) t = t.replace(/\*\*(?!.*\*\*)/s, '');
    return t.replace(/[\\*]+$/, '').trimEnd();
  }
  function cells(line) {   // a | inside `code` or \( \) does not divide
    const s = line.trim().replace(/^\|/, ''), out = ['']; let m; const rx = /\\\||`[^`]*`|\\\([\s\S]*?\\\)|\||[^|\\`]+|[\s\S]/g;
    while ((m = rx.exec(s))) { if (m[0] === '|') out.push(''); else out[out.length - 1] += m[0] === '\\|' ? '|' : m[0]; }
    if (out.length > 1 && !out[out.length - 1].trim()) out.pop();
    return out.map(c => c.trim());
  }

  function split(text) {   // a text whose lines count, and its tables: [string | {head, align, rows}]; for pages that set the words themselves
    const L = String(text || '').replace(/\r\n?/g, '\n').split('\n'), out = []; let words = [];
    const flush = () => { const s = words.join('\n').replace(/^\n+|\s+$/g, ''); if (s) out.push(s); words = []; };
    for (let i = 0; i < L.length; i++) {
      if (!isTable(L[i], L[i + 1])) { words.push(L[i]); continue; } flush();
      const t = blocks(L.slice(i), false, 0)[0]; out.push({ head: t.head, align: t.align, rows: t.rows }); i += 1 + t.rows.length;
    }
    flush(); return out;
  }

  // ---- inline: text -> [string | {t, ...}] ------------------------------------------------------------------
  const RX = [/(`+)([\s\S]*?[^`])\1(?!`)/, /\\\[([\s\S]+?)\\\]/, /(?<!\\)\$\$((?:[^\\$]|\\(?:text[a-z]*|[mh]box)\s*\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S])*\})*\})*\}|\\(?!(?:text[a-z]*|[mh]box)\s*\{)[\s\S])+?)\$\$/,
    /\\\(((?:[^\\]|\\(?:text[a-z]*|[mh]box)\s*\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S])*\})*\})*\}|\\(?!(?:text[a-z]*|[mh]box)\s*\{))+?)\\\)/,
    /(?<![\\$\w])\$(?=\S)((?:\\\$|\\(?:text[a-z]*|[mh]box)\s*\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S])*\})*\})*\}|\\(?!(?:text[a-z]*|[mh]box)\s*\{)|[^\\$\n]){1,400}?)(?<=[^\s\\])\$(?![\w$])/,   // these three as in app.js
    /\\([!-/:-@[-`{-~])/, /(!?)\[([^\]\n]*)\]\(\s*([^\s()]*(?:\([^\s()]*\)[^\s()]*)*)(?:\s+"[^"\n]*")?\s*\)/,
    /\*\*(?=\S)([\s\S]+?)(?<=\S)\*\*(?!\*)/, /(?<!\w)__(?=\S)([\s\S]+?)(?<=\S)__(?!\w)/, /~~(?=\S)([\s\S]+?)(?<=\S)~~/,
    /(?<![\w*])\*(?=[^\s*])([^*]+?)(?<=\S)\*(?![\w*])/, /(?<!\w)_(?=[^\s_])([^_]+?)(?<=\S)_(?!\w)/, /(?: {2,}|\\)\n|<br\s*\/?>/, /\n/];
  const CJK = /[\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]/, MATHY = /[\\^_={}<>+]/, WORDS = /^\s+(?=[\s\S]*[A-Za-z]{2})[A-Za-z\s,.;:'’-]+\s$/;   // WORDS: as in app.js, not a formula
  function inline(text, depth = 0) {
    const out = []; let rest = String(text), prev = '';
    const word = s => { if (!s) return; prev = s[s.length - 1]; if (typeof out[out.length - 1] === 'string') out[out.length - 1] += s; else out.push(s); };
    // the first match of any kind wins; on a tie the earlier kind (code before everything, formulas before marks)
    const next = RX.map(() => undefined);
    let base = 0;
    const full = rest;
    for (;;) {
      let best = null, kind = -1;
      for (let k = 0; k < RX.length; k++) {
        if (next[k] === null) continue;
        if (next[k] === undefined || next[k].index < base) { const g = new RegExp(RX[k].source, 'g'); g.lastIndex = base; next[k] = g.exec(full); }
        if (next[k] && (!best || next[k].index < best.index)) { best = next[k]; kind = k; }
      }
      if (!best) { word(full.slice(base)); return out; }
      word(full.slice(base, best.index));
      const m = best; let end = best.index + best[0].length;
      const sub = (t, s) => { if (depth > 5) word(s); else { out.push({ t, c: inline(s, depth + 1) }); prev = s[s.length - 1]; } };
      if (kind === 0) out.push({ t: 'code', text: m[2].replace(/\n/g, ' ').replace(/^ (.*[^ ].*) $/, '$1') });
      else if (kind === 2 && WORDS.test(m[1])) word(` ${m[1].trim()} `);
      else if (kind === 1 || kind === 2) out.push({ t: 'math', tex: m[1].trim(), disp: true });
      else if (kind === 3) out.push({ t: 'math', tex: m[1].trim() });
      else if (kind === 4) { const bare = m[1].replace(/\\\$/g, ''); if (MATHY.test(bare) || !/[A-Za-z]{3}|\d\s+[A-Za-z]{2}/.test(bare)) out.push({ t: 'math', tex: m[1].trim() }); else { word('$'); end = m.index + 1; } }
      else if (kind === 5) word(m[1]);
      else if (kind === 6) { if (m[1] || !/^https?:\/\//i.test(m[3])) word(m[2]); else out.push({ t: 'a', href: m[3], c: inline(m[2], depth + 1) }); }
      else if (kind < 12) sub(kind < 9 ? 'strong' : kind === 9 ? 's' : 'em', m[1]);
      else if (kind === 12) out.push({ t: 'br' });
      else if (!(CJK.test(prev) && CJK.test(full[end] || ''))) word(' ');
      if (kind !== 5 && kind !== 13 && typeof out[out.length - 1] !== 'string') prev = '';
      base = end;
    }
  }

  // ---- drawings: the source of an <svg> -> a tree of allowed things, or null ----------------------------------------
  const names = s => new Map(s.split(' ').map(x => [x.toLowerCase(), x]));
  const TAGS = names('svg g path line polyline polygon rect circle ellipse text tspan title desc defs marker linearGradient radialGradient stop clipPath pattern');
  const ATTRS = names('viewBox preserveAspectRatio x y x1 y1 x2 y2 cx cy r rx ry fx fy dx dy d points width height transform rotate id offset '
    + 'fill fill-opacity fill-rule stroke stroke-width stroke-opacity stroke-dasharray stroke-dashoffset stroke-linecap stroke-linejoin stroke-miterlimit opacity color '
    + 'stop-color stop-opacity font-family font-size font-weight font-style text-anchor dominant-baseline alignment-baseline baseline-shift letter-spacing textLength lengthAdjust '
    + 'marker-start marker-mid marker-end markerWidth markerHeight markerUnits refX refY orient gradientUnits gradientTransform spreadMethod clip-path clip-rule clipPathUnits '
    + 'patternUnits patternContentUnits patternTransform vector-effect paint-order');
  const ENT = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00a0', minus: '\u2212', times: '\u00d7', rarr: '\u2192', larr: '\u2190', middot: '\u00b7', deg: '\u00b0' };
  const decode = s => s.replace(/&(?:#(\d{1,7})|#x([0-9a-f]{1,6})|(\w+));/gi, (all, d, x, n) => {
    if (n) return Object.prototype.hasOwnProperty.call(ENT, n) ? ENT[n] : all;
    const c = d ? parseInt(d, 10) : parseInt(x, 16); return c > 0 && c <= 0x10ffff ? String.fromCodePoint(c) : ''; });
  const TOKEN = /<!--[\s\S]*?(?:-->|$)|<[?!][^>]*>|<\/\s*([\w:-]+)[^>]*>|<([A-Za-z][\w:-]*)((?:"[^"]*"|'[^']*'|[^<>"'])*)>|([^<]+)|</g;
  let made = 0;
  function attrs(raw, uid) {
    const out = {}; let m; const rx = /([A-Za-z_][\w:.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))/g;
    const put = (k, v) => {
      const name = ATTRS.get(k.toLowerCase()); if (!name) return;
      v = decode(v).trim(); if (!v || v.length > 20000) return;
      if (name === 'id') { v = v.replace(/[^\w-]/g, ''); if (v) out.id = uid + v; return; }
      const local = /^url\(\s*["']?#([\w-]+)["']?\s*\)$/i.exec(v);
      if (local) { out[name] = `url(#${uid}${local[1]})`; return; }
      if (/url|[\\<>{};@]|script|expression|\/\/|:/i.test(v)) return;
      out[name] = v;
    };
    while ((m = rx.exec(raw))) {
      const k = m[1], v = m[2] ?? m[3] ?? m[4] ?? '';
      if (k.toLowerCase() === 'style') { for (const d of decode(v).split(';')) { const i = d.indexOf(':'); if (i > 0) put(d.slice(0, i).trim(), d.slice(i + 1).replace(/!important/i, '')); } } else put(k, v);
    }
    return out;
  }
  function drawing(src) {
    const s = String(src || ''), at = s.search(/<svg[\s>]/i); if (at < 0 || s.length > 60000) return null;
    const uid = `dg${++made}-`, stack = []; let root = null, n = 0, m; TOKEN.lastIndex = at;
    while ((m = TOKEN.exec(s)) && n < 4000) {
      const top = stack[stack.length - 1];
      if (m[1]) {
        const name = m[1].toLowerCase(), i = stack.map(x => x.name).lastIndexOf(name); if (i >= 0) stack.length = i;
        if (root && !stack.length) break;
      } else if (m[2]) {
        const name = m[2].toLowerCase(), ok = TAGS.has(name) && !(root && name === 'svg') && !(top && top.off);
        const node = { name, t: TAGS.get(name), a: ok ? attrs(m[3], uid) : {}, c: [], off: !ok }; n++;
        if (ok) { if (top) top.c.push(node); else if (!root) root = node; }
        if (!/\/\s*$/.test(m[3])) stack.push(node);
      } else if (m[4] && top && !top.off && /^(?:text|tspan|title|desc)$/.test(top.name)) top.c.push(decode(m[4]).replace(/\s+/g, ' '));
    }
    if (!root || root.t !== 'svg' || !root.c.length) return null;
    const box = (root.a.viewBox || '').split(/[\s,]+/).map(Number);
    if (box.length !== 4 || box.some(x => !Number.isFinite(x)) || box[2] <= 0 || box[3] <= 0) {
      const w = parseFloat(root.a.width), h = parseFloat(root.a.height); if (!(w > 0 && h > 0)) return null;
      root.a.viewBox = `0 0 ${w} ${h}`; root.w = w;
    } else root.w = box[2];
    delete root.a.width; delete root.a.height; delete root.a.x; delete root.a.y;
    return root;
  }

  // ---- the sentences only -----------------------------------------------------------------------------------
  const words = a => a.map(x => (typeof x === 'string' ? x : x.t === 'br' ? ' ' : x.t === 'math' ? x.tex : x.text !== undefined ? x.text : words(x.c || []))).join('');
  function plain(text) {
    const line = b => (b.t === 'p' || b.t === 'h' ? words(inline(b.text)) : b.t === 'q' ? b.c.map(line).join('\n') : b.items ? b.items.map(i => i.map(line).join('\n')).join('\n') : '');
    return parse(text, false).map(line).filter(Boolean).join('\n');
  }

  // ---- the page ---------------------------------------------------------------------------------------------
  const NS = 'http://www.w3.org/2000/svg', LIVE = /^(?:widget|widget-button|mermaid)$/;
  const live = b => b.t === 'code' && LIVE.test(b.lang);
  function create(opts) {
    const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
    function put(el, text) {
      const fill = (to, list) => { for (const x of list) {
        if (typeof x === 'string') { to.appendChild(document.createTextNode(x)); continue; }
        if (x.t === 'math') { const s = mk('span', x.disp ? 'tex disp' : 'tex'); opts.tex(s, x.tex, !!x.disp); to.appendChild(s); continue; }
        const n = mk(x.t); if (x.t === 'code') n.textContent = x.text; else if (x.c) fill(n, x.c);
        if (x.t === 'a') { n.href = x.href; n.target = '_blank'; n.rel = 'noopener noreferrer'; }
        to.appendChild(n);
      } };
      fill(el, inline(text)); return el;
    }
    function svgNode(x) {
      if (typeof x === 'string') return document.createTextNode(x);
      const n = document.createElementNS(NS, x.t); for (const k in x.a) n.setAttribute(k, x.a[k]);
      for (const c of x.c) n.appendChild(svgNode(c)); return n;
    }
    function codeBox(b) {
      const box = mk('div', 'code'), pre = mk('pre'), bar = mk('div', 'cb'), copy = mk('button', 'cp', 'Copy'); copy.type = 'button';
      copy.addEventListener('click', async () => {
        let ok = true; try { await navigator.clipboard.writeText(b.text); } catch (_) { ok = false; }
        copy.textContent = ok ? 'Copied' : 'Copy failed'; setTimeout(() => { copy.textContent = 'Copy'; }, 1200);
      });
      bar.appendChild(mk('span', '', b.lang)); bar.appendChild(copy); pre.appendChild(mk('code', '', b.text)); box.appendChild(bar); box.appendChild(pre); return box;
    }
    function build(b, before, hold) {   // hold: it stands in a list or quote that is still being written
      if (opts.live && live(b)) {
        const button = b.lang === 'widget-button';
        if (b.open || (hold && !b.cut)) return mk('div', button ? '' : 'dia wait');
        if (b.cut) return button ? mk('div') : codeBox(b);     // the answer broke off in it
        return opts.live(b, (text, lang) => codeBox({ text, lang }), before);
      }
      if (b.t === 'p') return put(mk('p'), b.text);
      if (b.t === 'h') return put(mk('h' + Math.min(4, Math.max(2, b.n))), b.text);
      if (b.t === 'hr') return mk('hr');
      if (b.t === 'q') { const q = mk('blockquote'); for (const c of b.c) q.appendChild(build(c, before, hold)); return q; }
      if (b.t === 'math') { const d = mk('div', 'tex disp'); opts.tex(d, b.tex + (b.end ? `\\text{${b.end}}` : ''), true); return d; }
      if (b.t === 'table') {
        const wrap = mk('div', 'tb-w'), t = mk('table'), row = (r, tag) => { const tr = mk('tr'); b.head.forEach((_, i) => { const c = put(mk(tag), r[i] || ''); if (b.align[i]) c.style.textAlign = b.align[i]; tr.appendChild(c); }); return tr; };
        const th = mk('thead'), tb = mk('tbody'); th.appendChild(row(b.head, 'th')); for (const r of b.rows) tb.appendChild(row(r, 'td'));
        t.appendChild(th); t.appendChild(tb); wrap.appendChild(t); return wrap;
      }
      if (b.t === 'code') {
        if (b.lang !== 'svg') return codeBox(b);
        if (b.open) return mk('div', 'dia wait');            // still being drawn
        const tree = drawing(b.text); if (!tree) return codeBox(b);
        const box = mk('div', 'dia'), s = svgNode(tree); s.setAttribute('class', 'dg'); s.setAttribute('role', 'img'); s.style.width = Math.min(640, Math.round(tree.w)) + 'px'; box.appendChild(s); return box;
      }
      const list = mk(b.t); if (b.t === 'ol' && b.from !== 1) list.start = b.from;
      for (const it of b.items) {
        const li = mk('li'); it.forEach((c, i) => { if (i === 0 && c.t === 'p') { put(li, c.text); return; } li.appendChild(build(c, before, hold)); }); list.appendChild(li);
      }
      return list;
    }
    function render(el, text, partial) {
      const now = parse(text, partial), old = el._md || (el.textContent = '', []), keep = [];
      if (!el.classList.contains('md')) el.classList.add('md');
      now.forEach((b, i) => {
        const grows = partial && b.last && !(live(b) && !b.cut);   // the last block changes as it grows; a widget that is closed does not
        const key = b.src + (grows ? '\u0001' : ''), o = old[i];
        if (o && o.key === key) { keep.push(o); return; }
        const node = build(b, () => now.slice(0, i).filter(x => !live(x)).map(x => x.src).join('\n\n'), grows); if (o) el.replaceChild(node, o.node); else el.appendChild(node); keep.push({ key, node });
      });
      for (const o of old.slice(now.length)) el.removeChild(o.node);
      el._md = keep; const tag = opts.lang ? opts.lang(plain(text)) : ''; if (el.lang !== tag) el.lang = tag;
    }
    return { render };
  }
  window.AmadeusMd = { create, parse, split, inline, drawing, plain };
})();
