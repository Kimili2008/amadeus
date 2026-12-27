/* Curriculum: "I want to learn ___". Loaded by app.js when its tab is opened for the first time, with curriculum.css and
 * curriculum_map.js. The API is core/curriculum/service.py. The list has three levels, one at a time: the directory, a topic, its
 * problem set. The map has the topic beside it. The topic on show is the same in both. Values from the network are set with textContent, never as HTML; a link is made
 * only for an http(s) address.
 */
(() => {
  'use strict';

  // ---- the plain notation of the exercises (S_n^2, 10^6, E[X1 | S]) as TeX for KaTeX ------------------------------------
  const GREEK = /^(?:alpha|beta|gamma|delta|epsilon|theta|kappa|lambda|mu|nu|rho|sigma|tau|phi|chi|psi|omega|pi|Gamma|Delta|Theta|Lambda|Sigma|Phi|Psi|Omega)$/;
  const FUNC = /^(?:exp|ln|log|sin|cos|tan|max|min|sqrt|Var|Cov|Corr)$/, NATIVE = /^(?:exp|ln|log|sin|cos|tan|max|min)$/;
  const PART = /\d+(?:\.\d+)?|[A-Za-z]+\d*|>=|<=|!=|==|\s+|[\s\S]/g, SIGN = /^(?:[-=+*/<>|]|>=|<=|!=|==)$/;
  function balanced(s) {
    const open = []; for (const c of s) { if ('([{'.includes(c)) open.push(c); else if (')]}'.includes(c) && open.pop() !== '([{'[')]}'.indexOf(c)]) return false; }
    return !open.length;
  }
  function isMath(w) {   // a word that can stand in a formula
    if (!w) return false; if (SIGN.test(w)) return true; const p = w.match(PART);
    return p.every((x, i) => {
      if (/^\d/.test(x) || /^(?:[-()[\]{}^_+*/=<>|,%]|>=|<=|!=|==)$/.test(x)) return true;
      if (!/^[A-Za-z]/.test(x)) return false;
      return p[i - 1] === '_' || (p[i - 1] === '{' && /[\^_]/.test(p[i - 2] || '') && x.length < 4) || /^[A-Za-z]\d*$/.test(x) || GREEK.test(x) || /^d(?:[A-Z]|[txyzs])$/.test(x) || (FUNC.test(x) && p[i + 1] === '(');
    });
  }
  const isFormula = s => /[\^_=<>]/.test(s) && /[A-Za-z\d]/.test(s) || /(?:^|[^A-Za-z])(?:[A-Z]\[|(?:exp|ln|log|max|min|sqrt|Var|Cov|Corr|Phi)\()/.test(s) || /(?:^|[^A-Za-z\d])[A-Za-z]\d+(?![A-Za-z\d])/.test(s);
  function toTex(s) {
    const p = s.match(PART) || []; let out = '';
    const close = i => { let n = 0; for (let j = i; j < p.length; j++) { if (p[j] === '(') n++; if (p[j] === ')' && !--n) return j; } return -1; };
    for (let i = 0; i < p.length; i++) {
      const x = p[i], raised = p[i - 1] === '^' || p[i - 1] === '_';
      if (x === 'sqrt' && close(i + 1) > 0) { const j = close(i + 1); out += `\\sqrt{${toTex(p.slice(i + 2, j).join(''))}}`; i = j; continue; }
      if (/^\s+$/.test(x)) { out += /[A-Za-z\d)\]}]/.test((p[i - 1] || '').slice(-1)) && /[A-Za-z\d(]/.test((p[i + 1] || '')[0] || '') ? '\\, ' : ' '; continue; }
      const m = /^([A-Za-z]+)(\d*)$/.exec(x); let t = x;
      if (m) t = (GREEK.test(m[1]) ? `\\${m[1]} ` : NATIVE.test(m[1]) ? `\\${m[1]}` : FUNC.test(m[1]) ? `\\operatorname{${m[1]}}` : raised && m[1].length > 1 ? `\\text{${m[1]}}` : m[1]) + (m[2] ? `_{${m[2]}}` : '');
      else t = { '*': '\\cdot ', '>=': '\\ge ', '<=': '\\le ', '!=': '\\ne ', '==': '=', '|': '\\mid ', '%': '\\%' }[x] || x;
      out += raised && t.length > 1 ? `{${t}}` : t;
    }
    return out;
  }
  function mathParts(text) {   // -> [string | {tex, src}]
    const words = String(text).split(/(\s+)/), out = [], say = s => { if (!s) return; if (typeof out[out.length - 1] === 'string') out[out.length - 1] += s; else out.push(s); };
    const end = w => /^(.*?)([,.;:?!]*)$/.exec(w);   // what follows a formula at the end of a sentence
    for (let i = 0; i < words.length; i++) {
      if (i % 2 || !isMath(end(words[i])[1]) || !words[i]) { say(words[i]); continue; }
      let last = i, depth = 0;   // the longest run of such words; a comma ends it unless a bracket is open
      for (let j = i; j < words.length; j += 2) {
        const [, w, stop] = end(words[j]); if (!w || !isMath(w)) break; last = j;
        for (const c of w) depth += '([{'.includes(c) ? 1 : ')]}'.includes(c) ? -1 : 0; if (stop && (stop !== ',' || depth <= 0)) break;
      }
      let made = false;
      for (let j = last; j >= i && !made; j -= 2) {
        const first = words[i], tail = end(words[j]); if (SIGN.test(first) || SIGN.test(tail[1])) continue;
        if (j > i && (/^[aAI]$/.test(first) && !SIGN.test(words[i + 2]) || /^[aAI]$/.test(tail[1]) && !SIGN.test(words[j - 2]))) continue;
        let s = words.slice(i, j).join('') + tail[1], before = '', after = tail[2];
        if (!balanced(s) && s[0] === '(' && balanced(s.slice(1))) { before = '('; s = s.slice(1); }
        if (!balanced(s) && s.endsWith(')') && balanced(s.slice(0, -1))) { after = ')' + after; s = s.slice(0, -1); }
        if (!balanced(s) || !isFormula(s) || /[\^_]$/.test(s)) continue;
        say(before); out.push({ tex: toTex(s), src: s }); say(after); i = j; made = true;
      }
      if (!made) say(words[i]);
    }
    return out;
  }

  // ---- small helpers -------------------------------------------------------------------------------------------
  function safeUrl(u) { try { const x = new URL(String(u)); return x.protocol === 'https:' || x.protocol === 'http:' ? x.href : null; } catch (_) { return null; } }
  const feynman = (t, subject) => `I want to explain ${t.title} (part of ${subject}) back to you, the Feynman way, to test my understanding. `
    + 'Do not teach it first: ask me to begin, then listen. After my explanation, go through it rigorously: point out every gap, vague step and misconception, '
    + 'explain what is wrong and why, and ask me to repair the weakest part.';
  const PROBLEMS = () => typeof window !== 'undefined' && window.AnagnoProblems || typeof require === 'function' && require('./curriculum_problems.js');   // the files load in any order
  const problemLines = t => (t.problems && t.problems.length ? PROBLEMS().lines(t) : t.practice_prompts.map((x, i) => `${i + 1}. ${x}`));   // the real ones; without them the exercises
  function oneProblem(t, id) {   // the words that open a single problem
    const i = (t.problems || []).findIndex(p => p.id === id), x = i < 0 && (t.practice || []).find(p => p.id === id); return i < 0 ? (x ? x.text : '') : problemLines(t)[i].replace(/^\d+\. /, '');
  }
  const TASKS = [  // in the order of the learning loop. kind, name, drawing, what the button of an unopened one says, the words that open it in the chat (the core grades the answers)
    ['feynman', 'Teach back', 'M1.2 2h11.6v7.6H6.4l-2.8 2.6V9.6H1.2z', 'Start', feynman],
    ['problem_set', 'Problem set', 'M1.2 3.9l1.3 1.3 2.3-2.6M1.2 9.7l1.3 1.3 2.3-2.6M7.4 4h5.4M7.4 9.8h5.4', 'Submit solution',
      (t, subject, id) => id ? `Mark one problem of ${t.title} (part of ${subject}):\n${oneProblem(t, id)}\nDo not solve it. I will write my solution here; check the result and the reasoning rigorously.` : `I am working on the problem set of ${t.title} (part of ${subject}):\n${problemLines(t).join('\n')}\nDo not solve them. I will write my solutions here; check each one rigorously, the result and the reasoning.`],
    ['tutorial', 'Tutorial', 'M1.2 2.2h11.6v7.2H1.2zM7 9.4v3M4.4 12.4h5.2', 'Start',
      (t, subject) => `${t.teach_prompt || `Teach me ${t.title} (part of ${subject}).`} Make it an interactive one-to-one tutorial: find out first what I understand, start from what went wrong in my earlier work if there is any, ask one question at a time, go from easier to harder, and end with a demanding checkpoint question.`],
  ];
  const launch = (kind, t, subject, id) => TASKS.find(x => x[0] === kind)[4](t, subject, id);   // id: one problem of the set
  const taskOf = (t, kind) => (t.tasks && t.tasks[kind]) || { status: 'todo', credits: 0 };   // a core from before the tasks sends none
  const credits = topics => topics.reduce((n, t) => n + TASKS.reduce((m, [kind]) => m + (taskOf(t, kind).credits || 0), 0), 0);
  const KINDS = new Map([   // kind -> name, 14 x 14 line drawing
    ['textbook', ['Textbook', 'M7 3.4C5.6 2.3 3.6 2 1.3 2.2v8.6c2.3-.2 4.3.1 5.7 1.2 1.4-1.1 3.4-1.4 5.7-1.2V2.2C10.4 2 8.4 2.3 7 3.4zV12']],
    ['course', ['Course', 'M7 2.6 1 5.4l6 2.8 6-2.8zM3.4 6.7v3.1c1.8 1.9 5.4 1.9 7.2 0V6.7M13 5.4v3.4']],
    ['video', ['Video', 'M2.5 2.5h9a1 1 0 0 1 1 1v7a1 1 0 0 1-1 1h-9a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1zM5.8 5.1v3.8L9 7z']],
    ['paper', ['Paper', 'M2.8 1.2h5.4l3 3v8.6H2.8zM8 1.4v3h3M5 7.4h4M5 10h4']],
    ['article', ['Website', 'M7 1.2a5.8 5.8 0 1 0 0 11.6A5.8 5.8 0 1 0 7 1.2zM1.2 7h11.6M7 1.2c3 3.3 3 8.3 0 11.6M7 1.2c-3 3.3-3 8.3 0 11.6']],
    ['problem_set', ['Problem set', 'M1.2 3.9l1.3 1.3 2.3-2.6M1.2 9.7l1.3 1.3 2.3-2.6M7.4 4h5.4M7.4 9.8h5.4']],
    ['file', ['File', 'M2.8 1.2h5.4l3 3v8.6H2.8zM8 1.4v3h3']],
    ['note', ['Note', 'M1.5 3h11M1.5 7h11M1.5 11h6.5']],
  ]), CROSS = 'M3.5 3.5l7 7M10.5 3.5l-7 7', STAR = ['Core', 'M7 1.2l1.8 3.7 4 .6-2.9 2.8.7 4L7 10.4l-3.6 1.9.7-4L1.2 5.5l4-.6z'], SHOWN = 5;
  const kindOf = k => KINDS.get(k) || KINDS.get('article');   // a kind this page does not know is a page to read
  const STATES = [['todo', 'Todo'], ['learning', 'Learning'], ['done', 'Done']], GOALS = [['job', 'Job'], ['exam', 'Exam'], ['interview', 'Interview'], ['interest', 'Interest'], ['custom', 'Custom']], SCOPES = [['broad', 'Broad'], ['deep', 'Deep'], ['fast', 'Fast'], ['custom', 'Custom']];

  // what the user added: a file or note opens from the core, at its page; everything else must be a web address
  const mine = r => r.origin === 'user';
  function hrefOf(r, cid) {
    if (!mine(r) || !r.source_id || (r.kind !== 'file' && r.kind !== 'note')) return safeUrl(r.url);
    const page = /^pp?\. (\d+)/.exec(r.locator || ''); return `/api/curriculum/${encodeURIComponent(cid)}/sources/${encodeURIComponent(r.source_id)}/file` + (page ? `#page=${page[1]}` : '');
  }
  const FILES = ['.pdf', '.docx', '.txt', '.md'], MAX_MB = 20;
  const sizeOf = n => (n < 1e3 ? `${n} B` : n < 1e6 ? `${Math.round(n / 1e3)} KB` : `${(n / 1e6).toFixed(1)} MB`);
  function sourceLine(s) {   // type, then its size or its site
    const ext = (/\.(\w+)$/.exec(s.filename || '') || [])[1], u = s.kind === 'url' && safeUrl(s.url);
    return u ? new URL(u).hostname.replace(/^www\./, '') : `${s.kind === 'text' ? 'Note' : { pdf: 'PDF', docx: 'Word', md: 'Markdown' }[(ext || '').toLowerCase()] || 'Text'}, ${sizeOf(s.size || 0)}`;
  }

  function shutFrom(raw) {   // the collapsed categories as they were saved; anything unreadable means none
    try { const a = JSON.parse(raw); return new Set(Array.isArray(a) ? a.filter(x => typeof x === 'string') : []); } catch (_) { return new Set(); }
  }

  const groupsOf = doc => (doc.categories || []).map(c => { const own = doc.topics.filter(t => t.category_id === c.id); return { id: c.id, title: c.title, own, done: own.filter(t => t.mastery === 'done').length }; });   // the categories with their topics, for the list and the map
  function chipsOf(doc) { const a = groupsOf(doc).filter(g => g.own.length); return a.length > 1 ? a : []; }   // the buttons over the map: one category alone has nothing to tell apart

  function create(o) {   // o: root, getJSON(path), postJSON(path, body), tex(el, tex), rich(el, text), md(el, text), chat() shows it, send(text, task), calm()
    const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
    /* 'b ...': a button with a face (app.css .b); its words are in b.face */
    const btn = (cls, text, fn) => { const faced = /^b /.test(cls), b = mk('button', cls, faced ? undefined : text); b.type = 'button'; if (faced) b.append(b.face = mk('span', 'f', text)); if (fn) b.addEventListener('click', fn); return b; };
    const keep = { get: k => { try { return localStorage.getItem('anagno.curriculum.' + k); } catch (_) { return null; } }, set: (k, v) => { try { localStorage.setItem('anagno.curriculum.' + k, v); } catch (_) { /* private mode */ } } };
    const root = o.root, S = { all: [], doc: null, topic: null, view: keep.get('view') === 'map' ? 'map' : 'list', wide: false, level: 'list', at: {}, shut: new Set(), more: new Set(), failed: '', add: null, linked: { id: '', topics: {} } };   // wide: the map is folded away, and its topic has the whole width like one of the list; level: of the list view, list > topic > set; at: how far the first two were scrolled; add: the open "Add resource" of a topic {doc, id, m, el}; linked: the review cards and saved questions of each topic of the curriculum `id`
    const beside = () => S.view === 'map' && !S.wide, on = level => !beside() && S.level === level;   // beside: the topic is the panel next to the map
    const url = (...p) => '/api/curriculum/' + p.map(encodeURIComponent).join('/');
    const byId = id => S.doc && S.doc.topics.find(t => t.id === id), topic = () => byId(S.topic);
    let map = null, poll = 0, panel = null; const takers = [];   // panel: the open Sources dialog; takers: every place that takes files

    // the fixed parts
    const head = mk('header', 'cu-h'), strip = mk('div', 'cu-cs'), body = mk('div', 'cu-b'), tree = mk('nav', 'cu-t'), canvas = mk('div', 'cu-m'), detail = mk('article', 'cu-d'), blank = mk('div', 'cu-0');
    tree.setAttribute('aria-label', 'Topics'); detail.tabIndex = -1;   // it takes the focus when it opens, so that the keys scroll it
    const back = btn('b util cut cu-bk', undefined, () => up()), check = btn('b pri', ''), title =mk('div', 'cu-s'), pick = btn('b util cut cu-p', ''), menu = mk('div', 'cu-menu'), count = mk('span', 'cu-c'), views = segment([['list', 'List'], ['map', 'Map']], 'View', v => setView(v)), sources = btn('b util cu-so', 'Sources', () => leaving(openSources())), library = btn('b util cu-so', 'Answers', () => P && leaving(P.library()));
    const leaving = d => d.addEventListener('close', () => { if (on('topic')) up(); });   // both are about the whole curriculum: from a topic they lead back to the directory, or the map
    pick.setAttribute('aria-haspopup', 'menu'); pick.setAttribute('aria-expanded', 'false'); menu.setAttribute('role', 'menu'); menu.hidden = true; count.setAttribute('aria-live', 'polite');
    title.append(mk('span', '', 'I want to learn'), pick, menu); head.append(back, title, count, sources, library, views.el, check); body.append(tree, canvas, detail); root.append(head, strip, body, blank);
    strip.setAttribute('role', 'group'); strip.setAttribute('aria-label', 'Categories'); strip.hidden = true;
    const file = mk('input'), importStatus = mk('span', 'cu-c'), importButton = btn('b card', 'Import online curriculum...', () => file.click());
    file.type = 'file'; file.accept = '.json,application/json'; file.hidden = true;
    importStatus.setAttribute('role', 'status'); importStatus.hidden = true; root.append(file);
    let noticeTimer, emptyActions;
    file.addEventListener('change', async () => {
      const chosen = file.files[0]; file.value = ''; if (!chosen) return;
      clearTimeout(noticeTimer); importButton.disabled = true; importStatus.hidden = false; importStatus.textContent = 'Importing...';
      try {
        if (chosen.size > 5 * 1024 * 1024) throw new Error('The curriculum exceeds the 5 MB limit.');
        let pack;
        try { pack = JSON.parse(await chosen.text()); } catch (_) { throw new Error('The file must contain valid JSON.'); }
        if (!pack || Array.isArray(pack) || typeof pack !== 'object') throw new Error('The curriculum must be a JSON object.');
        const result = await call('POST', url('import'), pack);
        take(result.curriculum);
        importStatus.textContent = `Imported: ${result.title} (${result.topic_count} ${result.topic_count === 1 ? 'topic' : 'topics'})`;
        await load(result.id);
        noticeTimer = setTimeout(() => { importStatus.hidden = true; }, 6000);
      } catch (err) { importStatus.textContent = err.message; }
      finally { importButton.disabled = false; }
    });
    const pins = new Set(); let over = null, chips = [], chipKey = '';   // the checked categories; the one under the pointer; their buttons

    function segment(items, label, fn) {
      const el = mk('div', 'seg'); el.setAttribute('role', 'radiogroup'); el.setAttribute('aria-label', label);
      const set = v => { for (const b of el.children) { const on = b.dataset.v === v; b.setAttribute('aria-checked', String(on)); b.tabIndex = on || (v == null && b === el.firstChild) ? 0 : -1; } el.dataset.v = v || ''; };
      for (const [v, text] of items) { const b = btn('b tool', text, () => { if (el.dataset.v !== v) { set(v); fn(v); } }); b.setAttribute('role', 'radio'); b.dataset.v = v; el.appendChild(b); }
      el.addEventListener('keydown', e => { const by = { ArrowRight: 1, ArrowLeft: -1 }[e.key]; if (!by) return; e.preventDefault(); const a = [...el.children], b = a[(a.indexOf(document.activeElement) + by + a.length) % a.length]; b.focus(); b.click(); });
      return { el, set };
    }

    // ---- data ---------------------------------------------------------------------------------------------------
    async function call(method, path, sent) {
      const r = method === 'POST' ? await o.postJSON(path, sent || {}) : await fetch(path, { method }).then(async x => ({ status: x.status, body: await x.json().catch(() => ({})) }));
      if (r.status >= 300 || r.body.ok === false) throw new Error(r.body.error || String(r.status)); return r.body;
    }
    async function load(want) {   // the saved lists, then the one last on show
      const d = await o.getJSON('/api/curricula'); if (!Array.isArray(d.curricula)) throw new Error('no topic lists'); S.all = d.curricula;
      const id = [want, S.doc && S.doc.id, keep.get('last')].find(i => i && S.all.some(c => c.id === i)) || (S.all[0] && S.all[0].id);
      if (!id) { S.doc = null; draw(); return; }
      take(await o.getJSON(url(id)));
    }
    function take(doc) {
      if (!doc || !Array.isArray(doc.topics)) return;
      const fresh = !S.doc || S.doc.id !== doc.id; S.doc = doc; if (fresh) { S.shut = shutFrom(keep.get('collapsed.' + doc.id)); pins.clear(); over = null; }
      if (fresh || !topic()) {
        keep.set('last', doc.id); S.failed = ''; const was = keep.get('topic.' + doc.id), done = new Set(doc.topics.filter(t => t.mastery === 'done').map(t => t.id));
        S.level = 'list'; S.wide = false; S.at = {}; S.topic = (byId(was) || doc.topics.find(t => t.mastery === 'learning') || doc.topics.find(t => t.mastery === 'todo' && t.prereqs.every(p => done.has(p))) || doc.topics[0]).id;
      }
      draw(); if (fresh) loadLinked();
    }
    const linkedTo = id => (S.doc && S.linked.id === S.doc.id && S.linked.topics[id]) || null;
    function loadLinked() {
      const cid = S.doc && S.doc.id; if (!cid || !o.records) return;
      o.getJSON('/api/review/topics?curriculum_id=' + encodeURIComponent(cid)).then(d => {
        if (!d || !d.ok || !S.doc || S.doc.id !== cid) return; const now = { id: cid, topics: d.topics }; if (JSON.stringify(now) === JSON.stringify(S.linked)) return;
        S.linked = now; if (map) map.mark(S.doc); if (!on('set')) drawDetail();
      }).catch(() => {});
    }
    const refresh = async () => { const id = S.doc && S.doc.id; if (!id) return; const d = await o.getJSON(url(id)).catch(() => null); if (d && S.doc && S.doc.id === id) take(d); };
    function changed(t) { const i = S.doc.topics.findIndex(x => x.id === t.id); if (i >= 0) S.doc.topics[i] = t; draw(); }

    // ---- drawing ------------------------------------------------------------------------------------------------
    function draw() {
      const has = !!S.doc; head.hidden = body.hidden = !has; blank.hidden = has; clearTimeout(poll); if (!has) strip.hidden = true;
      if (!has) { if (!blank.querySelector('form')) { blank.textContent = ''; blank.appendChild(form(true)); blank.querySelector('input').focus(); } emptyActions.append(importButton, importStatus); return; }
      if (importStatus.parentNode !== head) head.append(importStatus);
      const all = S.doc.topics, busy = all.filter(t => t.resources_status === 'loading').length, matching = (S.doc.matching || {}).status, own = (S.doc.sources || []).length;
      body.classList.toggle('cu-guide', S.doc.starter_guide === true);
      title.firstChild.textContent = S.doc.starter_guide ? 'Starter guide' : 'I want to learn';
      pick.face.textContent = S.doc.subject; count.textContent = `${all.filter(t => t.mastery === 'done').length} of ${all.length} done \u00b7 ${credits(all)} cr` + (busy > 1 ? `, finding resources for ${busy}` : '') + (matching === 'running' ? ', matching your materials' : matching === 'error' ? ', your materials were not matched' : '');
      const saved = (S.doc.answers || []).length; sources.face.textContent = own ? `Sources ${own}` : 'Sources'; library.face.textContent = saved ? `Answers ${saved}` : 'Answers';
      const inMap = beside(), set = on('set'), deep = set || on('topic'), t = topic();
      views.set(S.view); body.classList.toggle('map', inMap); tree.hidden = !on('list'); canvas.hidden = !inMap; detail.hidden = on('list');
      title.hidden = count.hidden = deep; back.hidden = !deep; back.face.textContent = `\u2190 ${set ? t.title : S.wide ? 'Map' : S.doc.subject}`; sources.hidden = views.el.hidden = set; library.hidden = set && !saved;
      const find = set && !gradable(t); check.hidden = !set || find && !(P && P.canFind(t)); check.face.textContent = find ? 'Find problems' : 'Submit solution'; if (find) check.removeAttribute('aria-expanded'); else if (!check.getAttribute('aria-expanded')) check.setAttribute('aria-expanded', 'false'); check.onclick = () => (find ? P.find(t) : handIn(check, t));
      const stale = drawStrip(inMap);   // before the map, which is framed in the room that is left
      if (inMap) { drawMap(); if (stale) mark(); } else if (on('list')) drawTree();
      drawDetail(); if (set && o.problems && (t.problems || []).length) o.problems();   // the problems of a topic are on show (ONBOARDING)
      if (panel) panel(); if (busy || matching === 'running' || all.some(t => t.problems_status === 'loading')) poll = setTimeout(() => { if (!root.hidden) refresh(); }, 8000);   // the event stream says it sooner
    }
    function drawMap() { if (!map) map = window.AnagnoMap.create(canvas, { onSelect: id => select(id), calm: o.calm, note: id => (o.records ? o.records.count(linkedTo(id)) : ''), star: STAR[1] }); map.show(S.doc); map.select(S.topic); }
    /* The categories over the map. The buttons stay the same elements while the list is refreshed, so that the pointer and the focus
       stay on them. True: what is highlighted has changed without the pointer. */
    function drawStrip(inMap) {
      const all = inMap ? chipsOf(S.doc) : [], key = JSON.stringify([S.doc.id, all.map(g => [g.id, g.title])]); strip.hidden = !all.length;
      if (!inMap) { const was = over; over = null; if (was && map) mark(); return false; }
      const gone = [...pins].filter(id => !all.some(g => g.id === id)); for (const id of gone) pins.delete(id); if (over && !all.some(g => g.id === over)) { gone.push(over); over = null; }
      if (key !== chipKey) { chipKey = key; strip.textContent = ''; chips = all.map(g => chip(g)); strip.append(...chips); }
      all.forEach((g, i) => { chips[i].num.textContent = `${g.done}/${g.own.length}`; }); look(); return gone.length > 0;
    }
    function chip(g) {
      const b = btn('cu-cc', undefined, () => { if (pins.delete(g.id)) over = null; else pins.add(g.id); mark('pin'); });   // unchecked under the pointer: its highlight goes at once
      const box = sign('M4 7.2l2.1 2.1L10 5'), square = document.createElementNS('http://www.w3.org/2000/svg', 'rect'); b.dataset.key = g.id; b.setAttribute('role', 'checkbox');
      for (const [k, v] of [['viewBox', '0 0 14 14'], ['width', 14], ['height', 14]]) box.setAttribute(k, v); for (const [k, v] of [['x', 1], ['y', 1], ['width', 12], ['height', 12], ['rx', 2.5]]) square.setAttribute(k, v);
      box.prepend(square); b.append(box, mk('span', '', g.title), b.num = mk('span', 'n'));
      b.addEventListener('pointerenter', e => { if (e.pointerType === 'touch') return; over = g.id; mark(); });
      b.addEventListener('pointerleave', () => { if (over === g.id) { over = null; mark(); } }); return b;
    }
    function look() { for (const b of chips) { b.setAttribute('aria-checked', String(pins.has(b.dataset.key))); b.classList.toggle('over', over === b.dataset.key); } }
    function mark(how) { look(); map.filter(over ? [...pins, over] : pins, how || (over ? 'peek' : '')); }
    function shut(id, on) { if (S.shut.has(id) === on) return; if (on) S.shut.add(id); else S.shut.delete(id); keep.set('collapsed.' + S.doc.id, JSON.stringify([...S.shut])); }
    function sign(d = 'M1.5 3.5 5 7l3.5-3.5') {   // a small drawing without a name; the chevron of a category
      const NS = 'http://www.w3.org/2000/svg', s = document.createElementNS(NS, 'svg'), p = document.createElementNS(NS, 'path');
      for (const [k, v] of [['viewBox', '0 0 10 10'], ['width', 10], ['height', 10], ['fill', 'none'], ['stroke', 'currentColor'], ['stroke-width', 1.5], ['aria-hidden', 'true']]) s.setAttribute(k, v);
      p.setAttribute('d', d); s.append(p); return s;
    }
    function drawTree() {
      const at = tree.scrollTop, focus = tree.contains(document.activeElement) ? document.activeElement.dataset.key : null; tree.textContent = ''; failure(tree);
      for (const c of groupsOf(S.doc)) {
        const { own, done } = c;
        const h = btn('cu-g', undefined, () => { shut(c.id, !S.shut.has(c.id)); show(); }), list =mk('div', 'cu-l'), rows = mk('div'); h.dataset.key = c.id;
        const show = () => { const off = S.shut.has(c.id); h.setAttribute('aria-expanded', String(!off)); list.classList.toggle('shut', off); };   // in place, so that it can move
        h.append(sign(),mk('span', '', c.title), mk('span', 'n', `${done}/${own.length}`));
        for (const t of own) {
          const b = btn('cu-i ' + t.mastery, undefined, () => select(t.id)); b.dataset.key = t.id; b.append(mk('i'), mk('span', '', t.title));
          if (t.starred) b.append(icon([t.star_reason || 'Starred', STAR[1]], 'cu-star'));
          b.setAttribute('aria-label', `${t.title}, ${STATES.find(s => s[0] === t.mastery)[1]}${t.starred ? ', starred' : ''}`); rows.appendChild(b);
        }
        show(); list.append(rows); tree.append(h, list);
      }
      tree.scrollTop = at; if (focus) { const b = [...tree.querySelectorAll('[data-key]')].find(x => x.dataset.key === focus); if (b) b.focus({ preventScroll: true }); }
    }
    function links(p, label, ids) {
      const known = ids.map(byId).filter(Boolean); if (!known.length) return;
      const line = mk('span', 'cu-r', label + ' '); known.forEach((t, i) => { if (i) line.append(', '); const a = mk('span', 'cu-a', t.title), go = () => select(t.id); a.setAttribute('role', 'button'); a.tabIndex = 0;   // a real button cannot break across lines
        a.addEventListener('click', go); a.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); } }); line.appendChild(a); }); line.append('.'); p.append(line, ' ');
    }
    function exercise(li, text) {
      if (/\\\(|\\\[|\$\S/.test(text) && !/[\^_]/.test(text.replace(/\\(?:text[a-z]*|[mh]box)\s*\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S])*\})*\})*\}/g, '').replace(/\$[^$]+\$|\\\([\s\S]*?\\\)|\\\[[\s\S]*?\\\]/g, ''))) { o.rich(li, text); return; }   // already TeX
      for (const x of mathParts(text)) { if (typeof x === 'string') li.append(x); else { const s = mk('span', 'tex'); o.tex(s, x.tex, false); li.appendChild(s); } }
    }
    function icon([name, d], cls) {
      const NS = 'http://www.w3.org/2000/svg', s = document.createElementNS(NS, 'svg'), tip = document.createElementNS(NS, 'title'), p = document.createElementNS(NS, 'path');
      for (const [k, v] of [['class', cls], ['viewBox', '0 0 14 14'], ['width', 14], ['height', 14], ['fill', 'none'], ['stroke', 'currentColor'], ['stroke-width', 1.5], ['role', 'img'], ['aria-label', name]]) s.setAttribute(k, v);
      tip.textContent = name; p.setAttribute('d', d); s.append(tip, p); return s;
    }
    function resourceLink(r) {
      const a = mk('a');
      a.href = hrefOf(r, S.doc.id); a.target = '_blank'; a.rel = 'noopener noreferrer';
      return a;
    }
    function resources(t, box) {
      const own = t.resources.filter(r => hrefOf(r, S.doc.id)), all = S.more.has(t.id), inMap = beside(), shown = SHOWN + own.filter(mine).length;   // the user's own are never folded away
      if (!own.length) return;
      if (S.doc.starter_guide) {
        const list = mk('ul', 'cu-readings');
        for (const r of own) {
          const item = mk('li'), a = resourceLink(r);
          const kind = r.kind || 'link';
          a.textContent = r.title;
          item.append(mk('span', 'cu-resource-kind', kind[0].toUpperCase() + kind.slice(1)), a);
          list.append(item);
        }
        box.append(list); return;
      }
      const table = mk('table', 'cu-w'), top = mk('tr'), thead = mk('thead'), rows = mk('tbody');
      for (const name of ['Title', 'Source', 'Notes']) { const th = mk('th', '', name); th.scope = 'col'; top.append(th); }
      thead.append(top); table.append(thead, rows);
      own.slice(0, all ? own.length : shown).forEach((r, i) => {
        const tr = mk('tr'), cell = mk('td', 'cu-w1'), a = resourceLink(r), note = mk('td', 'cu-w3'), name = String(r.title), last = name.lastIndexOf(' ') + 1;
        const cut = inMap ? name.length : Math.max(last, name.length - 24), end = mk('span', 'cu-ic', name.slice(cut));   // the last word and the icons stay on one line
        if (inMap) a.title = name;   // there a long title is cut off
        end.append(icon(kindOf(r.kind), 'cu-kind')); if (r.core === true && !mine(r)) end.append(icon(STAR, 'cu-star'));
        a.append(mk('span', 'cu-tt', name.slice(0, cut)), end); cell.append(mk('span', 'cu-no', `${i + 1}.`), a);
        const says = [r.locator, r.note].filter(Boolean).join(': '); if (says) note.append(mk('span', '', says)); if (r.link_status === 'restricted') note.append(mk('span', 'cu-lock', 'May ask you to sign in.'));
        if (mine(r)) {   // the star is the state and the switch
          tr.className = 'own'; if (!note.firstChild) note.classList.add('cu-nt'); const acts = mk('span', 'cu-ra');
          const star = btn('cu-sb', undefined, () => setCore(t, r)), x = cross(`Remove ${name}`, () => removeResource(t, r)); star.dataset.v = 'core-' + r.id; star.dataset.tip = 'Core'; star.setAttribute('aria-label', `Core: ${name}`); star.setAttribute('aria-pressed', String(r.core === true));
          star.append(icon(STAR, 'cu-star')); acts.append(star, x); note.append(acts);
        }
        tr.append(cell, mk('td', 'cu-w2', [r.author_or_source, mine(r) && 'yours'].filter(Boolean).join(', ')), note); rows.append(tr);
      });
      const hint = [own.some(r => !mine(r)) && 'In recommended order.', own.some(r => r.core === true) && 'Starred items are the core path.'].filter(Boolean).join(' ');
      if (hint) box.append(mk('p', 'cu-hint', hint)); box.append(table);
      if (!all && own.length > shown) box.append(btn('b util cu-more', `Show ${own.length - shown} more`, () => { S.more.add(t.id); drawDetail(); detail.querySelectorAll('.cu-w a')[shown].focus({ preventScroll: true }); }));
    }
    function cross(label, fn) { const b = btn('cu-sb cu-rm', undefined, fn); b.dataset.tip = 'Remove'; b.setAttribute('aria-label', label); b.append(icon(['Remove', CROSS], '')); return b; }
    function adding(t, box) {   // "+ Add resource", or its open form: that stays the same element while the topic is drawn again
      if (S.add && S.add.id === t.id && S.add.doc === S.doc.id) { box.append(S.add.el); return; }
      box.append(btn('b util cu-add', '+ Add resource', () => {
        const doc = S.doc.id, el = mk('div', 'cu-af'), shut = () => { if (S.add && S.add.el === el) { S.add = null; if (S.doc && S.doc.id === doc) drawDetail(); } };
        const m = materials(async s => { await call('POST', url(doc, 'topics', t.id, 'resources'), { upload: s.id }); await refresh(); return !s.error; }, shut);
        m.row.append(btn('b card cu-no2', 'Cancel', () => { m.discard(); shut(); })); el.append(m.el); S.add = { doc, id: t.id, el, m }; drawDetail(); m.link.focus();
      }));
    }
    const gradable = t => !!((t.problems || []).length || t.practice_prompts.length);
    function amount(t) {
      const n = (t.problems || []).length, k = t.practice_prompts.length;
      return n ? `${n} problem${n > 1 ? 's' : ''}` : t.problems_status === 'loading' ? 'Finding problems' : k ? `${k} practice exercise${k > 1 ? 's' : ''}` : 'No problems yet';
    }
    function rowsOfTasks(t, box) {   // on a topic's own page: one row for each task, and the problems on a page of their own
      const table = mk('table', 'cu-w cu-v'), rows = mk('tbody'); table.setAttribute('aria-label', 'Tasks'); table.append(rows);
      TASKS.forEach(([kind, name, , first], i) => {
        const now = taskOf(t, kind).status, set = kind === 'problem_set', tr = mk('tr'), cell = mk('td', 'cu-w1'), state = mk('td', 'cu-v3 ' + now), says = { in_progress: 'In progress', passed: 'Passed' }[now]; cell.append(mk('span', 'cu-no', `${i + 1}.`));
        if (now !== 'todo') state.append(mk('i')); if (now === 'passed') state.title = taskOf(t, kind).note || '';
        if (set) {   // the whole row leads to the page; its name is the button for the keys
          const enter = e => { e.stopPropagation(); to('set'); }, a = btn('b util cu-vo', name, enter); a.dataset.v = 'set';
          cell.append(a, mk('span', 'cu-vn', amount(t))); tr.className = 'cu-vr'; tr.addEventListener('click', enter); if (gradable(t)) state.append(says || 'Not started');
        } else {
          const b = btn('b util', says || first, () => openTask(t, kind)); b.dataset.v = 'task-' + kind; b.setAttribute('aria-label', `${name}: ${says || first}`);
          cell.append(mk('span', 'cu-tt', name)); state.append(b);
        }
        tr.append(cell, mk('td', 'cu-v2', '10 cr'), state); rows.append(tr);
      });
      box.append(table);
    }
    function tasks(t, box) {
      if (!beside()) { rowsOfTasks(t, box); return; }
      const table = mk('table', 'cu-w cu-v'), rows = mk('tbody'), list = t.practice_prompts, real = t.problems || []; table.setAttribute('aria-label', 'Tasks'); table.append(rows);
      TASKS.forEach(([kind, name, drawing, first], i) => {
        const now = taskOf(t, kind).status, tr = mk('tr'), cell = mk('td', 'cu-w1'), end = mk('span', 'cu-ic'), state = mk('td', 'cu-v3 ' + now);
        end.append(icon([name, drawing], 'cu-kind')); cell.append(mk('span', 'cu-no', `${i + 1}.`), mk('span', 'cu-tt', name), end);
        if (kind === 'problem_set' && !list.length && !real.length) state.append('No exercises yet');
        else {
          const text = { in_progress: 'In progress', passed: 'Passed' }[now] || first, b = btn('b util', text, () => (kind === 'problem_set' ? handIn(b, t) : openTask(t, kind)));
          b.setAttribute('aria-label', `${name}: ${text}`); if (now !== 'todo') state.append(mk('i')); if (now === 'passed') b.title = taskOf(t, kind).note || ''; state.append(b);
        }
        tr.append(cell, mk('td', 'cu-v2', '10 cr'), state); rows.append(tr);
      });
      box.append(table);
      if (P) P.section(t, box); else if (list.length) { const ol = mk('ol'); for (const x of list) { const li = mk('li'); exercise(li, String(x)); ol.append(li); } box.append(ol); }
    }
    // OPEN-BOARD: a problem (text gives its words, at once or later) or a task of the topic on the shared whiteboard
    const boardOf = (t, kind) => ({ key: `${S.doc.id}/${t.id}/${kind}`, title: t.title, statement: kind === 'feynman' ? `Explain ${t.title} in your own words.` : `${t.title}${t.summary ? '\n' + t.summary : ''}` });
    const typeset = s => (/\\\(|\\\[|\$\S/.test(s) ? s : mathParts(s).map(x => (typeof x === 'string' ? x : `$${x.tex}$`)).join(''));
    function sheetOf(t, id, text) {
      let got; const later = new Promise(ok => { got = ok; }), now = text(s => got(typeset(s))); return { key: `${S.doc.id}/${t.id}/${id}`, title: t.title, statement: typeset(now), ...(!now && { later }) };
    }
    const toBoard = (t, id, text) => o.board(sheetOf(t, id, text));
    function handIn(b, t) {   // Submit solution: the whole set; one problem of it is handed in on its board
      if (!o.submit) { openTask(t, 'problem_set'); return; } let board = null;
      o.submit(b, { task: { curriculum_id: S.doc.id, topic_id: t.id, task_kind: 'problem_set' }, get board() { return (board ||= boardOf(t, 'problem_set')); } });
    }
    let asking = false;   // a second click meanwhile must not open it twice
    async function openTask(t, kind, id) {   // the core marks it as begun; only a graded answer in the chat earns the credit. id: one problem of the set
      const doc = S.doc, task = { curriculum_id: doc.id, topic_id: t.id, task_kind: kind, ...(id && { problem_id: id }) };
      if (kind === 'problem_set') {   // what was opened before goes on in the chat, without its first message; the core knows
        if (asking) return; asking = true; S.failed = '';
        try { if ((await call('POST', '/api/curriculum-task/resume', task)).resumed) { o.chat(); return; } }
        catch (_) { if (S.doc && S.doc.id === doc.id) { S.failed = 'The chat could not be opened. Is the core running?'; draw(); detail.scrollTop = 0; } return; }
        finally { asking = false; }
      }
      if (kind === 'tutorial' && o.board) { call('POST', url(doc.id, 'topics', t.id, 'task'), { task_kind: kind }).catch(() => {}); o.board(boardOf(t, kind)); }   // on the board, with its tutor; what is submitted there is marked in the chat
      const now = doc.topics.find(x => x.id === t.id) || t; if (taskOf(now, kind).status === 'todo') { now.tasks = { ...now.tasks, [kind]: { status: 'in_progress', credits: 0 } }; draw(); }
      if (kind === 'tutorial' && o.board) return;
      o.send(launch(kind, t, doc.subject, id), task, ...(o.board && kind !== 'problem_set' ? [boardOf(t, kind)] : []));
    }
    function failure(box) { if (!S.failed) return; const p = mk('p', 'cu-e', S.failed); p.setAttribute('role', 'alert'); box.append(p); }
    function drawDetail() {
      if (on('list')) return;
      const t = topic(), set = on('set'), key = `${beside() ? 'map' : 'list'} ${set ? 'set' : ''} ${t.id}`, same = detail.dataset.id === key, at = detail.scrollTop, focus = same && detail.contains(document.activeElement) ? document.activeElement.dataset.v : null, typing = same && /^(?:INPUT|TEXTAREA|SELECT)$/.test((document.activeElement || {}).tagName) && detail.contains(document.activeElement) ? document.activeElement : null;
      detail.textContent = ''; detail.dataset.id = key; if (set) detail.append(mk('h2', '', 'Problem set')); if (set) failure(detail); if (set && P) P.section(t, detail, true); else about(t);
      detail.scrollTop = same ? at : 0; if (focus) { const b = detail.querySelector(`[data-v="${focus}"]`); if (b) b.focus({ preventScroll: true }); } if (typing && typing.isConnected) typing.focus({ preventScroll: true });
    }
    function about(t) {   // a topic: beside the map, or a page of its own
      const top = mk('div', 'cu-hd'), star = btn('cu-sb', undefined, () => setStar(t, !t.starred)); star.dataset.v = 'star'; star.setAttribute('aria-label', 'Star this topic'); star.setAttribute('aria-pressed', String(!!t.starred));
      star.append(icon(['Star', STAR[1]], 'cu-star')); top.append(mk('h2', '', t.title), star); detail.append(top);
      if (beside()) { const acts = mk('div', 'cu-hr'), b = btn('b card cu-uf', 'Unfold', unfold); b.face.prepend(sign('M6 1h3v3M9 1 5.8 4.2M4 9H1V6M1 9l3.2-3.2')); b.dataset.v = 'unfold'; acts.append(star, b); top.prepend(acts); }
      if (t.starred && t.star_reason) detail.append(mk('p', 'cu-why', t.star_reason)); if (t.summary) detail.append(mk('p', 'cu-x', t.summary));
      if (!S.doc.starter_guide && !beside()) { const near = mk('p', 'cu-n'); links(near, 'Builds on', t.prereqs); links(near, 'Unlocks', S.doc.topics.filter(x => x.prereqs.includes(t.id)).map(x => x.id)); if (near.firstChild) detail.append(near); }   // beside the map its lines say it
      const state = segment(STATES, 'Progress', v => progress(t, v)); state.set(t.mastery); state.el.classList.add('cu-state');
      const acts = mk('div', 'cu-go'); acts.append(state.el); detail.append(acts);
      if (S.doc.starter_guide === true) {
        const steps = S.doc.topics, index = steps.indexOf(t);
        detail.prepend(mk('p', 'cu-step-label', `Step ${index + 1} of ${steps.length}`));
        if (t.summary) detail.append(detail.querySelector('.cu-x'));
        failure(detail);
        if (t.resources.length) resources(t, group('Resources'));
        const practice = group('Try it');
        practice.append(mk('p', '', t.practice_prompts[0]));
        const actions = {
          1: ['Ask on Home', o.chat], 3: ['New curriculum', openNew],
          6: ['Open Board', () => o.board()], 7: ['Open Study room', o.studyRoom],
          8: ['Open Review', o.openReview], 9: ['Open Plugins', o.openPlugins],
          10: ['Open Competition', () => o.compete({})],
        };
        const action = actions[index + 1], nav = mk('div', 'cu-step-actions');
        if (action) nav.append(btn('b card', action[0], action[1]));
        if (steps[index + 1]) nav.append(btn('b util', 'Next step', () => select(steps[index + 1].id)));
        practice.append(nav); records();
        return;
      }
      if (o.compete) { const c = btn('b util', 'Work against someone on this topic', () => o.compete({ topic: `${S.doc.id}/${t.id}` })); c.dataset.v = 'compete'; acts.append(c); }   // COMPETITIVE
      failure(detail);
      const found = group('Resources'); resources(t, found); adding(t, found);
      tasks(t, group('Tasks')); records();
      if (t.resources_status === 'loading') { const p = mk('p', 'cu-wait', 'Finding resources, about half a minute.'); p.setAttribute('role', 'status'); detail.append(p); }
      else if (t.resources_status !== 'done') {
        const p = mk('div', 'cu-find'); if (t.resources_status === 'error') p.append(mk('p', 'cu-e', 'The search did not work.')); p.append(btn('b card', t.resources_status === 'error' ? 'Try again' : 'Find resources', () => enrich(t))); detail.append(p);
      }
      function records() { const own = linkedTo(t.id); if (own && own.items.length) group('Review').append(...own.items.map(o.records.row)); }
      function group(name) { const s = mk('section', 'cu-k'), box = mk('div'); s.append(mk('h3', '', name), box); detail.append(s); return box; }
    }

    // ---- what the user does ----------------------------------------------------------------------------------------
    function select(id) {
      const t = byId(id); if (!t) return; S.topic = id; S.failed = ''; keep.set('topic.' + S.doc.id, id); shut(t.category_id, false);
      if (beside()) { map.select(id, true); drawDetail(); } else to('topic');
    }
    function unfold() { S.wide = true; S.level = 'topic'; S.failed = ''; draw(); detail.focus({ preventScroll: true }); }
    function fold() { S.wide = false; S.level = 'list'; S.failed = ''; draw(); map.select(S.topic, true); const b = detail.querySelector('[data-v="unfold"]'); if (b) b.focus({ preventScroll: true }); }   // the map as it was left, with the topic on show
    const rowOf = id => [...tree.querySelectorAll('.cu-i')].find(b => b.dataset.key === id);
    function to(level) {   // to another level of the list; going back, to where it was left
      const was = S.level, rise = level === 'list' || was === 'set'; if (was !== 'set') S.at[was] = (was === 'list' ? tree : detail).scrollTop;
      S.level = level; S.failed = ''; draw(); const pane = level === 'list' ? tree : detail; if (rise) pane.scrollTop = S.at[level] || 0;
      const b = rise && (level === 'list' ? rowOf(S.topic) : detail.querySelector('[data-v="set"]')); (b || detail).focus({ preventScroll: true }); if (b) b.scrollIntoView({ block: 'nearest' });
    }
    const up = () => (S.level === 'set' ? to('topic') : S.wide ? fold() : to('list'));
    function setView(v) { if (on('list')) S.at.list = tree.scrollTop; S.view = v; S.wide = false; S.level = 'list'; keep.set('view', v); draw(); if (v === 'list') { tree.scrollTop = S.at.list || 0; const b = rowOf(S.topic); if (b) b.scrollIntoView({ block: 'nearest' }); } }
    /* Escape goes up one level. It is caught before app.js, which leaves the page with it. A dialog, the menu and a field keep their own:
       in a form it leaves the field, and an empty form is closed. */
    document.addEventListener('keydown', e => {
      if (e.key !== 'Escape' || e.isComposing || root.hidden || !S.doc || !menu.hidden || beside() || S.level === 'list' || document.querySelector('dialog[open]')) return;
      const at = document.activeElement, typing = at && /^(?:INPUT|TEXTAREA|SELECT)$/.test(at.tagName); if (typing && !root.contains(at)) return;
      e.preventDefault(); e.stopPropagation(); const f = detail.querySelector('.cu-af');
      if (!f) up(); else if (![...f.querySelectorAll('input,textarea,select')].some(x => x.value) && !f.querySelector('li')) { f.querySelector('.cu-no2').click(); detail.focus({ preventScroll: true }); } else if (typing) at.blur();
    }, true);
    function save(t, key, value, path, sent) {   // shown at once, put back when it could not be saved
      const doc = S.doc, was = t[key]; t[key] = value; S.failed = ''; draw();
      call('POST', path, sent).catch(() => { const now = doc.topics.find(x => x.id === t.id); if (now && now[key] === value) now[key] = was; if (S.doc === doc) { S.failed = 'Not saved. Is the core running?'; draw(); } });
    }
    const progress = (t, mastery) => save(t, 'mastery', mastery, url(S.doc.id, 'progress'), { topic_id: t.id, mastery });
    const setStar = (t, starred) => save(t, 'starred', starred, url(S.doc.id, 'topics', t.id, 'star'), { starred });
    function setCore(t, r) {
      const doc = S.doc, now = r.core !== true, path = url(doc.id, 'topics', t.id, 'resources', r.id); r.core = now; S.failed = ''; drawDetail();
      call('POST', path, { core: now }).catch(() => { r.core = !now; if (S.doc === doc) { S.failed = 'Not saved. Is the core running?'; drawDetail(); } });
    }
    function removeResource(t, r) { S.failed = ''; call('DELETE', url(S.doc.id, 'topics', t.id, 'resources', r.id)).then(refresh).catch(() => { S.failed = 'It could not be removed.'; drawDetail(); }); }
    function enrich(t) {
      const doc = S.doc; t.resources_status = 'loading'; draw();
      call('POST', url(doc.id, 'topics', t.id, 'enrich')).then(d => { if (S.doc && S.doc.id === doc.id && d.topic) changed(d.topic); }).catch(() => { t.resources_status = 'error'; if (S.doc === doc) draw(); });
    }
    function showMenu(on) {
      if (menu.hidden === !on) return; menu.hidden = !on; pick.setAttribute('aria-expanded', String(on)); if (!on) return; menu.textContent = '';
      const item = (text, fn) => { const b = btn('b util', text, () => { showMenu(false); fn(); }); b.setAttribute('role', 'menuitem'); menu.appendChild(b); return b; };
      for (const c of S.all) { const b = item(c.subject, () => { if (c.id !== S.doc.id) o.getJSON(url(c.id)).then(take).catch(() => {}); }); b.setAttribute('role', 'menuitemradio'); b.setAttribute('aria-checked', String(c.id === S.doc.id)); }
      menu.appendChild(mk('hr'));
      item('Import online curriculum...', () => file.click());
      item('New curriculum...', openNew);
      if (S.doc.topics.some(t => t.resources_status === 'pending' || t.resources_status === 'error')) item('Enrich remaining topics', () => call('POST', url(S.doc.id, 'enrich')).then(refresh).catch(() => { S.failed = 'The search could not start.'; draw(); }));
      item(`Delete ${S.doc.subject}...`, openDelete); menu.firstChild.focus();
    }
    pick.addEventListener('click', () => showMenu(menu.hidden));
    document.addEventListener('pointerdown', e => { if (!title.contains(e.target)) showMenu(false); });
    root.addEventListener('keydown', e => {
      if (menu.hidden) return; if (e.key === 'Tab') { showMenu(false); return; }
      if (e.key === 'Escape') { e.stopPropagation(); showMenu(false); pick.focus(); return; }   // else it would also leave the page
      const by = { ArrowDown: 1, ArrowUp: -1 }[e.key]; if (!by) return; e.preventDefault(); const a = [...menu.querySelectorAll('button')]; a[(a.indexOf(document.activeElement) + by + a.length) % a.length].focus();
    });

    // ---- the user's own materials: files, a link, a note -----------------------------------------------------------------
    /* Each one is uploaded and read at once, one after the other. attach(source): it goes where it belongs right away; true = its
       line can go. Without attach (a new curriculum) the lines stay, and ids() is what Generate sends. */
    function materials(attach, empty) {
      const el = mk('div', 'cu-ma'), zone = mk('label', 'cu-dz'), file = mk('input'), link = mk('input'), name = mk('input'), text = mk('textarea'), list = mk('ul'), row = mk('div', 'cu-go'), held = [];
      let queue = Promise.resolve();
      file.type = 'file'; file.multiple = true; file.accept = FILES.join(','); file.setAttribute('aria-label', 'Choose files'); zone.append(file, mk('span', '', 'Drop PDF, Word, .txt or .md files, or '), mk('span', 'cu-a', 'choose'));
      for (const [n, hint, max] of [[link, 'Paste a link', 2000], [name, 'Title', 160], [text, 'Paste text or a note', 400000]]) { n.placeholder = hint; n.setAttribute('aria-label', hint); n.maxLength = max; n.spellcheck = false; }
      link.type = name.type = 'text'; text.rows = 2; name.hidden = true;
      const go = btn('b card', 'Add', () => flush()), sync = () => { name.hidden = !text.value.trim(); go.hidden = !text.value.trim() && !link.value.trim(); };
      sync(); link.addEventListener('input', sync); text.addEventListener('input', sync);
      if (attach) row.append(go); el.append(list, zone, link, name, text); if (attach) el.append(row);
      const done = () => { if (empty && !held.length && !link.value && !text.value) empty(); };
      const problem = x => (x instanceof TypeError ? 'Not added. Is the core running?' : x.message), forget = id => call('DELETE', '/api/curriculum/uploads/' + id).catch(() => {});
      function add(label, make, undo) {
        const li = mk('li'), title = mk('span', 'cu-tt', label), state = mk('span', 'n', 'Reading...'), item = { id: null, off: false, bad: false };
        const drop = () => { item.off = true; li.remove(); const i = held.indexOf(item); if (i >= 0) held.splice(i, 1); }, tell = (s, bad) => { state.textContent = s; state.className = bad ? 'cu-e' : 'n'; };
        li.append(title, state, cross(`Remove ${label}`, () => { drop(); if (item.id) forget(item.id); done(); })); list.append(li); held.push(item);
        queue = queue.then(async () => {
          if (item.off) return;
          try {
            const { source } = await call('POST', '/api/curriculum/uploads', await make()); if (item.off) { forget(source.id); return; }
            title.textContent = source.name; if (!attach) { item.id = source.id; tell(source.error || sourceLine(source), !!source.error); return; }
            if (await attach(source)) { drop(); done(); } else tell(source.error, true);
          } catch (x) { item.bad = true; tell(problem(x), true); if (undo) undo(); }
        });
        return queue;
      }
      const base64 = f => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(',')[1] || ''); r.onerror = () => no(new Error('The file could not be read.')); r.readAsDataURL(f); });
      const files = all => { for (const f of all) add(f.name, async () => {
        if (!FILES.some(e => f.name.toLowerCase().endsWith(e))) throw new Error('Only PDF, Word (.docx), .txt and .md files.'); if (f.size > MAX_MB * 1024 * 1024) throw new Error(`Larger than ${MAX_MB} MB.`);
        return { kind: 'file', name: f.name, data: await base64(f) };
      }); };
      function flush(only) {   // the link and the note that are typed but not added yet
        const u = link.value.trim(), t = only ? '' : text.value.trim(), title = name.value.trim();
        if (u) { link.value = ''; for (const one of u.split(/\s+/)) add(one, () => ({ kind: 'url', url: one }), attach && (() => { if (!link.value) { link.value = one; sync(); } })); }
        if (t) { text.value = name.value = ''; add(title || t.slice(0, 60), () => ({ kind: 'text', title, text: t }), () => { if (!text.value) { text.value = t; name.value = title; sync(); } }); }
        sync(); return queue;
      }
      file.addEventListener('change', () => { files([...file.files]); file.value = ''; });
      link.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing && link.value.trim()) { e.preventDefault(); flush(true); } });
      const m = { el, row, link, zone, files, flush, ids: () => held.filter(i => i.id).map(i => i.id), bad: () => held.some(i => i.bad), clear: () => { held.length = 0; list.textContent = ''; }, discard: () => { for (const i of [...held]) { i.off = true; if (i.id) forget(i.id); } m.clear(); } };
      takers.push(m); return m;
    }
    const taker = () => { for (let i = takers.length - 1; i >= 0; i--) if (!takers[i].el.isConnected && takers[i] !== (S.add && S.add.m)) takers.splice(i, 1); return takers.filter(m => m.el.offsetParent).pop(); };
    const carries = e => e.dataTransfer && [...e.dataTransfer.types].includes('Files');   // a file dropped beside the field must not replace the page
    root.addEventListener('dragover', e => { if (!carries(e)) return; e.preventDefault(); const m = taker(); e.dataTransfer.dropEffect = m ? 'copy' : 'none'; if (m) m.zone.classList.add('over'); });
    root.addEventListener('dragleave', e => { if (!e.relatedTarget || !root.contains(e.relatedTarget)) for (const m of takers) m.zone.classList.remove('over'); });
    root.addEventListener('drop', e => { if (!carries(e)) return; e.preventDefault(); const m = taker(); for (const x of takers) x.zone.classList.remove('over'); if (m) m.files([...e.dataTransfer.files]); });

    function openSources() {
      const cid = S.doc.id, list = mk('ul', 'cu-src'), say = mk('p', 'cu-hint'), row = mk('div', 'cu-go'); let asking = null, ran = false, problem = ''; say.setAttribute('role', 'status');
      const m = materials(async s => { await call('POST', url(cid, 'sources'), { uploads: [s.id] }); await refresh(); return true; });
      const go = btn('b pri', 'Match to topics', () => { ran = true; problem = ''; S.doc.matching = { status: 'running' }; draw(); call('POST', url(cid, 'sources', 'match')).then(refresh, x => { S.doc.matching = null; problem = x.message; draw(); }); });
      const show = () => {
        const all = S.doc.sources || [], { status, added } = S.doc.matching || {}; list.textContent = ''; list.hidden = !all.length;
        for (const s of all) {
          const li = mk('li'), href = hrefOf({ origin: 'user', source_id: s.id, kind: s.kind === 'file' ? 'file' : s.kind === 'text' ? 'note' : 'article', url: s.url }, cid), a = mk(href ? 'a' : 'span', 'cu-tt', s.name), n = S.doc.topics.filter(t => t.resources.some(r => r.source_id === s.id)).length;
          if (href) { a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer'; } a.title = s.name; const used = n ? `${n} topic${n > 1 ? 's' : ''}` : 'no topic yet';
          if (asking === s.id) {
            const yes = btn('b util', 'Delete', () => { asking = null; call('DELETE', url(cid, 'sources', s.id)).then(refresh).catch(() => { problem = 'It could not be deleted.'; show(); }); go.focus(); });
            li.append(a, mk('span', 'n', n ? `Also from ${used}?` : 'Delete it?'), yes, btn('b util', 'Keep', () => { asking = null; show(); }));
          } else li.append(a, mk('span', 'n', `${sourceLine(s)}, ${used}`), cross(`Delete ${s.name}`, () => { asking = s.id; show(); list.querySelector('button.util').focus(); }));
          if (s.error) li.append(mk('span', 'cu-e', s.error)); list.append(li);
        }
        const running = status === 'running'; if (running) ran = true; go.disabled = running || !all.some(s => s.status === 'ready'); go.face.textContent = running ? 'Matching...' : 'Match to topics';
        say.textContent = problem || (status === 'error' ? 'The matching did not work. Try again.' : ran && status === 'done' ? (added ? `${added} added to your topics.` : 'Nothing new to add.') : ''); say.hidden = !say.textContent;
      };
      row.append(go, btn('b card', 'Close', () => d.close())); show(); panel = show;
      const d = dialog('Sources', [mk('h2', '', 'Sources'), list, m.el, row, say]); d.classList.add('cu-sd'); d.addEventListener('close', () => { panel = null; m.discard(); }); return d;
    }

    // ---- real problems and the Answer library: curriculum_problems.js ---------------------------------------------------
    const P = window.AnagnoProblems ? PROBLEMS().create({ mk, btn, cross, dialog, call: (m, p, b) => (m === 'GET' ? o.getJSON(p) : call(m, p, b)), url, safeUrl, refresh, exercise, md: o.md, ...(o.board && { board: (t, id, text) => toBoard(t, id, text) }), review: o.review, doc: () => S.doc, passed: t => taskOf(t, 'problem_set').status === 'passed',
      redraw: () => { if (S.doc) (beside() ? drawDetail : draw)(); }, panel: (fn, old) => { if (fn || panel === old) panel = fn; } }) : null;

    // ---- dialogs ----------------------------------------------------------------------------------------------------
    function dialog(name, content) {
      const d = mk('dialog', 'cu-dlg'); d.setAttribute('aria-label', name); d.append(...content); root.appendChild(d);
      d.addEventListener('keydown', e => e.stopPropagation()); d.addEventListener('close', () => d.remove()); d.showModal(); return d;
    }
    function openNew() { const f = form(false), d = dialog('New curriculum', [f]); f.addEventListener('cu-close', () => d.close()); d.addEventListener('close', () => f.dispatchEvent(new Event('cu-gone'))); }
    function openDelete() {
      const doc = S.doc, err = mk('p', 'cu-e'), row = mk('div', 'cu-go'); err.hidden = true;
      const yes = btn('b pri', 'Delete', () => { yes.disabled = true; call('DELETE', url(doc.id)).then(() => { d.close(); S.doc = null; return load(); }).catch(() => { yes.disabled = false; err.textContent = 'It could not be deleted.'; err.hidden = false; }); });
      const no = btn('b card', 'Cancel', () => d.close()); row.append(yes, no);
      const d = dialog('Delete curriculum', [mk('h2', '', `Delete ${doc.subject}?`), mk('p', '', `Its ${doc.topics.length} topics, your progress and the resources found for them are deleted. This cannot be undone.`), err, row]); no.focus();
    }
    function picker() {   // the models and efforts of the switcher beside the microphone; an older core has no default for a list: no picker
      const el = mk('div', 'cu-q'), pick = label => { const l = mk('label', 'cu-pk'), s = mk('select'); s.setAttribute('aria-label', label); s.addEventListener('change', () => { touched = true; sync(); }); l.append(s); el.append(l); return s; };
      let touched = false, shown = '', tries = 0; el.append(mk('span', '', 'Model')); const model = pick('Model'), effort = pick('Effort'); el.hidden = true;
      const sync = () => { effort.disabled = !model.value.startsWith('local-cli:'); };   // an API model has no effort here
      const option = (value, text, off) => { const x = mk('option', '', text); x.value = value; x.disabled = !!off; return x; };
      const load = () => o.getJSON('/api/teaching-model').then(d => {
        const g = d.generation; if (!g || !Array.isArray(d.models) || !Array.isArray(d.efforts)) return;
        const all = d.models.some(m => m.id === g.model) ? d.models : [...d.models, { id: g.model, name: g.model.split(/[/:]/).pop(), status: 'ready' }], key = JSON.stringify([all, g]);
        if (key !== shown) {
          const want = touched ? { model: model.value, effort: effort.value } : g; shown = key;
          model.replaceChildren(...all.map(m => { const off = m.status && m.status !== 'ready'; return option(m.id, off ? `${m.name}, ${m.status}` : m.name, off); }));
          effort.replaceChildren(...d.efforts.map(e => option(e, e.charAt(0).toUpperCase() + e.slice(1)))); model.value = want.model; effort.value = want.effort; sync(); el.hidden = false;
        }
        if (all.some(m => !m.status) && ++tries < 8) setTimeout(() => { if (el.isConnected) load(); }, 1500);   // '' = not checked yet
      }).catch(() => {});
      load(); return { el, get: () => (el.hidden ? {} : { model: model.value, effort: effort.value }) };
    }
    function form(first) {   // first: on the empty page, without the level
      const f = mk('form', 'cu-f' + (first ? ' first' : '')), field = (label, n) => { const l = mk('label', 'cu-q'); l.append(mk('span', '', label), n); return l; };
      const input = max => { const i = mk('input'); i.type = 'text'; i.maxLength = max; i.spellcheck = false; return i; };
      const subject = input(120), level = input(400), all = mk('input'), own = input(120), goal = segment(GOALS, 'Goal', v => { own.hidden = v !== 'custom'; if (!go.disabled) err.hidden = true; }), err = mk('p', 'cu-e'), row = mk('div', 'cu-go'), go = btn('b pri', 'Generate'), by = picker();
      f.autocomplete = 'off'; f.noValidate = true; subject.autofocus = true; goal.set('interest'); all.type = 'checkbox'; all.checked = true; go.type = 'submit'; err.setAttribute('role', 'status'); err.hidden = true;
      own.hidden = true; own.placeholder = 'e.g. Build a trading bot'; own.setAttribute('aria-label', 'Your goal'); own.addEventListener('input', () => { if (!go.disabled) err.hidden = true; });
      const goals = mk('div', 'cu-q cu-gs'), choice = mk('div'); choice.append(goal.el, own); goals.append(mk('span', '', 'Goal'), choice); f.append(field('I want to learn', subject), goals);
      const reach = input(200), scope = segment(SCOPES, 'Scope', v => { reach.hidden = v !== 'custom'; }), scopes = mk('div', 'cu-q cu-gs'), extent = mk('div'); scope.set('broad'); reach.hidden = true; reach.placeholder = 'Empty: AI decides'; reach.setAttribute('aria-label', 'Your scope');
      extent.append(scope.el, reach); scopes.append(mk('span', '', 'Scope'), extent); f.append(scopes);
      const m = materials(), own2 = mk('div', 'cu-q cu-ms'); own2.append(mk('span', '', 'Study materials'), m.el); m.link.placeholder = 'Paste a link and press Return';
      f.addEventListener('cu-gone', () => { if (!f.classList.contains('busy')) m.discard(); });   // while the list is written they are still needed
      if (!first) { level.placeholder = 'Optional'; f.append(field('Level', level)); }
      const c = mk('label', 'cu-o'); c.append(all, mk('span', '', 'Find resources for all topics in background')); f.append(own2, by.el, c);
      if (first) emptyActions = row;
      row.append(go); if (!first) row.append(btn('b card', 'Cancel', () => f.dispatchEvent(new Event('cu-close')))); f.append(row, err);
      f.addEventListener('submit', async e => {
        e.preventDefault(); const s = subject.value.trim(); if (go.disabled) return; if (!s) { subject.focus(); return; }
        const custom = goal.el.dataset.v === 'custom', detail = own.value.trim();
        if (custom && !detail) { err.classList.remove('wait'); err.textContent = 'Write your goal first.'; err.hidden = false; own.focus(); return; }
        go.disabled = true; f.classList.add('busy'); err.hidden = false; err.classList.add('wait'); err.textContent = 'Reading your materials.'; await m.flush();
        if (m.bad()) { err.classList.remove('wait'); err.textContent = 'One of the materials could not be added. Remove it to go on.'; go.disabled = false; f.classList.remove('busy'); return; }
        err.textContent = 'Writing the topic list. This can take a few minutes.'; const uploads = m.ids();
        try {
          const doc = await call('POST', '/api/curriculum/generate', { subject: s, goal: goal.el.dataset.v, ...(custom && { goal_detail: detail }), scope: scope.el.dataset.v, ...(scope.el.dataset.v === 'custom' && reach.value.trim() && { scope_detail: reach.value.trim() }), level: level.value.trim(), enrich: all.checked, ...(uploads.length && { uploads }), ...by.get() });
          m.clear(); f.dispatchEvent(new Event('cu-close')); await load(doc.id); subject.value = ''; err.hidden = true;
        } catch (x) { err.classList.remove('wait'); err.textContent = x.message === 'another list is being written' ? 'Another topic list is still being written.' : 'The topic list could not be written. Try again.'; }
        go.disabled = false; f.classList.remove('busy');
      });
      return f;
    }

    return {
      open: id => load(id).then(loadLinked).catch(() => { if (S.doc) return; head.hidden = body.hidden = true; blank.hidden = false; blank.textContent = ''; const p = mk('p', 'cu-e', 'The topic lists could not be loaded. '); p.append(btn('b util', 'Try again', () => { blank.textContent = ''; load().catch(() => blank.append(p)); })); blank.append(p); }),
      show: async at => {   // the page of a task {curriculum_id, topic_id, task_kind}, on the way back from the board
        if (!S.doc || S.doc.id !== at.curriculum_id) await load(at.curriculum_id).catch(() => {}); if (!S.doc || S.doc.id !== at.curriculum_id || !byId(at.topic_id) || beside() && S.topic === at.topic_id) return;
        const level = at.task_kind === 'problem_set' ? 'set' : 'topic'; if (S.topic === at.topic_id && S.level === level) return; S.topic = at.topic_id; keep.set('topic.' + S.doc.id, S.topic); S.level = level; draw();
      },
      linked: loadLinked,
      event: d => { if (S.doc && d.id === S.doc.id && !root.hidden) refresh(); },
    };
  }

  const api = { create, mathParts, toTex, safeUrl, launch, credits, kindOf, shutFrom, hrefOf, sourceLine, groupsOf, chipsOf };
  if (typeof window !== 'undefined') window.AnagnoCurriculum = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
