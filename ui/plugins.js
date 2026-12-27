/* PLUGINS: the page behind the plug icon of the rail. Browse (catalog, an address, a .zip on this Mac), the check before a
   plugin is switched on, and the plugin in use. The core decides everything (core/plugins/api.py); after each action the
   page asks it again, so a switch always shows what the core really has. Text from a plugin is only ever set as text. */
(() => {
  'use strict';
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  function btn(cls, text, go) { const b = mk('button', 'b ' + cls); b.type = 'button'; b.append(mk('span', 'f', text)); if (go) b.addEventListener('click', go); return b; }

  const NOTE = 'Plugins contain only data: text, voice files and colors. Only a private plugin can bring its own interface, which runs code in this window.';
  const SCREEN = 'Screen control (Freefall) stays in Settings.';
  const CALLS = ['calls', 'idle_opener'];
  const WHY = {
    bad_url: 'Use an https address, without a user name or a special port.',
    unsafe_address: 'That address does not lead to a public server.',
    hash_mismatch: 'The file does not match the expected SHA-256. Nothing was installed.',
    not_found: 'There is no file at that path.',
    not_installed: 'This plugin is no longer installed.',
    no_catalog: 'No catalog is set up.',
    not_in_catalog: 'The catalog no longer has this plugin.',
    private_plugin: 'This pack is marked private, so a catalog may not offer it.',
    too_large: 'The pack is too large.',
    bad_zip: 'This is not a usable .zip file.',
    unsafe_zip: 'The pack has files that are not allowed. Nothing was installed.',
    file_type: 'The pack has a file type that is not allowed. Nothing was installed.',
    offline: 'The download failed. Check the address and the connection.',
    timeout: 'The download took too long.',
    http_error: 'The server did not give the file.',
    bad_catalog: 'The catalog could not be read.',
    busy: 'The plugin is in use right now. Try again in a moment.',
    not_removable: 'This plugin is not in the plugins folder of the app, so it cannot be removed here.',
    disk_error: 'It could not be saved on this Mac.',
    auth_required: 'This page has lost its access to the core. Reload the window.',
  };
  /** What went wrong, in plain words. r: {status, body} of a POST */
  function why(r) {
    const b = (r && r.body) || {};
    if (b.code === 'invalid_plugin') return 'This is not a valid plugin: ' + (b.error || 'no reason given') + '.';
    if (WHY[b.code]) return WHY[b.code];
    if (r && r.status === 404) return 'This core does not know this action yet. Restart it.';
    return b.error ? 'It did not work: ' + b.error + '.' : 'It did not work. Try again.';
  }
  const packOf = p => (p.distribution === 'shareable' ? 'Shareable' : 'Private pack');
  const shorten = h => (h.length > 24 ? h.slice(0, 12) + '…' + h.slice(-8) : h);
  const asks = p => Object.keys(p.capabilities || {});
  /** Does the pack bring a look of its own? `base` is the built-in entry of the list. */
  function hasLook(p, base) {
    const own = p.theme || {}, plain = (base && base.theme) || {};
    return Object.keys(own).some(k => own[k] !== plain[k]) || Object.keys(p.theme_dark || {}).length > 0 || !!(p.look && p.look.type !== 'orrery') || (p.assets || []).some(a => a.startsWith('look.'));
  }
  /** What the pack can change, by its plain names. */
  function parts(p, base) {
    return ['Persona', ...(p.voice ? ['Voice'] : []), ...(hasLook(p, base) ? ['Look'] : []), ...(CALLS.some(c => asks(p).includes(c)) ? ['Calls & proactive'] : []), ...(p.shell ? ['Interface, with its own code'] : [])];
  }
  /** One switch for several capabilities: on only when all that the plugin asks for are on. `some`: the ones that are */
  function stateOf(p, caps) {
    const mine = caps.filter(c => asks(p).includes(c)), some = mine.filter(c => p.capabilities[c].granted && p.capabilities[c].module);
    return { mine, some, on: mine.length > 0 && some.length === mine.length };
  }
  /** The SHA-256 of an install, or of a later check. Verified = there was an expected hash and it matched; nothing else is */
  function shaState(v) {
    if (v.unchanged === false) return { text: 'Changed since it was installed', hash: v.files_sha256 };
    if (v.verified === true) return { text: 'Verified', hash: v.sha256 || '' };
    return { text: 'No expected hash provided', hash: v.sha256 || v.files_sha256 || '' };
  }
  function checkLine(v) {
    if (v.unchanged === false) return 'The files have changed since this pack was installed. Digest of the files now:';
    if (v.verified === true) return 'Verified. The pack matched its expected SHA-256, and no file has changed since.';
    if (v.unchanged === true) return 'No file has changed since the install. No expected hash was provided, so the pack is not verified. Its SHA-256:';
    return 'The pack is valid, but there is no record of its install to compare with. Digest of the files:';
  }
  /** A path as people paste it: quotes around it, or a file:// address */
  function cleanPath(t) {
    t = String(t).trim().replace(/^(['"])(.*)\1$/, '$2');
    if (/^file:\/\//i.test(t)) { try { t = decodeURIComponent(t.replace(/^file:\/\/(localhost)?/i, '')); } catch (_) { /* as it is */ } }
    return t;
  }

  /** o: {root, getJSON, postJSON, visible(), look() -> 'companion' | 'paper', reload() (theme and names of the page)} */
  function create(o) {
    const S = { view: 'auto', asked: false, d: null, voice: null, cat: null, err: '', busy: '', sure: '', check: null, n: 0, timer: null, drawn: '' };
    const col = mk('div', 'col'); o.root.append(col);
    const post = (route, body) => o.postJSON('/plugins/' + route, body || {}).then(r => { if (r.status !== 200 || !r.body || !r.body.ok) throw new Error(why(r)); return r.body; }, () => { throw new Error('The core is not answering.'); });
    const base = () => S.d.plugins.find(p => p.builtin), byId = id => S.d.plugins.find(p => p.id === id && !p.builtin);
    /** the plugin that is on, or that comes on at the next idle moment */
    const current = () => (S.d.pending && S.d.pending !== 'default' && byId(S.d.pending)) || byId(S.d.active) || null;

    // ---- asking the core ----
    function load(force) {
      const n = ++S.n; clearTimeout(S.timer);
      return Promise.all([o.getJSON('/plugins'), o.getJSON('/settings/voice').catch(() => null)]).then(([d, v]) => {
        if (n !== S.n) return; if (!d || !Array.isArray(d.plugins)) throw new Error('older core');
        S.d = d; S.voice = v && Array.isArray(v.speaking) ? v : null; draw(force);
        if (d.pending) S.timer = setTimeout(() => { if (o.visible() && !S.busy) load(); }, 2500);
      }).catch(e => { if (n !== S.n) return; S.d = null; S.drawn = ''; col.replaceChildren(mk('h1', '', 'Plugins'), mk('p', '', e.message === 'older core' ? 'Plugins are available after the core is restarted.' : 'The core is not answering.')); });
    }
    function loadCatalog() {
      S.cat = null; S.asked = true; draw();
      return o.getJSON('/plugins/catalog').then(c => { S.cat = c && c.status ? c : { status: 'unavailable', plugins: [] }; }, () => { S.cat = { status: 'unavailable', plugins: [] }; }).then(() => draw());
    }
    /** One action at a time. `name` marks its button while it runs */
    async function run(name, job) {
      if (S.busy) return; S.busy = name; S.err = ''; draw(true);
      try { await job(); } catch (e) { S.err = e.message; }
      S.busy = ''; await load(true);
    }

    // ---- the check before a plugin is switched on ----
    /** p: its entry in the list. sha: an install reply or a check. from: where it came from ('' = it was here already) */
    function confirm(p, sha, from) {
      const dlg = mk('dialog', 'sub-d pl-d'), h = mk('h2', '', `${from ? 'Install' : 'Enable'} ${p.name}`), dl = mk('dl'), s = shaState(sha), dd = mk('dd', '', s.text), can = mk('dd');
      h.id = 'plDlgT'; dlg.setAttribute('aria-labelledby', h.id); if (s.hash) dd.append(digest(s.hash));
      for (const x of parts(p, base())) can.append(mk('div', '', x));
      dl.append(mk('dt', '', 'SHA-256'), dd, mk('dt', '', 'Can change'), can);
      const err = mk('p', 'pl-err'); err.setAttribute('role', 'alert');
      const no = btn('util', 'Cancel', () => dlg.close()), yes = btn('pri', from ? 'Install & enable' : 'Enable', async () => {
        if (yes.disabled) return; yes.disabled = no.disabled = true; err.textContent = ''; S.err = '';
        try { await post('enable', { id: p.id }); } catch (e) { err.textContent = e.message; yes.disabled = no.disabled = false; return; }
        try { await allow(p, asks(p), true); } catch (e) { S.err = `${p.name} is on, but its permissions were not saved. ${e.message}`; }
        S.view = 'auto'; S.check = null; dlg.close(); o.reload();
      });
      const end = mk('div', 'end'); end.append(no, yes);
      dlg.append(h, mk('p', '', `${packOf(p)}, v${p.version}${from ? ', from ' + from : ''}`), dl, mk('p', '', SCREEN), err, end);
      dlg.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); if (yes.disabled) e.preventDefault(); } });   // Escape closes this, not the page
      dlg.addEventListener('close', () => { dlg.remove(); load(true); });
      document.body.append(dlg); dlg.showModal(); yes.focus();
    }
    function digest(hash) {
      const b = mk('button', 'stu-a pl-sha', shorten(hash)); b.type = 'button'; b.title = hash; b.setAttribute('aria-label', 'Copy SHA-256 ' + hash);
      b.addEventListener('click', () => Promise.resolve().then(() => navigator.clipboard.writeText(hash)).then(() => 'Copied', () => 'Not copied').then(t => { b.textContent = t; setTimeout(() => { b.textContent = shorten(hash); }, 1600); }));
      return b;
    }
    /** Installed now, not switched on: Cancel in the dialog leaves it like that */
    const install = (name, route, body, from) => run(name, async () => {
      const r = await post(route, body); S.sure = ''; if (route === 'import' || body.url) clearForms();
      const d = await o.getJSON('/plugins'); S.d = d; const p = byId(r.id); if (!p) throw new Error('It was installed, but the core does not list it.');
      if (S.cat && S.cat.status === 'ok') loadCatalog();
      confirm(p, r, from);
    });
    const turnOn = p => run('on:' + p.id, async () => { confirm(p, await post('verify', { id: p.id }), ''); });

    // ---- what the plugin may do ----
    /** Granted to this plugin and switched on in the core, or neither. The grant is always sent as the whole list */
    async function allow(p, caps, on) {
      if (!caps.length) return;
      const now = asks(p).filter(c => p.capabilities[c].granted), want = asks(p).filter(c => (caps.includes(c) ? on : now.includes(c)));
      await post('grant', { id: p.id, capabilities: want });
      await post('modules', Object.fromEntries(caps.map(c => [c, on])));
    }

    // ---- drawing ----
    const word = (name, text, doing) => (S.busy === name ? doing : text);
    function act(cls, name, text, doing, go) { const b = btn(cls, word(name, text, doing), go); b.disabled = !!S.busy; b.dataset.v = name; return b; }
    function item(name, sub, ...right) {
      const r = mk('div', 'r it'), l = mk('div'); l.append(mk('div', 'k', name)); if (sub) l.append(mk('p', '', sub));
      const v = mk('div', 'pl-v'); v.append(...right); r.append(l, v); return r;
    }
    const sec = (title, ...kids) => { const s = mk('section', 'sec'); if (title) s.append(mk('h2', '', title)); s.append(...kids); return s; };
    const removeRow = p => {   // asked once more, in its place
      const row = mk('div', 'acts'), q = mk('p', 'pl-q', `Remove ${p.name || p.id} from this Mac?`);
      row.append(q, act('util', 'keep', 'Cancel', '', () => { S.sure = ''; draw(true); }), act('card', 'rm:' + p.id, 'Remove', 'Removing', () => run('rm:' + p.id, async () => { S.sure = ''; await post('uninstall', { id: p.id }); S.check = null; S.view = 'auto'; if (S.cat && S.cat.status === 'ok') loadCatalog(); o.reload(); })));
      return row;
    };
    const askRemove = p => act('util', 'ask:' + p.id, 'Remove', '', () => { S.sure = p.id; draw(true); });

    // the forms are made once: what was typed stays while the rest of the page is drawn again
    const F = forms();
    function field(label, hint, type) {
      const l = mk('label', 'stu-in'), i = mk('input'); i.type = type || 'text'; i.placeholder = hint; i.spellcheck = false; i.autocomplete = 'off'; i.setAttribute('aria-label', label); l.append(i); return [l, i];
    }
    function forms() {
      const web = mk('form', 'pl-form'), [ul, url] = field('Plugin URL', 'https://example.com/plugin.zip', 'url'), [sl, sha] = field('Expected SHA-256 of the download, optional', 'Expected SHA-256 (optional)');
      const get = btn('card', 'Download'), row = mk('div', 'url'); get.type = 'submit'; row.append(ul, get); web.noValidate = true; web.append(row, sl);
      const file = mk('input'); file.type = 'file'; file.accept = '.zip,application/zip'; file.hidden = true;
      const disk = mk('form', 'pl-form pl-disk'), [pl, path] = field('Full path of the .zip file', '/Users/you/Downloads/plugin.zip'), [hl, hash] = field('Expected SHA-256 of the file, optional', 'Expected SHA-256 (optional)');
      const go = btn('card', 'Import'), prow = mk('div', 'url'), say = mk('p', '', ''); go.type = 'submit'; prow.append(pl, go); disk.noValidate = true; disk.hidden = true; disk.append(say, prow, hl);
      const pick = btn('card', 'Import .zip', () => { tell(''); disk.hidden = false; file.value = ''; file.click(); path.focus(); });
      const tell = name => { say.textContent = `${name ? `The page cannot see which folder ${name} is in. ` : ''}Paste the full path of the file. In Finder, select it and press Option-Command-C.`; };
      const from = () => { const p = cleanPath(path.value); if (!p) { path.focus(); return; } bring(p, hash.value); };
      const bring = (p, h) => install('import', 'import', { path: p, ...expected(h) }, p.split('/').pop());
      const expected = v => (v.trim() ? { sha256: v.trim() } : {});
      file.addEventListener('change', () => {
        const f = file.files && file.files[0]; if (!f) return;
        if (typeof f.path === 'string' && f.path.startsWith('/')) { path.value = f.path; bring(f.path, hash.value); return; }   // an app window may give the path; a browser never does
        tell(f.name); path.placeholder = '/Users/you/Downloads/' + f.name; path.focus();
      });
      disk.addEventListener('submit', e => { e.preventDefault(); from(); });
      web.addEventListener('submit', e => { e.preventDefault(); const u = url.value.trim(); if (!u) { url.focus(); return; } let host = 'the web'; try { host = new URL(u).hostname || host; } catch (_) { /* the core says what is wrong */ } install('url', 'install', { url: u, ...expected(sha.value) }, host); });
      const line = mk('div', 'r'); line.append(mk('div', 'k', 'From a file on this Mac'), pick); const box = sec('Add your own', web, line, file, disk);
      return { box, get, go, pick, clear() { for (const i of [url, sha, path, hash]) i.value = ''; disk.hidden = true; } };
    }
    const clearForms = () => F.clear();

    function browse(cur) {
      const out = [], rest = S.d.plugins.filter(p => !p.builtin && p !== cur);
      if (cur) { const b = btn('util back', cur.name, () => { S.view = 'auto'; S.err = ''; draw(true); }); b.firstChild.prepend(chevron()); out.push(b); }
      out.push(mk('h1', '', 'Plugins'), mk('p', '', cur ? `${cur.name} is ${S.d.pending === cur.id ? 'pending' : 'enabled'}.` : rest.length ? 'No plugin enabled.' : 'No plugin installed.'));
      if (rest.length) out.push(sec('Installed', ...rest.flatMap(p => {
        if (S.sure === p.id) return [removeRow(p)];
        const r = p.removable ? [askRemove(p)] : [];
        return [p.valid === false ? item(p.id, 'Not usable: ' + (p.error || 'invalid') + '.', ...r) : item(p.name, `${packOf(p)}, v${p.version}`, ...r, act('card', 'on:' + p.id, 'Enable', 'Checking', () => turnOn(p)))];
      })));
      out.push(catalog()); out.push(F.box, sec('', mk('p', '', NOTE)));
      F.get.disabled = F.go.disabled = F.pick.disabled = !!S.busy; F.get.firstChild.textContent = word('url', 'Download', 'Downloading'); F.go.firstChild.textContent = word('import', 'Import', 'Importing');
      return out;
    }
    function catalog() {
      const c = S.cat; if (!c) return sec('Catalog', mk('p', '', 'Loading the catalog.'));
      if (c.status === 'unconfigured') return sec('Catalog', mk('p', '', 'There is no catalog yet. You can add a plugin of your own.'));
      if (c.status !== 'ok') { const b = btn('util pl-again', 'Try again', loadCatalog); return sec('Catalog', mk('p', '', 'The catalog cannot be reached right now. Installed plugins still work.'), b); }
      if (!c.plugins.length) return sec('Catalog', mk('p', '', 'The catalog is empty.'));
      return sec('Catalog', ...c.plugins.map(p => item(`${p.name}, v${p.version}`, p.description || '', p.installed === p.version ? mk('p', '', 'Installed')
        : act('card', 'cat:' + p.id, p.installed ? 'Update' : 'Install', 'Installing', () => install('cat:' + p.id, 'install', { catalog_id: p.id }, 'the catalog')))));
    }
    function chevron() { const w = mk('span', 'pl-chev'); w.setAttribute('aria-hidden', 'true'); w.textContent = '›'; return w; }   // turned round in app.css

    function row(name, right, sub) { const r = mk('div', sub ? 'r it' : 'r'), l = mk('div'), k = mk('div', 'k', name); l.append(k); if (sub) l.append(mk('p', '', sub)); r.append(l, right); k.id = 'plK' + name.charCodeAt(0); if (right.getAttribute('role') === 'switch') right.setAttribute('aria-labelledby', k.id); return r; }
    function toggle(p, caps, key) {
      const s = stateOf(p, caps), b = mk('button', 'tg'); b.type = 'button'; b.dataset.v = key; b.setAttribute('role', 'switch'); b.setAttribute('aria-checked', String(s.on)); b.append(mk('i')); b.disabled = !!S.busy;
      b.addEventListener('click', () => run(key, () => allow(p, s.mine, !s.on))); return b;
    }
    function installed(p) {
      const waits = S.d.pending === p.id, off = S.d.pending === 'default', on = waits ? 'On once enabled' : 'On while enabled', hd = mk('div', 'hd'), l = mk('div');
      l.append(mk('h2', '', p.name), mk('p', '', `${packOf(p)}, v${p.version}${p.shell ? '' : ', data-only'}`)); hd.append(l, mk('p', '', waits ? 'Pending' : off ? 'Turning off' : 'Enabled'));
      const box = sec('', hd); if (waits || off) box.append(mk('p', 'pl-wait', waits ? 'It starts at the next idle moment.' : 'It stops at the next idle moment.'));
      box.append(row('Persona', mk('p', '', on)));
      if (p.voice) {
        const fish = asks(p).includes('fish_tts'), says = S.voice && S.voice.speaking, v = stateOf(p, ['fish_tts']);
        const silent = fish && v.on && !waits && says && !says.includes('fish') ? `The plugin's voice is not available, so ${says.length ? 'the core voice speaks' : 'replies are text only'}.` : '';
        const known = ['fish', 'system', 'openai'].includes(p.voice);
        box.append(row('Voice', fish ? toggle(p, ['fish_tts'], 'voice') : mk('p', '', known ? on : 'Not supported, the core voice speaks'), silent));
      }
      if (hasLook(p, base())) box.append(row('Look', mk('p', '', o.look() === 'companion' ? on : 'Mini orb only'), o.look() === 'companion' ? '' : 'For the whole window, choose Plugin colors in Settings.'));
      if (p.shell) box.append(row('Interface', btn('card', 'Choose', o.shell)));
      const c = stateOf(p, CALLS);
      if (c.mine.length) box.append(row('Calls & proactive', toggle(p, CALLS, 'calls'), !c.on && c.some.length ? (c.some[0] === 'calls' ? 'Only calls are on.' : 'Only conversation openers are on.') : ''));
      if (S.sure === p.id) box.append(removeRow(p));
      else {
        const acts = mk('div', 'acts'); acts.append(act('card', 'verify', 'Re-verify', 'Checking', () => run('verify', async () => { S.check = null; S.check = { id: p.id, ...await post('verify', { id: p.id }) }; })),
          act('card', 'off', 'Disable', 'Disabling', () => run('off', async () => { await post('disable'); S.check = null; o.reload(); })), ...(p.removable ? [askRemove(p)] : [])); box.append(acts);
      }
      if (S.check && S.check.id === p.id) { const s = shaState(S.check), line = mk('p', 'pl-check', checkLine(S.check) + ' '); line.setAttribute('role', 'status'); if (s.hash) line.append(digest(s.hash)); box.append(line); }
      const more = mk('div', 'r'); more.append(mk('div', 'k', 'Add another plugin'), btn('card', 'Browse', () => { S.view = 'browse'; S.err = S.sure = ''; o.root.scrollTop = 0; loadCatalog(); }));
      return [mk('h1', '', 'Plugins'), box, sec('', mk('p', '', SCREEN)), sec('', more)];
    }
    function draw(force) {
      if (!S.d) return; const cur = current(), now = JSON.stringify([S.d, S.voice, S.cat, S.view, S.err, S.busy, S.sure, S.check, o.look()]);
      if (!force && now === S.drawn) return; S.drawn = now;
      const had = col.contains(document.activeElement) ? document.activeElement : null, v = had && had.dataset.v, showBrowse = !cur || S.view === 'browse';
      const kids = showBrowse ? browse(cur) : installed(cur), said = S.err || (S.d.error ? `A plugin could not be used: ${S.d.error}.` : '');
      if (said) { const e = mk('p', 'pl-err', said); e.setAttribute('role', 'alert'); const at = kids.findIndex(k => k.tagName === 'H1') + 1; kids.splice(kids[at].tagName === 'P' ? at + 1 : at, 0, e); }
      col.replaceChildren(...kids);
      if (had && had.isConnected) had.focus(); else if (v) { const b = col.querySelector(`[data-v="${v}"]`); if (b) b.focus(); }
      if (showBrowse && !S.cat && !S.asked) loadCatalog();
    }
    return {
      open(view) { S.view = view === 'browse' ? 'browse' : 'auto'; S.err = S.sure = ''; S.check = null; S.asked = false; S.cat = null; o.root.scrollTop = 0; return load(true); },
      event() { if (o.visible() && !S.busy) load(); },
    };
  }
  const api = { create, why, packOf, shorten, hasLook, parts, stateOf, shaState, checkLine, cleanPath };
  if (typeof window !== 'undefined') window.AnagnoPlugins = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
