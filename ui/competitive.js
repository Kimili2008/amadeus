/* COMPETITIVE: the overview, the lobby, a running match and its replay on #compete. Loaded when it is first opened (app.js openCompete). The sheet of a
   match is the Open Board (board.js) with its tutor off; times, marks and what may be seen are decided in core/competitive. */
(function () {
  'use strict';
  // ---- rules without a page (tests/test_competitive_ui.py) ------------------------------------------------
  const two = n => String(n).padStart(2, '0'), num = n => Math.round(n).toLocaleString('en-US');
  function clock(s) { s = Math.max(0, Math.ceil(s)); const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60; return h ? `${h}:${two(m)}:${two(s % 60)}` : `${m}:${two(s % 60)}`; }
  const minute = s => Math.floor(s / 60), hm = m => `${Math.floor(m / 60)}:${two(m % 60)}`;
  const signed = v => { const n = Math.round(v); return n > 0 ? '+' + n : n < 0 ? '−' + -n : '0'; };
  const score = s => (s.total === null ? 'not marked yet' : s.total.toFixed(2));
  function headline(you, others) { return [...others.map(p => `${p.name} ${score(p.score)}`), `you ${score(you.score)}`].join(', '); }
  function toggle(m, on) { const n = m.others - (m.past_record ? 1 : 0); return m.past_record && !n ? (on ? 'Hide' : 'Show past record') : on ? 'Hide' : `Show ${m.others} other${m.others === 1 ? '' : 's'}`; }
  /* The rows of the pace strip. Only "You" until the learner asks for the others; ticks have no labels. A past record has no head and ends at this minute. */
  function pace(m, t, shown) {
    const you = { name: 'You', kind: 'you', to: t, ticks: m.me.log.filter(x => x <= t), head: true }; if (!shown || !m.rows) return [you];
    return [you, ...m.rows.map(r => (r.live ? { name: r.name, kind: 'live', to: t, ticks: r.log.filter(x => x <= t), head: true } : { name: 'Past record', kind: 'past', to: t, ticks: r.log.filter(x => x <= t), head: false }))];
  }
  /* The solid part of the lobby's line: from a little before now to after the arena. 150 px for an hour, less when the evening is far. */
  function axis(now, arena, minutes, width) {   // now, arena: seconds since 1970; width: px -> positions in px
    const back = .35, ahead = (arena - now) / 3600 + minutes / 60 + .5, span = Math.max(width / 150, back + ahead), px = width / span, x = t => ((t - now) / 3600 + back) * px;
    const step = [1, 2, 3, 6, 12].find(s => s * px >= 58) || 24, ticks = [], d = new Date(now * 1000); d.setMinutes(0, 0, 0);
    for (let i = 0; i < 60; i++) { d.setHours(d.getHours() + 1); const at = d.getTime() / 1000; if (x(at) > width - 24) break; if (d.getHours() % step === 0 && x(at) - x(now) > 34) ticks.push({ x: x(at), label: `${two(d.getHours())}:00` }); }
    return { now: x(now), arena: x(arena), block: minutes / 60 * px, ticks };
  }
  const length = m => (m < 60 ? `${m} min` : `${Math.floor(m / 60)} h${m % 60 ? ' ' + two(m % 60) : ''}`);
  const arenaName = e => `Open arena ${e.today ? '' : 'tomorrow '}at ${e.time}`;
  const seatsLine = e => (e.seats === 0 ? 'No one has a seat yet.' : e.held && e.seats === 1 ? 'You have the only seat so far.' : `${e.seats} ${e.seats === 1 ? 'person has' : 'people have'} a seat.`);
  const recordLine = r => (!r ? 'Nobody has offered an attempt on this topic yet.' : r.sample ? `Sample record, rated ${num(r.rating)}.` : `Someone rated ${num(r.rating)}.`);   // a sample is not a person
  // the overview marks these as "Example data": rooms and a ranking of many people need a server, which there is not yet
  const ROOMS = [['Sprint · Ito Integral and Ito\'s Lemma', '2 in the room — ends 14:40'], ['Deep · Linear Algebra', '3 in the room — starts 21:00']];
  const RANKING = [['quiet-fox', 1702, 12], ['paper-kite', 1668, -7], ['north-lamp', 1615, 3], ['slow-river', 1574, 9], ['ink-stone', 1521, -4], ['late-owl', 1456, 6]];
  const ofPaper = m => m.paper.parts || [];
  const current = m => { const p = ofPaper(m), open = p.find(x => m.me.handed[x.label] === undefined); return (open || p[p.length - 1] || {}).label || ''; };
  const core = { clock, hm, signed, headline, toggle, pace, axis, current, length, arenaName, seatsLine, recordLine };
  if (typeof window === 'undefined') { module.exports = core; return; }

  const OFF = 'Off for this problem until the match ends.', NO = 'I can’t help with this problem until the match ends.', WORDS = ['no', 'one', 'two', 'three', 'four', 'five', 'six'];
  const svg = d => `<svg viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;   // own drawings only
  const ICON = { clip: svg('<path d="m20 11.4-8.3 8.3a5 5 0 0 1-7.1-7.1l8.6-8.6a3.35 3.35 0 0 1 4.75 4.75l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4l7.7-7.7"/>'), file: svg('<path d="M6 3.6h8l4.4 4.4v12.4H6z"/><path d="M13.8 3.8v4.4h4.4"/>'), x: svg('<path d="m7 7 10 10M17 7 7 17"/>'), down: svg('<path d="m7 9.5 5 5 5-5"/>') };
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  /* 'b ...': a button with a face (app.css .b); its words are in b.face */
  const btn = (cls, text, fn) => { const faced = /^b /.test(cls), b = mk('button', cls, faced ? undefined : text); b.type = 'button'; if (faced) b.append(b.face = mk('span', 'f', text)); b.addEventListener('click', fn); return b; };
  const row = (cls, ...kids) => { const n = mk('div', cls); n.append(...kids.filter(Boolean)); return n; };
  const day = iso => { const d = new Date(iso + 'T12:00:00'); return isNaN(d) ? '' : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' }); };

  function create(o) {   // o: root, getJSON, postJSON, rich(el, text), board(root, options) -> Promise of an AnagnoBoard, openBoard(what), rail(name), hash(text), live(bool), curriculum()
    const root = o.root, keep = { get: k => { try { return localStorage.getItem('anagno.compete.' + k); } catch (_) { return null; } }, set: (k, v) => { try { localStorage.setItem('anagno.compete.' + k, v); } catch (_) { /* private mode */ } } };
    let player = keep.get('player'); if (!/^[0-9a-f]{16}$/.test(player || '')) { player = [...crypto.getRandomValues(new Uint8Array(8))].map(b => b.toString(16).padStart(2, '0')).join(''); keep.set('player', player); }
    const S = { view: '', on: false, topic: '', pid: '', mode: 'sprint', lobby: null, invite: null, code: '', want: false, m: null, at: 0, shown: false, all: false, part: '', busy: false, say: '', id: '', r: null, ask: false, open: '' };
    const get = (name, q) => o.getJSON(`/api/competitive/${name}?` + new URLSearchParams({ player, ...q })), rich = (cls, text, tag) => { const n = mk(tag || 'div', cls); o.rich(n, String(text)); return n; };
    async function post(name, body) { let r; try { r = await o.postJSON('/api/competitive/' + name, { player, ...body }); } catch (_) { throw new Error('The core is not answering.'); } if (r.status !== 200 || !r.body || r.body.ok === false) throw new Error((r.body && r.body.error) || 'That did not work.'); return r.body; }
    const line = text => { const p = mk('p', 'cp-err', text); p.setAttribute('role', 'alert'); return p; };
    const sw = (label, on, fn) => { const w = mk('div', 'cp-sw'), t = mk('span', '', label), b = btn('tg', '', () => fn(b.getAttribute('aria-checked') !== 'true')); b.append(mk('i')); b.setAttribute('role', 'switch'); b.setAttribute('aria-checked', String(!!on)); b.setAttribute('aria-label', label); w.append(b, t); return w; };
    let turn = 0; function show(view) { turn++; S.view = view; S.say = ''; root.textContent = ''; root.className = 'cp cp-' + view; root.scrollTop = 0; o.rail(view === 'replay' ? 'points' : 'competition'); }
    const away = () => { if (bd.b && bd.open) { bd.open = false; return bd.b.leave(); } return Promise.resolve(); };

    const focused = () => (document.activeElement && root.contains(document.activeElement) ? document.activeElement.dataset.v : null), refocus = v => { const n = v && root.querySelector(`[data-v="${v}"]`); if (n) n.focus({ preventScroll: true }); };
    const take = d => { if (S.topic && S.topic !== d.topic.id) S.pid = ''; S.lobby = d; S.topic = d.topic.id; };
    async function seat() { const d = S.lobby; S.say = ''; try { d.arena = (await post('seat', { topic: d.topic.id, mode: d.mode, on: !d.arena.held })).arena; } catch (x) { S.say = x.message; } redraw(); }

    // ---- the overview (#compete/overview): the rating, what is open now, the ranking -------------------------------
    async function overview() {
      await away(); if (S.view !== 'overview') show('overview'); o.hash('#compete/overview'); const mine = turn, mode = S.mode; let d;
      try { d = await get('lobby', { topic: S.topic, mode }); if (!d.ok) throw new Error(); } catch (_) { if (mine === turn) root.replaceChildren(line('The core is not answering.')); return; }
      if (mine !== turn || mode !== S.mode) return; o.live(!!d.live); take(d); drawOverview();
    }
    function drawOverview() {
      const d = S.lobby, r = d.record, at = focused(); root.textContent = '';
      const link = (v, text, fn) => { const b = btn('cp-l', text, fn); b.dataset.v = v; return b; }, item = (name, text, act) => { const li = mk('li'); li.append(row('', mk('h3', '', name), mk('p', 'cp-g', text)), ...(act ? [act] : [])); return li; };
      const list = (...items) => { const u = mk('ul', 'cp-rows'); u.append(...items); return u; }, example = cls => mk('span', 'cp-ex ' + cls, 'Example data');
      const modes = mk('div', 'cp-len'); modes.setAttribute('role', 'radiogroup'); modes.setAttribute('aria-label', 'Length');
      for (const [m, name] of [['sprint', 'Sprint'], ['deep', 'Deep']]) {
        const b = link(m, name, () => { if (m !== S.mode) { S.mode = m; S.invite = null; S.code = ''; S.say = ''; overview(); } }); b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', String(m === d.mode));
        if (m === 'deep') modes.append(mk('span', '', '·')); modes.append(b, mk('small', '', length(d.minutes[m][0])));
      }
      const go = btn('b pri', d.live ? 'Go back to your match' : 'Start a match', () => lobby()); go.dataset.v = 'match'; root.append(row('cp-oh', mk('h1', '', 'Competition'), row('cp-act', modes, go)));
      const sum = row('', mk('b', '', 'Rating')); if (Number.isInteger(d.played)) sum.append(mk('span', 'cp-g', `${num(d.played)} match${d.played === 1 ? '' : 'es'} played`)); root.append(row('cp-sum', mk('div', 'cp-num', num(d.rating)), sum));
      const toRecord = async () => { await lobby(); refocus('go'); };   // the lobby says the topic and what is at stake before the clock starts
      const copy = async () => { const v = S.invite; if (!v || v.topic.id !== d.topic.id || v.mode !== d.mode) return invite(); S.copied = await copyText(linkOf(v.code)); return lobby(); };   // one that is open already stays the one
      const own = list(item(arenaName(d.arena), seatsLine(d.arena), link('seat', d.arena.held ? 'Release your seat' : 'Hold a seat', seat)), item('Invite a classmate', 'One or two people.', link('copy', 'Copy link', copy)),
        item(r ? `Past record, ${day(r.date)}` : 'Past record', recordLine(r), r && link('record', 'Start against this record', toRecord))); own.title = d.topic.title;
      const table = mk('table', 'cp-rank'), tr = (tag, cells) => { const t = mk('tr'); t.append(...cells.map(c => mk(tag, '', c))); return t; }; table.append(tr('th', ['Rank', 'Handle', 'Rating', 'Recent']), ...RANKING.map(([who, n, move], i) => tr('td', [String(i + 1), who, num(n), signed(move)])));
      const left = mk('section'), right = mk('section'); left.append(row('cp-sh', mk('h2', '', 'Ongoing & upcoming')), own, ...(S.say ? [line(S.say)] : []), example('cp-exr'), list(...ROOMS.map(x => item(...x)))); right.append(row('cp-sh', mk('h2', '', 'World ranking'), example('')), table);
      root.append(row('cp-over', left, right)); refocus(at);
    }

    // ---- the lobby ----------------------------------------------------------------------------------------
    async function lobby(topic, mode, pid) {
      await away(); if (topic !== undefined) { S.topic = topic; S.pid = pid || ''; } if (mode) S.mode = mode; if (S.view !== 'lobby') show('lobby'); o.hash('#compete'); const mine = turn; let d;
      try { d = await get('lobby', { topic: S.topic, mode: S.mode }); if (!d.ok) throw new Error(); } catch (_) { if (mine === turn) root.replaceChildren(line('The core is not answering.')); return; }
      if (mine !== turn || S.view !== 'lobby') return; if (d.live) { match(d.live); return; } o.live(false); take(d); drawLobby();
    }
    function drawLobby() {
      const d = S.lobby, at = focused(); root.textContent = '';
      const title = mk('label', 'cp-topic'), pick = mk('select'); pick.setAttribute('aria-label', 'Topic'); pick.dataset.v = 'topic'; const by = new Map();
      for (const t of d.topics) { const e = mk('option', '', t.title); e.value = t.id; e.selected = t.id === d.topic.id; if (!t.of) { pick.append(e); continue; } if (!by.has(t.of)) { const g = mk('optgroup'); g.label = t.of; by.set(t.of, g); pick.append(g); } by.get(t.of).append(e); }
      pick.addEventListener('change', () => { S.invite = null; S.code = ''; lobby(pick.value); }); const chev = mk('span'); chev.innerHTML = ICON.down; title.append(pick, chev); root.append(title);
      const modes = mk('div', 'cp-modes'); modes.setAttribute('role', 'radiogroup'); modes.setAttribute('aria-label', 'Length');
      for (const [m, name] of [['sprint', 'Sprint'], ['deep', 'Deep']]) {
        const all = d.minutes[m][0], b = btn('b util cp-mode', '', () => { if (m !== S.mode) { S.invite = null; S.code = ''; lobby(undefined, m); } }); b.dataset.v = m; b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', String(m === d.mode));
        b.face.append(mk('b', '', name), mk('span', '', m === 'sprint' ? `${all} minutes, straight to the problem` : `${Math.floor(all / 60)} h ${two(all % 60)}, learn first, then solve`)); modes.append(b);
      }
      root.append(modes);
      const r = d.record, line1 = mk('div', 'cp-axis'), cols = mk('div', 'cp-cols'), W = root.clientWidth - 88, wide = W >= 920, cw = W < 1060 ? 240 : 300, solid = W - 372, minutes = d.minutes[d.mode][0], a = axis(d.now, d.arena.at, minutes, solid);
      const put = (cls, left, width, text) => { const n = mk('div', cls, text); n.style.left = left + 'px'; if (width) n.style.width = width + 'px'; line1.append(n); return n; };
      if (wide) {
        put('cp-dash', 0, 330); if (r) put('cp-ghost', 0, Math.min(300, Math.max(26, a.block))); const cut = mk('span', 'cp-cut'); cut.innerHTML = '<svg viewBox="0 0 26 20" aria-hidden="true"><path d="M4 18 10 2M14 18 20 2"/></svg>'; line1.append(cut);
        put('cp-solid', 372, solid); put('cp-block', 372 + a.now, a.block); put('cp-block', 372 + a.arena, a.block); put('cp-now', 371 + a.now, 0); const t = new Date(d.now * 1000); put('cp-nowt', 381 + a.now, 0, `Now, ${two(t.getHours())}:${two(t.getMinutes())}`);
        for (const k of a.ticks) { put('cp-tick', 372 + k.x, 0); put('cp-hour', 342 + k.x, 60, k.label); } root.append(line1);
      }
      const col = (left, name, ...kids) => { const c = row('cp-col', mk('h2', '', name), ...kids); if (wide) c.style.left = left + 'px'; cols.append(c); return c; };
      const x1 = 372 + a.now, x2 = Math.max(x1 + cw + 16, Math.min(372 + a.arena, W - cw)); if (wide) { cols.style.setProperty('--w1', Math.min(330, x1 - 46) + 'px'); cols.style.setProperty('--w2', cw + 'px'); }
      col(0, r ? `Past record, ${day(r.date)}` : 'Past record', mk('p', '', !r ? 'Nobody has offered an attempt on this topic yet. After a match yours can be the first.'
        : r.sample ? `Sample record: an attempt written out for this app, not by a person, at a rating of ${num(r.rating)}. It is replayed at its own pace. Nobody is here now.`
          : `A finished attempt by someone rated ${num(r.rating)} that day, replayed at its own pace. This person is not here now.`), S.pid && r ? mk('p', '', 'You get the problem this record was made on, not the one you came from.') : null);
      col(x1, 'Invite a classmate', inviteBox()); const e = d.arena, empty = e.last && e.last.what !== 'match';
      const seats = seatsLine(e) + (e.seats > (e.held ? 1 : 0) ? ' They will be split into rooms of two or three.' : ''), hold = btn('b card', e.held ? 'Release your seat' : 'Hold a seat', seat); hold.dataset.v = 'seat';
      col(x2, arenaName(e), empty ? mk('p', 'cp-told', e.last.what === 'empty' ? `Nobody else had a seat at ${e.time}, so no room opened.${r ? ' You can start against the past record instead.' : ''}` : 'The room could not be opened: no problem could be prepared.') : null, mk('p', '', seats), hold);
      root.append(cols); const foot = mk('div', 'cp-foot'), says = mk('div'), go = btn('b pri', 'Start against this record', start); go.dataset.v = 'go'; go.disabled = !r;
      if (r) { const s = r.stakes, st = `win ${signed(s.win)}, draw ${signed(s.draw)}, lose ${signed(s.lose)}`; says.append(mk('p', 'cp-stakes', r.sample ? `A sample record changes no rating. A real one at ${num(r.rating)} would be: ${st}.` : `Against this record: ${st}. Records count half.`)); }
      says.append(mk('p', 'cp-g', `You are rated ${num(d.rating)}.` + (d.paper ? ` This paper is rated ${num(d.paper.rating)} and cannot lift anyone above ${num(d.paper.ceiling)}.` : ''))); if (S.say) says.append(line(S.say));
      foot.append(says, go); root.append(foot); refocus(at);
    }
    async function start() { if (S.busy) return; S.busy = true; S.say = ''; try { match((await post('start', { topic: S.topic, mode: S.mode })).match); } catch (x) { S.say = x.message; drawLobby(); } finally { S.busy = false; } }

    // ---- with classmates ------------------------------------------------------------------------------------
    const RATED = 'Count it for our ratings, if everyone agrees';
    function inviteBox() {   // in the lobby, for the one who invites
      const box = mk('div'), v = S.invite; if (!v) {
        const copy = btn('b card', 'Copy link', invite); copy.dataset.v = 'copy'; box.append(mk('p', '', 'One or two people. You start it when they have opened your link.'), copy, sw(RATED, S.want, on => { S.want = on; drawLobby(); })); return box;
      }
      box.append(...people(v)); return box;
    }
    const linkOf = code => `${location.origin}${location.pathname}#compete/invite/${code}`;
    function people(v) {   // who is in, the vote on ratings, and the start: the same for host and guest
      const me = v.players.find(p => p.you), out = [], link = mk('input', 'cp-link'); link.readOnly = true; link.value = linkOf(v.code); link.setAttribute('aria-label', 'Link'); link.addEventListener('focus', () => link.select());
      if (!v.full) out.push(link, mk('p', 'cp-g', S.copied ? 'Copied. For now the link opens on this Mac only.' : 'For now this link opens on this Mac only.'));
      out.push(mk('p', '', v.players.length === 1 ? 'Nobody has opened it yet.' : v.players.map(p => `${p.you ? 'You' : p.name}${p.rated ? ' (rated)' : ''}`).join(', ')));
      if (me) out.push(sw(RATED, me.rated, async on => { try { S.invite = await post('rated', { code: v.code, on }); } catch (x) { S.say = x.message; } redraw(); }));
      if (v.players.length > 1) out.push(mk('p', 'cp-g', v.rated ? 'This match will be rated.' : 'This match will not be rated.'));
      if (v.error) out.push(line(v.error)); if (v.state === 'preparing') { const p = mk('p', 'cp-g', 'Preparing a problem. This can take a minute.'); p.setAttribute('role', 'status'); out.push(p); }
      else if (me && v.players.length > 1) { const b = btn('b pri', 'Start now', async () => { try { S.invite = await post('begin', { code: v.code }); } catch (x) { S.say = x.message; } redraw(); }); b.dataset.v = 'begin'; out.push(b); }
      return out;
    }
    const redraw = () => (S.view === 'lobby' ? drawLobby() : S.view === 'invite' ? drawInvite() : S.view === 'overview' ? drawOverview() : null);
    async function copyText(t) { try { await navigator.clipboard.writeText(t); return true; } catch (_) { return false; } }
    async function invite() {
      if (S.busy) return; S.busy = true; S.say = '';
      try { const v = await post('invite', { topic: S.topic, mode: S.mode, problem_id: S.pid }); S.code = v.code; if (S.want) await post('rated', { code: v.code, on: true }); S.copied = await copyText(linkOf(v.code)); S.invite = await get('invite', { code: v.code }); }
      catch (x) { S.say = x.message; } finally { S.busy = false; }
      if (S.view === 'overview' && !S.say) await lobby(); else redraw();   // the invitation goes on in the lobby
    }
    async function guest(code) {   // #compete/invite/<code>
      await away(); show('invite'); S.code = code; o.hash('#compete/invite/' + code); await pollInvite(true);
    }
    async function pollInvite(first) {
      if (!S.code) return; const mine = turn; let v; try { v = await get('invite', { code: S.code }); } catch (_) { v = { ok: false, error: 'The core is not answering.' }; } if (mine !== turn) return;
      if (v.ok && v.match && v.state === 'started') { S.invite = null; S.code = ''; match(v.match); return; }
      if (!v.ok) { if (S.view === 'invite') root.replaceChildren(line(v.error || 'This invitation does not exist.')); return; }
      if (!first && JSON.stringify(v) === JSON.stringify(S.invite)) return; S.invite = v; redraw();
    }
    function drawInvite() {
      const v = S.invite, box = mk('div', 'cp-inv'); root.textContent = ''; box.append(mk('h1', '', v.topic.title), mk('p', 'cp-g', `${v.mode === 'sprint' ? 'Sprint' : 'Deep'}, with ${v.players.map(p => (p.you ? 'you' : p.name)).join(' and ')}`));
      if (v.joined) box.append(...people(v));
      else if (v.state !== 'open') box.append(mk('p', '', 'This match has started already.'));
      else if (v.full) box.append(mk('p', '', 'Three people are in this match already.'));
      else { const name = mk('input', 'cp-name'); name.maxLength = 40; name.placeholder = 'Your name'; name.setAttribute('aria-label', 'Your name'); box.append(name, btn('b pri', 'Join', async () => { try { S.invite = await post('join', { code: v.code, name: name.value.trim() }); } catch (x) { S.say = x.message; } redraw(); })); }
      if (S.say) box.append(line(S.say)); root.append(box);
    }

    // ---- a running match --------------------------------------------------------------------------------------
    const bd = { root: mk('section', 'bd'), b: null, load: null, open: false }, U = {};
    const clip = btn('b tool bd-b', '', () => pickFile.click()), pickFile = mk('input'); clip.face.innerHTML = ICON.clip; clip.setAttribute('aria-label', 'Attach a PNG, JPG or PDF'); clip.dataset.tip = 'Attach a PNG, JPG or PDF'; clip.classList.add('cp-clip'); pickFile.type = 'file'; pickFile.accept = '.png,.jpg,.jpeg,.pdf'; pickFile.hidden = true;
    pickFile.addEventListener('change', () => { const f = pickFile.files[0]; pickFile.value = ''; if (f) attach(f); });
    const elapsed = () => (S.m ? S.m.elapsed_s + (performance.now() - S.at) / 1000 : 0), learning = () => !!S.m && elapsed() < S.m.learn_s;
    async function match(id) {
      if (S.view === 'match' && S.id === id) { reload(); return; } show('match'); Object.assign(S, { id, m: null, shown: false, all: false, part: '', ask: false, busy: false }); o.hash('#compete/match/' + id); await reload();
    }
    async function reload() {
      const id = S.id, mine = turn; let d; try { d = await get('match', { id, ...(S.shown && { others: '1' }) }); } catch (_) { return; } if (mine !== turn || S.view !== 'match' || S.id !== id) return;
      if (!d.ok) { root.replaceChildren(line('This match does not exist.')); return; } if (d.state !== 'live') { S.m = null; o.live(false); await away(); replay(id); return; }
      const first = !S.m, opened = S.m && S.m.phase !== d.phase; S.m = d; S.at = performance.now(); o.live(true); if (!S.part || opened) S.part = current(d); if (first || opened) drawMatch(); else update();
    }
    const offLine = () => { const w = mk('div', 'cp-off'); for (const t of ['View answer', 'Submit solution']) { const b = btn(t === 'Submit solution' ? 'b pri' : 'b util', t, () => {}); b.disabled = true; w.append(b); } return row('cp-offs', w, mk('p', 'cp-g cp-sm', OFF)); };
    function drawMatch() {
      const m = S.m, deep = m.mode === 'deep', learn = m.phase === 'learn'; root.textContent = ''; root.className = `cp cp-match ${m.mode}${learn ? ' learn' : ''}`;
      U.clock = mk('div', 'cp-clock'); U.clock.setAttribute('role', 'timer'); U.clock.setAttribute('aria-label', 'Time left'); U.parts = mk('div', 'cp-parts'); U.files = mk('div', 'cp-files'); U.err = mk('p', 'cp-err'); U.err.setAttribute('role', 'alert'); U.end = mk('div', 'cp-end'); U.no = mk('p', 'cp-no'); U.strip = mk('div', 'cp-strip');
      U.hand = btn('b pri', '', handIn); U.hand.dataset.v = 'hand'; const work = row('cp-work', bd.root, U.files, row('cp-hand', U.err, U.hand), pickFile), note = mk('p', 'cp-note', m.paper.adapted + (deep ? '' : ' The source opens after the match.'));
      if (deep) {
        U.band = mk('div', 'cp-text'); U.more = btn('b util', '', () => { S.all = !S.all; drawParts(); }); U.no.textContent = learn ? '' : NO;
        root.append(row('cp-band', row('cp-bl', U.band, row('cp-bm', note, U.more, U.end)), row('cp-br', U.clock, offLine())), work); work.append(U.no); if (learn) note.textContent = '';
      } else {
        root.append(row('cp-prob', mk('h1', '', m.topic.title), rich('cp-st', m.paper.statement), U.parts, note, offLine(), U.no, U.end), work); work.prepend(U.clock);
      }
      root.append(U.strip); drawParts(); update(); sheet();
    }
    async function sheet() {
      const m = S.m, id = m.id; if (!bd.load) bd.load = o.board(bd.root, { bare: true, only: ['pen', 'eraser', 'type'], more: [clip], quiet: () => true }).then(b => { bd.b = b; }).catch(() => { bd.load = null; });
      await bd.load; if (!bd.b || S.view !== 'match' || S.id !== id) return; bd.open = true; bd.b.open({ key: m.board, statement: m.topic.title, title: m.topic.title });
    }
    function drawParts() {
      const m = S.m, deep = m.mode === 'deep', parts = m.paper.parts;
      if (deep) {
        U.band.textContent = ''; U.more.hidden = !parts.length;
        if (!parts.length) { U.band.append(mk('p', '', m.topic.title), mk('p', '', `Learn first. The tutor is here as always. The problem opens at ${hm(m.learn_s / 60)}.`)); return; }
        U.band.append(rich('', m.paper.statement, 'p')); const list = S.all ? parts : parts.filter(p => p.label === S.part); U.band.classList.toggle('all', S.all);
        for (const p of list) { const e = S.all ? btn('cp-bp', '', () => { S.part = p.label; S.all = false; drawParts(); update(); }) : mk('p'); o.rich(e, `(${p.label}) ${p.text}`); if (S.all) { e.append(mk('span', 'cp-g cp-sm', `${p.marks} marks${after(p.label)}`)); e.setAttribute('aria-current', String(p.label === S.part)); } U.band.append(e); }
        U.more.face.textContent = S.all ? 'Only this part' : `All ${WORDS[parts.length] || parts.length} parts`; U.more.setAttribute('aria-expanded', String(S.all)); return;
      }
      U.parts.textContent = ''; for (const p of parts) {
        const b = btn('cp-p', '', () => { S.part = p.label; drawParts(); update(); }); b.setAttribute('aria-current', String(p.label === S.part)); b.append(mk('span', 'cp-pl', `(${p.label})`), rich('cp-pt', p.text, 'span'), mk('span', 'cp-g cp-sm', `${p.marks} mark${p.marks === 1 ? '' : 's'}`));
        const t = m.me.handed[p.label]; if (t !== undefined) b.append(mk('span', 'cp-g cp-sm cp-ph', `Handed in after ${minute(t)} min`)); U.parts.append(b);
      }
    }
    const after = label => { const t = S.m.me.handed[label]; return t === undefined ? '' : `, handed in after ${minute(t)} min`; };
    function update() {
      const m = S.m; U.hand.face.textContent = `Hand in (${S.part})`; U.hand.hidden = m.phase === 'learn' || m.finished; U.hand.disabled = S.busy; U.err.textContent = S.say; U.files.textContent = '';
      for (const f of m.me.files) {
        const c = mk('span', 'cp-file'), name = btn('b util cut', f.name, () => preview(f)), x = btn('b util', '', async () => { try { await post('upload-delete', { match: m.id, file: f.id }); m.me.files = m.me.files.filter(q => q.id !== f.id); S.say = ''; } catch (e) { S.say = e.message; } if (S.m === m) update(); });
        x.face.innerHTML = ICON.x; x.setAttribute('aria-label', `Remove ${f.name}`); c.innerHTML = ICON.file; c.append(name, x); U.files.append(c);
      }
      U.end.textContent = ''; if (m.finished) U.end.append(mk('p', 'cp-g cp-sm', 'You have finished. The marks open when the match ends for everyone.'));
      else if (S.ask) U.end.append(mk('span', 'cp-sm', 'End it now, with what you have handed in? '), btn('b util', 'End it', finish), btn('b util', 'Keep going', () => { S.ask = false; update(); }));
      else if (m.phase === 'solve') U.end.append(btn('b util', 'Finish early', () => { S.ask = true; update(); }));
      drawStrip(); beat(); clear();
    }
    function clear() {   // on a narrow window the sheet ends above the files and the button (competitive.css)
      const work = bd.root.parentElement; if (!work) return; const low = work.getBoundingClientRect().bottom, tops = [U.files, U.hand.parentElement].map(e => e.getBoundingClientRect()).filter(r => r.height > 0).map(r => r.top);
      bd.root.style.setProperty('--clear', Math.max(66, Math.ceil(low - Math.min(low, ...tops)) + 8) + 'px');
    }
    function drawStrip() {
      const m = S.m, t = Math.min(elapsed(), m.length_s), box = U.strip, max = m.length_s, pc = s => 100 * s / max + '%', plot = mk('div', 'cp-plot'), deep = m.mode === 'deep', all = max / 60; box.textContent = '';
      if (m.learn_s) { const l = mk('div', 'cp-learn'); l.style.width = pc(m.learn_s); plot.append(l); for (const [n, a, b] of [['Learn', 0, m.learn_s], ['Solve', m.learn_s, max]]) { const e = mk('span', 'cp-ax cp-phase', n); e.style.left = pc((a + b) / 2); plot.append(e); } }
      const step = all <= 60 ? 10 : 30, gaps = Math.floor(all / step); for (let i = 0; i <= gaps; i++) { const e = mk('i', 'cp-at'); e.style.left = pc(i * step * 60); plot.append(e); const w = mk('span', 'cp-ax', deep ? hm(i * step) : i * step + (i * step === all ? ' min' : '')); w.style.left = pc(i * step * 60); if (!(deep && m.learn_s && [m.learn_s / 2, (m.learn_s + max) / 2].some(c => Math.abs(c - i * step * 60) < max * .03))) plot.append(w); }
      const rows = pace(m, t, S.shown), sw2 = m.others ? btn('b util', toggle(m, S.shown), () => { S.shown = !S.shown; if (S.shown) reload(); else { delete m.rows; drawStrip(); } }) : null; if (sw2) { sw2.setAttribute('aria-expanded', String(S.shown)); sw2.dataset.v = 'others'; }
      rows.forEach((r, i) => {
        const y = 14 + i * 22, name = mk('div', 'cp-who', r.name), l = mk('div', 'cp-run ' + r.kind); name.style.top = y - 5 + 'px'; l.style.top = y + 'px'; l.style.width = r.head && r.ticks.length ? `max(${pc(r.to)}, calc(${pc(Math.max(...r.ticks))} + 12px))` : pc(r.to); if (r.head) l.append(mk('i', 'cp-head')); plot.append(l);
        for (const k of r.ticks) { const e = mk('i', 'cp-ho ' + r.kind); e.style.left = pc(k); e.style.top = y - 5 + 'px'; plot.append(e); } if (i === 1 && sw2) name.append(sw2); box.append(name);
        if (r.kind === 'past') { const e = mk('span', 'cp-gone', m.sample ? 'Sample record. Nobody is here now.' : 'This person is not here now.'); e.style.top = y - 8 + 'px'; e.style.left = `calc(${pc(r.to)} + 12px)`; plot.append(e); }
      });
      if (sw2 && rows.length === 1) { const w = row('cp-who alone', sw2); w.style.top = '33px'; box.append(w); } box.append(plot);
    }
    let sec = -1;
    function beat() {   // each second: the clock, and each few seconds the line
      const m = S.m; if (!m || S.view !== 'match' || !U.clock) return; const t = elapsed(), left = m.length_s - t; U.clock.textContent = clock(left); const now = Math.floor(t); if (now !== sec && now % 5 === 0) { sec = now; drawStrip(); }
      if (left <= 0 || (m.phase === 'learn' && t >= m.learn_s)) { if (!S.late || performance.now() - S.late > 1500) { S.late = performance.now(); reload(); } }
    }
    async function handIn() {
      if (S.busy || !bd.b) return; const m = S.m, part = S.part; S.busy = true; S.say = ''; const w = bd.b.work(); update();
      try { const r = await post('handin', { match: m.id, part, lines: w.lines, picture: w.picture }); if (S.m !== m && S.id !== m.id) return; S.m.me.handed[part] = r.at; S.m.me.log.push(r.at); for (const f of S.m.me.files) if (!f.part) f.part = part; const next = current(S.m); if (S.m.me.handed[next] === undefined) S.part = next; }
      catch (x) { S.say = x.message; } finally { S.busy = false; } if (S.view === 'match' && S.m) { drawParts(); update(); }
    }
    function attach(f) {
      const m = S.m, r = new FileReader(); S.say = ''; r.onerror = () => { S.say = 'This file could not be read.'; update(); };
      r.onload = async () => { try { const a = await post('upload', { match: m.id, name: f.name, type: f.type, data: String(r.result).split(',')[1] || '' }); if (S.m && S.id === m.id) S.m.me.files.push(a.file); } catch (x) { S.say = x.message; } if (S.view === 'match' && S.m) update(); }; r.readAsDataURL(f);
    }
    const fileUrl = (id, name) => `/api/competitive/file/${id}/${player}/${name}`;
    function preview(f) { look(f.name, Array.from({ length: f.pages }, (_, i) => fileUrl(S.id, f.kind === 'pdf' ? `${f.id}-p${i + 1}.png` : `${f.id}.${f.kind}`))); }
    function look(name, urls) {
      const d = mk('dialog', 'cp-look'), pages = mk('div'); d.setAttribute('aria-label', name); for (const [i, u] of urls.entries()) { const im = mk('img'); im.alt = `${name}, page ${i + 1}`; im.src = u; im.loading = 'lazy'; im.addEventListener('error', () => im.replaceWith(mk('p', 'cp-g', `Page ${i + 1} cannot be shown.`))); pages.append(im); }
      const x = btn('b util', 'Close', () => d.close()); d.append(row('cp-lh', mk('span', '', name), x), pages); d.addEventListener('close', () => d.remove()); d.addEventListener('click', e => { if (e.target === d) d.close(); }); d.addEventListener('keydown', e => e.stopPropagation()); root.append(d); d.showModal();
    }
    async function finish() { S.ask = false; try { await post('finish', { match: S.m.id }); } catch (x) { S.say = x.message; update(); return; } reload(); }

    // ---- the replay ---------------------------------------------------------------------------------------------
    async function replay(id) {
      await away(); if (S.view !== 'replay' || S.id !== id) { show('replay'); S.id = id; S.open = ''; o.hash('#compete/replay/' + id); } const mine = turn; let d; try { d = await get('replay', { id }); } catch (_) { d = { ok: false, error: 'The core is not answering.' }; } if (mine !== turn) return;
      if (!d.ok) { root.replaceChildren(line(d.error || 'This match does not exist.')); return; } S.r = d; drawReplay();
    }
    const steps = (p, ids) => { const w = mk('div', 'cp-steps'); for (const i of ids) { const s = p.steps[i], e = mk('div', s.ok ? '' : 'bad'); if (s.typed && !/\$/.test(s.text) && window.AnagnoBoardCore && !window.AnagnoBoardCore.isProse(s.text)) o.rich(e, '$' + window.AnagnoBoardCore.toTeX(s.text) + '$'); else o.rich(e, s.text); w.append(e); } return w; };
    function shown(d, side, p, ids, big) {   // one person's part, or some steps of it
      const w = steps(p, ids); if (side !== d.you) w.dataset.who = side.name; if (!p.steps.length) w.append(mk('p', 'cp-g', p.at === null ? 'Not handed in.' : 'No steps to show.')); const pics = [...(p.picture ? [['Handwriting', [fileUrl(d.id, p.picture)]]] : []), ...p.files.map(f => [f.name, Array.from({ length: f.pages }, (_, i) => fileUrl(d.id, f.kind === 'pdf' ? `${f.id}-p${i + 1}.png` : `${f.id}.${f.kind}`))])];
      if (ids[0] === 0 || !p.steps.length) for (const [name, urls] of pics) { if (big && name === 'Handwriting') { const im = mk('img', 'cp-ink'); im.src = urls[0]; im.alt = `${side.name}, part ${p.label}, as written`; w.append(im); } else w.append(btn('b util cut', name, () => look(name, urls))); }
      return w;
    }
    function drawReplay() {
      const d = S.r; root.textContent = ''; if (d.state !== 'done') { const p = mk('p', 'cp-wait', 'The match has ended. The marks are being worked out.'); p.setAttribute('role', 'status'); root.append(p); clearTimeout(S.poll); S.poll = setTimeout(() => { if (S.view === 'replay' && S.on) replay(d.id); }, 4000); return; }
      const all = [d.you, ...d.others], labels = d.you.parts.map(p => p.label), top = mk('div', 'cp-top'), table = mk('table', 'cp-marks'), head = mk('tr'); head.append(mk('td'), ...labels.map(l => mk('td', '', `(${l})`)), mk('td', '', 'Marks and time')); table.append(head);
      for (const p of all) { const tr = mk('tr'); tr.append(mk('td', '', p.name)); for (const x of p.parts) { const c = mk('td'); c.append(mk('b', '', x.marks === null ? 'not marked' : `${x.marks} of ${x.of}`)); if (x.at !== null) c.append(mk('span', '', ` at ${minute(x.at)} min`)); tr.append(c); } const c = mk('td'); c.append(mk('b', '', `${p.score.marks} + ${p.score.bonus.toFixed(2)}`)); tr.append(c); table.append(tr); }
      const rt = d.rating, moved = mk('div', 'cp-rt'); moved.append(mk('p', 'cp-stakes', rt.from !== rt.to ? `Your rating goes from ${num(rt.from)} to ${num(rt.to)}.` : `Your rating stays at ${num(rt.from)}.`), ...rt.why.map(t => mk('p', 'cp-g cp-sm', t))); if (d.record) moved.append(mk('p', 'cp-g cp-sm', d.record.sample ? 'The past record is a sample, not a person.' : `The past record is from ${day(d.record.date)}. This person was not here.`));
      top.append(row('', mk('h1', '', headline(d.you, d.others)), table), moved); root.append(top);
      const book = mk('div', `cp-book n${d.others.length}`); book.append(mk('b', 'cp-c1', 'You'), mk('span', 'cp-c2'), ...d.others.map(p => mk('b', '', p.name)), mk('hr')); let opened = false;
      d.you.parts.forEach((p, i) => {
        const pages = d.others.map(x => x.page && x.page.parts[i]).filter(Boolean), a = pages[0], lost = p.marks !== p.of, big = lost && !opened; if (big) opened = true; const split = d.others.length === 1 && a && a.how === 'step' ? a.rows : [[p.steps.map((_, k) => k), null]];
        split.forEach(([mine, theirs], k) => {
          const g = mk('div', 'cp-c2'), last = k === split.length - 1, at = big && a && a.heading ? split.findIndex(r => r[0].some(q => p.steps[q] && !p.steps[q].ok)) : -1, here = split.length === 1 || (at >= 0 ? k === at : last);
          if (here) pages.forEach((x, q) => { if (d.others.length > 1 && (x.heading || x.note)) g.append(mk('p', 'cp-sm', `${d.others[q].name}:`)); if (x.how === 'different') g.append(mk('p', 'cp-sm', 'Different methods')); if (x.heading) g.append(rich('cp-h', x.heading)); if (x.note) g.append(rich('cp-sm', x.note, 'p')); });
          if (here && p.note && (lost || !pages.some(x => x.note))) g.append(rich('cp-sm', p.note, 'p')); if (!g.childNodes.length && a && a.how === 'step') g.append(mk('p', 'cp-sm cp-same', 'Same step'));
          const left = row('cp-c1', mk('span', 'cp-lb', k ? '' : `(${p.label})`), shown(d, d.you, p, mine, big)); if (last && lost && p.at !== null) left.append(btn('b util', 'Work on this line', () => workOn(d, p)));
          book.append(left, g, ...d.others.map(x => shown(d, x, x.parts[i], theirs || x.parts[i].steps.map((_, q) => q), big)), mk('hr', last ? '' : 'in'));
        });
      });
      const sums = d.others.map(x => x.page).filter(Boolean); if (sums.some(x => x.you || x.them)) book.append(rich('cp-c1 cp-s', (sums.find(x => x.you) || {}).you || ''), mk('span', 'cp-c2'), ...d.others.map(x => rich('cp-s', (x.page && x.page.them) || ''))); root.append(book);
      if (sums.some(x => !x.written)) root.append(mk('p', 'cp-g cp-sm', 'The notes between the two pages could not be written.')); if (d.loose.length) root.append(mk('p', 'cp-g cp-sm', `Attached but never handed in: ${d.loose.join(', ')}.`));
      if (d.you.parts.some(p => p.marks === null) || sums.some(x => !x.written)) root.append(btn('b util', 'Mark again', async () => { try { await post('remark', { match: d.id }); } catch (_) { /* it stays */ } replay(d.id); }));
      const next = btn('b pri cp-next', '', another), foot = mk('div', 'cp-foot'), links = mk('div', 'cp-links'), more = mk('div', 'cp-more'); o.rich(next.face, `Try another problem on ${d.slip || d.topic.title}`); next.dataset.v = 'next'; const tab = (name, key) => { const b = btn('b util', name, () => { S.open = S.open === key ? '' : key; fill(); }); b.setAttribute('aria-expanded', 'false'); b.dataset.k = key; return b; };
      links.append(tab('Source problem and answer', 'source'), tab('Question a mark', 'mark')); foot.append(next, links); root.append(foot, more);
      const fill = () => { more.textContent = ''; for (const b of links.children) b.setAttribute('aria-expanded', String(b.dataset.k === S.open)); if (S.open === 'source') more.append(...source(d)); if (S.open === 'mark') more.append(doubt(d)); if (S.open) more.scrollIntoView({ block: 'nearest' }); }; fill();
      if (d.can_offer) { const w = sw('Offer this attempt as a past record. It shows the date and your rating of that day, never your name.', d.offered, async on => { try { d.offered = (await post('record', { match: d.id, on })).offered; } catch (_) { /* as it was */ } w.firstChild.setAttribute('aria-checked', String(d.offered)); }); root.append(w); }
      async function another() { next.disabled = true; next.face.textContent = 'Writing a problem'; try { const q = await post('next', { match: d.id }); o.openBoard({ key: q.key, title: q.title, statement: q.statement }); } catch (x) { more.replaceChildren(line(x.message)); } next.disabled = false; o.rich(next.face, `Try another problem on ${d.slip || d.topic.title}`); }
    }
    function workOn(d, p) { const q = d.paper.parts.find(x => x.label === p.label), bad = p.steps.find(s => !s.ok); o.openBoard({ key: `match-work/${d.id}/${p.label}`, title: d.topic.title, statement: `${d.paper.statement}\n(${p.label}) ${q.text}${bad ? `\nYour line: ${bad.text}` : ''}` }); }
    function source(d) {
      const s = d.paper.source, out = [mk('h2', '', s.title)]; if (s.note) out.push(mk('p', 'cp-g', s.note)); if (/^https?:\/\//.test(s.url || '')) { const a = mk('a', 'cp-l', `Open the source${s.page ? `, page ${s.page}` : ''}`); a.href = s.url + (s.page ? `#page=${s.page}` : ''); a.target = '_blank'; a.rel = 'noopener noreferrer'; out.push(a); }
      out.push(rich('cp-st', d.paper.statement)); for (const a of d.paper.answers) { const q = d.paper.parts.find(x => x.label === a.label); out.push(row('cp-an', rich('cp-n', `(${a.label}) ${q.text}`), rich('', a.answer))); } return out;
    }
    function doubt(d) {
      const f = mk('form', 'cp-doubt'), part = mk('select'), text = mk('textarea'), ok = btn('b card', 'Keep this note', () => {}); ok.type = 'submit'; part.setAttribute('aria-label', 'Part'); text.rows = 3; text.maxLength = 2000; text.placeholder = 'Which mark, and why?'; text.setAttribute('aria-label', 'Which mark, and why?');
      for (const p of d.you.parts) { const e = mk('option', '', `Part (${p.label})`); e.value = p.label; part.append(e); } f.append(part, text, ok); for (const x of d.disputes) f.append(mk('p', 'cp-g cp-sm', `Part (${x.part}): ${x.note}`)); f.append(mk('p', 'cp-g cp-sm', 'The note is kept with this match. It does not change the marks or a rating.'));
      f.addEventListener('submit', async e => { e.preventDefault(); const note = text.value.trim(); if (!note) return; try { await post('dispute', { match: d.id, part: part.value, note }); d.disputes.push({ part: part.value, note }); f.replaceWith(doubt(d)); } catch (x) { f.append(line(x.message)); } }); return f;
    }

    // ---- open, close, events --------------------------------------------------------------------------------------
    function go(hash) { const p = String(hash || '').replace(/^#compete\/?/, '').split('/'); if (p[0] === 'invite' && /^[a-z2-9]{8}$/.test(p[1] || '')) return guest(p[1]); if (p[0] === 'match' && /^[0-9a-f]{12}$/.test(p[1] || '')) return match(p[1]); if (p[0] === 'replay' && /^[0-9a-f]{12}$/.test(p[1] || '')) return replay(p[1]); return p[0] === 'overview' ? overview() : lobby(); }
    setInterval(() => { if (S.on) beat(); }, 250); setInterval(() => { if (!S.on || document.hidden) return; if (S.view === 'match' && S.m) reload(); else if (S.code && (S.view === 'lobby' || S.view === 'invite')) pollInvite(); }, 5000);
    new ResizeObserver(() => { if (S.on && S.view === 'match' && S.m && U.hand) clear(); if (S.on && S.view === 'lobby' && S.lobby && root.clientWidth !== S.w) { S.w = root.clientWidth; drawLobby(); } }).observe(root);
    return {
      open: what => { S.on = true; return what && what.topic ? lobby(what.topic, what.mode, what.problem) : go(what && what.hash); },
      leave: () => { S.on = false; S.view = ''; S.m = null; turn++; return away(); },
      event: d => { if (d.what === 'started') o.live(true); if (!S.on) return; if (S.view === 'match' && d.match === S.id) { if (d.what === 'closed' || (d.what === 'handin' && S.shown)) reload(); } else if (S.view === 'replay' && d.match === S.id && d.what === 'marked') replay(S.id); else if (S.code && (d.invite === S.code || d.what === 'started')) pollInvite(); else if (d.arena && S.view === 'lobby') lobby(); else if (S.view === 'overview' && d.what !== 'handin') overview(); },
      board: d => { if (bd.b) bd.b.event(d); }, frame: () => { if (bd.b && bd.open && S.m && S.m.mode === 'deep') bd.b.frame(); }, player, get running() { return S.view === 'match' && !!S.m; },
      ask: t => { if (S.view === 'match' && learning() && bd.b) bd.b.ask(t); else if (S.view === 'match' && S.m && U.no) U.no.textContent = NO; else return false; return true; },   // spoken words while the match is on the page
    };
  }
  window.AnagnoCompete = { create, core };
})();
