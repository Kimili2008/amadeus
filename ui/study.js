/* STUDY-ROOM: the slip that sets up a study session, the caption beside the mini orb, and the sessions on Footprints.
   The core (core/study_room.py) keeps the session and decides what may end it; this only shows it. */
(() => {
  'use strict';
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  function btn(cls, text, go) { const b = mk('button', 'b ' + cls); b.type = 'button'; b.append(mk('span', 'f', text)); b.addEventListener('click', go); return b; }
  const face = (b, text) => { b.firstChild.textContent = text; };
  const clock = t => new Date(t).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  const count = (n, one) => `${n} ${one}${n === 1 ? '' : 's'}`;

  /** "Social, video and games are blocked until 15:40." Past four names the rest is a number. */
  function blockedLine(labels, until) {
    if (!labels.length) return 'Choose at least one category to block.';
    const low = labels.map((l, i) => (i ? l.toLowerCase() : l)), shown = low.length > 4 ? [...low.slice(0, 3), `${low.length - 3} more`] : low;
    const words = shown.length > 1 ? `${shown.slice(0, -1).join(', ')} and ${shown[shown.length - 1]}` : shown[0];
    return `${words} ${shown.length > 1 || /[^s]s$/.test(words) && !/(news|politics)$/i.test(words) ? 'are' : 'is'} blocked until ${until}.`;
  }
  const minutesLeft = (end, now) => Math.max(0, Math.ceil((end - now) / 60000));
  const took = s => (s.actual_minutes < 1 ? 'under 1 min' : `${Math.round(s.actual_minutes)} min`);
  const sessionLine = s => [s.stuck_points.length ? count(s.stuck_points.length, 'stuck point') : 'No stuck points', ...(s.cards_added ? [`${count(s.cards_added, 'card')} added to review`] : [])].join(', ');
  const reviewHash = id => '#review/session/' + id;

  // ---- the topic menu: every topic of every curriculum, by name. The slip has it, and a review card or a saved question (review.js) ----
  function loadTopics(getJSON) {
    return getJSON('/api/curricula').then(d => Promise.all(((d && d.curricula) || []).map(c => getJSON('/api/curriculum/' + encodeURIComponent(c.id)).catch(() => null))))
      .then(docs => docs.filter(d => d && Array.isArray(d.topics)).map(d => ({ id: d.id, subject: d.subject, topics: d.topics.map(t => ({ curriculum_id: d.id, topic_id: t.id, title: t.title })) }))).catch(() => []);
  }
  /** o: {anchor: the button that opens it, topics() -> as loadTopics, or null while they load, pick(topic), none: also "No topic", which picks null} */
  function topicMenu(o) {
    const el = mk('div', 'stu-m'), find = mk('input'), rows = mk('div', 'stu-ml'); el.hidden = true; el.append(find, rows); o.anchor.setAttribute('aria-expanded', 'false');
    Object.assign(find, { type: 'text', placeholder: 'Find a topic', spellcheck: false }); find.setAttribute('aria-label', 'Find a topic');
    const outside = e => { if (!el.contains(e.target) && e.target !== o.anchor) open(false); }, take = t => { open(false); o.pick(t); };
    function open(on) {
      el.hidden = !on; o.anchor.setAttribute('aria-expanded', String(on)); document.removeEventListener('pointerdown', outside); if (!on) return;
      document.addEventListener('pointerdown', outside); find.value = ''; draw(); find.focus();
    }
    function draw() {
      const q = find.value.trim().toLowerCase(), all = o.topics(); rows.textContent = ''; if (!all) { rows.append(mk('p', 'stu-n', 'Loading')); return; }
      if (o.none && !q) rows.append(btn('util', 'No topic', () => take(null)));
      let some = false; for (const c of all) {
        const hits = c.topics.filter(t => !q || t.title.toLowerCase().includes(q)); if (!hits.length) continue; some = true; rows.append(mk('p', 'stu-n', c.subject));
        for (const t of hits) rows.append(btn('util', t.title, () => take(t)));
      }
      if (!some) rows.append(mk('p', 'stu-n', all.length ? 'No topic has that name.' : 'There is no curriculum yet.'));
    }
    find.addEventListener('input', draw); o.anchor.addEventListener('click', () => open(el.hidden));
    el.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); open(false); o.anchor.focus(); } });
    return { el, open, loaded() { if (!el.hidden) draw(); } };
  }

  /** One finished session as Footprints shows it. */
  function entry(s, when) {
    const w = mk('div', 'stu-e'), top = mk('div', 'stu-et'); top.append(mk('h3', '', `${s.goal}, ${took(s)}`), mk('time', '', when)); w.append(top, mk('p', '', sessionLine(s)));
    if (s.cards_added) { const a = mk('a', 'stu-a', `Review ${count(s.cards_added, 'new card')}`); a.href = reviewHash(s.id); w.append(a); }
    return w;
  }

  /** o: {page, home, icon, cap, getJSON, postJSON, open, close, orb, ended, changed} */
  function create(o) {
    const S = { active: null, end: 0, minutes: 50, custom: false, strict: false, info: null, off: new Set(), topic: null, topics: null, busy: false, error: '' };
    let ui = null;

    // ---- the running session: one line, on Home and beside the orb ----
    function lineOf(where) {
      const w = mk('div', 'stu-w'), t = mk('div', 'stu-t'), goal = mk('span', 'stu-g'), left = mk('span'), lock = mk('p'), stop = btn('card', 'End session', end); t.append(goal, left); w.append(t, lock, stop); where.append(w);
      return { w, draw() {
        const a = S.active; w.hidden = !a; if (!a) return; const n = minutesLeft(S.end, Date.now());
        goal.textContent = a.goal; goal.title = a.goal; left.textContent = `, ${n}m left`; lock.hidden = !a.strict; lock.textContent = `Locked until ${clock(S.end)}`; stop.hidden = a.strict; } };
    }
    const start = btn('card', 'Start studying', () => o.open()); o.home.append(start);
    const lines = [lineOf(o.home), lineOf(o.cap)];
    function draw() {
      start.hidden = !!S.active; for (const l of lines) l.draw();
      const name = S.active ? 'Study session' : 'Start studying'; o.icon.dataset.tip = name; o.icon.setAttribute('aria-label', name); o.icon.classList.toggle('live', !!S.active);
    }
    function take(a) {
      const was = S.active; S.active = a || null; S.end = a ? Date.parse(a.end) : 0; draw(); if (!!was !== !!a) { if (ui) render(); o.changed(); }
      if (was && !a) o.ended();
    }
    const load = () => o.getJSON('/study/room').then(d => { if (d && d.ok) take(d.active); }).catch(() => {});
    function end() {
      if (S.busy) return; S.busy = true;
      o.postJSON('/study/room/end', {}).then(load, load).then(() => { S.busy = false; });
    }
    setInterval(() => { if (!S.active) return; draw(); if (Date.now() >= S.end) load(); }, 1000);
    setInterval(load, 20000);

    // ---- the slip ----
    const labels = () => (S.info ? S.info.categories.filter(c => !S.off.has(c.id)) : []);
    const limit = () => (S.strict && S.info ? S.info.max_minutes : 480);
    function minutes() { const n = S.custom ? Number(ui.own.value) : S.minutes; return Number.isInteger(n) && n > 0 ? n : 0; }
    function refresh() {
      if (!ui || !ui.go) return; const n = minutes(), info = S.info, ok = !!(info && info.available), long = n > limit();
      ui.durs.forEach(([b, v]) => b.setAttribute('aria-checked', String(S.custom ? v === 0 : v === S.minutes))); ui.ownBox.hidden = !S.custom;
      ui.lock.disabled = !ok; ui.lock.setAttribute('aria-checked', String(S.strict)); ui.why.textContent = info && !ok ? info.reason : ''; ui.why.hidden = !ui.why.textContent;
      ui.block.hidden = !S.strict; for (const b of ui.cats.children) b.setAttribute('aria-pressed', String(!S.off.has(b.dataset.id)));
      const on = labels(); ui.note.textContent = ''; let note = ['Nothing is blocked. End anytime.'];
      if (long) note = [S.strict ? `A strict lock can last ${limit()} minutes at most.` : `A session can last ${limit()} minutes at most.`];
      else if (S.strict) note = on.length ? [blockedLine(on.map(c => c.label), clock(Date.now() + n * 60000)), 'You can’t end early.'] : [blockedLine([], '')];
      note.forEach((t, i) => { if (i) ui.note.append(mk('br')); ui.note.append(t); });
      face(ui.go, S.strict ? (n ? `Lock in for ${n}m` : 'Lock in') : 'Start studying');
      ui.go.disabled = S.busy || !n || long || !ui.goal.value.trim() || (S.strict && !on.length); ui.err.textContent = S.error; ui.err.hidden = !S.error;
    }
    function begin() {
      if (ui.go.disabled) return; S.busy = true; S.error = ''; refresh();
      const goal = ui.goal.value.trim(), topic = S.topic && S.topic.title === goal ? S.topic : null;
      o.postJSON('/study/room/start', { goal, minutes: minutes(), topic, strict: S.strict, blocklist: S.strict ? labels().map(c => c.id) : [] }).then(r => {
        S.busy = false; if (r.status === 200 && r.body && r.body.ok) { S.topic = null; ui = null; take(r.body.active); o.close(); o.orb(true); return; }
        S.error = (r.body && r.body.error) || 'The session could not start.'; if (r.body && r.body.strict_unavailable) setup(); refresh();
      }).catch(() => { S.busy = false; S.error = 'The core is not answering.'; refresh(); });
    }
    function setup() {   // asked each time the slip opens: the helper may have come or gone
      const none = reason => ({ available: false, reason, categories: [], max_minutes: 120 });
      return o.getJSON('/study/room/setup').then(d => { S.info = (d && d.strict) || none('The running core has no study room yet. Restart Amadeus.'); }).catch(() => { S.info = none('The core is not answering.'); }).then(() => {
        if (!S.info.available) S.strict = false; if (!ui || !ui.cats) return; ui.cats.textContent = '';
        for (const c of S.info.categories) {
          const b = btn('card', c.label, () => { if (S.off.has(c.id)) S.off.delete(c.id); else S.off.add(c.id); refresh(); });
          b.dataset.id = c.id; b.title = [c.sites && count(c.sites, 'site'), c.apps && count(c.apps, 'app')].filter(Boolean).join(', '); ui.cats.append(b);
        }
        refresh(); });
    }
    function render() {
      const slip = mk('div', 'stu-slip'); slip.append(mk('h2', '', 'Study room')); o.page.textContent = ''; o.page.append(slip);
      if (S.active) { ui = { }; const l = lineOf(slip); l.draw(); lines[2] = l; const row = mk('div', 'stu-row'); row.append(btn('util', 'Back', () => o.close())); slip.append(row); return; }
      lines.length = 2; ui = { durs: [] }; const lab = (text, id) => { const l = mk('div', 'stu-l', text); l.id = id; return l; };
      const box = mk('div', 'stu-in'); ui.goal = mk('input'); Object.assign(ui.goal, { type: 'text', maxLength: 120, spellcheck: false, autocomplete: 'off' }); ui.goal.setAttribute('aria-labelledby', 'stuGoal');
      ui.pick = mk('button', 'stu-a', 'Pick a topic'); ui.pick.type = 'button';
      ui.menu = topicMenu({ anchor: ui.pick, topics: () => S.topics, pick: t => { S.topic = t; ui.goal.value = t.title; refresh(); ui.goal.focus(); } }); box.append(ui.goal, ui.pick, ui.menu.el);
      ui.goal.addEventListener('input', refresh); ui.goal.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing && !S.strict) begin(); });   // a lock takes a click of its own
      const set = mk('div', 'stu-set'); set.setAttribute('role', 'radiogroup'); set.setAttribute('aria-labelledby', 'stuDur');
      for (const [text, v] of [['25m', 25], ['50m', 50], ['90m', 90], ['Custom', 0]]) { const b = btn('card', text, () => { S.custom = !v; if (v) S.minutes = v; refresh(); if (!v) ui.own.focus(); }); b.setAttribute('role', 'radio'); ui.durs.push([b, v]); set.append(b); }
      ui.ownBox = mk('label', 'stu-own'); ui.own = mk('input'); Object.assign(ui.own, { type: 'text', inputMode: 'numeric', maxLength: 3, value: String(S.minutes) }); ui.own.setAttribute('aria-label', 'Minutes'); ui.ownBox.append(ui.own, 'minutes'); ui.own.addEventListener('input', refresh); set.append(ui.ownBox);
      const lockRow = mk('div', 'stu-lock'); ui.lock = mk('button', 'tg'); ui.lock.type = 'button'; ui.lock.id = 'stuStrict'; ui.lock.append(mk('i')); ui.lock.setAttribute('role', 'switch'); ui.lock.setAttribute('aria-labelledby', 'stuLock');
      ui.lock.addEventListener('click', () => { S.strict = !S.strict; S.error = ''; refresh(); }); lockRow.append(lab('Strict lock', 'stuLock'), ui.lock); ui.why = mk('p', 'stu-why');
      ui.block = mk('div', 'stu-block'); ui.cats = mk('div', 'stu-set'); ui.cats.setAttribute('role', 'group'); ui.cats.setAttribute('aria-labelledby', 'stuBlock'); ui.block.append(lab('Blocklist', 'stuBlock'), ui.cats);
      ui.note = mk('p', 'stu-note'); ui.err = mk('p', 'stu-why'); ui.err.setAttribute('role', 'alert'); const row = mk('div', 'stu-row'); ui.go = btn('pri', 'Start studying', begin); row.append(ui.go, btn('util', 'Cancel', () => o.close()));
      slip.append(lab('Goal', 'stuGoal'), box, lab('Duration', 'stuDur'), set, lockRow, ui.why, ui.block, ui.note, ui.err, row); refresh();
    }
    setInterval(() => { if (ui && ui.go && S.strict && !o.page.hidden) refresh(); }, 5000);   // the end time moves on while the slip is open

    draw(); load();
    return { load, get active() { return S.active; },
      show() { S.error = ''; S.strict = false; S.info = null; S.topics = null; render(); if (S.active) return; ui.goal.focus(); setup(); loadTopics(o.getJSON).then(all => { S.topics = all; if (ui && ui.menu) ui.menu.loaded(); }); } };
  }
  window.AnagnoStudy = { create, entry, loadTopics, topicMenu, blockedLine, minutesLeft, sessionLine, took, reviewHash };
})();
