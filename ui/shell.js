/* An interface that a plugin brings (core/plugins/shell.py): it is loaded, given its place and the host API below, and taken
   away again without a trace. Also the page Settings > Interface & Plugins. Nothing here runs until the core names one.

   The plugin's script calls  AnagnoShell.register(host => view)  once. `view` may have  parts()  (a switch has changed) and
   unmount().  The host:
     info            what GET /plugins/shell says about it: addresses, wallpapers, ringtones, saved values and files
     parts           {boot, avatar, phone, theme, persona, voice, calls}: which of its parts are on
     root            its own element, with the content of its html
     open(view)      home, curriculum, board, study, review, competition, points, plugins, settings, interface
     place(box)      where the pages stand: {left, top, right, bottom} in px from the edges of the window. rail: with the rail
     adopt(name, el) moves the conversation ('chat') or the input line ('line') into el; both go back by themselves
     send(text)  stop()  mini()  hint(text)  answer(call_id)  seen()  conversation() -> [{me, text, node() -> copies of its nodes}]  figure(ctx, dpr, x, y, w)  level()
     page  state  mic {on, click()}  embedded
     save(key, value)  keep(key, File | null) -> Promise of its address
     lang            the language of the text on the screen, en | zh | ja; '' until the core has said it
     words(map)      {"the page's own English word": "the same in another language"}: the notices, waiting lines and buttons
                     that the page itself shows on Home. null: English again. {n} is a number
     camera          {state: off | starting | on | denied | missing, on, stream, click()}: while it is on, its picture goes with the user's words
     compact(on, box)  the whole window becomes a small widget that floats on the desktop, and back. box: {w, h: its size in px, x, y: where its
                     centre is on the page now, hit: [{x, y, w, h}] the parts that take clicks, if not all of it}. Only root is left on
                     the page then, on nothing. -> false: it cannot (a browser, an older app); true: `compact` events follow
     compacted       {on, small: the window has that size already, failed: it did not shrink}
     canCompact      whether it can be asked for here
     drag(event)     in a pointerdown of the widget: the window follows the pointer. The held element has the class `drag`
     on(name, fn)    compact (compacted), subtitle {text, end, ask: a question waits for an answer} while it is on: the words being said;
                     page, state, turn, emotion, language, camera, call {type: phone_ring | phone_end | phone_missed, ...} */
