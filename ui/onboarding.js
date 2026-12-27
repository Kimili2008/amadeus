/* First steps on Home. Checks follow successful actions. */
(() => {
  'use strict';
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  function btn(cls, text, go) { const b = mk('button', 'b ' + cls); b.type = 'button'; b.append(mk('span', 'f', text)); b.addEventListener('click', go); return b; }
  function sign(d, name) {
    const NS = 'http://www.w3.org/2000/svg', s = document.createElementNS(NS, 'svg'), p = document.createElementNS(NS, 'path'); s.setAttribute('viewBox', '0 0 24 24'); p.setAttribute('d', d);
    if (name) { s.setAttribute('role', 'img'); s.setAttribute('aria-label', name); } else s.setAttribute('aria-hidden', 'true'); s.append(p); return s;
  }
  const TICK = 'M5 12.6l4.6 4.6L19 7.4';
  const STEPS = [['curriculum', 'Open the guide or your own topic list'], ['study', 'Start a study session'], ['practice', 'Work on a problem, use the Board or rate a review card'], ['plugins', 'Explore packs in Plugins']];

  /** Which step an answered call has done, or ''. page: the page that is open; path: without its query; r: {status, body} */
  function stepOf(page, method, path, sent, r) {
    const b = r && r.body; if (!b || r.status !== 200 || b.ok === false) return '';
    if (method === 'GET') {
      if (page === 'curriculum' && /^\/api\/curriculum\/[^/]+$/.test(path) && Array.isArray(b.topics)) return 'curriculum';   // the study slip reads the same lists on its own page
      return page === 'plugins' && path === '/plugins' && Array.isArray(b.plugins) ? 'plugins' : '';
    }
    if (path === '/study/room/start') return b.active ? 'study' : '';
    if (path === '/api/review/rate') return 'practice';
    return path === '/api/board/save' && Object.keys((sent && sent.items) || {}).length ? 'practice' : '';   // an empty board is not used yet
  }
  function create(o) {
    let s = null, shown = '', sent = new Set();   // sent: steps on their way to the core
    const slip = mk('section', 'on-s');
    slip.setAttribute('aria-label', 'First steps'); slip.hidden = true; o.home.append(slip);
    function take(d) { if (!d || !Array.isArray(d.done) || !Array.isArray(d.steps)) return; s = d; o.ready(); draw(); }
    let last = Promise.resolve();   // one after the other, so that an older answer never comes last
    const post = body => (last = last.catch(() => {}).then(() => o.postJSON('/settings/onboarding', body)).then(r => { if (r.status !== 200) throw new Error(String(r.status)); take(r.body); }));
    /** shown at once, then as the core has it */
    function change(body, now) { if (!s) return; Object.assign(s, now); draw(); post(body).catch(() => {}); }
    function done(step) {
      if (!step || !s || !s.list || s.done.includes(step) || sent.has(step)) return;
      sent.add(step); post({ done: step }).catch(() => {}).then(() => sent.delete(step));
    }
    /** postJSON or getJSON of a page, watched: the page gets the same answers */
    const watchGet = get => path => get(path).then(b => { done(stepOf(o.page(), 'GET', path.split('?')[0], null, { status: 200, body: b })); return b; });
    const watchPost = send => (path, body) => send(path, body).then(r => { done(stepOf(o.page(), 'POST', path, body, r)); return r; });

    function draw() {
      const now = JSON.stringify(s); if (!s || now === shown) return; shown = now;
      slip.hidden = !s.list; if (!s.list) return;
      const had = slip.contains(document.activeElement);
      slip.textContent = '';
      const top = mk('div', 'on-h', 'First steps '), ul = mk('ul');
      top.append(mk('span', 'n', `· ${s.done.length} of ${STEPS.length}`));
      for (const [step, text] of STEPS) {
        const li = mk('li'); if (s.done.includes(step)) { li.className = 'done'; li.append(text, sign(TICK, 'Done')); } else { const b = mk('button', '', text); b.type = 'button'; b.addEventListener('click', () => o.go(step)); li.append(b); } ul.append(li);
      }
      slip.append(top, ul, btn('util', 'Dismiss', () => change({ close: 'list' }, { list: false }))); if (had) slip.querySelector('button').focus();
    }
    return {
      load: () => o.getJSON('/settings/onboarding').then(take).catch(() => {}), draw, done, watchGet, watchPost,
      replay: () => post({ replay: true }).then(() => s.guide),
    };
  }
  const api = { create, stepOf, STEPS };
  if (typeof window !== 'undefined') window.AnagnoOnboarding = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
