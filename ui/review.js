/* REVIEW CARDS: the Review page. One card in the middle: the question, then the answer and four ratings with their real intervals.
   "All cards" is the list of them; a card opened from there or from its topic can be read before it is due, but not rated. The core (core/review_cards.py) keeps the cards and decides which one is due; this only shows it. */
(() => {
  'use strict';
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  function btn(cls, text, go) { const b = mk('button', 'b ' + cls); b.type = 'button'; b.append(mk('span', 'f', text)); b.addEventListener('click', go); return b; }
  const FILTERS = [['', 'All', 'all'], ['screenshot', 'Screenshots', 'screenshot'], ['problem', 'Problems', 'problem'], ['board', 'Board steps', 'board'], ['anki', 'Anki', 'anki']];
  const RATINGS = [[1, 'Again'], [2, 'Hard'], [3, 'Good'], [4, 'Easy']];
  const ADD = 'Add to review', ADDED = 'In review', MAX_APKG = 100 * 1024 * 1024;   // as MAX_FILE in core/anki_import.py

  const problemRef = (cid, tid, pid) => `problem:${cid}/${tid}/${pid}`, boardRef = (id, t) => `board:${id}:${Math.trunc(t)}`, pointRef = id => 'stuck:' + id;
  /** "Screenshot, 21 Dec"; a problem has its place in the source instead of a day. */
  const sourceLine = (c, when) => [c.label, c.source !== 'problem' && c.ts ? when(c.ts) : ''].filter(Boolean).join(', ');
  const sizeOf = n => (n > 260 ? ' long' : n > 90 ? ' mid' : '');
  const whole = t => String(t).replace(/([A-Za-z])–(?=[A-Za-z])/g, '$1⁠–⁠');   // two names joined by a dash stay on one line
  /** Which key does what: 'show', a rating, or null. */
  function keyOf(e, open) {
    if (e.repeat || e.metaKey || e.ctrlKey || e.altKey || e.isComposing) return null;
    if (open) return /^[1-4]$/.test(e.key) ? Number(e.key) : null;
    return e.key === ' ' || e.key === 'Enter' ? 'show' : null;
  }
  /** What stands there when nothing is due. */
  function restLine(d, now) {
    if (!d.total) return 'No cards here yet.';
    if (!d.next) return 'Nothing to review now.';
    const t = new Date(d.next), today = t.toDateString() === now.toDateString();
    return `Nothing to review now. The next card is due ${today ? 'at ' + t.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) : 'on ' + t.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })}.`;
  }
  /** "Due now", "Due 14:05", "Due 30 Dec", and the year when it is another one. */
  function dueLine(due, now) {
    const t = new Date(due); if (t <= now) return 'Due now'; if (t.toDateString() === now.toDateString()) return 'Due ' + t.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    return 'Due ' + t.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', ...(t.getFullYear() !== now.getFullYear() && { year: 'numeric' }) });
  }
  /** What a topic has, as the map says it: d is one entry of /api/review/topics. */
  function countLine(d) {
    if (!d || !d.count) return ''; const what = !d.questions ? 'review card' : !d.cards ? 'question' : 'study record'; return `${d.count} ${what}${d.count === 1 ? '' : 's'}`;
  }
  /** What came of an import: d is the answer of /api/anki/import/*. */
  const importLine = d => [`Imported ${d.added}`, d.duplicates && `${d.duplicates} already there`, d.skipped && `${d.skipped} without text`].filter(Boolean).join(', ');
  /** Plain notation (x^2, S_n) of a printed text as TeX between dollars; a text that has TeX already stays. */
  const notation = (text, mathParts) => (/\\\(|\\\[|\$\S/.test(text) ? text : mathParts(text).map(x => (typeof x === 'string' ? x : `$${x.tex}$`)).join(''));

  /** o: {root, getJSON, postJSON, rich(el, text), tex(el, tex, display), md(text) -> element, picture(name, box), when(ts), visible(), source(card),
      board() -> Promise of AnagnoBoardCore, math() -> Promise of mathParts, at(hash) (the page shows something else now), counted(counts),
      topic(t) opens a topic, point(id) opens a question on Footprints} */
  function create(o) {
    const S = { filter: '', session: '', card: '', all: false, list: [], line: null, d: null, open: false, busy: false, n: 0, refs: new Set(), timer: null };
    const top = mk('div', 'rv-top'), tabs = mk('div', 'rv-tabs'), mid = mk('div', 'rv-mid'); tabs.setAttribute('role', 'group'); tabs.setAttribute('aria-label', 'Source');
    let said = null; const last = btn('util rv-last', 'Add last stuck point', addLast); last.setAttribute('aria-live', 'polite'); 
    const every = btn('util rv-all', 'All cards', () => { S.all = !S.all; S.session = S.card = ''; o.at(S.all ? '#review/all' : ''); load(); });
    top.append(tabs, every, last); o.root.append(top, mid);

    const syncRow = mk('div', 'anki-actions'), syncNote = mk('span');
    const syncButton = btn('card', 'Sync to Anki', async () => {
      syncButton.disabled = true;
      syncNote.textContent = 'Syncing...';
      try {
        const { body } = await o.postJSON('/api/anki/sync', {});
        syncNote.textContent = body.ok ? `Synced: +${body.added} added, ${body.updated} updated` : body.error || 'Sync failed';
      } catch {
        syncNote.textContent = 'The core is not answering.';
      } finally {
        syncButton.disabled = false;
      }
    });
    syncRow.hidden = true;
    syncNote.setAttribute('role', 'status');
    syncRow.append(syncButton, syncNote);
    top.append(syncRow);
    async function loadSyncButton() {
      try {
        const data = await o.getJSON('/api/anki/config');
        syncRow.hidden = !data.config.enabled;
      } catch {
        syncRow.hidden = true;
      }
    }

    // ---- Anki decks: a file, or a deck of the Anki that runs here ----
    const bring = mk('div', 'anki-actions rv-bring'), file = mk('input'), deck = mk('select', 'rv-deck'), brought = mk('span'); let importing = false;
    bring.hidden = true; file.type = 'file'; file.accept = '.apkg'; file.hidden = true; deck.setAttribute('aria-label', 'Anki deck'); brought.setAttribute('role', 'status');
    const pick = btn('card', 'Choose .apkg', () => { file.value = ''; file.click(); });
    const pull = btn('card', 'Import deck', () => run(async () => ['/api/anki/import/connect', { deck: deck.value }]));
    const opener = btn('card', 'Import Anki', () => {
      bring.hidden = !bring.hidden; opener.setAttribute('aria-expanded', String(!bring.hidden));
      if (!bring.hidden && !importing) { brought.textContent = ''; decks(); }
    });
    opener.setAttribute('aria-expanded', 'false'); deck.hidden = pull.hidden = true;
    bring.append(pick, file, deck, pull, brought); top.append(opener, bring);
    function decks() {
      o.getJSON('/api/anki/decks').then(d => {
        const had = deck.value; deck.replaceChildren(...(d.decks || []).map(name => { const x = mk('option', '', name); x.value = name; return x; }));
        if ((d.decks || []).includes(had)) deck.value = had;
        deck.hidden = pull.hidden = !deck.options.length; if (!d.ok && !importing) brought.textContent = d.error;
      }).catch(() => { if (!importing) brought.textContent = 'The core is not answering.'; });
    }
    /** request() -> Promise of [route, body] */
    async function run(request) {
      if (importing) return; importing = true; pick.disabled = pull.disabled = deck.disabled = true; brought.textContent = 'Importing...';
      try {
        const { body } = await o.postJSON(...await request());
        brought.textContent = body.ok ? importLine(body) : body.error || 'Import failed';
        if (body.added) { refs(); if (o.visible()) load(true); }
      } catch (e) {
        brought.textContent = e.reading ? 'The file could not be read.' : 'The core is not answering.';
      } finally {
        importing = pick.disabled = pull.disabled = deck.disabled = false;
      }
    }
    const base64 = f => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(',')[1] || ''); r.onerror = () => no(Object.assign(new Error('unreadable'), { reading: true })); r.readAsDataURL(f); });
    file.addEventListener('change', () => {
      const f = file.files[0]; if (!f) return;
      if (f.size > MAX_APKG) { brought.textContent = 'This file is over 100 MB. Export it without media.'; return; }
      run(async () => ['/api/anki/import/apkg', { data: await base64(f) }]);
    });

    // ---- the list on the core ----
    const refs = () => o.getJSON('/api/review/refs').then(d => { if (d && Array.isArray(d.refs)) S.refs = new Set(d.refs); }).catch(() => {});
    function add(body) {   // -> {ok, added, ref} or {ok: false, error}
      return o.postJSON('/api/review/add', body).then(r => { const b = r.body || {}; if (r.status !== 200 || !b.ok) return { ok: false, error: b.error || 'It could not be added.' }; S.refs.add(b.ref); return b; })
        .catch(() => ({ ok: false, error: 'The core is not answering.' }));
    }
    function addLast() {
      if (last.disabled) return; last.disabled = true;
      add({ source: 'last' }).then(r => { last.firstChild.textContent = r.ok ? (r.added ? 'Added' : 'Already in review') : r.error; clearTimeout(said); said = setTimeout(() => { last.firstChild.textContent = 'Add last stuck point'; }, 2200); })
        .then(() => { last.disabled = false; if (o.visible()) load(true); });
    }
    /** A button that adds one thing, once: ref names it, body asks for it (it may be a promise). */
    function button(cls, ref, body, say) {
      const has = S.refs.has(ref), b = btn(cls, has ? ADDED : ADD, () => {
        if (b.disabled) return; b.disabled = true;
        Promise.resolve(body()).then(add).then(r => { b.firstChild.textContent = r.ok ? ADDED : ADD; b.disabled = r.ok; if (!r.ok) (say || (t => { b.firstChild.textContent = t; }))(r.error); });
      });
      b.disabled = has; return b;
    }

    // ---- the topic of a record ----
    function tag(t) { const b = mk('button', 'tl-t', t.title); b.type = 'button'; b.addEventListener('click', () => o.topic(t)); return b; }
    /** The topic and the way to change it. named: false where the topic stands beside it already. -> {el, set(topic)} */
    function topicLine(ref, topic, named) {
      const el = mk('div', 'tl'), name = mk('span'), pick = mk('button', 'stu-a'), err = mk('span', 'tl-e'); let all = null; pick.type = 'button'; err.setAttribute('role', 'alert');
      const set = t => { topic = t; name.replaceChildren(...(t && named ? [tag(t)] : [])); name.hidden = !name.firstChild; pick.textContent = t ? 'Change topic' : 'Add topic'; };
      const menu = window.AnagnoStudy.topicMenu({ anchor: pick, none: true, topics: () => all, pick: t => {
        err.textContent = ''; o.postJSON('/api/review/topic', { ref, topic: t && { curriculum_id: t.curriculum_id, topic_id: t.topic_id } }).then(r => { if (r.status !== 200) throw new Error(String(r.status)); set(r.body.topic); }).catch(() => { err.textContent = 'Not saved. Try again.'; }); pick.focus(); } });
      pick.addEventListener('click', () => { if (menu.el.hidden) return; menu.el.scrollIntoView({ block: 'nearest' }); if (!all) window.AnagnoStudy.loadTopics(o.getJSON).then(x => { all = x; menu.loaded(); }); });
      el.append(name, pick, err, menu.el); set(topic); return { el, set };
    }
    /** One record in a list: a card opens here, a question that is no card yet on Footprints. */
    function row(c) {
      const w = mk('div', 'ptw'), b = mk('button', 'pt'), t = mk('span'), card = c.kind === 'card'; b.type = 'button'; o.rich(t, String(c.question || c.label || 'Question').slice(0, 300));
      b.append(t, mk('time', '', card ? dueLine(c.due, new Date()) : o.when(c.ts))); b.addEventListener('click', () => { if (card) location.hash = '#review/card/' + c.id; else o.point(c.id); }); w.append(b); if (c.topic) w.append(tag(c.topic)); return w;
    }

    // ---- the page ----
    function loadList(n) {
      return o.getJSON('/api/review/list').then(d => {
        if (n !== S.n) return; if (!d || !d.ok) throw new Error('no cards'); S.d = null; S.open = false; S.list = d.cards; drawTabs();
        const box = mk('div', 'rv-list'); box.append(...d.cards.filter(c => !S.filter || c.source === S.filter).map(row)); mid.replaceChildren(box.firstChild ? box : mk('p', 'rv-rest', 'No cards here yet.'));
      }).catch(() => { if (n === S.n) lost(); });
    }
    function lost() { S.d = null; S.open = false; S.list = []; drawTabs(); mid.replaceChildren(mk('p', 'rv-rest', 'The core is not answering.')); }
    function drawTabs() {
      every.firstChild.textContent = S.all ? 'Due cards' : 'All cards';
      const c = S.all ? S.list.reduce((m, x) => { m.all++; m[x.source] = (m[x.source] || 0) + 1; return m; }, { all: 0 }) : S.d ? S.d.counts : {}, had = tabs.contains(document.activeElement) ? document.activeElement.dataset.k : null; tabs.textContent = '';
      for (const [k, name, count] of [...(S.session ? [['session', 'This session', 'session']] : []), ...FILTERS]) {
        const on = S.session ? k === 'session' : !S.card && k === S.filter, b = mk('button', 'rv-tab', `${name} ${c[count] || 0}`); b.type = 'button'; b.dataset.k = k; b.setAttribute('aria-pressed', String(on));
        b.addEventListener('click', () => { if (k === 'session') return; const left = S.session || S.card; S.session = S.card = ''; S.filter = k; if (left) o.at(''); load(); }); tabs.append(b); if (had === k) b.focus();
      }
    }
    /** quiet: a card that is being answered stays, only the counts change */
    function load(quiet) {
      const n = ++S.n, q = new URLSearchParams(); clearTimeout(S.timer); if (S.all) return loadList(n); if (S.card) q.set('id', S.card); else if (S.session) q.set('session', S.session); else if (S.filter) q.set('source', S.filter);
      return o.getJSON('/api/review/cards' + (q.size ? '?' + q : '')).then(d => {
        if (n !== S.n) return; if (d && !d.ok && S.card && d.counts) { S.d = d; S.open = false; drawTabs(); mid.replaceChildren(mk('p', 'rv-rest', d.error)); return; }
        if (!d || !d.ok) throw new Error('no cards'); const old = S.d && S.d.card, same = quiet && old && (S.open || d.card && d.card.id === old.id && d.card.reps === old.reps);
        S.d = same ? { ...d, card: old } : d; o.counted(d.counts); drawTabs(); if (!same) draw();
        clearTimeout(S.timer); if (!S.d.card && d.next) S.timer = setTimeout(() => { if (o.visible()) load(true); }, Math.min(36e5, Math.max(1000, Date.parse(d.next) - Date.now() + 500)));
      }).catch(() => { if (n === S.n) lost(); });
    }
    function pictures(list, alt, box, failed) {
      for (const src of list) { const i = mk('img'); i.alt = alt; i.addEventListener('error', () => { i.remove(); if (failed && !box.querySelector('img')) failed(); }); i.src = src; box.append(i); }
    }
    const fitted = (el, cls) => { el.className = cls + sizeOf(el.textContent.length); };
    async function words(text, plain) { return plain && text ? o.math().then(m => notation(text, m), () => text) : text; }
    async function front(c, q, more) {
      const write = async () => { const text = whole(await words(c.question, c.plain)); if (c.source === 'problem') q.replaceChildren(o.md(text)); else o.rich(q, text); fitted(q, c.source === 'anki' ? 'rv-q rv-text' : 'rv-q'); };
      if ((c.images || []).length) { q.className = 'rv-img'; pictures(c.images, 'The problem, as printed', q, write); } else await write();
      if (c.line) { const l = mk('div', 'rv-line'), C = await o.board().catch(() => null); if (!C || C.isProse(c.line)) o.rich(l, c.line); else o.tex(l, C.toTeX(c.line), false); more.append(l); }
      if (c.context) more.append(o.md(c.context));
      if (c.shot) o.picture(c.shot, more);
    }
    async function back(c, a) {
      if (c.answer_by) a.append(mk('p', 'rv-by', c.answer_by));
      if ((c.answer_images || []).length) { const box = mk('div', 'rv-img'); a.append(box); pictures(c.answer_images, 'The answer', box); }
      let text = await words(c.answer, c.answer_plain); if (text && c.source === 'board') text = await o.board().then(C => C.typeset(text), () => text);
      if (text) { if (c.source === 'anki') { const t = mk('div', 'rv-text'); o.rich(t, whole(text)); a.append(t); } else a.append(o.md(whole(text))); a.classList.toggle('long', a.textContent.length > 700); } else if (!(c.answer_images || []).length) a.append(mk('p', 'rv-by', 'No answer is saved for this one yet.'));
    }
    function draw() {
      const c = S.d.card; S.open = S.busy = false; if (!c) { mid.replaceChildren(mk('p', 'rv-rest', restLine(S.d, new Date()))); return; }
      const card = mk('article', 'rv-card'), away = c.source !== 'anki', src = away ? mk('button', 'stu-a rv-src', sourceLine(c, o.when)) : mk('div', 'rv-by rv-src', c.label), q = mk('div', 'rv-q'), more = mk('div', 'rv-more'), acts = mk('div', 'rv-acts');
      if (away) { src.type = 'button'; src.addEventListener('click', () => o.source(c)); } acts.append(btn('card', 'Show answer', show)); S.line = topicLine(c.ref, c.topic || null, true); card.append(src, S.line.el, q, more, acts); mid.replaceChildren(card); o.root.parentNode.scrollTop = 0; front(c, q, more); if (S.d.due === false) show();
    }
    function show() {
      const c = S.d && S.d.card, acts = mid.querySelector('.rv-acts'); if (!c || S.open || !acts) return; S.open = true;
      const a = mk('div', 'rv-a'); if (S.d.due === false) { acts.replaceWith(a, mk('p', 'rv-by rv-next', dueLine(c.due, new Date()))); back(c, a); return; }
      const rates = mk('div', 'rv-rates'); rates.setAttribute('role', 'group'); rates.setAttribute('aria-label', 'How well did you know it?');
      for (const [r, name] of RATINGS) { const b = btn('card', name, () => rate(r)); b.dataset.r = r; b.dataset.tip = 'Key ' + r; b.firstChild.append(mk('small', '', c.intervals[r])); rates.append(b); }
      acts.replaceWith(a, rates); back(c, a);
    }
    function rate(r) {
      const c = S.d && S.d.card; if (!c || !S.open || S.busy || S.d.due === false) return; S.busy = true;
      o.postJSON('/api/review/rate', { id: c.id, rating: r, reps: c.reps }).then(x => { if (x.status !== 200 && x.status !== 409 && x.status !== 404) throw new Error(String(x.status)); S.open = false; if (S.card) { S.card = ''; o.at(''); } return load(); })
        .catch(() => { S.busy = false; const card = mid.querySelector('.rv-card'); if (card && !card.querySelector('.rv-err')) { const e = mk('p', 'rv-err', 'That could not be saved. Try again.'); e.setAttribute('role', 'alert'); card.append(e); } });
    }
    document.addEventListener('keydown', e => {
      if (!o.visible() || e.target.closest('input,textarea,select,dialog,.stu-m')) return; const k = keyOf(e, S.open); if (k === null || k === 'show' && e.target.closest('button')) return;
      if (!S.d || !S.d.card) return; e.preventDefault(); if (k === 'show') show(); else rate(k);
    });
    refs();
    return { add, button, has: ref => S.refs.has(ref), refs, tag, topicLine, row, open(at) { loadSyncButton(); S.session = at.session || ''; S.card = at.card || ''; S.all = !!at.all; if (S.session) S.filter = ''; return load(); },
      event(d) {
        if (d && d.what === 'topic') { const c = S.d && S.d.card; if (c && c.ref === d.ref) { c.topic = d.topic; S.line.set(d.topic); } if (S.all && o.visible()) load(); return; }
        refs(); if (o.visible() && !S.busy) load(true); } };
  }
  const api = { create, problemRef, boardRef, pointRef, sourceLine, sizeOf, keyOf, restLine, dueLine, countLine, importLine, notation, ADD, ADDED };
  if (typeof window !== 'undefined') window.AnagnoReview = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