(() => {
  'use strict';
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  const PARTS = [['boot', 'Boot splash screen'], ['avatar', 'Live2D avatar'], ['phone', 'Phone call overlay'], ['theme', 'Dark theme']];
  const PACK = [['persona', 'Persona'], ['voice', 'Voice'], ['calls', 'Proactive calls']];
  const WAIT = 'anagno.shell';   // the last start had an interface: the built-in one is not shown first
  const store = { get: k => { try { return localStorage.getItem(k); } catch (e) { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* no storage */ } } };
  let make = null;   // what the plugin's script has registered

  /** o: {getJSON, postJSON, stage, page: its element, host: the parts of the API that the page has, look(theme | null): colours, row(shells, name)} */
  function create(o) {
    const html = document.documentElement, S = { d: null, first: true, view: null, root: null, link: null, script: null, on: false, busy: false, err: '', n: 0 };
    const subs = {}, homes = {};
    if (store.get(WAIT) === '1') { html.classList.add('shell-wait'); setTimeout(() => html.classList.remove('shell-wait'), 5000); }
    const load = (tag, attrs) => new Promise((ok, no) => { const n = Object.assign(document.createElement(tag), attrs); n.onload = () => ok(n); n.onerror = () => { n.remove(); no(new Error('not loaded')); }; document.head.append(n); });
    const emit = (name, data) => { for (const fn of subs[name] || []) { try { fn(data); } catch (e) { console.error(e); } } };

    function adopt(name, el) {
      const node = o.nodes[name]; if (!homes[name]) { homes[name] = document.createComment(name); node.before(homes[name]); } el.append(node);
    }
    function giveBack() { for (const name of Object.keys(homes)) { homes[name].replaceWith(o.nodes[name]); delete homes[name]; } }
    function place(box) {
      const px = v => `${Math.round(v)}px`; o.stage.style.inset = [box.top, box.right, box.bottom, box.left].map(px).join(' '); html.classList.toggle('shell-rail', !!box.rail);
    }
    // ---- the window as a small widget ----
    const C = { on: false, small: false, failed: false, w: 0, h: 0, timer: 0 }, compacted = () => ({ on: C.on, small: C.small, failed: C.failed });
    function mark(on, small, failed = false) {
      const was = C.on; Object.assign(C, { on, small, failed }); clearTimeout(C.timer); html.classList.toggle('compact-widget', on);
      if (was && !on) removeEventListener('resize', fits); if (was !== on && o.compacted) o.compacted(on); emit('compact', compacted());
    }
    function fits() {   // the window says itself which size it has: also when the app has brought it back
      const small = innerWidth <= C.w + 2 && innerHeight <= C.h + 2; if (small && !C.small) mark(true, true); else if (!small && C.small) leave();
    }
    function leave() { if (!C.on) return; o.bridge({ type: 'compact', on: false }); mark(false, false); }
    function compact(on, box) {
      if (!on) {   // drawn as the widget until the window is large again
        if (C.on && C.small) { o.bridge({ type: 'compact', on: false }); clearTimeout(C.timer); C.timer = setTimeout(leave, 700); } else leave(); return true;
      }
      if (C.on) return true; if (!S.on || !o.canCompact || !o.canCompact() || !box) return false;
      const { w, h, x = innerWidth / 2, y = innerHeight / 2, hit = [] } = box; if (!(w >= 80 && w <= 800 && h >= 80 && h <= 800)) return false;
      C.w = Math.round(w); C.h = Math.round(h); addEventListener('resize', fits); mark(true, false);
      o.bridge({ type: 'compact', on: true, w: C.w, h: C.h, x, y, hit });
      C.timer = setTimeout(() => { if (C.small) return; o.bridge({ type: 'compact', on: false }); mark(false, false, true); }, 2500); return true;
    }
    function drag(e) {
      if (!C.small || e.button) return; const el = e.currentTarget, x = e.screenX, y = e.screenY; let far = false; el.setPointerCapture(e.pointerId);
      const send = (phase, m) => o.bridge({ type: 'orbMove', phase, dx: m.screenX - x, dy: m.screenY - y });
      const move = m => { if (!far) { if (Math.hypot(m.screenX - x, m.screenY - y) < 5) return; far = true; el.classList.add('drag'); o.bridge({ type: 'orbMove', phase: 'start', dx: 0, dy: 0 }); } send('move', m); };
      const up = m => { el.classList.remove('drag'); el.removeEventListener('pointermove', move); for (const k of ['pointerup', 'pointercancel']) el.removeEventListener(k, up); if (far && m.type === 'pointerup') send('end', m); };
      el.addEventListener('pointermove', move); for (const k of ['pointerup', 'pointercancel']) el.addEventListener(k, up);
    }
    const toBase64 = file => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(',')[1] || ''); r.onerror = () => no(new Error('The file could not be read.')); r.readAsDataURL(file); });
    async function data(body) { const r = await o.postJSON('/plugins/shell/data', body); if (r.status !== 200) throw new Error((r.body && r.body.error) || 'It could not be saved.'); return r.body.url; }

    async function mount(info, parts) {
      const root = S.root = mk('div'); root.id = 'shellRoot'; make = null;
      S.link = await load('link', { rel: 'stylesheet', href: info.style });
      if (info.html) { const text = await fetch(info.html).then(r => { if (!r.ok) throw new Error('not loaded'); return r.text(); }); root.append(...new DOMParser().parseFromString(text, 'text/html').body.childNodes); }
      S.script = await load('script', { src: info.script }); if (!make) throw new Error('nothing registered');
      document.body.prepend(root); html.classList.add('shelled'); S.on = true; colours(); atPage(o.host.page);
      const host = Object.create(o.host, Object.getOwnPropertyDescriptors({ info, get parts() { return S.d.parts; }, root, place, adopt, compact, get compacted() { return compacted(); }, drag, get canCompact() { return !!(o.canCompact && o.canCompact()); }, on: (name, fn) => { (subs[name] ||= []).push(fn); }, save: (key, value) => data({ key, value }), keep: async (key, file) => data({ key, file: file && await toBase64(file) }) }));
      S.view = make(host); store.set(WAIT, '1');
    }
    function unmount() {
      leave();
      if (S.view && S.view.unmount) { try { S.view.unmount(); } catch (e) { console.error(e); } }
      giveBack(); for (const k of Object.keys(subs)) delete subs[k]; for (const k of ['root', 'link', 'script']) { if (S[k]) S[k].remove(); S[k] = null; }
      S.view = null; S.on = false; o.stage.style.inset = ''; html.classList.remove('shelled', 'shell-home', 'shell-rail', 'shell-theme'); store.set(WAIT, '0'); o.host.hint(''); if (o.host.words) o.host.words(null); o.look(null);
    }
    function colours() { html.classList.toggle('shell-theme', !!theme()); o.look(theme()); }
    const theme = () => (S.on && S.d.active && S.d.parts.theme ? S.d.active.theme : null);
    function atPage(name) { html.classList.toggle('shell-home', S.on && name === 'home'); emit('page', name); }

    /** What the core says now. The page is loaded again for an interface that starts later: its policy comes with the page */
    async function sync() {
      const n = ++S.n, d = await o.getJSON('/plugins/shell').catch(() => null); if (n !== S.n) return;
      if (!d || !d.ok) { html.classList.remove('shell-wait'); return; }   // an older core, or none: what is shown stays
      clearTimeout(S.again); if (d.switching) S.again = setTimeout(sync, 3000);   // it waits for an idle moment; asking applies it
      const was = S.d; S.d = d; o.row(d.shells.length > 0, d.active ? d.active.name : 'Anagno');
      const id = d.active && `${d.active.id} ${d.active.version}`, before = was && was.active && `${was.active.id} ${was.active.version}`;
      if (id && !S.on && !S.first && id !== S.failed) { store.set(WAIT, '1'); location.reload(); return; }
      if (S.on && id !== before) { unmount(); if (id) { location.reload(); return; } }
      else if (S.on && JSON.stringify(d.parts) !== JSON.stringify(was.parts)) { colours(); if (S.view && S.view.parts) S.view.parts(); }
      else if (id && S.first) {
        S.first = false;
        try { await mount(d.active, d.parts); } catch (e) { console.error(e); S.failed = id; unmount(); S.err = `${d.active.name} could not be started.`; }
      }
      S.first = false; html.classList.remove('shell-wait'); draw();
    }

    // ---- Settings > Interface & Plugins ----
    async function act(route, body) {
      if (S.busy) return; S.busy = true; S.err = ''; draw();
      const r = await o.postJSON('/plugins/shell' + route, body).catch(() => null); S.busy = false;
      if (!r || r.status !== 200) S.err = (r && r.body && r.body.error) || 'The core is not answering.';
      await sync(); draw();
    }
    const sec = (title, ...kids) => { const s = mk('section', 'sec'); s.append(mk('h2', '', title), ...kids); return s; };
    function choice(id, name) {
      const b = mk('button', 'ui-opt'), on = (S.d.active ? S.d.active.id : S.d.pending ? S.d.chosen : null) === id; b.type = 'button'; b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', String(on)); b.disabled = S.busy; b.dataset.v = 'ui:' + id;
      b.append(mk('i'), mk('span', '', name)); b.addEventListener('click', () => { if (!on) act('', { id }); }); return b;
    }
    function toggle([key, name]) {
      const r = mk('div', 'r'), k = mk('div', 'k', name), b = mk('button', 'tg'); k.id = 'uiK' + key; b.type = 'button'; b.dataset.v = key; b.disabled = S.busy; b.setAttribute('role', 'switch'); b.setAttribute('aria-labelledby', k.id);
      b.setAttribute('aria-checked', String(S.d.parts[key])); b.append(mk('i')); b.addEventListener('click', () => act('/parts', { [key]: !S.d.parts[key] })); r.append(k, b); return r;
    }
    function draw() {
      const el = o.page; if (el.hidden || !S.d) return; const at = el.contains(document.activeElement) && document.activeElement.dataset.v, a = S.d.active, col = mk('div', 'col');
      const back = mk('button', 'b util back'), f = mk('span', 'f', 'Settings'), ch = mk('span', 'pl-chev', '›'); back.type = 'button'; ch.setAttribute('aria-hidden', 'true'); f.prepend(ch); back.append(f); back.addEventListener('click', () => o.host.open('settings'));
      const group = mk('div'); group.setAttribute('role', 'radiogroup'); group.setAttribute('aria-label', 'Active UI shell'); group.append(...S.d.shells.map(s => choice(s.id, s.name)), choice(null, 'Anagno (default Paper-Ink)'));
      col.append(back, mk('h1', '', 'Interface & Plugins')); if (S.err) { const e = mk('p', 'pl-err', S.err); e.setAttribute('role', 'alert'); col.append(e); }
      col.append(sec('Active UI shell', group)); if (S.d.pending) col.append(mk('p', 'pl-wait', 'It starts at the next idle moment.'));
      if (a) { const of = list => list.filter(([k]) => k in S.d.parts).map(toggle); col.append(sec(`${a.name} UI modules`, ...of(PARTS)), sec('Companion pack', ...of(PACK))); }
      el.replaceChildren(col); if (at) { const b = el.querySelector(`[data-v="${at}"]`); if (b) b.focus(); }
    }
    return { get on() { return S.on; }, get compact() { return C.on; }, leave, sync, emit, page: atPage, open: () => { draw(); sync(); } };
  }
  window.AnagnoShell = { create, register: fn => { make = fn; } };
})();
