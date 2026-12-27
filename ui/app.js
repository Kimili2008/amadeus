/* anagno main window (UI v4): the rail, Home (ink orrery, conversation above one ruled line), the formula tray and
 * derivation column, Footprints, Review, Plugins, Settings, and the mini orb. Wired to the core:
 *
 *   GET  /plugins/active     the active plugin: colors (CSS vars, dark), names, the hint in the ask line (SSE plugin_changed: a new one)
 *   GET  /dialogue/plugins   its subtitle marker and languages; on an older core also its colors
 *   GET/POST /plugins/...    the Plugins page (plugins.js), and an interface that a plugin brings (shell.js)
 *   GET/POST /settings/voice                      Settings > Voice & audio > Voice output
 *   GET/POST /settings/tone, /settings/language   Settings > Persona
 *   GET/POST /settings/teaching                   Settings > General > Teaching model
 *   GET/POST /settings/onboarding                 First steps (onboarding.js), Settings > General > Introduction
 *   GET/POST /api/teaching-model                  the switcher beside the mic: teaching model and effort
 *   POST /turn               {"text"} start a turn
 *   GET  /events             SSE: reply.delta, reply.done, memory, plugin_changed, language_changed, formula
 *                            V85S2 (voice.engine: core only): voice.audio / voice.done -> the WebAudio player
 *                            (voice.js), which drives the orb level and the mouth value and posts /voice/state
 *   V85S3 (voice.engine: core only): the mic button opens this page's mic (mic.js, opt-in, a click only). An utterance
 *                            goes POST /voice/asr (local ASR) -> its text -> POST /turn, like a typed message. Speech
 *                            over the voice stops the player and posts /voice/interrupt (barge-in).
 *
 * A lesson is one Markdown answer (`md` on reply.delta / reply.done / screen.ui), drawn by md.js in the conversation itself.
 * The tray and the derivation column belong to Teaching Beats and are off (BOARD) unless the core has them switched on
 * (GET /settings/teaching `beats`, or a `formula` event with beats).
 *
 * `formula` (optional, after a reply): {"topic", "steps": [{"sec"} | {"tex"}], "step"} shows the formulas up to `step`
 * in the tray (narrow window) or the derivation column (wide); {"step": n} advances; {"close": true} closes. With "beats"
 * [{"spoken", "latex", "note"}] it is a lesson, shown step by step in time with the voice (see `deck`). Every
 * value from the network is set with textContent, never as HTML.
 * Query: ?embed (inside the app window: no fake title bar), ?demo (local sample turn and derivation, no network turn).
 */
(() => {
  'use strict';
  const Q = new URLSearchParams(location.search), DEMO = Q.has('demo');
  const EMBED = Q.has('embed');
  if (EMBED) document.body.classList.add('embed');
  const $ = id => document.getElementById(id);
  let subTo = null;   // while the window is a widget of a plugin's interface, the subtitles go there and not to the app
  const bridge = msg => { if (subTo && msg.type === 'orbSub') { subTo(msg); return; } try { window.webkit.messageHandlers.amadeus.postMessage(msg); } catch (_) { /* browser preview */ } };

  // ---- network ------------------------------------------------------------------------------------
  // The core has restarted and this page's cookie is an old one (403 auth_required, nothing was done): /ui/ gives a new one and
  // the call is made again. If that does not help, the page is loaded again, once (until /events says that it has access).
  let renewing = null;
  const refused = r => (r.status !== 403 ? Promise.resolve(false) : r.clone().json().then(b => b.code === 'auth_required', () => false));
  const renew = () => (renewing ||= fetch('/ui/', { cache: 'no-store' }).catch(() => {}).then(() => { renewing = null; }));
  const reloaded = v => { try { if (v === undefined) return sessionStorage.getItem('anagno.reloaded') === '1'; if (v) sessionStorage.setItem('anagno.reloaded', '1'); else sessionStorage.removeItem('anagno.reloaded'); } catch (_) { return true; } return v; };
  async function call(p, opt) {
    let r = await fetch(p, opt); if (!await refused(r)) return r;
    await renew(); r = await fetch(p, opt);
    if (await refused(r) && !reloaded()) { reloaded(true); if (reloaded()) location.reload(); }
    return r;
  }
  const getJSON = p => call(p, { cache: 'no-store' }).then(r => r.json());
  const postJSON = (p, b) => call(p, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b) })
    .then(async r => ({ status: r.status, body: await r.json().catch(() => ({})) }));

  // ---- canvas + colours -------------------------------------------------------------------------------
  const cv = $('cv'), g = cv.getContext('2d'), win = $('win'), pane = $('pane');
  const SC = 0.265, RAIL = 52;
  let INK = [43, 41, 37], ACC = [194, 89, 63];
  const probe = document.createElement('canvas').getContext('2d');
  function rgbOf(name, fb) {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    probe.fillStyle = fb; probe.fillStyle = v || fb;
    const s = probe.fillStyle;
    if (s[0] === '#') return [1, 3, 5].map(i => parseInt(s.slice(i, i + 2), 16));
    const m = s.match(/\d+(\.\d+)?/g); return m ? m.slice(0, 3).map(Number) : null;
  }
  function refreshInk() { INK = rgbOf('--ink', '#2B2925') || INK; ACC = rgbOf('--live', '#C2593F') || ACC; }

  // ---- theme / plugins --------------------------------------------------------------------------------
  const VAR_KEY = /^--[a-z][a-z-]{0,30}$/, BAD = /[;{}<>\\]|url\s*\(|expression|@|\/\*/i;
  let marker = null, activeId = null;
  const LOOK = { builtin: true, vars: {}, dark: {}, set: new Set(), n: 0 }, HINT = 'Ask a question';   // no plugin: the page's own colors and words
  let hint = HINT;
  // UI84FIX1: loose subtitle-marker regexes, built from the active marker (see splitSub)
  let markerRx = null, markerTail = null;
  const JP = /[\u3040-\u30ff\u3400-\u9fff\uff66-\uff9f]/, TAG = /\[[A-Za-z_]{2,20}\]/g;
  const BAR_EDGE = /^[\s|\uff5c:\uff1a]+|[\s|\uff5c]+$/g;
  // LANG: voice / subtitle language (zh, en, ja) from the core. One language: the spoken text is the subtitle.
  // Two: only the subtitle part is shown. VO = the voice text's script, used only when it cannot be mistaken for
  // the subtitle's (a CJK voice with English subtitles); otherwise the split relies on the marker and newlines.
  let langs = { voice: 'ja', subtitle: 'en', mono: false }, langKnown = false;
  const LATIN = /[A-Za-z]/;
  const voiceRx = () => (!langs.mono && langs.subtitle === 'en' && langs.voice !== 'en' ? JP : null);
  function setLangs(l) {
    if (!l || typeof l !== 'object') return;
    const ok = c => c === 'zh' || c === 'en' || c === 'ja';
    if (ok(l.voice) && ok(l.subtitle)) { langs = { voice: l.voice, subtitle: l.subtitle, mono: l.voice === l.subtitle }; langKnown = true; SHELL.emit('language', langs.subtitle); }
    if (typeof askLang === 'function') askLang();   // SELECT-ASK: its button and question bar follow at once
  }
  function buildMarker(mk) {
    markerRx = markerTail = null;
    const m = typeof mk === 'string' ? /^([^\w\s]+)[ \t]*([A-Za-z0-9]+)[ \t]*([^\w\s]+)$/.exec(mk.trim()) : null;
    if (!m) return;
    const set = new Set(m[1] + m[3]);
    for (const c of [...set]) { const k = c.charCodeAt(0); if (k >= 0x21 && k <= 0x7e) set.add(String.fromCharCode(k + 0xfee0)); }
    const esc = x => x.replace(/[\\^$.*+?()[\]{}|\/-]/g, '\\$&'), cls = '[' + [...set].map(esc).join('') + ']', L = m[2];
    // streamed chunks are joined with a space (onDelta), so spaces may sit between any two marker characters
    const S = '[ \\t]*', bars = n => `(?:${cls}${S}){${n}}`, lab = [...L].map(esc).join(S);
    let pre = ''; for (let i = L.length - 1; i >= 0; i--) pre = `(?:${esc(L[i])}${S}${pre})?`;   // EN -> (?:E(?:N)?)?
    markerRx = new RegExp(`${bars('1,3')}${lab}${S}${cls}(?:${S}${cls}){0,2}|${bars('2,3')}${lab}(?![A-Za-z0-9])`, 'i');
    markerTail = new RegExp(`${S}${bars('1,3')}${pre}${bars('0,3')}$`, 'i');
  }
  function applyTheme(t) {
    if (!t || typeof t !== 'object') return;
    const map = m => (m && typeof m === 'object' ? m : {});
    LOOK.builtin = typeof t.builtin === 'boolean' ? t.builtin : t.id === 'default'; LOOK.vars = map(t.vars); LOOK.dark = map(t.dark);
    if ('subtitle_marker' in t) {   // not in GET /plugins/active
      marker = typeof t.subtitle_marker === 'string' && t.subtitle_marker ? t.subtitle_marker : null;
      setLangs(t.languages);
      buildMarker(marker);
    }
    if (typeof t.id === 'string') activeId = t.id;
    $('pluginName').textContent = LOOK.builtin ? 'None' : String(t.name || t.id || '').slice(0, 60);
    applyPrefs();
  }
  const mqDark = matchMedia('(prefers-color-scheme: dark)');
  function paint() {   // the plugin's variables, or none of them: app.css has the neutral ones. Its dark set only where it colors the whole window
    const st = document.documentElement.style, want = LOOK.over ? { ...LOOK.vars, ...LOOK.over } : LOOK.builtin ? {} : { ...LOOK.vars, ...(mqDark.matches && PREF.look === 'companion' ? LOOK.dark : {}) };
    for (const k of LOOK.set) st.removeProperty(k); LOOK.set.clear();
    for (const k of Object.keys(want)) {
      const v = want[k];   // checked by the core already; checked again here
      if (VAR_KEY.test(k) && typeof v === 'string' && v.length <= 160 && !BAD.test(v)) { st.setProperty(k, v); LOOK.set.add(k); }
    }
    refreshInk();
  }
  function loadPlugins() {
    const n = ++LOOK.n, ask = p => getJSON(p).catch(() => null);   // core not reachable: what is shown stays
    return Promise.all([ask('/dialogue/plugins'), ask('/plugins/active')]).then(([d, a]) => {
      if (n !== LOOK.n) return;
      if (d && d.theme) applyTheme(d.theme);
      if (!a || !a.ok) return;   // an older core
      applyTheme({ id: a.id, name: a.name, builtin: a.builtin === true, vars: a.look && a.look.vars, dark: a.look && a.look.dark });
      const who = (!a.builtin && a.identity) || {}, text = (v, max) => (typeof v === 'string' ? v.trim().slice(0, max) : '');
      hint = text(who.input_hint, 120) || (text(who.assistant_name, 60) ? 'Ask ' + text(who.assistant_name, 60) : HINT); drawHint();
    });
  }

  // ---- rotation helpers (3x3 row-major) ---------------------------------------------------------------
  const P = { det: 2.03, span: 4 * Math.PI, damp: 0.016, ds: 25.0, r0: 3.0, r1: 1.1, a0: 1.0, a1: 0.25, ring: 60, sc: 14 };
  const RINGA = Math.acos(92 / 330), RTILT = -14 * Math.PI / 180;
  const NS = 4200, tau = new Float64Array(NS), X = new Float64Array(NS), Y = new Float64Array(NS), Z = new Float64Array(NS), L = new Float64Array(NS);
  for (let i = 0; i < NS; i++) tau[i] = P.span * i / (NS - 1);
  const I3 = () => [1, 0, 0, 0, 1, 0, 0, 0, 1];
  const mul = (a, b) => { const r = new Array(9); for (let i = 0; i < 3; i++) for (let j = 0; j < 3; j++) r[i * 3 + j] = a[i * 3] * b[j] + a[i * 3 + 1] * b[3 + j] + a[i * 3 + 2] * b[6 + j]; return r; };
  const Rx = b => { const c = Math.cos(b), s = Math.sin(b); return [1, 0, 0, 0, c, s, 0, -s, c]; };
  const Ry = a => { const c = Math.cos(a), s = Math.sin(a); return [c, 0, s, 0, 1, 0, -s, 0, c]; };
  const Rz = c_ => { const c = Math.cos(c_), s = Math.sin(c_); return [c, -s, 0, s, c, 0, 0, 0, 1]; };
  const ap = (m, x, y, z) => [m[0] * x + m[1] * y + m[2] * z, m[3] * x + m[4] * y + m[5] * z, m[6] * x + m[7] * y + m[8] * z];
  function ortho(m) {
    let a = [m[0], m[1], m[2]], b = [m[3], m[4], m[5]];
    const n = v => { const l = Math.hypot(...v); return v.map(x => x / l); };
    a = n(a); const d = a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; b = n(b.map((x, i) => x - d * a[i]));
    const c = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    return [...a, ...b, ...c];
  }
  const angOf = m => Math.acos(Math.max(-1, Math.min(1, (m[0] + m[4] + m[8] - 1) / 2)));
  const axisRot = (ax, th) => { const s = Math.sin(th), c = Math.cos(th), [x, y, z] = ax, C = 1 - c;
    return [c + x * x * C, x * y * C - z * s, x * z * C + y * s, y * x * C + z * s, c + y * y * C, y * z * C - x * s, z * x * C - y * s, z * y * C + x * s, c + z * z * C]; };
  function shrinkTo(Ru, M, f) {   // Ru -> M, only a fraction f of the step
    const RT = [Ru[0], Ru[3], Ru[6], Ru[1], Ru[4], Ru[7], Ru[2], Ru[5], Ru[8]], d = mul(RT, M);
    const th = Math.acos(Math.max(-1, Math.min(1, (d[0] + d[4] + d[8] - 1) / 2))); if (th < 1e-6) return M;
    let ax = [d[7] - d[5], d[2] - d[6], d[3] - d[1]]; const l = Math.hypot(...ax) || 1; ax = ax.map(x => x / l);
    return ortho(mul(Ru, axisRot(ax, th * f)));
  }
  function limited(D, Ru) {      // soft limit: thicker air the farther from rest, no bounce
    const a0 = angOf(Ru), M = ortho(mul(D, Ru)), a1 = angOf(M); if (a1 <= a0) return M;
    const x = Math.min(Math.max((a0 - 1.05) / 1.05, 0), 1), f = 1 - 0.88 * x * x * (3 - 2 * x);
    return f >= 0.999 ? M : shrinkTo(Ru, M, f);
  }
  function shrink(m, f) {        // rotate toward identity, angle *= f (no overshoot)
    const th = Math.acos(Math.max(-1, Math.min(1, (m[0] + m[4] + m[8] - 1) / 2))); if (th < 1e-5) return I3();
    let ax = [m[7] - m[5], m[2] - m[6], m[3] - m[1]], l = Math.hypot(...ax);
    if (l < 1e-6) { ax = [Math.sqrt(Math.max(0, (m[0] + 1) / 2)), Math.sqrt(Math.max(0, (m[4] + 1) / 2)), Math.sqrt(Math.max(0, (m[8] + 1) / 2))]; l = Math.hypot(...ax) || 1; }
    return axisRot(ax.map(x => x / l), th * f);
  }

  // ---- tweens, timers, smooth scroll ------------------------------------------------------------------
  let simT = 0, DT = 1 / 60;
  const V = { orbM: 0, fx: 0, fy: 0, fw: 0 }, TW = {}, LATER = [], ANIMS = [], SCR = [];
  const eOut = p => 1 - Math.pow(1 - p, 3), eIO = p => p < .5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2, eSine = p => -(Math.cos(Math.PI * p) - 1) / 2;
  function tw(k, to, dur, e = eIO) { TW[k] = { a: V[k], b: to, t0: simT, d: dur, e }; }
  function later(dt, fn) { LATER.push({ t: simT + dt, fn }); }
  function stepTw() {
    for (const k in TW) { const o = TW[k], p = (simT - o.t0) / o.d; if (p >= 1) { V[k] = o.b; delete TW[k]; } else V[k] = o.a + (o.b - o.a) * o.e(p); }
    for (let i = LATER.length - 1; i >= 0; i--) if (LATER[i].t <= simT) { const f = LATER[i].fn; LATER.splice(i, 1); f(); }
    for (let i = ANIMS.length - 1; i >= 0; i--) { const a = ANIMS[i], p = Math.min(1, (simT - a.t0) / a.d);
      a.el.style.opacity = eOut(p).toFixed(3); a.el.style.transform = `translateY(${((1 - eOut(p)) * a.dy).toFixed(2)}px)`;
      if (p >= 1) { a.el.style.transform = ''; ANIMS.splice(i, 1); } }
  }
  function appear(el, dy = 6) { el.style.opacity = 0; ANIMS.push({ el, t0: simT, d: 0.45, dy }); }
  const cancelScroll = el => { for (let i = SCR.length - 1; i >= 0; i--) if (SCR[i].el === el) SCR.splice(i, 1); };
  function scrollTo(el, to, d = 0.6) { to = Math.max(0, Math.min(to, el.scrollHeight - el.clientHeight)); cancelScroll(el); SCR.push({ el, a: el.scrollTop, b: to, t0: simT, d }); }
  function stepScroll() { for (let i = SCR.length - 1; i >= 0; i--) { const s = SCR[i], p = Math.min(1, (simT - s.t0) / s.d); s.el.scrollTop = s.a + (s.b - s.a) * eIO(p); if (p >= 1) SCR.splice(i, 1); } }

  // ---- conversation ---------------------------------------------------------------------------------
  const chat = $('chat'), msgs = $('msgs'), tail = $('tail'), dscroll = $('dscroll'), dlist = $('dlist');
  let state = 'idle', curReply = null, follow = true, thinkingEl = null, speakT0 = 0;
  let curTurn = null, curRaw = '', formulaTurn = null, endTimer = null;
  // UI84S2: Core voice events (SSE voice.state / voice.asr / voice.mic). voiceLive = the bridge has reported once.
  let voiceLive = false, voiceSpeaking = false, lastDone = null;
  const VOICE_GRACE_MS = 8000;
  const bottomOf = el => el.scrollHeight - el.clientHeight;
  function setState(s) { if (state !== s) { state = s; bridge({ type: 'state', state: s }); SHELL.emit('state', s); } }
  let talk = false;   // something has been said: the figure moves up and the words get the room
  function addMsg(cls) {
    if (!talk) { talk = true; layout(); }
    const d = document.createElement('div'); d.className = 'm ' + cls; msgs.insertBefore(d, thinkingEl || tail); appear(d); SHELL.emit('turn'); return d;
  }
  function addUser(t) { const d = addMsg('u'), s = scriptOf(t); d.textContent = t; d.lang = s === 'zh' ? 'zh-Hans' : s || ''; return d; }
  // UI84FIX1: the model does not always write the marker exactly (`||EN|`, `|EN|`, fullwidth bars \uff5c). A marker
  // shaped <punct><label><punct> also matches 1-3 of its punctuation (ASCII or fullwidth) per side; while a reply is
  // still streaming, a marker cut off at the end (`||E`, `\uff5c\uff5c`) is hidden until the rest arrives.
  function splitSub(raw, partial) {
    if (!markerRx) {
      if (marker) { const i = raw.indexOf(marker); if (i >= 0) return [raw.slice(0, i).trim(), raw.slice(i + marker.length).trim()]; }
      return [raw.trim(), ''];
    }
    const t = partial ? raw.replace(markerTail, '') : raw, main = [], sub = [];
    for (const line of t.split('\n')) {
      const parts = line.split(markerRx);
      main.push(parts[0]);
      for (let i = 1; i < parts.length; i++) {
        // newline forgotten: the next line's speech follows this subtitle on the same line
        const VO = voiceRx(), j = VO && i < parts.length - 1 ? parts[i].search(VO) : -1;
        if (j > 0) { sub.push(parts[i].slice(0, j)); main.push(parts[i].slice(j)); } else sub.push(parts[i]);
      }
    }
    const clean = a => a.map(x => x.replace(TAG, ' ').replace(BAR_EDGE, '').replace(/[ \t]{2,}/g, ' ').trim()).filter(Boolean).join(' ');
    return [clean(main), clean(sub)];
  }
  // UI84FIX2: LaTeX in replies (\(..\), \[..\], $$..$$, $..$) and drawer steps is drawn by the vendored KaTeX
  // (ui/katex, no network). Plain text stays text nodes; KaTeX builds the math nodes itself (trust off), so no reply
  // text is ever parsed as HTML. Without KaTeX, or on a parse error, the source is shown as text.
  // Between $$ and $$ no other $ can stand (only \$ or inside \text{..}): without this, two stray $$ take the words between them for a formula.
  // The words of \text{..}, \mbox{..} and the like are one piece (braces three deep): a $ or \) inside them does not end the formula. As in md.js and core/voice_bridge.py.
  const MATH = /\\\[([\s\S]+?)\\\]|(?<!\\)\$\$((?:[^\\$]|\\(?:text[a-z]*|[mh]box)\s*\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S])*\})*\})*\}|\\(?!(?:text[a-z]*|[mh]box)\s*\{)[\s\S])+?)\$\$|\\\(((?:[^\\]|\\(?:text[a-z]*|[mh]box)\s*\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S])*\})*\})*\}|\\(?!(?:text[a-z]*|[mh]box)\s*\{))+?)\\\)|(?<![\\$\w])\$(?=\S)((?:\\\$|\\(?:text[a-z]*|[mh]box)\s*\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S]|\{(?:[^{}\\]|\\[\s\S])*\})*\})*\}|\\(?!(?:text[a-z]*|[mh]box)\s*\{)|[^\\$\n]){1,400}?)(?<=[^\s\\])\$(?![\w$])/g;
  const MATHY = /[\\^_={}]|^(?!.*[A-Za-z]{3})[ -~]+$/;   // between single dollars: a sign of LaTeX, or no word in it ($S$, $df$, $x + 1$), so $HOME$ stays text
  const WORDS = /^\s+(?=[\s\S]*[A-Za-z]{2})[A-Za-z\s,.;:'’-]+\s$/;   // between $$ and $$, with spaces inside them: only words, so the text between two empty formulas
  const isMath = (m, tex) => !!tex && !(m[4] !== undefined && !MATHY.test(tex.replace(/\\\$/g, ''))) && !(m[2] !== undefined && WORDS.test(m[2]));
  const KX = { throwOnError: false, trust: false, strict: 'ignore', maxSize: 12, maxExpand: 200, output: 'html' };
  // Text commands this KaTeX does not know: it would read their words as mathematics, where a $ is an error. In \text it reads $..$ and \$ itself.
  const TEXTS = { '\\mbox': '\\text', '\\textsc': '\\text', '\\textsl': '\\textit' };
  function texInto(el, tex, display) {
    const k = window.katex;
    if (k && typeof k.render === 'function') { try { k.render(tex, el, Object.assign({ displayMode: display, macros: { ...TEXTS } }, KX)); return; } catch (_) { /* text below */ } }
    el.textContent = tex;
  }
  const KANA = /[\u{3040}-\u{30ff}\u{31f0}-\u{31ff}\u{ff66}-\u{ff9f}]/u, HAN = /[\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{f900}-\u{faff}]/u;
  function scriptOf(t) {   // same rough rule as core.language.detect: kana = ja, Han = zh, Latin = en
    t = String(t || '').replace(/\[[A-Za-z_]{2,20}\]/g, ' ');
    return KANA.test(t) ? 'ja' : HAN.test(t) ? 'zh' : /[A-Za-z]/.test(t) ? 'en' : null;
  }
  // Chinese and Japanese put no space after a full stop, but replies arrive as sentences joined with one.
  const tidyCJK = t => t.replace(/([\u{3001}\u{3002}\u{300d}\u{300f}\u{ff01}\u{ff09}\u{ff0c}\u{ff1a}\u{ff1b}\u{ff1f}])[ \t]+(?=\S)/gu, '$1');
  // Many characters are drawn differently in Chinese and in Japanese: the element says which one it is (fonts: app.css).
  // Kanji without kana are Japanese when the page shows Japanese.
  function langTag(t) { const s = scriptOf(String(t).replace(MATH, ' ')); return s === 'ja' || (s === 'zh' && langs.subtitle === 'ja') ? 'ja' : s === 'zh' ? 'zh-Hans' : s === 'en' ? 'en' : ''; }
  const plainText = t => t.replace(/\\\$/g, '$');   // \$ among words is a dollar sign; inside a formula KaTeX reads it
  function setRich(el, text) {
    text = tidyCJK(text); const tag = langTag(text); if (el.lang !== tag) el.lang = tag;
    el.textContent = ''; let last = 0, m; MATH.lastIndex = 0;
    while ((m = MATH.exec(text))) {
      const tex = (m[1] ?? m[2] ?? m[3] ?? m[4]).trim(), words = m[2] !== undefined && WORDS.test(m[2]);
      if (!words && !isMath(m, tex)) continue;
      if (m.index > last) el.appendChild(document.createTextNode(plainText(text.slice(last, m.index))));
      if (words) { el.appendChild(document.createTextNode(` ${tex} `)); last = m.index + m[0].length; continue; }
      const sp = document.createElement('span'), disp = m[1] !== undefined || m[2] !== undefined;
      sp.className = disp ? 'tex disp' : 'tex'; texInto(sp, tex, disp); el.appendChild(sp); last = m.index + m[0].length;
    }
    if (last < text.length) el.appendChild(document.createTextNode(plainText(text.slice(last))));
  }
  // UI84FIX4: each formula once. An equation the F1 drawer shows is not drawn again in the chat bubble: the
  // sentence keeps a short reference and no dangling ", , and ." is left. An equation repeated in one reply (no
  // drawer) is drawn the first time only. Only the drawing changes; the raw reply (voice, history) does not.
  // el._drawn: a Set of drawer keys, PENDING (reply still arriving; the drawer follows reply.done) or null.
  const BOARD = { on: true };   // the tray and the column; off from the start below unless the core has beats
  const PENDING = 'pending', PANEL = 'shown alongside', PANEL_P = '(shown alongside)';   // true for the tray and the column
  const EQ = /=|<|>|\\(?:le|ge|leq|geq|neq|ne|approx|equiv|propto|sim|simeq|to|rightarrow|Rightarrow|iff|mapsto)(?![A-Za-z])/;
  const texKey = t => String(t).replace(/\\(?:left|right|displaystyle|textstyle|quad|qquad)(?![A-Za-z])|\\[,;:! ]/g, '')
    .replace(/\\[dt]frac(?![A-Za-z])/g, '\\frac').replace(/\s+/g, '').replace(/[.,;]+$/, '');
  const SEE = { zh: '\u{ff08}\u{89c1}\u{65c1}\u{8fb9}\u{7684}\u{516c}\u{5f0f}\u{ff09}', ja: '\u{ff08}\u{6a2a}\u{306e}\u{5f0f}\u{ff09}' };   // "(see the formula alongside)"
  function onceMath(text, drawn) {
    if (!text) return text;
    const see = SEE[scriptOf(text.replace(MATH, ' '))];   // Chinese and Japanese: no English words in the sentence
    const seen = new Set(); let out = '', last = 0, m, cut = false; MATH.lastIndex = 0;
    while ((m = MATH.exec(text))) {
      const tex = (m[1] ?? m[2] ?? m[3] ?? m[4]).trim(); if (!isMath(m, tex)) continue;
      const k = texKey(tex), inPanel = !!drawn && EQ.test(tex) && (drawn === PENDING || drawn.has(k));
      const gap = inPanel ? '\u0001' : !see && EQ.test(tex) && seen.has(k) ? '\u0002' : null;   // a symbol said twice stays
      seen.add(k);
      out += text.slice(last, m.index) + (gap || m[0]); last = m.index + m[0].length; if (gap) cut = true;
    }
    if (!cut) return text;
    out += text.slice(last);
    if (see) {   // a formula on its own between two sentences leaves nothing behind, one inside a sentence a short reference
      return tidyCJK(out.replace(/\u0001(?:[\s,\u{3001}\u{ff0c}\u{548c}\u{3068}]*\u0001)+/gu, '\u0001').replace(/(^|[\u{3002}\u{ff01}\u{ff1f}.!?])\s*\u0001\s*[\u{3002}.]?\s*/gu, '$1')
        .replace(/\s*[:\u{ff1a}]?\s*\u0001\s*/gu, see)).trim();
    }
    // a run of left-out formulas joined by commas / "and" / "or" is one gap
    out = out.replace(/[\u0001\u0002](?:\s*[,;]?\s*(?:(?:and|or)\s+)?[\u0001\u0002])+/g, g => (g.includes('\u0001') ? '\u0001' : '\u0002'));
    out = out.replace(/\b(is|are|was|were)\s*:?\s*\u0001/gi, (_, v) => v + ' ' + PANEL)      // "are X, Y and Z." -> "are shown in ..."
      .replace(/(^|[.!?]\s+)\u0001\s+(?=[a-z])(are\b)?/g, (_, a, are) => a + (are ? 'The formulas shown are' : 'The formula shown '))   // "X is Gauss's law."
      .replace(/\s*:?\s*\u0001\s*(?=[.!?]|$)/g, ' ' + PANEL_P)                              // "...equations: X." -> "...equations (shown ...)."
      .replace(/\s*:\s*\u0001/g, ' ' + PANEL_P)
      .replace(/[\u0001\u0002]/g, '');
    return out.replace(/\(\s*\)/g, '').replace(/[ \t]+([,.;:!?])/g, '$1').replace(/([,;:])(?:\s*[,;:])+/g, '$1')
      .replace(/[,;:]\s*(?=[.!?]|$)/g, '').replace(/,?\s+(?:and|or)\s*(?=[.,;!?]|$)/gi, '')
      .replace(/(^|[.!?]\s+)[,;:]\s*/g, '$1').replace(/[ \t]{2,}/g, ' ').trim();
  }
  // UI84FIX3: /ui shows only the English subtitle, in the primary reply style. The raw reply (Japanese for the
  // voice) is never changed: only what is drawn here. While streaming, speech without its subtitle yet is held
  // back (no Japanese flash); a reply with no subtitle at all (plain English) is shown as it is.
  function displayText(raw, partial) {
    let [a, s] = splitSub(raw, partial);
    if (langs.mono) return a;   // LANG: one language: the spoken text, anything after a stray marker dropped
    // the next spoken line can follow a subtitle before its own marker arrives (streaming), or have none at all:
    // cut it while streaming; on the final text, only a speech-only tail (no Latin letters) is cut
    const VO = voiceRx(), k = VO ? s.search(VO) : -1;
    if (k >= 0 && (partial || !LATIN.test(s.slice(k)))) s = s.slice(0, k).trim();
    if (s) return s;
    if (partial && (VO ? VO.test(a) : !!a)) return '';   // speech without its subtitle yet is held back
    return a;
  }
  // LANG2: the main view always shows the subtitle language. The core voice checks every spoken sentence and
  // translates it when the model wrote the wrong language; its voice.audio subtitle (part 0 of each sentence) is
  // used whenever the reply text drawn here is not in the subtitle language. Until it arrives nothing is shown;
  // after the turn ends without one (no core voice), the reply text is shown as before.
  const SUBS = new Map();   // turn_id -> [checked subtitle per sentence]
  function shownText(el, raw, partial) {
    const t = displayText(raw, partial), got = t ? scriptOf(t) : null;
    if (!got || got === langs.subtitle) return t;
    const subs = (SUBS.get(el._turn) || []).filter(Boolean);
    if (subs.length) return subs.join(' ');
    return CORE_VOICE && !el._settled ? '' : t;
  }
  function onVoiceSub(d) {
    if (typeof d.turn_id !== 'string' || d.part !== 0 || typeof d.subtitle !== 'string' || !d.subtitle.trim()) return;
    let a = SUBS.get(d.turn_id);
    if (!a) { a = []; SUBS.set(d.turn_id, a); if (SUBS.size > 30) SUBS.delete(SUBS.keys().next().value); }
    a[Number.isInteger(d.sentence) && d.sentence >= 0 && d.sentence < 200 ? d.sentence : a.length] = d.subtitle.trim();
    for (const el of msgs.children) if (el._turn === d.turn_id && !el._isMd && typeof el._raw === 'string') setReplyText(el, el._raw, el._partial);
  }
  function setReplyText(el, raw, partial) {
    if (el._beats || el._ask) { redraw(el); return; }   // a lesson's words follow its step, not the stream
    el._raw = raw; el._partial = partial;
    if (el._isMd) { MD.render(el.firstChild, raw, partial); if (el._onShown && ORBSUB.on) el._onShown(window.AmadeusMd.plain(raw)); return; }
    if (el._aside && el._cut.lead !== null && shownText(el, raw, partial) === el._cut.text) setRich(el.firstChild, onceMath(el._cut.lead, el._cut.keys));
    else setRich(el.firstChild, onceMath(shownText(el, raw, partial), el._drawn));
    if (el._onShown) el._onShown(shownText(el, raw, partial));   // ORB-SUBTITLES
  }
  function addReply(raw, turn, md) {
    if (curReply) curReply.classList.add('past');
    const d = addMsg('a'); d.appendChild(document.createElement('div')); d._isMd = !!md; if (BOARD.on && !md) d._drawn = PENDING;   // UI84FIX4
    d._onShown = t => { if (d === curReply) orbSub(t); };   // ORB-SUBTITLES
    d._turn = turn; curReply = d; if (deck.on && deck.turn === turn) deckBind(d); setReplyText(d, raw, true); return d;
  }
  function clearThinking() { ladder.forEach(clearTimeout); ladder = []; if (thinkingEl) { thinkingEl.remove(); thinkingEl = null; } }
  // ORB-SUBTITLES: while the app window is the compact orb, the native pill under it shows the same text as the
  // reply here (subtitle language, no markers). Plain text only; the whole reply (MULTILINE-SUBTITLES: the pill grows
  // and keeps the newest lines in view; `max` is only a safety cap for very long replies).
  const ORBSUB = { on: false, last: null, max: 2000 };
  function orbSubTail(t) {
    t = tidyCJK(String(t || '').replace(MATH, (m, a, b, c, d) => (a ?? b ?? c ?? d ?? '').trim()).replace(/\s+/g, ' ')).trim();
    if (t.length <= ORBSUB.max) return t;
    const parts = t.match(/[^.!?\u3002\uff01\uff1f]+[.!?\u3002\uff01\uff1f]*\s*/g) || [t];
    let out = '';
    for (let i = parts.length - 1; i >= 0; i--) { const n = parts[i] + out; if (n.trim().length > ORBSUB.max) break; out = n; }
    out = out.trim();
    if (out) return out;
    const cut = t.slice(-ORBSUB.max), sp = cut.indexOf(' ');
    return '\u2026' + (sp >= 0 && sp < 24 ? cut.slice(sp + 1) : cut).trimStart();
  }
  function orbSub(text) {
    if (!EMBED || !ORBSUB.on) return;
    const t = orbSubTail(text);
    if (!t || t === ORBSUB.last) return;
    ORBSUB.last = t; bridge(state === 'speaking' ? { type: 'orbSub', text: t } : { type: 'orbSub', text: t, end: true });
  }
  function orbSubEnd() { if (EMBED && ORBSUB.on && ORBSUB.last) bridge({ type: 'orbSub', end: true }); ORBSUB.last = null; }
  // waiting: the satellite speeds up at once, words come at 2.5 s, a way out at 8 s
  let ladder = [];
  const STOPPED = new Set();   // turns the user stopped: whatever still arrives is not shown
  function face(b, text) {   // the words of a button stand in its face, which is what moves (app.css .b)
    let f = b.querySelector('.f'); if (!f) { f = document.createElement('span'); f.className = 'f'; b.append(f); } f.textContent = text; }
  // The page's own words in the language of an interface that a plugin brings (shell.js, host.words). `inWords` is for the words
  // written here; the names in index.html (tooltips, notices) are changed in place, and go back to English with words(null).
  let nameOf = null; const ownWords = new Map();
  const inWords = (t, n) => { const s = (nameOf && nameOf[t]) || t; return n === undefined ? s : s.replace('{n}', n); };
  function setWords(map) {
    nameOf = map && typeof map === 'object' ? map : null;
    if (!ownWords.size) for (const e of document.querySelectorAll('#rail [data-tip],#wmic,#note .nv,#scrb .f,#inp')) ownWords.set(e, { tip: e.dataset.tip, name: e.getAttribute('aria-label'), text: e.matches('.nv,.f') ? e.textContent : null });
    for (const [e, o] of ownWords) { if (o.tip) e.dataset.tip = inWords(o.tip); if (o.name) e.setAttribute('aria-label', inWords(o.name)); if (o.text) e.textContent = inWords(o.text); }
    syncWinMic(); drawHint();
  }
  function showThinking() {
    clearThinking(); setState('thinking');
    const el = thinkingEl = document.createElement('div'); el.className = 'm a th'; el.textContent = calm() ? inWords('Thinking') : '';
    msgs.insertBefore(el, tail); appear(el, 0);
    ladder = [setTimeout(() => { if (!el._ask) el.textContent = inWords('Working through it.'); }, 2500), setTimeout(() => {
      el.textContent = inWords('Still working'); if (el._ask) return;   // a picture question cannot be called back
      const b = document.createElement('button'); b.type = 'button'; b.className = 'b util stop'; face(b, inWords('Stop')); b.addEventListener('click', stopTurn);
      el.append(b);
    }, 8000)];
    follow = true; later(0.05, () => scrollTo(chat, bottomOf(chat), 0.3));
  }
  function stopTurn() {
    if (curTurn) { STOPPED.add(curTurn); postJSON('/voice/interrupt', { turn_id: curTurn, listening: !!(MIC && MIC.on) }).catch(() => {}); }
    if (curReply && curReply._isMd) curReply._partial = false;   // nothing more comes: what was held back is shown
    endSpeak(); micBack();
  }
  const anchorTop = () => {   // the question and the start of its answer
    if (!curReply) return bottomOf(chat);
    const q = curReply.previousElementSibling, top = q && q.classList.contains('u') ? q.offsetTop - 14 : curReply.offsetTop - 24;
    return Math.min(bottomOf(chat), Math.max(0, top));
  };
  function anchorReply() { scrollTo(chat, anchorTop(), 0.3); }
  function endSpeak() {
    if (endTimer) { clearTimeout(endTimer); endTimer = null; }
    clearThinking();
    if (state === 'speaking') { if (curReply) curReply.classList.add('past'); }
    if (curReply && !curReply._settled) { curReply._settled = true; if (typeof curReply._raw === 'string') setReplyText(curReply, curReply._raw, curReply._partial); }   // LANG2
    orbSubEnd();   // ORB-SUBTITLES: the pill fades a few seconds after the speech ends
    setState('idle'); curTurn = null;
    if (SCRN.hold && SCRN.text) { orbNote(SCRN.text); scrHold(SCRN.text); }   // BRIEF-C: the result, after the voice
  }
  // reply stream (SSE). One reply element per turn; deltas are appended as they arrive.
  function onDelta(d) {
    const text = typeof d.text === 'string' ? d.text : ''; if (!text || STOPPED.has(d.turn_id)) return;
    if (endTimer) { clearTimeout(endTimer); endTimer = null; }
    if (d.md && curReply && curReply._isMd && curReply._turn === d.turn_id) {   // the next piece, as it is
      curTurn = d.turn_id; setState('speaking'); curReply.classList.remove('past');
      curRaw = curReply._raw + text; setReplyText(curReply, curRaw, true);
      if (follow) later(0.02, () => scrollTo(chat, Math.min(anchorTop(), bottomOf(chat)), 0.6));
    } else if (d.turn_id !== curTurn || !curReply || state !== 'speaking') {
      clearThinking(); curTurn = d.turn_id; curRaw = text; setState('speaking'); speakT0 = performance.now();
      if (curReply && curReply._beats && curReply._turn === d.turn_id) curReply.classList.remove('past');   // a lesson goes on after a pause
      else addReply(curRaw, d.turn_id, d.md); follow = true; later(0.02, anchorReply);
    } else {
      // two lines that each have a subtitle stay two lines, or the second one's speech would count as subtitle
      curRaw += (marker && curRaw.includes(marker) && text.includes(marker) ? '\n' : ' ') + text; setReplyText(curReply, curRaw, true);
      if (follow) later(0.02, () => scrollTo(chat, Math.min(anchorTop(), bottomOf(chat)), 0.6));
    }
  }
  function onDone(d) {
    const text = typeof d.text === 'string' ? d.text : '';
    lastDone = d.turn_id;
    if (STOPPED.has(d.turn_id)) return;
    if (!text) { if (state !== 'speaking' && !voiceSpeaking) endSpeak(); return; }
    if (d.md && curReply && curReply._turn === d.turn_id) setState('speaking');
    else if (d.turn_id !== curTurn || !curReply || state !== 'speaking') onDelta({ text, turn_id: d.turn_id, md: d.md });
    curRaw = text; if (curReply) setReplyText(curReply, curRaw, false);   // final text: nothing held back
    // UI84FIX4: the drawer (if any) follows reply.done; without one, the formulas go back inline
    const doneEl = curReply;
    if (doneEl && doneEl._drawn === PENDING) later(2.5, () => { if (doneEl._drawn === PENDING) { doneEl._drawn = null; setReplyText(doneEl, doneEl._raw || '', false); } });
    if (doneEl) doneEl._raw = text;
    // UI84S2: the voice is playing: its real end (SSE voice.state idle) ends speaking, not the estimate
    if (voiceSpeaking) { if (endTimer) { clearTimeout(endTimer); endTimer = null; } return; }
    // Speaking lasts about as long as the reply takes to say (the voice bridge comes in Slice 2).
    const est = Math.max(1.2, Math.min(14, d.md ? String(d.spoken || '').length * 0.06 : splitSub(text)[0].length * 0.06)) * 1000;
    // with a live voice bridge, wait longer for the audio to start (its speaking event cancels this timer)
    const left = Math.max(400, est - (performance.now() - speakT0)) + (voiceLive && !muted(d.turn_id) && (!d.md || d.spoken) ? VOICE_GRACE_MS : 0);
    if (endTimer) clearTimeout(endTimer);
    // Unpinned formulas go away after a reply that did not use them.
    endTimer = setTimeout(() => { endTimer = null; endSpeak(); if (panel.open && formulaTurn !== d.turn_id && !pinned() && !deck.on && !SCRN.tex) closePanel(); }, left);
  }
  // UI84S2: Speaking state and transcribed words
  function onVoiceState(d) {
    voiceLive = true;
    if (d.state === 'speaking') {
      voiceSpeaking = true; if (endTimer) { clearTimeout(endTimer); endTimer = null; }
      if (state !== 'speaking') { clearThinking(); setState('speaking'); speakT0 = performance.now(); }
    } else if (d.state === 'thinking') {
      if (state === 'idle') showThinking();
    } else if (d.state === 'idle') {
      voiceSpeaking = false; const t = lastDone;
      if (state !== 'idle') { endSpeak(); if (panel.open && t !== null && formulaTurn !== t && !pinned() && !deck.on && !SCRN.tex) closePanel(); }
    }
  }
  function onVoiceAsr(d) {
    if (d.final === false || typeof d.text !== 'string' || !d.text.trim()) return;
    scrNewTurn();
    if (curReply && state === 'speaking') endSpeak();
    addUser(d.text.trim().slice(0, 4000)); if (state !== 'thinking') showThinking();
  }
  function sendTurn(text, voice, task, sent) {   // sent: the core has these words already (a submitted solution), this is its answer. voice: these are spoken words (after a screenshot they are about it); task: a curriculum task these words open
    scrNewTurn();
    if (VOICE && VOICE.speaking) { VOICE.stop(true); voiceSpeaking = false; }   // V85S2: a new turn cuts the voice
    if (curReply && state === 'speaking') endSpeak();
    const u = addUser(text); showThinking();
    if (DEMO) { demoTurn(); return; }
    const failed = () => { u.classList.add('fail'); if (state === 'thinking') endSpeak(); micBack(); };
    const picture = sent ? null : CAMERA.frame();   // what the camera shows as they speak
    const step = task ? null : deckStep(), asked = deck.asked;  // Teaching Beats: the step on show goes with the question
    (sent ? Promise.resolve(sent) : postJSON('/turn', { text, ...(voice ? { source: 'voice' } : {}), ...(step ? { beat: step } : {}), ...(task ? { task_context: task } : {}), ...(picture ? { picture } : {}) })).then(r => {
      const b = r.body || {};
      if (r.status !== 200 || b.ok === false) failed();
      else if (b.confirm_answered || b.lock_answered || b.screen_answered) { if (b.confirm_answered) scrDone(); if (state === 'thinking') endSpeak(); micBack(); }
      else if (b.confirm_waiting) { u.classList.add('fail'); if (state === 'thinking') endSpeak(); micBack(); }   // AMA-62: not a yes / no: the card stays
      else if (b.select_ask) askHeard(b.select_ask, u);   // SELECT-ASK: explained (SSE screen.ui follows) or dropped
      else if (typeof b.turn_id === 'string') { MINE.add(b.turn_id); if (step) asked.add(b.turn_id); if (state === 'thinking') curTurn = b.turn_id; }
      else micBack();
    }).catch(failed);
  }
  // V85S2: core-owned voice.
  const VOICE = window.AmadeusVoice ? window.AmadeusVoice.create({
    post: postJSON, log: m => bridge({ type: 'ui', ev: m }), restState: () => (MIC && MIC.on ? 'listening' : 'idle'),
    onSpeaking: () => { onVoiceState({ state: 'speaking' }); if (MIC) MIC.resume(false); },
    onIdle: () => { onVoiceState({ state: 'idle' }); if (MIC) MIC.resume(false); } }) : null;
  // Settings > Speak replies aloud: off = the replies to this page's own turns stay silent (calls and the companion's
  // own lines follow the app's settings; "Hear" always plays)
  const MINE = new Set();
  const muted = id => !PREF.speak && typeof id === 'string' && (MINE.has(id) || id.startsWith('ask-'));
  if (VOICE) {
    const play = VOICE.audio, done = VOICE.done;
    VOICE.audio = d => { if (d && (muted(d.turn_id) || STOPPED.has(d.turn_id))) return; play(d); };
    VOICE.done = d => { if (d && muted(d.turn_id)) { postJSON('/voice/state', { state: MIC && MIC.on ? 'listening' : 'idle', source: 'core' }).catch(() => {}); micBack(); return; } done(d); };
  }
  // V85S3: this page's mic (voice.engine core only). CORE_VOICE is set from GET /voice/engine.
  let CORE_VOICE = false;
  const MIC = window.AmadeusMic ? window.AmadeusMic.create({
    post: postJSON, log: m => bridge({ type: 'ui', ev: m }), isSpeaking: () => !!(VOICE && VOICE.speaking),
    sinceOnset: () => (VOICE && VOICE.sinceOnset ? VOICE.sinceOnset() : Infinity),   // V85S4 echo guard
    onState: () => { if (CORE_VOICE) { ORB.mic = MIC.on; syncOrbCtl(); syncWinMic(); micReport(); } },
    onUtterance: t => { if (page === 'board' && OB.b) { micBack(); OB.b.ask(t); } else if (page === 'compete' && CP.b && CP.b.ask(t)) micBack(); else sendTurn(t.slice(0, 4000), true); }, onBargeIn: bargeIn }) : null;
  const CAMERA = window.AnagnoCamera.create({ onChange: s => { ORB.cam = s === 'on' || s === 'starting'; syncOrbCtl(); bridge({ type: 'cam', on: CAMERA.on }); SHELL.emit('camera', s); } });   // camera.js
  function micBack() { if (MIC && MIC.on && !(VOICE && VOICE.speaking)) MIC.resume(true); }
  function bargeIn(info) {   // the user spoke over the voice: stop it here and in the core (TTS stream, queue, turn)
    if (!VOICE || !VOICE.speaking) return;
    const vlog = m => { try { console.log(m); } catch (_) { /* ignore */ } bridge({ type: 'ui', ev: m }); };
    const queued = VOICE.stats().queued, cut = VOICE.stop('barge'); voiceSpeaking = false;
    // V85FIX1: latency = speech onset (mic audio clock) -> barge decision + decision -> player stopped (wall clock)
    const onsetMs = info && Number.isFinite(info.onsetMs) ? info.onsetMs : 0;
    const wall = info && Number.isFinite(info.at) ? Math.max(0, performance.now() - info.at) : 0;
    vlog(`v85fix1: player stopped turn=${String(cut || curTurn || '-').slice(0, 8)} latency=${Math.round(onsetMs + wall)} ms (onset->detect ${onsetMs} ms, detect->stop ${Math.round(wall)} ms) dropped=${queued} chunks`);
    if (curReply && state === 'speaking') endSpeak();
    const tid = cut || curTurn || undefined;
    vlog(`v85fix1: interrupt sent turn=${String(tid || '-').slice(0, 8)}`);
    postJSON('/voice/interrupt', { turn_id: tid, listening: true })
      .then(r => { const x = (r && r.body) || {}; vlog(`v85fix1: interrupt ${r && r.status} tts_cut=${!!x.tts_cut} dialogue_cut=${!!x.dialogue_cut}`); })
      .catch(() => vlog('v85fix1: interrupt failed'));
  }
  function micClick() {   // a user gesture: the only way this page opens the mic
    if (!CORE_VOICE || !MIC) { setMic(!ORB.mic); return; }
    if (MIC.on) MIC.stop(); else MIC.start().then(() => { ORB.mic = MIC.on; syncOrbCtl(); syncWinMic(); micReport(); });
  }
  // V85S4: the app's mute hotkey drives this mic (voice.engine core). want: true / false / null = toggle /
  // 'state' = ask. Returns 'on' | 'off' (the state asked for) or 'none' (microphone unavailable).
  let micSent = null;
  function micReport() { if (MIC && MIC.on !== micSent) { micSent = MIC.on; bridge({ type: 'micState', on: MIC.on }); } }
  window.__amdMic = want => {
    if (!CORE_VOICE || !MIC) return 'none';
    if (want === 'state') return MIC.on ? 'on' : 'off';
    const to = want === null || want === undefined ? !MIC.on : !!want;
    if (to !== MIC.on) micClick();   // evaluateJavaScript from the app counts as a user gesture
    return to ? 'on' : 'off';
  };
  let mouthSent = -1, mouthAt = 0;
  function mouthTick() {   // the mouth value for a Live2D view outside this page (app bridge), at most every 40 ms
    if (!VOICE || !EMBED) return;
    const v = VOICE.speaking ? Math.round(VOICE.level() * 50) / 50 : 0, now = performance.now();
    if (v !== mouthSent && now - mouthAt >= 40) { mouthSent = v; mouthAt = now; bridge({ type: 'mouth', v }); }
  }
  if (VOICE && !DEMO) getJSON('/voice/engine').then(d => {
    if (!d || d.engine !== 'core') return;
    voiceLive = true;
    if (MIC) { CORE_VOICE = true; ORB.mic = false; syncOrbCtl(); syncWinMic(); micReport(); }   // off until the user clicks
    if (MIC && typeof d.echo_guard_ms === 'number') MIC.setGuard(d.echo_guard_ms);   // V85S4
  }).catch(() => {});
  const form = $('inpForm'), inp = $('inp');
  form.addEventListener('submit', e => { e.preventDefault(); const t = inp.value.trim(); if (!t) return; inp.value = '';
    if (SHELL.on && page === 'board' && OB.b) OB.b.ask(t); else if (!(SHELL.on && page === 'compete' && CP.b && CP.b.ask(t))) sendTurn(t.slice(0, 4000)); });
  inp.addEventListener('keydown', e => { if (e.key === 'Escape') inp.blur(); });
  document.addEventListener('keydown', e => { if (e.altKey && e.code === 'Space') { e.preventDefault(); if (V.orbM < 0.5) { showPage('home'); inp.focus(); } } });
  // user scrolling: stop following, cancel programmatic scroll
  chat.addEventListener('wheel', () => { cancelScroll(chat); follow = false; }, { passive: true });
  chat.addEventListener('pointerdown', () => { cancelScroll(chat); follow = false; });
  dscroll.addEventListener('wheel', () => cancelScroll(dscroll), { passive: true });
  dscroll.addEventListener('pointerdown', () => cancelScroll(dscroll));

  const LIVE = window.AmadeusWidgets ? window.AmadeusWidgets.create({ make: b => postJSON('/api/widget', b).then(r => r.body), trace: b => postJSON('/api/teaching/trace', b).then(r => r.body), math: b => postJSON('/api/teaching/math', b).then(r => r.body) }) : null;   // widgets.js
  const MD = window.AmadeusMd ? window.AmadeusMd.create({ tex: texInto, lang: langTag, live: LIVE }) : null;   // md.js

  // ---- memory pill (4 s) ------------------------------------------------------------------------------
  const note = $('note'); let noteTimer = null;
  function noted() { note.classList.add('on'); clearTimeout(noteTimer); noteTimer = setTimeout(() => note.classList.remove('on'), 4000); }

  // ---- SCREEN FIX: screen control card (the memory pill's style) and orb states ---------------------------
  // looking / acting: the orb thinks; awaiting_confirm: the card asks (tap Allow / Cancel, or say / type yes or
  // no: POST /turn answers the card) and the orb shows the coral ring; done / error / idle: the card fades.
  // AMA-62: tool.resolved (tap, voice, typing, timeout) clears the card; local-tool cards show `action`.
  const scr = $('scr'), scrV = $('scrv'), scrBtns = $('scrb'); let scrTimer = null, scrId = null;
  // BRIEF-C: text = the screen task's words on show; hold = a result to be read (again after the voice);
  // pill = those words are in the orb's subtitle; tex = a screen result's formula is on show; said = its text
  const SCRN = { busy: false, ask: false, text: '', hold: false, pill: false, tex: false, said: '' };
  const SCR_WORD = { looking: 'Looking', acting: 'Acting', done: 'Done', error: 'Stopped' };
  function scrShow(on) { scr.classList.toggle('on', on); }
  function scrAsk(on) {
    SCRN.ask = on; scr.classList.toggle('ask', on); scrBtns.hidden = !on;
    if (ORB.inst) ORB.inst.el.classList.toggle('ask', on);
    if (EMBED) bridge({ type: 'orbSub', yield: on });   // ORB-SUBTITLES: the pill gives way to the confirm card / "?"
  }
  function onScreenState(d) {
    const st = d.state; if (st === 'queued') return;   // BRIEF-C: the running task goes on
    clearTimeout(scrTimer); scrPlain();
    SCRN.busy = st === 'looking' || st === 'acting' || st === 'awaiting_confirm';
    if (st === 'awaiting_confirm') { scrV.textContent = scrAskText(d.action); scrShow(true); return; }
    scrAsk(false); scrId = null;
    if (!SCR_WORD[st]) { scrShow(false); return; }
    scrV.textContent = inWords(SCR_WORD[st]);   // BRIEF-C: the step in plain words follows as screen.ui, never the raw line
    scrShow(true);
    if (st === 'done' || st === 'error') scrTimer = setTimeout(() => scrShow(false), 2500);
  }
  function onToolPending(d) {
    if (d.name !== 'screen_confirm' || typeof d.id !== 'string') return;
    scrId = d.id; const a = d.args || {};
    scrV.textContent = scrAskText(a.kind === 'local' ? a.action : a.text);
    clearTimeout(scrTimer); scrAsk(true); scrShow(true);
  }
  // BRIEF-C: everything a screen task says is shown here (SSE screen.ui), never in Freefall's own overlay: the card
  // in the main window, the multi-line subtitle under the compact orb. Formulas are in the panel (SSE formula).
  const readMs = t => Math.max(4000, Math.min(14000, t.length * 60));
  function orbNote(text) {   // the reply being spoken owns the subtitle
    if (!EMBED || !ORBSUB.on || state === 'speaking') return;
    const t = orbSubTail(text); if (!t) return;
    ORBSUB.last = null; SCRN.pill = true; bridge({ type: 'orbSub', text: t });
  }
  function orbNoteEnd() { if (SCRN.pill && EMBED && ORBSUB.on && state !== 'speaking') bridge({ type: 'orbSub', end: true }); SCRN.pill = false; }
  function scrPlain() { orbNoteEnd(); scr.classList.remove('res'); SCRN.text = ''; SCRN.hold = false; }
  function scrHold(text) {
    clearTimeout(scrTimer);
    scrTimer = setTimeout(() => { if (state === 'speaking' && SCRN.hold) { scrHold(text); return; } scrPlain(); scrShow(false); }, readMs(text));
  }
  function scrNewTurn() { SCRN.tex = false; if (SCRN.hold) { clearTimeout(scrTimer); scrPlain(); scrShow(false); } }
  function onScreenUi(d) {
    const text = typeof d.text === 'string' ? d.text.trim() : '';
    if (d.final) SCRN.said = text;
    if (d.source === 'select_ask') {   // SELECT-ASK: the answer stays in the chat; progress shows under the orb only
      if (text && d.final) askShow(text, !!d.spoken, !!d.md); else if (text) orbNote(text);
      return;
    }
    if (!text || SCRN.ask || d.kind === 'confirm') return;   // the confirm card: screen.state + tool.pending
    clearTimeout(scrTimer);
    const long = d.kind !== 'progress';
    scr.classList.toggle('res', long); setRich(scrV, onceMath(text, BOARD.on ? PENDING : null)); scrV.scrollTop = 0;
    SCRN.text = text; SCRN.hold = !!d.final && !d.spoken; scrShow(true); orbNote(text);
    if (d.final) scrHold(text);
  }
  // CONFIRM: the core sends the question in plain words, in the subtitle language; never the raw step
  const SCR_ASK = { zh: '\u8981\u7ee7\u7eed\u8fd9\u4e00\u6b65\u5417\uff1f', en: 'Go ahead with this step?',
    ja: '\u3053\u306e\u64cd\u4f5c\u3092\u5b9f\u884c\u3057\u307e\u3059\u304b\uff1f' };
  function scrAskText(t) {
    t = typeof t === 'string' ? t.trim() : '';
    return t && !/^(?:click|double|drag|type|press|hold|scroll|open|copy)\b/i.test(t) ? t.slice(0, 80) : (SCR_ASK[langs.subtitle] || SCR_ASK.en);
  }
  function scrDone() { scrId = null; scrAsk(false); if (!SCRN.busy) scrShow(false); }
  function onToolResolved(d) { if (d && typeof d.id === 'string' && d.id === scrId) scrDone(); }
  function scrAnswer(ok) {
    if (!scrId) return; const id = scrId; scrId = null; scrAsk(false);
    postJSON('/dialogue/confirm', { id, decision: ok ? 'approve' : 'deny' }).catch(() => {});
  }
  $('scrok').addEventListener('click', () => scrAnswer(true));
  $('scrno').addEventListener('click', () => scrAnswer(false));

  // ---- formulas: the tray above the line, or the derivation column in a wide window ---------------------------
  // One list, two places. The column adds the screenshot asked about and the reply's own words between the formulas.
  const SIDE_AUTO = 760, SIDE_MIN = 640;   // window widths: unfolds by itself / may be unfolded by hand
  const panel = { open: false, items: [], shown: new Set(), step: 0, side: null, shot: null, h: 0 };
  const pinEl = $('pin'), tray = $('tray'), side = $('side'), tlist = $('tlist'), handle = $('handle'), fig = $('fig');
  const pinned = () => pinEl.getAttribute('aria-pressed') === 'true';
  const setPin = v => pinEl.setAttribute('aria-pressed', v ? 'true' : 'false');
  const texts = () => panel.items.filter(s => s.tex);
  const atSide = () => panel.open && (!deck.on || hasBoard() || !!panel.shot) && page === 'home' && (panel.side === null ? innerWidth >= SIDE_AUTO : panel.side && innerWidth >= SIDE_MIN);
  const tidy = s => {   // the words between two formulas, as a line of their own
    const t = s.replace(/^[\s.,;:!?)]+/, '').replace(/^\d+[.)]\s+/, '').replace(/[\s,;:]+$/, '').replace(/\n\s*\d+[.)]?$/, '').trim();
    return /^[a-z]{2}/.test(t) ? t[0].toUpperCase() + t.slice(1) : /[\p{L}\d]/u.test(t) ? t : '';
  };
  const SUM = /[-+*\/^]|\\(?:frac|dfrac|tfrac|sqrt|int|sum|prod|lim|pm|cdot|times)(?![A-Za-z])/;   // more than a bare symbol
  function derive(steps, text) {   // -> [{cap, tex}]: section titles, or the reply's text cut at the formulas
    const out = [], eqs = []; let cap = '', secs = false;
    const isEq = x => EQ.test(x) || SUM.test(x), few = steps.some(s => s && typeof s.tex === 'string' && isEq(s.tex));
    for (const s of steps.slice(0, 60)) {
      if (!s || typeof s !== 'object') continue;
      if (typeof s.sec === 'string') { cap = s.sec.slice(0, 80); secs = true; continue; }
      if (typeof s.tex !== 'string' || (few && !isEq(s.tex))) continue;
      eqs.push(s.tex); out.push({ cap, tex: s.tex }); cap = '';
    }
    if (secs || !text) return out;
    const at = findEqs(eqs, text); if (!at) return out;   // not this text's formulas
    const cut = []; let last = 0;
    for (const f of at) { cut.push({ cap: tidy(text.slice(last, f.from)), tex: f.tex }); last = f.to; }
    const end = tidy(text.slice(last)); if (end) cut.push({ cap: end, tex: '' });
    return cut;
  }
  function findEqs(eqs, text) {   // where each formula stands in the text, or null when one is missing
    const at = []; let m; MATH.lastIndex = 0;
    while (at.length < eqs.length && (m = MATH.exec(text))) {
      const tex = (m[1] ?? m[2] ?? m[3] ?? m[4]).trim();
      if (texKey(tex.slice(0, 400)) === texKey(eqs[at.length].slice(0, 400))) at.push({ from: m.index, to: m.index + m[0].length, tex });
    }
    return at.length === eqs.length ? at : null;
  }
  // An answer with its derivation at the side is split, never copied: the chat keeps the short answer in prose (whole
  // sentences before the first formula's own sentence, else those after the last formula), the column has the steps.
  // -> {items: for the column, lead: for the chat; null = the whole text, its formulas replaced by a reference}
  const ALONE = 'The derivation is shown on the right.';
  function share(steps, text) {
    const items = derive(steps, text), eqs = items.filter(s => s.tex);
    if (!text || !items.some(s => s.cap) || steps.some(s => s && typeof s.sec === 'string')) return { items, lead: null };
    if (eqs.length < 2) return { items: eqs.map(s => ({ cap: '', tex: s.tex })), lead: null };   // one formula: no steps
    const at = findEqs(eqs.map(s => s.tex), text), mask = text.replace(MATH, m => 'X'.repeat(m.length));   // no cut inside a formula
    const from = at[0].from, to = at[at.length - 1].to, nl = mask.slice(0, from).indexOf('\n');
    const open = /^[\s\S]*(?:[^\s\d][.!?]["')\]*]*(?=\s+[^\s\p{Ll}])|[\u{3002}\u{ff01}\u{ff1f}])/u.exec(nl < 0 ? mask.slice(0, from + 1) : mask.slice(0, nl) + '\nX');
    if (open && !/^\s*(?:\d+[.)]|[-*#]+)\s/.test(open[0])) return { items: derive(steps, text.slice(open[0].length)), lead: text.slice(0, open[0].length).trim() };
    const gap = /(?:[.!?]["')\]*]*\s|[\u{3002}\u{ff01}\u{ff1f}]|\n)\s*(?=[^\s\p{Ll}.,;:!?)])/u.exec(mask.slice(to)), end = gap ? to + gap.index + gap[0].length : text.length;
    if (/\p{L}/u.test(mask.slice(end))) return { items: derive(steps, text.slice(0, end)), lead: text.slice(end).replace(/^\d+[.)]\s+/, '').trim() };
    return { items, lead: ALONE };
  }
  // The chat leaves out only what the open column really shows: folded, closed, narrow or replaced = the whole text again.
  function syncPane() {
    const on = atSide();
    for (const el of msgs.children) {
      if (!el._cut) continue;
      const aside = on && el._cut.items.every(s => panel.shown.has(s) && s.tex.length <= 400);   // longer: drawn cut off
      if (aside !== !!el._aside) { el._aside = aside; redraw(el); }
    }
  }
  function redraw(el) {
    if (el._beats) { const t = hasBoard() ? deck.beats[deck.i].spoken || '' : deckText(); el.classList.toggle('ask', !hasBoard()); if (el._said === t) return; el._said = t; setRich(el.firstChild, t); if (el._onShown) el._onShown(t); return; }
    if (!el._ask) { setReplyText(el, el._raw || '', el._partial); return; }
    if (el._isMd) { MD.render(el.firstChild, el._raw, false); return; }
    const c = el._aside ? el._cut : null;   // a screenshot answer: plain text, no voice line in it
    setRich(el.firstChild, onceMath(c && c.lead !== null ? c.lead : el._raw, c ? c.keys : null));
  }
  // Teaching Beats: a lesson (SSE formula with `beats`) is shown one step at a time. The column has the steps so far, the
  // tray only the current one (all of them when unfolded), the chat the words of the current step. The step follows the
  // voice; the arrows, the keys or a click move it by hand, which holds the voice until Space lets it go on.
  const deck = { on: false, beats: [], i: 0, all: false, tall: false, turn: null, topic: '', said: -1, asked: new Set() };
  const HL = /\\hl(?=\s*\{)/g, beatTex = t => t.replace(HL, () => `\\textcolor{#${ACC.map(x => x.toString(16).padStart(2, '0')).join('')}}`);
  const MAX_BEATS = 16;   // = core/dialogue/teaching.py
  // A step in words only has nothing for the board: it gets no row there, and a lesson without any equation or note opens no
  // column or tray at all (the chat then has all its words). The first row stays in view during an introduction in words.
  const bare = b => !b.latex && !b.note, hasBoard = () => deck.beats.some(b => !bare(b));
  const offBoard = i => bare(deck.beats[i]) || (!deck.all && i > Math.max(deck.i, deck.beats.findIndex(b => !bare(b))));
  const deckText = () => deck.beats.map(b => [b.spoken, b.latex ? `$$${b.latex.replace(HL, '')}$$` : ''].filter(Boolean).join('\n')).join('\n\n');
  function deckBind(el) { el._beats = true; el._cut = null; el._drawn = null; el._said = null; }
  function deckStep() {   // the step a question is about, for POST /turn
    if (!deck.on || !panel.open) return null;
    return { beat_index: deck.i, total: deck.beats.length, topic: deck.topic, ...deck.beats[deck.i] };
  }
  function openDeck(d) {
    const str = (o, k, n) => (o && typeof o[k] === 'string' ? o[k].trim().slice(0, n) : ''), beats = [];
    for (const b of d.beats.slice(0, MAX_BEATS)) { const x = { spoken: str(b, 'spoken', 1200), latex: str(b, 'latex', 1200), note: str(b, 'note', 240) }; if (x.spoken || x.latex) beats.push(x); }
    if (!beats.length || STOPPED.has(d.turn_id)) return;
    const turn = String(d.turn_id || '').replace(/^screen-/, ''), asked = turn.startsWith('ask-');
    if (turn && turn === deck.turn) { moreBeats(beats); return; }
    inlineAgain(null);
    Object.assign(deck, { on: true, beats, i: 0, all: false, tall: false, turn, topic: str(d, 'topic', 120), said: -1, asked: new Set() });
    Object.assign(panel, { items: beats.map(b => ({ cap: '', tex: b.latex.replace(HL, '') })), step: 60, shot: asked ? ASK.shot : null, h: 0 });
    const el = asked ? SCRN.el : curReply && curReply._turn === turn ? curReply : null;   // a chat reply follows (addReply)
    if (el) { deckBind(el); redraw(el); }
    tlist.textContent = dlist.textContent = ''; dlist.classList.remove('one');
    beats.forEach((b, i) => dlist.appendChild(beatRow(b, i)));
    openPanel(); later(0.02, () => { dscroll.scrollTop = 0; });
  }
  function moreBeats(beats) {   // the same lesson with the steps written since: they are added, nothing on show is drawn again
    const from = deck.beats.length, had = hasBoard(); if (beats.length <= from) return;
    deck.beats.push(...beats.slice(from));
    if (!deck.on) {   // closed meanwhile: it stays closed, its text in the chat grows
      for (const el of msgs.children) if (el._ask && el._turn === deck.turn) { el._raw = deckText(); redraw(el); }
      return;
    }
    for (let i = from; i < deck.beats.length; i++) {
      panel.items.push({ cap: '', tex: deck.beats[i].latex.replace(HL, '') });
      for (const box of deck.tall ? [dlist, tlist] : [dlist]) { const row = beatRow(deck.beats[i], i); row.hidden = offBoard(i); box.appendChild(row); }
    }
    if (!had) { for (const el of msgs.children) if (el._beats) redraw(el); if (hasBoard()) { drawPanel(); layout(); return; } }
    deckNav(); if (deck.all) layout();
  }
  function beatRow(b, i) {
    const row = document.createElement('div'), n = document.createElement('span'); row.className = 'bt'; n.className = 'n'; n.textContent = String(i + 1); row.appendChild(n);
    beatInto(row, b, 'f'); row.addEventListener('click', () => { if (!String(getSelection())) goStep(i); }); return row;
  }
  function beatInto(box, b, cls) {
    if (b.latex) { const f = document.createElement('div'); f.className = cls; f.lang = langTag(b.spoken + b.note); texInto(f, beatTex(b.latex), true); box.appendChild(f); }
    if (b.note) { const t = document.createElement('div'); t.className = 'nt'; setRich(t, b.note); box.appendChild(t); }
  }
  function drawDeck() {
    const mark = box => [...box.children].forEach((r, i) => { r.hidden = offBoard(i); r.classList.toggle('cur', i === deck.i); });
    mark(dlist); tlist.textContent = '';
    if (deck.tall) { deck.beats.forEach((b, i) => tlist.appendChild(beatRow(b, i))); mark(tlist); } else beatInto(tlist, deck.beats[deck.i], 'tf');
    for (const e of [side, tray]) e.classList.toggle('all', deck.all);
    deckNav();
  }
  function deckNav() {
    const n = deck.beats.length;
    for (const e of document.querySelectorAll('.bnav .pos')) e.textContent = `${deck.i + 1} / ${n}`;
    for (const e of document.querySelectorAll('.bnav [data-step]')) e.disabled = e.dataset.step === '1' ? deck.i === n - 1 : deck.i === 0;
    face($('deckAll'), deck.all ? 'Step by step' : 'Show all');
    face($('deckOpen'), deck.tall ? 'Fold' : 'Unfold');
    $('sideCopy').hidden = !texts().length;
  }
  function setStep(i) {
    if (!deck.on || i === deck.i || !deck.beats[i]) return;
    deck.i = i; for (const el of msgs.children) if (el._beats) redraw(el);
    drawPanel(); layout(); later(0.02, showStep);
  }
  function showStep() {   // the current step in view, with what follows it when there is room
    const box = side.hidden ? tlist : dscroll, row = (side.hidden ? tlist : dlist).children[deck.i]; if (!deck.on || !row || row.hidden || (side.hidden && !deck.tall)) return;
    const from = side.hidden ? 0 : dscroll.offsetTop, top = row.offsetTop - from, to = Math.max(0, Math.min(top - 18, top + row.offsetHeight + 40 - box.clientHeight));
    if (calm()) box.scrollTop = to; else scrollTo(box, to, 0.3);
  }
  function goStep(i) { if (VOICE && VOICE.speaking && i !== deck.i && deck.beats[i]) VOICE.pause(); setStep(i); }
  function deckTick() {   // the voice has reached another step
    if (!deck.on || !VOICE || !VOICE.speaking || VOICE.paused) return;
    const b = VOICE.beat(); if (b && b.turn === deck.turn && b.beat !== deck.said) { deck.said = b.beat; setStep(b.beat); }
  }
  function deckSpace() {
    if (!VOICE || !VOICE.speaking) { setStep(deck.i + 1); return; }
    if (VOICE.paused) { if (deck.said >= 0) setStep(deck.said); VOICE.resume(); } else VOICE.pause();
  }
  function fitTex() {   // an equation wider than its place gets smaller, down to 70 %, then scrolls
    for (const f of document.querySelectorAll('.deck :is(.f,.tf):not(.b>.f)')) {
      f.style.fontSize = ''; if (!f.clientWidth || f.scrollWidth <= f.clientWidth) continue;
      f.style.fontSize = (parseFloat(getComputedStyle(f).fontSize) * Math.max(0.7, f.clientWidth / f.scrollWidth * 0.985)).toFixed(2) + 'px';
    }
  }

  function drawHint() { inp.placeholder = deck.on && hasBoard() ? inWords('Ask about step {n}...', deck.i + 1) : shellHint || hint; }
  function drawPanel() {
    for (const e of [side, tray]) e.classList.toggle('deck', deck.on);
    $('sideNav').hidden = $('trayNav').hidden = !deck.on; $('deckPin').setAttribute('aria-pressed', pinned() ? 'true' : 'false'); face($('deckPin'), pinned() ? 'Unpin' : 'Pin');
    drawHint();
    fig.hidden = !panel.shot; if (panel.shot) fig.src = panel.shot; else fig.removeAttribute('src');
    if (deck.on) { drawDeck(); return; }
    tlist.textContent = dlist.textContent = ''; panel.shown.clear(); let k = 0, n = 0;
    const all = texts().length;
    for (const s of panel.items) {
      if (s.tex ? k > panel.step : panel.step < all - 1) { k += s.tex ? 1 : 0; continue; }   // a later step: not reached yet
      panel.shown.add(s);
      const row = document.createElement('div'); row.className = 'st';
      const no = document.createElement('span'); no.className = 'n'; no.textContent = String(++n); row.appendChild(no);
      if (s.cap) { const c = document.createElement('div'); setRich(c, s.cap); row.appendChild(c); }
      if (s.tex) {
        k++;
        for (const [box, cls] of [[row, 'f'], [tlist, 'tf']]) { const f = document.createElement('div'); f.className = cls; texInto(f, s.tex.slice(0, 400), true); box.appendChild(f); }
      }
      dlist.appendChild(row);
    }
    dlist.classList.toggle('one', n < 2);
    if (dlist.classList.contains('one')) for (const x of dlist.querySelectorAll('.n')) x.remove();
    $('sideCopy').hidden = $('trayCopy').hidden = !all;
    syncPane();
  }
  function inlineAgain(keep) {   // formulas no longer on show go back into their sentences, a lesson becomes one text
    for (const el of msgs.children) if (el._beats) { el._beats = false; el._ask = true; el._raw = deckText(); el.classList.add('ask'); redraw(el); }
    deck.on = false;
    for (const el of msgs.children) if (el !== keep && el._drawn instanceof Set) { el._drawn = null; setReplyText(el, el._raw || '', el._partial); }
  }
  function openPanel() { panel.open = true; drawPanel(); layout(); }
  function closePanel() {
    if (!panel.open) return;
    if (deck.on && deck.topic && !DEMO) postJSON('/lesson/close', { topic: deck.topic }).catch(() => {});   // its conversation can end
    panel.open = false; panel.items = []; panel.shot = null; setPin(false); inlineAgain(null); drawPanel(); layout(); }
  function showShot(src) {   // the picture a question was about: next to its answer while the window is wide
    if (!BOARD.on || (panel.open && pinned())) return;
    if (panel.open) inlineAgain(null);
    SCRN.tex = true; Object.assign(panel, { items: [], step: 0, shot: src }); openPanel();
  }
  function onFormula(d) {
    if (d.close) { closePanel(); return; }
    if (deck.on && !Array.isArray(d.beats) && (pinned() || deck.asked.has(d.turn_id))) {   // an answer about a step: its formula stays in the sentence
      if (curReply && curReply._turn === d.turn_id && !curReply._beats) { curReply._drawn = null; setReplyText(curReply, curReply._raw || curRaw, lastDone !== d.turn_id); }
      return;
    }
    formulaTurn = d.turn_id === undefined ? curTurn : d.turn_id;
    if (d.source === 'screen') SCRN.tex = true;   // BRIEF-C: stays open past the "done" line, until the next turn
    if (Array.isArray(d.beats)) { openDeck(d); return; }
    if (Array.isArray(d.steps)) {
      if (deck.on) { inlineAgain(null); panel.items = []; }
      const mine = !!curReply && !!formulaTurn && curReply._turn === formulaTurn;
      const text = mine ? shownText(curReply, curReply._raw || curRaw, false) : d.source === 'screen' ? SCRN.said : '';
      const cut = share(d.steps, text), items = cut.items; if (!items.length) return;
      const before = panel.open && pinned() ? panel.items : [], n = before.filter(s => s.tex).length;
      const asked = d.source === 'screen' && /^screen-ask-/.test(String(d.turn_id));
      if (!before.length) { inlineAgain(mine ? curReply : null); panel.shot = asked ? ASK.shot : null; } else if (asked && ASK.shot) panel.shot = ASK.shot;
      const el = mine ? curReply : asked && SCRN.el && SCRN.el._raw === text ? SCRN.el : null;
      if (el) el._cut = { ...cut, text, keys: new Set(items.filter(s => s.tex).map(s => texKey(s.tex))) };
      if (mine) {   // UI84FIX4: the reply leaves out what is shown here
        curReply._drawn = new Set(d.steps.filter(x => x && typeof x.tex === 'string').map(x => texKey(x.tex.slice(0, 400))));
        setReplyText(curReply, curReply._raw || curRaw, lastDone !== formulaTurn);
      }
      panel.items = [...before, ...items].slice(-60); panel.step = n + (Number.isInteger(d.step) ? d.step : 0);
      openPanel(); later(0.02, () => { dscroll.scrollTop = n ? bottomOf(dscroll) : 0; tlist.scrollTop = n ? bottomOf(tlist) : 0; });
      return;
    }
    if (Number.isInteger(d.step) && panel.open) { panel.step = d.step; drawPanel(); layout(); later(0.02, () => { scrollTo(dscroll, bottomOf(dscroll), 0.3); scrollTo(tlist, bottomOf(tlist), 0.3); }); }
  }
  pinEl.addEventListener('click', () => setPin(!pinned()));
  $('trayX').addEventListener('click', closePanel);
  $('trayWide').addEventListener('click', () => { panel.side = true; layout(); });
  $('xbtn').addEventListener('click', () => { if (texts().length) { panel.side = false; layout(); } else closePanel(); });   // folds into the tray
  async function copyTex(b) {
    const t = texts().slice(0, panel.step + 1).map(s => s.tex).join('\n');
    let ok = false;
    try { await navigator.clipboard.writeText(t); ok = true; } catch (_) {
      const a = document.createElement('textarea'); a.value = t; document.body.appendChild(a); a.select();
      try { ok = document.execCommand('copy'); } catch (_) { /* no clipboard here */ } a.remove();
    }
    face(b, ok ? 'Copied' : 'Copy failed'); setTimeout(() => face(b, 'Copy LaTeX'), 1200);
  }
  for (const id of ['trayCopy', 'sideCopy']) $(id).addEventListener('click', e => copyTex(e.currentTarget));
  // a lesson's own controls: the arrows, Left / Right, Space (hold or go on; without a voice: next step), Show all, Unfold
  for (const b of document.querySelectorAll('.bnav [data-step]')) b.addEventListener('click', () => goStep(deck.i + Number(b.dataset.step)));
  $('deckAll').addEventListener('click', () => { deck.all = !deck.all; drawPanel(); layout(); later(0.02, showStep); });
  $('deckPin').addEventListener('click', () => { setPin(!pinned()); drawPanel(); });
  $('deckOpen').addEventListener('click', () => { if (innerWidth >= SIDE_MIN) panel.side = true; else { deck.tall = !deck.tall; panel.h = 0; } drawPanel(); layout(); });
  document.addEventListener('keydown', e => {
    if (!deck.on || !panel.open || page !== 'home' || ORB.on || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || e.isComposing) return;
    const t = e.target, by = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if ((!by && e.key !== ' ') || (t.tagName === 'INPUT' && t.value) || t.tagName === 'SELECT' || (e.key === ' ' && t.closest && t.closest('button'))) return;
    e.preventDefault(); if (by) goStep(deck.i + by); else if (!e.repeat) deckSpace();
  });
  // the tray and its equations are measured again once the pane has reached its new width
  pane.addEventListener('transitionend', e => { if (e.target === pane && e.propertyName === 'right' && deck.on) layout(); });
  if (document.fonts && document.fonts.addEventListener) document.fonts.addEventListener('loadingdone', () => { if (deck.on) layout(); });
  // the handle follows the pointer 1:1; pulled down to the line = closed
  let pull = null;
  handle.addEventListener('pointerdown', e => { pull = { y: e.clientY, h: tray.offsetHeight }; pane.classList.add('drag'); handle.setPointerCapture(e.pointerId); });
  handle.addEventListener('pointermove', e => { if (!pull) return; panel.h = Math.max(24, pull.h + pull.y - e.clientY); layout(); });
  const pullEnd = () => { if (!pull) return; pull = null; pane.classList.remove('drag'); if (panel.h && panel.h < 90) { panel.h = 0; closePanel(); } else layout(); };
  handle.addEventListener('pointerup', pullEnd); handle.addEventListener('pointercancel', pullEnd);
  handle.addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.stopPropagation(); closePanel(); return; }
    const by = { ArrowUp: 24, ArrowDown: -24 }[e.key]; if (!by) return;
    e.preventDefault(); panel.h = Math.max(100, tray.offsetHeight + by); layout();
  });

  // ---- layout: where the figure, the words, the tray and the column go. Never changes the window itself. ---------
  let page = 'home', cw = 0, ch = 0;
  const OB = { b: null, load: null, task: null, say: 0, ids: new Set() };   // OPEN-BOARD: the board once it was opened, the task of the chat, its own spoken lines
  const CP = { b: null, load: null, live: false, line: '' }, arenaLine = $('arenaLine');   // COMPETITIVE: the match page once it was opened, whether a match runs, the line on Home
  // an interface that a plugin brings (shell.js): off, and nothing of the page changes, until the user has chosen one
  let shellHint = '';
  const SHELL = window.AnagnoShell.create({ getJSON, postJSON, stage: $('stage'), page: $('interface'), nodes: { chat: $('chat'), line: document.querySelector('#home>.line') }, bridge, compacted: subtitles,
    canCompact: () => EMBED && !ORB.on && !!(window.__amdNative && window.__amdNative.compact === true),
    look: over => { LOOK.over = over; applyPrefs(); layout(true); }, row: (on, name) => { $('rowShell').hidden = !on; $('shellName').textContent = name; }, host: {
      open: v => { if (v === 'board') openBoard(OB.task); else if (v === 'study') openStudy('study'); else if (v === 'competition') openCompete({ hash: '#compete/overview' }); else if (v === 'home' || v in PAGES) showPage(v); },
      get page() { return page; }, get state() { return state; }, embedded: EMBED, send: t => sendTurn(String(t).slice(0, 4000)), stop: stopTurn, mini: () => toOrb(true), hint: t => { shellHint = t; drawHint(); },
      answer: id => postJSON('/phone/answer', { call_id: id }), seen: () => postJSON('/phone/seen', {}), level: () => (VOICE && VOICE.speaking ? VOICE.level() : 0),
      get lang() { return langKnown ? langs.subtitle : ''; }, words: setWords, camera: { get state() { return CAMERA.state; }, get on() { return CAMERA.on; }, get stream() { return CAMERA.stream; }, click: () => CAMERA.toggle() },
      mic: { get on() { return CORE_VOICE ? !!(MIC && MIC.on) : voiceLive && ORB.mic; }, get state() { return CORE_VOICE && MIC ? MIC.state : 'off'; }, click: () => micClick() }, figure: (c, dpr, x, y, w) => drawFigure(c, dpr, x, y, w, MOON, figT, flowPh),
      conversation: () => [...msgs.children].filter(e => e.matches('.m.u,.m.a:not(.th)')).map(e => ({ me: e.classList.contains('u'), node: () => { const c = e.cloneNode(true); c.removeAttribute('style'); return c.childNodes; }, text: e.classList.contains('u') ? e.textContent : e._isMd ? window.AmadeusMd.plain(e._raw) : typeof e._raw === 'string' ? shownText(e, e._raw, e._partial) : e.textContent })) } });
  const stuHome = $('stuHome'), stuBtn = $('stuBtn'), orbCap = $('orbCap'); let STU = null, ONB = null;   // STUDY-ROOM (study.js), ONBOARDING (onboarding.js)
  const setVar = (k, v) => document.documentElement.style.setProperty(k, v);
  function layout(now) {
    if (ORB.on || innerWidth < 240) return;   // the mini orb's own small window
    const w = innerWidth, h = innerHeight, narrow = w <= 560, low = h <= 560, base = low ? 60 : narrow ? 84 : 92;
    const wide = atSide(), sw = wide ? Math.round(Math.max(290, Math.min(560, w * 0.49))) : 0, pw = w - RAIL - sw;
    if (side.hidden === wide) side.hidden = !wide;
    win.classList.toggle('sided', wide); setVar('--sidew', sw + 'px');
    const showTray = panel.open && !wide && (deck.on ? hasBoard() : texts().length > 0); let th = 0;
    if (deck.on) { tray.hidden = !showTray; fitTex(); }
    if (showTray) {
      tray.hidden = false; $('trayWide').hidden = w < SIDE_MIN;
      const max = Math.round(h * (deck.on && deck.tall ? 0.6 : 0.4)), want = [...tlist.children].reduce((a, x) => a + x.offsetHeight + (deck.on && deck.tall && !x.hidden ? 16 : 0), 0) + (deck.on ? 74 : 84);
      th = Math.min(max, panel.h || Math.max(low || deck.on ? 132 : 170, want)); if (!pull) th = Math.max(th, 110);
    } else tray.hidden = true;
    setVar('--trayh', th + 'px');
    // the figure: centred and large until something is said, then above the words
    const fw = talk ? (low ? (showTray ? 58 : 88) : narrow || h < 680 ? 112 : 210) : Math.min(310, pw * 0.62, (h - base - 110) * 0.86 / FB.k), fh = fw * FB.k;
    const top = low ? 40 : fw > 150 ? 76 : 56, fy = talk ? top + fh / 2 : low ? (h - base + 30) / 2 : (h - base) / 2 + 36, fx = pw / 2;
    syncPane();
    if (now || !V.fw) { for (const k of ['fx', 'fy', 'fw']) delete TW[k]; Object.assign(V, { fx, fy, fw }); }
    else if (calm()) Object.assign(V, { fx, fy, fw });
    else { tw('fx', fx, 0.28, eOut); tw('fy', fy, 0.28, eOut); tw('fw', fw, 0.28, eOut); }
    Object.assign(hit.style, { left: fx - fw / 2 + 'px', top: fy - fh / 2 + 'px', width: fw + 'px', height: fh + 'px' });
    chat.style.top = (talk ? top + fh + (fw > 150 ? 20 : 8) : 46) + 'px';
    const dpr = Math.max(2, Math.ceil(devicePixelRatio || 1));
    if (cw !== w - RAIL || ch !== h || cv.width !== cw * dpr) {
      cw = w - RAIL; ch = h; cv.width = cw * dpr; cv.height = ch * dpr; cv.style.width = cw + 'px'; cv.style.height = ch + 'px';
    }
    strip.hidden = !(waiting && !talk && !showTray && !focusOn); arenaLine.hidden = !(CP.line && !talk && !showTray && !focusOn);
    // STUDY-ROOM: above those lines while Home is empty and tall enough, else as a small button beside the input
    const roomy = !talk && !showTray && h >= 720; stuHome.hidden = !roomy; stuBtn.hidden = roomy;
    stuHome.style.bottom = `calc(var(--base) + ${20 + 40 * ((strip.hidden ? 0 : 1) + (arenaLine.hidden ? 0 : 1))}px)`;
    if (ONB) ONB.draw();
    if (talk && follow) later(0.26, () => { if (follow && curReply) anchorReply(); });
  }

  // ---- A2 Ink Orrery ----------------------------------------------------------------------------------
  // The figure never changes with the state: only the satellite does, by where it is and how fast it goes.
  let Ru = I3(), om = [0, 0, 0], dragging = false, px = 0, py = 0, pend = [0, 0, 0], lastInput = -9, lastDragEnd = -9, flowPh = 0, figT = 0;
  const K = Math.PI / 560, BASE = Rz(RTILT);
  function build(t) {
    const phi = 0.25 * Math.sin(2 * Math.PI * t / 8);
    for (let i = 0; i < NS; i++) { const T = tau[i], dec = Math.exp(-P.damp * T);
      X[i] = 250 * Math.sin(P.det * T + Math.PI / 2 + phi) * dec; Y[i] = 250 * Math.sin(3 * T) * dec; Z[i] = 95 * Math.sin(2 * T + 0.8 + phi) * dec;
      L[i] = i ? L[i - 1] + Math.hypot(X[i] - X[i - 1], Y[i] - Y[i - 1]) : 0; }
  }
  const interp = (s, A) => { let lo = 0, hi = NS - 1; while (hi - lo > 1) { const m = (lo + hi) >> 1; if (L[m] <= s) lo = m; else hi = m; } const f = (s - L[lo]) / (L[hi] - L[lo] || 1); return A[lo] + (A[hi] - A[lo]) * f; };
  function dots(t, flow, R) {
    build(t);
    const Rv = mul(R, BASE), Lt = L[NS - 1], n = Math.floor(Lt / P.ds), th = 1.5 * t * Math.PI / 180, cc = Math.cos(th), sn = Math.sin(th), items = [];
    for (let i = 0; i < n; i++) {
      const s = ((i * P.ds + flow * P.ds) % Lt + Lt) % Lt, u = s / Lt;
      let x = interp(s, X), y = interp(s, Y); const z = interp(s, Z);
      [x, y] = [x * cc - y * sn, x * sn + y * cc];
      const f = Math.min(u / 0.03, 1) * Math.max(0, Math.min((1 - u) / 0.15, 1));
      if (f <= 0.003) continue;
      const [a, b, c] = ap(Rv, x, y, z);
      items.push({ x: a, y: b, z: c, r: P.r0 + (P.r1 - P.r0) * u, a: (P.a0 + (P.a1 - P.a0) * u) * f, k: 0 });
    }
    const ca = Math.cos(RINGA), sa = Math.sin(RINGA);
    for (let i = 0; i < P.ring; i++) { const aa = 2 * Math.PI * i / P.ring + 0.1 * t, x = 330 * Math.cos(aa), y0 = 330 * Math.sin(aa);
      const [a, b, c] = ap(Rv, x, y0 * ca, y0 * sa); items.push({ x: a, y: b, z: c, r: 1.1, a: 0.5, k: 1 }); }
    return items.sort((p, q) => p.z - q.z);
  }
  const FB = (() => {   // the figure's box at rest: its centre and size in figure units
    let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
    for (const d of dots(0, 0, I3())) { x0 = Math.min(x0, d.x); x1 = Math.max(x1, d.x); y0 = Math.min(y0, d.y); y1 = Math.max(y1, d.y); }
    const w = x1 - x0 + 24, h = y1 - y0 + 24; return { x: (x0 + x1) / 2, y: (y0 + y1) / 2, w, k: h / w };
  })();
  function ringPoint(ph) { const Rv = mul(Ru, BASE), ca = Math.cos(RINGA), sa = Math.sin(RINGA), ps = 1.9 + ph;
    return ap(Rv, 330 * Math.cos(ps), 330 * Math.sin(ps) * ca, 330 * Math.sin(ps) * sa); }
  function drawFigure(c, dpr, cx, cy, w, moon, t, flow, acc = ACC) {
    const S = w / (FB.w * SC), items = dots(t, flow, Ru), [mx, my, mz] = ringPoint(moon.ph);
    c.setTransform(dpr * S, 0, 0, dpr * S, dpr * (cx - FB.x * SC * S), dpr * (cy - FB.y * SC * S));
    const drawMoon = () => { const q = (1 + mz / 330) / 2;
      c.fillStyle = `rgba(${acc[0]},${acc[1]},${acc[2]},${(0.62 + 0.38 * q) * moon.vis})`; c.beginPath(); c.arc(mx * SC, my * SC, 2.0 + 0.6 * q, 0, 6.2832); c.fill(); };
    let done = false;
    for (const d of items) {
      if (!done && mz < d.z) { drawMoon(); done = true; }
      const dep = d.z / 330; let r = d.r, al = d.a;
      if (d.k === 1) { const q = (1 + dep) / 2; r = (0.9 + 0.4 * q) * 0.62 + 0.18; al = .25 + .45 * q; }
      else r = r * SC * 1.05 * (1 + 0.10 * dep) + 0.12;
      c.fillStyle = `rgba(${INK[0]},${INK[1]},${INK[2]},${Math.max(0, Math.min(1, al))})`;
      c.beginPath(); c.arc(d.x * SC, d.y * SC, r, 0, 6.2832); c.fill();
    }
    if (!done) drawMoon();
  }
  // idle 24 s a turn, thinking 4 s, speaking 12 s, focus 48 s; listening = held at 6 o'clock, towards the line;
  // a capture = held on the side of the screen being captured. Reduced motion: one fixed place per state, faded.
  const TAU = 2 * Math.PI, SPEED = { idle: TAU / 24, thinking: TAU / 4, speaking: TAU / 12, focus: TAU / 48 };
  const MOON = { ph: 0, w: SPEED.idle, vis: 1, key: 'idle' };
  let focusOn = false;
  function sky() {
    if (ASK.busy) return 'capture';
    if (page === 'board' && OB.b && OB.b.busy && state !== 'speaking') return 'thinking';
    if (state === 'thinking' || (SCRN.busy && !SCRN.ask && state !== 'speaking')) return 'thinking';
    if (state === 'speaking') return 'speaking';
    if (CORE_VOICE && MIC && (MIC.state === 'listening' || MIC.state === 'hearing')) return 'listening';
    return focusOn ? 'focus' : 'idle';
  }
  function phaseFor(deg) {   // the orbit phase that puts the satellite at this screen angle (90 = 6 o'clock)
    const want = deg * Math.PI / 180; let best = 0, bd = 9;
    for (let i = 0; i < 720; i++) { const p = ringPoint(i / 720 * TAU), d = Math.abs(((Math.atan2(p[1], p[0]) - want + 3 * Math.PI) % TAU) - Math.PI); if (d < bd) { bd = d; best = i / 720 * TAU; } }
    return best;
  }
  const captureSide = () => (screenX + innerWidth / 2 > screen.width / 2 ? 180 : 0);
  function updateMoon(dt) {
    const M = MOON, m = sky(), hold = m === 'listening' ? 90 : m === 'capture' ? captureSide() : null;
    if (calm()) {
      if (M.key !== m) { M.vis -= dt / 0.06; if (M.vis <= 0) { M.vis = 0; M.key = m; M.ph = hold === null ? (m === 'thinking' ? phaseFor(270) : 0) : phaseFor(hold); } }
      else M.vis = Math.min(1, M.vis + dt / 0.06);
      return;
    }
    M.key = m; M.vis = Math.min(1, M.vis + dt / 0.06);
    if (hold !== null) { const d = ((phaseFor(hold) - M.ph) % TAU + 3 * Math.PI) % TAU - Math.PI; M.ph += d * (1 - Math.exp(-dt / 0.07)); M.w = 0; return; }
    M.w += (SPEED[m] - M.w) * (1 - Math.exp(-dt / 0.12)); M.ph = (M.ph + M.w * dt) % TAU;
  }
  function frame() {
    if (page !== 'home' || SHELL.on || V.orbM >= 0.999 || !cw) return;
    const dpr = cv.width / cw; g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, cw, ch);
    drawFigure(g, dpr, V.fx, V.fy, V.fw, MOON, figT, flowPh);
  }
  // drag the figure: shallow 3D with a soft limit, momentum, smooth return to rest
  const hit = $('hit'), hpos = e => { const r = hit.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  hit.addEventListener('pointerdown', e => { dragging = true; hit.classList.add('drag'); [px, py] = hpos(e); pend = [0, 0, 0]; om = [0, 0, 0]; hit.setPointerCapture(e.pointerId); });
  hit.addEventListener('pointermove', e => { if (!dragging) return; const [x, y] = hpos(e); pend[1] += (x - px) * K; pend[0] += (y - py) * K; px = x; py = y; });
  const hitUp = () => { if (!dragging) return; dragging = false; hit.classList.remove('drag'); lastDragEnd = simT; if (simT - lastInput > 0.1) om = [0, 0, 0]; };
  hit.addEventListener('pointerup', hitUp); hit.addEventListener('pointercancel', hitUp);

  // ---- compact Orb B + shared microphone ------------------------------------------------------------
  const ORBD = 104, WRAP = Math.round(ORBD * 120 / 88), stage = $('stage'), orbHost = $('orbHost');
  const store = { get: k => { try { return localStorage.getItem(k); } catch (_) { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch (_) { /* private mode */ } } };
  const ORB = { on: false, inst: null, x: 0, y: 0, placed: false, mic: store.get('amadeus.mic') !== '0', cam: false, show: false, hideAt: -1,
    look: { x: 0, y: 0 }, blink: 0, nextBlink: 3, blinkT0: -9, blinkDur: .15, dbl: false, vLP: .5, vLP1: .5, env: 0, level: 0, scale: 1, sqT0: -9, mx: -1e4, my: -1e4, drag: null, suppress: false };
  const rnd = Math.random;
  function syncOrbCtl() { if (ORB.inst) ORB.inst.setControls({ show: ORB.show, mic: ORB.mic, cam: ORB.cam, shot: ORB.shot || '' }); }
  function poke() { ORB.show = true; ORB.hideAt = simT + 1.2; syncOrbCtl(); }
  const OI = window.Orb.icons;
  function syncWinMic() { const b = $('wmic'), on = CORE_VOICE ? !!(MIC && MIC.on) : voiceLive && ORB.mic; b.classList.toggle('live', on);
    b.dataset.tip = inWords(on ? 'Mute' : 'Microphone'); b.setAttribute('aria-pressed', on ? 'true' : 'false');
    if (CORE_VOICE && MIC) b.dataset.mic = MIC.state; else delete b.dataset.mic; }   // V85S3: off/listening/hearing/thinking
  function setMic(v) { ORB.mic = !!v; store.set('amadeus.mic', ORB.mic ? '1' : '0'); syncOrbCtl(); syncWinMic(); bridge({ type: 'mic', on: ORB.mic }); }
  const clampOrb = () => { const h = ORBD / 2 + 4; ORB.x = Math.max(h, Math.min(innerWidth - h, ORB.x)); ORB.y = Math.max(h, Math.min(innerHeight - h, ORB.y)); };
  function setOrb(on) {
    on = !!on; if (on === ORB.on) return; ORB.on = on;
    // UI84FIX3: in the app window the orb always starts on the figure (the window shrinks around that point);
    // a stale position from the last compact window (72, 72) put it in the corner
    if (on && (!ORB.placed || EMBED)) { const r = stage.getBoundingClientRect(); ORB.x = r.left + RAIL + V.fx; ORB.y = r.top + V.fy; ORB.placed = true; clampOrb(); }
    if (on) hideTip();
    ORBSUB.on = on; ORBSUB.last = null;   // ORB-SUBTITLES: a reply already under way shows at once in the pill
    if (on && state === 'speaking' && curReply && typeof curReply._raw === 'string') orbSub(curReply._isMd ? window.AmadeusMd.plain(curReply._raw) : shownText(curReply, curReply._raw, curReply._partial));
    if (on && SCRN.text) orbNote(SCRN.text);   // BRIEF-C
    ORB.show = false; syncOrbCtl(); tw('orbM', on ? 1 : 0, 0.45); bridge({ type: 'orb', on, x: Math.round(ORB.x), y: Math.round(ORB.y) });
  }
  // UI84S2: inside the app window the compact orb is its own small window: keep the orb centred, and a drag
  // moves the window (screen-space deltas over the bridge) instead of the orb inside the page.
  const compactView = () => innerWidth < 240 && innerHeight < 240;
  addEventListener('resize', () => { if (ORB.on && compactView()) { ORB.x = innerWidth / 2; ORB.y = innerHeight / 2; } else if (ORB.placed) clampOrb(); layout(true); });
  function setMicQuiet(v) { v = !!v; if (v === ORB.mic) return; ORB.mic = v; store.set('amadeus.mic', v ? '1' : '0'); syncOrbCtl(); syncWinMic(); }
  ORB.inst = window.Orb.mount(orbHost, { size: ORBD, onMic: v => { if (CORE_VOICE) micClick(); else setMic(v); poke(); }, onCam: () => { CAMERA.toggle(); poke(); }, onShot: () => { poke(); askTrigger(); }, onExpand: () => { bridge({ type: 'ui', ev: 'expand clicked' }); requestOrb(false); } });
  orbHost.style.width = orbHost.style.height = WRAP + 'px';
  $('wmic').addEventListener('click', micClick);
  // UI84FIX3: the shrink button and the orb's expand button go through one guarded toggle. A repeat while a morph
  // is in flight (0.45 s) is dropped; a click for the state the page is already in re-sends it to the app, so
  // the page and the window can never stay out of step.
  let orbBusyUntil = 0;
  function requestOrb(on) {
    on = !!on; const now = performance.now();
    if (on === ORB.on) { bridge({ type: 'orb', on, x: Math.round(ORB.x), y: Math.round(ORB.y) }); return false; }
    if (now < orbBusyUntil) return false;
    orbBusyUntil = now + 450; setOrb(on); return true;
  }
  // the window is a widget already (shell.js, host.compact): no orb then
  const toOrb = on => (on && SHELL.compact ? false : requestOrb(on)); ORB.unfloat = () => SHELL.leave();
  function subtitles(on) {   // to the widget, from the reply that is under way
    subTo = null; ORBSUB.on = on || ORB.on; ORBSUB.last = null; if (!on) return;
    let asked = false; subTo = m => {   // a question stays until it is answered; `yield` comes with every step of a screen task
      if (m.yield === false && !asked) return; asked = SCRN.ask;
      SHELL.emit('subtitle', { text: asked ? scrV.textContent : m.text || '', end: !asked && (m.end === true || m.yield === false), ask: asked }); };
    if (state === 'speaking' && curReply && typeof curReply._raw === 'string') orbSub(curReply._isMd ? window.AmadeusMd.plain(curReply._raw) : shownText(curReply, curReply._raw, curReply._partial));
    else if (SCRN.ask) subTo({ yield: true }); else if (SCRN.text) orbNote(SCRN.text);
  }
  const collapseBtn = $('collapse');
  // ---- SELECT-ASK: drag a box on the screen, then ask about it -------------------------------------------
  // Button, shortcut (this page) or the app's OS-wide hotkey (__amdSelectAsk) -> the core's native selector -> the
  // question bar (Enter asks, empty = explain it, Esc drops it) -> the answer comes back as SSE screen.ui + formula.
  // GET /api/select-ask/status decides whether any of it is offered (off, or an older core: nothing is shown).
  // V2: from the orb with this page's mic open, the orb stays: the next spoken words are about the screenshot (the core
  // holds it for a while); otherwise the question bar opens. All copy is in the subtitle language and follows it live.
  const ASK = { on: false, key: null, busy: false, cap: null, last: null, shot: null, listen: false, keyText: '' };
  const ASK_COPY = {
    label: { zh: '\u{622a}\u{56fe}', en: 'Screenshot', ja: '\u{30b9}\u{30af}\u{30ea}\u{30fc}\u{30f3}\u{30b7}\u{30e7}\u{30c3}\u{30c8}' },
    bar: { zh: '\u{76f4}\u{63a5}\u{56de}\u{8f66}\u{5373}\u{8bb2}\u{89e3}', en: 'Press Enter to explain', ja: '\u{6539}\u{884c}\u{30ad}\u{30fc}\u{3067}\u{8aac}\u{660e}' },
    ready: { zh: '\u{622a}\u{597d}\u{4e86}\u{ff0c}\u{60f3}\u{95ee}\u{4ec0}\u{4e48}\u{ff1f}', en: 'Got it. What about it?', ja: '\u{64ae}\u{308c}\u{305f}\u{3002}\u{4f55}\u{304c}\u{77e5}\u{308a}\u{305f}\u{3044}\u{ff1f}' },
    wait: { zh: '\u{6b63}\u{5728}\u{770b}\u{622a}\u{56fe}', en: 'Looking at it', ja: '\u{898b}\u{3066}\u{3044}\u{307e}\u{3059}' } };
  const askT = k => ASK_COPY[k][langs.subtitle] || ASK_COPY[k].en;
  const askBtn = $('askBtn'), railShot = $('railShot'), askBar = $('askBar'), askInp = $('askInp');
  function askLang() {
    askBtn.textContent = askT('label'); askInp.placeholder = askT('bar'); askInp.setAttribute('aria-label', askT('label'));
    ORB.shot = ASK.on ? askT('label') : ''; syncOrbCtl();
  }
  function askKey(s) {   // "Cmd+Shift+A" -> the KeyboardEvent fields it must match
    const p = typeof s === 'string' ? s.split('+') : [], k = p.pop() || '';
    if (!p.length || !/^[A-Z0-9]$/.test(k)) return null;
    return { code: (/\d/.test(k) ? 'Digit' : 'Key') + k, metaKey: p.includes('Cmd'), ctrlKey: p.includes('Ctrl'), altKey: p.includes('Alt'), shiftKey: p.includes('Shift') };
  }
  const askHit = (e, k) => !!k && Object.keys(k).every(f => e[f] === k[f]);
  function askSetup(d) {
    ASK.on = !!(d && d.enabled === true); ASK.key = ASK.on ? askKey(d.hotkey) : null;
    askBtn.hidden = railShot.hidden = !ASK.on; if (!ASK.on) askClose();
    ASK.keyText = ASK.key ? d.hotkey.split('+').map(k => ({ Cmd: '\u2318', Shift: '\u21e7', Ctrl: '\u2303', Alt: '\u2325' }[k] || k)).join('') : '';
    askLang();
  }
  function askLoad() { getJSON('/api/select-ask/status').then(askSetup).catch(() => { /* keep what is shown */ }); }
  function askClose() { ASK.cap = null; askBar.hidden = true; askInp.value = ''; }
  function askFocus() { if (!askBar.hidden) askInp.focus(); }
  function askDrop() { askClose(); askInp.blur && askInp.blur(); bridge({ type: 'returnFocus' }); postJSON('/api/select-ask/cancel', {}).catch(() => {}); }   // later words are not about it
  function askNote(text) { clearTimeout(scrTimer); scrPlain(); SCRN.text = text; SCRN.hold = true; orbNote(text); scrHold(text); }
  function askWait() { if (state === 'thinking' && thinkingEl) { thinkingEl._ask = true; thinkingEl.textContent = askT('wait'); } }
  function askPicture(u) {   // the captured region, above the question (narrow) or in the derivation column (wide)
    const p = ASK.last && ASK.last.image_path; ASK.shot = null; if (typeof p !== 'string') return;
    getJSON('/api/select-ask/image?name=' + encodeURIComponent(p.split('/').pop())).then(d => {
      if (!d || typeof d.src !== 'string' || !d.src.startsWith('data:image/jpeg;base64,')) return;
      ASK.shot = d.src; const im = document.createElement('img'); im.className = 'm crop'; im.alt = 'Your screenshot'; im.src = d.src;
      if (u && u.parentNode === msgs) { msgs.insertBefore(im, u); appear(im); }
      showShot(d.src);
    }).catch(() => { /* an older core: the answer comes without its picture */ });
  }
  function askHeard(what, u) {   // the core took the spoken words as the answer to "what about it?"
    askClose();
    if (what === 'explain') { askWait(); askPicture(u); } else { if (state === 'thinking') endSpeak(); micBack(); }
  }
  function askOpen(cap) {
    ASK.last = cap;
    if (typeof showPage === 'function') showPage('home');
    if (ORB.on && cap.pending === true && CORE_VOICE && MIC && MIC.on) { askNote(askT('ready')); return; }
    ASK.cap = cap; askBar.hidden = false; askInp.value = '';
    if (ORB.on) requestOrb(false); if (ORB.unfloat) ORB.unfloat();   // the bar needs the full window
    bridge({ type: 'selectAsk' });   // the app brings its window forward for typing
    if (ASK.listen && CORE_VOICE && MIC && !MIC.on) micClick();   // Settings: listen after a screenshot
    askFocus(); setTimeout(askFocus, 500);   // again after the orb has grown back: a hidden field takes no focus
  }
  function askTrigger() {
    if (!ASK.on || ASK.busy) return false;
    ASK.busy = true; askClose();
    postJSON('/api/select-ask/trigger', {}).then(r => {
      const b = r.body || {};
      if (r.status === 200 && b.status === 'captured') askOpen(b);
      else if (typeof b.message === 'string') onScreenUi({ kind: 'result', text: b.message, final: true, source: 'select_ask' });
    }).catch(() => {}).finally(() => { ASK.busy = false; });
    return true;
  }
  function askSubmit() {
    const cap = ASK.cap, question = askInp.value.trim(); if (!cap) return;
    askClose(); scrNewTurn();
    const u = addUser(question || askT('label')); if (state === 'idle') showThinking(); askWait(); askPicture(u);
    askInp.blur && askInp.blur(); bridge({ type: 'returnFocus' });   // the keyboard goes back to the app in front before
    const end = ok => { if (!ok) u.classList.add('fail'); if (state === 'thinking') endSpeak(); };
    postJSON('/api/select-ask/ask', { image_path: cap.image_path, question, app: cap.app, window_title: cap.window_title, rect: cap.rect })
      .then(r => end(r.status === 200)).catch(() => end(false));
  }
  function askShow(text, spoken, md) {   // spoken: the core also says a short version (SSE voice.audio); the mic waits for it
    if (state === 'thinking') endSpeak();
    if (!spoken) micBack();
    if (!SCRN.ask) { scrShow(false); askNote(md ? window.AmadeusMd.plain(text) : text); }   // the orb's subtitle, kept while it is spoken
    if (curReply) curReply.classList.add('past');
    const el = addMsg('a ask'); el.appendChild(document.createElement('div')); el._isMd = !!md; if (md) MD.render(el.firstChild, text, false); else setRich(el.firstChild, onceMath(text, null));
    el._ask = true; el._raw = text; SCRN.el = el;   // its formulas may follow (onFormula)
    follow = true; later(0.02, () => scrollTo(chat, Math.min(bottomOf(chat), Math.max(0, el.offsetTop - 60)), 0.7));
  }
  askBtn.addEventListener('click', askTrigger); railShot.addEventListener('click', askTrigger);
  askBar.addEventListener('submit', e => { e.preventDefault(); askSubmit(); });
  askInp.addEventListener('keydown', e => { if (e.key === 'Escape' && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); askDrop(); } });
  document.addEventListener('keydown', e => { if (askHit(e, ASK.key)) { e.preventDefault(); if (!e.repeat) askTrigger(); } });
  window.__amdSelectAsk = () => (askTrigger() ? 'on' : 'off');

  collapseBtn.innerHTML = OI.collapse;
  collapseBtn.addEventListener('pointerdown', e => e.stopPropagation());
  collapseBtn.addEventListener('click', e => { e.preventDefault(); e.stopPropagation(); bridge({ type: 'ui', ev: 'shrink clicked' }); requestOrb(true); });
  document.addEventListener('pointermove', e => { ORB.mx = e.clientX; ORB.my = e.clientY; });
  document.addEventListener('pointerleave', () => { ORB.mx = ORB.my = -1e4; });
  orbHost.addEventListener('pointerdown', e => { ORB.suppress = false; if (e.target.closest('.ob')) return;
    ORB.drag = { sx: e.clientX, sy: e.clientY, ssx: e.screenX, ssy: e.screenY, ox: ORB.x, oy: ORB.y, moved: false, win: compactView() }; orbHost.setPointerCapture(e.pointerId); });
  orbHost.addEventListener('pointermove', e => { const d = ORB.drag; if (!d) return; const dx = e.clientX - d.sx, dy = e.clientY - d.sy;
    const sdx = e.screenX - d.ssx, sdy = e.screenY - d.ssy;
    if (!d.moved && Math.hypot(d.win ? sdx : dx, d.win ? sdy : dy) > 4) { d.moved = true; orbHost.classList.add('drag'); if (d.win) bridge({ type: 'orbMove', phase: 'start', dx: 0, dy: 0 }); }
    if (d.moved && d.win) bridge({ type: 'orbMove', phase: 'move', dx: sdx, dy: sdy });
    else if (d.moved) { ORB.x = d.ox + dx; ORB.y = d.oy + dy; clampOrb(); } });
  const orbUp = e => { const d = ORB.drag; if (!d) return; ORB.drag = null; orbHost.classList.remove('drag');
    if (d.moved && d.win && e && typeof e.screenX === 'number') bridge({ type: 'orbMove', phase: 'end', dx: e.screenX - d.ssx, dy: e.screenY - d.ssy });
    if (d.moved) { ORB.sqT0 = simT; ORB.suppress = true; } };
  orbHost.addEventListener('pointerup', orbUp); orbHost.addEventListener('pointercancel', orbUp);
  orbHost.addEventListener('click', e => { if (ORB.suppress) { ORB.suppress = false; e.stopPropagation(); e.preventDefault(); } }, true);
  function orbTick(dt) {
    const m = V.orbM;
    if (m > 0) { const r = stage.getBoundingClientRect(); win.style.transformOrigin = `${(ORB.x - r.left).toFixed(1)}px ${(ORB.y - r.top).toFixed(1)}px`;
      win.style.transform = `scale(${(1 - 0.8 * m).toFixed(4)})`; win.style.opacity = (1 - m).toFixed(3); }
    else { win.style.transform = ''; win.style.opacity = ''; }
    win.style.visibility = m >= 0.999 ? 'hidden' : ''; win.style.pointerEvents = m > 0.02 ? 'none' : '';
    orbHost.style.display = m > 0.001 ? 'block' : 'none';
    // UI84FIX1: in the app window, Orb B is a transparent floating orb: no page background from the moment the
    // morph starts until the study window is fully back (app.css html.orb rules)
    if (EMBED) document.documentElement.classList.toggle('orb', ORB.on || m > 0.001);
    if (orbHost.style.display === 'none') return;
    const th = state === 'thinking' || (SCRN.busy && !SCRN.ask && state !== 'speaking'), sp = state === 'speaking';
    if (simT >= ORB.nextBlink) { ORB.blinkT0 = simT; ORB.blinkDur = th ? 0.42 : 0.15; ORB.dbl = !th && rnd() < 0.12; ORB.nextBlink = simT + 2.5 + 3.5 * rnd(); }
    const bl = u => u < 0 || u > 1 ? 0 : (u < 0.4 ? eSine(u / 0.4) : 1 - eSine((u - 0.4) / 0.6));
    const u = (simT - ORB.blinkT0) / ORB.blinkDur; ORB.blink = Math.max(bl(u), ORB.dbl ? bl(u - 1.35) : 0);
    const dx = ORB.mx - ORB.x, dy = ORB.my - ORB.y, dd = Math.hypot(dx, dy);
    let tx = 0.12 * Math.sin(simT * 0.31), ty = 0.08 * Math.sin(simT * 0.23 + 1);
    if (th) { tx = -0.45 + 0.06 * Math.sin(simT * 0.7); ty = -0.5 + 0.05 * Math.sin(simT * 0.9 + 1); }
    else if (ORB.on && dd < 240) { const k = Math.min(dd, 150) / 150 * 0.6 / (dd || 1); tx = dx * k; ty = dy * k; }
    const kl = 1 - Math.exp(-dt / 0.18); ORB.look.x += (tx - ORB.look.x) * kl; ORB.look.y += (ty - ORB.look.y) * kl;
    ORB.env += ((sp ? 1 : 0) - ORB.env) * (1 - Math.exp(-dt / 0.2));
    const t = simT, core = VOICE && VOICE.speaking, raw = core ? VOICE.level() : (0.5 + 0.2 * Math.sin(6.2832 * 2.3 * t) + 0.14 * Math.sin(6.2832 * 3.4 * t + 1.3) + 0.1 * Math.sin(6.2832 * 1.3 * t + 0.4)) * (0.62 + 0.38 * Math.max(0, Math.sin(6.2832 * 0.37 * t))) + (rnd() - 0.5) * 0.16;
    const kv = 1 - Math.exp(-dt / 0.06); ORB.vLP1 += (Math.max(0, Math.min(1, raw)) - ORB.vLP1) * kv; ORB.vLP += (ORB.vLP1 - ORB.vLP) * kv;
    ORB.level = ORB.env * Math.max(0, Math.min(1, (ORB.vLP - 0.16) / 0.62)); ORB.scale = 1 + 0.068 * ORB.level;
    if ((ORB.on && dd < WRAP / 2 + 12) || ORB.drag) ORB.hideAt = simT + 1.2;
    const show = ORB.on && m > 0.95 && !(ORB.drag && ORB.drag.moved) && simT < ORB.hideAt;
    if (show !== ORB.show) { ORB.show = show; syncOrbCtl(); }
    ORB.inst.setState({ mode: sp && ORB.env > 0.5 ? 'speaking' : th ? 'thinking' : 'idle', look: ORB.look, blink: ORB.blink, level: ORB.level, t: simT, scale: ORB.scale });
    const cap = placeCap(m), us = simT - ORB.sqT0, sq = us < 0.7 ? 0.05 * Math.exp(-us / 0.13) * Math.cos(us * 6.2832 * 2.6) : 0, k = (0.3 + 0.7 * m) * (cap ? 0.62 : 1);
    orbHost.style.opacity = Math.min(1, m * 1.5).toFixed(3);
    orbHost.style.transform = `translate(${(ORB.x - WRAP / 2).toFixed(1)}px,${((cap || ORB.y) - WRAP / 2).toFixed(1)}px) scale(${(k * (1 + sq)).toFixed(4)},${(k * (1 - sq)).toFixed(4)})`;
  }

  // STUDY-ROOM: the words of the running session stand beside the orb; in the orb's own small window they stand under it,
  // and the orb makes room. -> where the orb's centre goes then, else 0
  function placeCap(m) {
    const on = !!(STU && STU.active) && ORB.on && m > 0.95 && !(SCRN.ask && compactView()); if (orbCap.hidden === on) orbCap.hidden = !on; if (!on) return 0;
    const tight = compactView(); orbCap.classList.toggle('tight', tight); const r = orbCap.getBoundingClientRect(), side = ORB.x + 78 + r.width + 8 > innerWidth && ORB.x - 78 - r.width > 8 ? -1 : 1;
    const x = tight ? (innerWidth - r.width) / 2 : side > 0 ? ORB.x + 78 : ORB.x - 78 - r.width, y = tight ? innerHeight - r.height - 9 : ORB.y - r.height / 2;
    orbCap.style.transform = `translate(${Math.round(x)}px,${Math.round(y)}px)`; return tight ? Math.max(35, y / 2 + 1) : 0;
  }

  // ---- pages and the rail ---------------------------------------------------------------------------------
  const strip = $('strip'), rail = $('rail'), PAGES = { study: $('study'), points: $('points'), review: $('review'), plugins: $('plugins'), interface: $('interface'), settings: $('settings'), curriculum: $('curriculum'), board: $('openboard'), compete: $('compete') };
  function railMark(name) { for (const b of rail.querySelectorAll('[data-page]')) { const on = b.dataset.page === name; b.classList.toggle('on', on); if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current'); } }
  function showPage(name, curriculumId) {
    if (page === name) return; if (page === 'board' && OB.b) OB.b.leave(); if (page === 'compete' && CP.b) CP.b.leave(); page = name;
    if ((name !== 'board' && location.hash === '#board') || (name !== 'compete' && location.hash.startsWith('#compete')) || (name !== 'review' && location.hash.startsWith('#review')) || (name !== 'plugins' && location.hash.startsWith('#plugins'))) history.replaceState(null, '', location.pathname + location.search);
    $('home').classList.toggle('away', name !== 'home');
    for (const k in PAGES) PAGES[k].hidden = k !== name;
    railMark(name === 'board' || name === 'study' ? 'home' : name === 'compete' ? 'competition' : name === 'interface' ? 'settings' : name);
    if (name === 'points') loadPoints(); if (name === 'review') loadReview(); if (name === 'settings') openSettings(); if (name === 'plugins') PLG.open(location.hash === '#plugins/browse' ? 'browse' : ''); if (name === 'curriculum') openCurriculum(curriculumId);
    if (name === 'interface') SHELL.open();
    if (name === 'home') loadWaiting();
    layout(); SHELL.page(name);
  }
  // Curriculum (curriculum.js): its files and data are loaded when the tab is first opened, nothing before
  let CUR = null;
  const fetchPart = (tag, attrs) => new Promise((ok, no) => { const n = Object.assign(document.createElement(tag), attrs); n.onload = ok; n.onerror = () => { n.remove(); no(new Error('not loaded')); }; document.head.appendChild(n); });
  let curJs = null;   // also the notation of a printed problem on a review card
  const loadCurJs = () => (curJs ||= fetchPart('script', { src: 'curriculum.js' }).catch(e => { curJs = null; throw e; }));
  function openCurriculum(id) {
    if (!CUR) CUR = Promise.all([fetchPart('link', { rel: 'stylesheet', href: 'curriculum.css' }), fetchPart('script', { src: 'curriculum_map.js' }), fetchPart('script', { src: 'crop_select.js' }), fetchPart('script', { src: 'curriculum_problems.js' }), loadCurJs(), loadSubmit()])
      .then(() => window.AnagnoCurriculum.create({ root: PAGES.curriculum, getJSON: ONB.watchGet(getJSON), postJSON, problems: () => ONB.done('practice'), tex: texInto, rich: setRich, md: (el, t) => (MD ? MD.render(el, t, false) : setRich(el, t)), calm, chat: () => { showPage('home'); inp.focus(); }, send: (t, task, board) => { showPage('home'); OB.task = board || null; boardBtn.hidden = !board; sendTurn(t.slice(0, 4000), false, task); }, studyRoom: () => openStudy('study'), openReview, openPlugins, board: openBoard, submit: submitWork, compete: openCompete, review: { button: REV.button, ref: w => window.AnagnoReview.problemRef(w.curriculum_id, w.topic_id, w.problem_id) }, records: { row: REV.row, count: window.AnagnoReview.countLine } }));
    CUR.then(c => c.open(id)).catch(() => { CUR = null; });
  }
  // Submit solution (submit.js): what: {task, board} of a problem or a task. From the board, and whatever is on a board, it is marked there,
  // beside the work; a file handed in from the Curriculum tab is marked in the chat, which then goes on with it
  let SUB = null;
  const loadSubmit = () => (SUB ||= fetchPart('script', { src: 'submit.js' }).catch(e => { SUB = null; throw e; }));
  function submitWork(anchor, what) {
    return loadSubmit().then(() => window.AnagnoSubmit.choose(anchor, {
      send: async work => {   // -> '' or why not
        if (page === 'board' && OB.b) return OB.b.grade(work);
        const r = await postJSON('/api/curriculum-task/submit', { ...what.task, ...work }).catch(() => null), b = (r && r.body) || {}; if (!r || r.status !== 200 || !b.ok) return b.error || 'It could not be sent. Is the core running?';
        showPage('home'); OB.task = what.board || null; boardBtn.hidden = !what.board; sendTurn(b.text, false, what.task, r); return '';
      },
      board: async send => {   // its pages as they are; an empty one opens
        await openBoard(what.board); if (!OB.b) return; const pages = OB.b.pages(); if (!pages.some(p => p.lines.length || p.picture)) { OB.b.tell('There is nothing on the board yet.'); return; }
        const why = await send({ pages }); if (why) OB.b.tell(why); } }));
  }
  function leaveBoard(key) {   // Exit: back to the problem set or the topic the board belongs to, or to the chat it was opened from
    const at = window.AnagnoBoardCore.taskOf(key), from = OB.from; if (!at && from === 'compete') { openCompete({ hash: OB.hash }); return; } if (!at || from === 'home' || from === 'review') { showPage(from || 'home'); return; }
    showPage('curriculum'); if (CUR) CUR.then(c => c.show(at)).catch(() => {});
  }
  // OPEN-BOARD (board.js): the shared whiteboard, loaded when it is first opened: from a problem, a task, the chat of a task, or #board
  function openBoard(what) {   // {key, statement, title, later} of a problem or a task; nothing = the board that was open last
    if (page !== 'board') { OB.from = location.hash === '#board' ? '' : page; OB.hash = location.hash; } showPage('board'); if (location.hash !== '#board') history.replaceState(null, '', '#board');
    if (!OB.load) OB.load = makeBoard(PAGES.board, { rail: n => { if (page === 'board') railMark(n); }, quiet: () => CP.live, exit: leaveBoard, review: { add: REV.add, has: REV.has, boardRef: window.AnagnoReview.boardRef }, submit: (b, key) => submitWork(b, { task: window.AnagnoBoardCore.taskOf(key), board: { key, statement: '', title: OB.b.title } }) }).then(b => { OB.b = b; });
    return OB.load.then(() => OB.b.open(what)).then(() => { if (page !== 'board') OB.b.leave(); }).catch(() => { OB.load = null; });
  }
  let boardFiles = null;
  function loadBoard() {
    if (!boardFiles)boardFiles = Promise.all([fetchPart('link', { rel: 'stylesheet', href: 'board.css' }), fetchPart('script', { src: 'board_hand.js' }), fetchPart('script', { src: 'board_core.js' })]).then(() => fetchPart('script', { src: 'board.js' }));
    return boardFiles.catch(e => { boardFiles = null; throw e; });
  }
  function makeBoard(root, more) {   // one for the board page, one for the sheet of a match
    return loadBoard().then(() => window.AnagnoBoard.create({ root, postJSON: ONB.watchPost(postJSON), rich: setRich, tex: texInto, calm, figureK: FB.k, rail: () => {},
        figure: (c, dpr, x, y, w, live) => drawFigure(c, dpr, x, y, w, MOON, figT, flowPh, live ? ACC : rgbOf('--gray', '#6E6860')),
        mic: { on: () => (CORE_VOICE ? !!(MIC && MIC.on) : voiceLive && ORB.mic), hearing: () => !!(CORE_VOICE && MIC && MIC.state === 'hearing'), click: micClick },
        speaking: () => voiceSpeaking || !!(VOICE && VOICE.speaking), hush: () => { if (VOICE && VOICE.speaking) { VOICE.stop(true); voiceSpeaking = false; } },
        say: (t, task) => { if (!CORE_VOICE || !PREF.speak) return false; OB.say++; postJSON('/voice/say', { text: t, ...(task && { task_kind: task }) }).then(r => { if (r.status !== 200) throw new Error(String(r.status)); }).catch(() => { OB.say = Math.max(0, OB.say - 1); micBack(); }); return true; }, ...more }));
  }
  // COMPETITIVE (competitive.js): the overview, the lobby, a match and its replay, loaded when first opened. what: {topic, mode, problem} of the lobby, or {hash}
  function openCompete(what) {
    showPage('compete');
    if (!CP.load) CP.load = Promise.all([fetchPart('link', { rel: 'stylesheet', href: 'competitive.css' }), fetchPart('script', { src: 'competitive.js' }), loadBoard().catch(() => {})])   // the board sets typed lines as mathematics, in a replay too
      .then(() => { CP.b = window.AnagnoCompete.create({ root: PAGES.compete, getJSON, postJSON, rich: setRich, board: makeBoard, openBoard, rail: n => { if (page === 'compete') railMark(n); },
        hash: h => { if (page === 'compete' && location.hash !== h) history.replaceState(null, '', h); }, live: on => { CP.live = on; } }); });
    return CP.load.then(() => { if (page === 'compete') return CP.b.open(what); }).catch(() => { CP.load = null; });
  }
  const myPlayer = () => { let p = null; try { p = localStorage.getItem('anagno.compete.player'); } catch (_) { /* private mode */ } return /^[0-9a-f]{16}$/.test(p || '') ? p : '0'.repeat(16); };   // made when the page is first opened
  function loadArena() {   // Home offers a way back to an active match
    if (DEMO) return; getJSON('/api/competitive/home?player=' + myPlayer()).then(d => {
      if (!d || !d.ok) return; CP.live = !!d.live; CP.line = d.live ? 'Your match is running. Go back to it.' : ''; face(arenaLine, CP.line); layout();
    }).catch(() => {});
  }
  arenaLine.addEventListener('click', () => openCompete({}));
  function ownLine(d) {   // what the board says aloud stands under its orb, not in the chat
    if (typeof d.turn_id !== 'string' || !d.turn_id.startsWith('say-')) return false; if (OB.ids.has(d.turn_id)) return true;
    if (!OB.say) return false; OB.say--; OB.ids.add(d.turn_id); return true;
  }
  const boardBtn = $('boardBtn'); boardBtn.addEventListener('click', () => openBoard(OB.task));
  addEventListener('hashchange', () => { if (location.hash === '#board' && page !== 'board') openBoard(); else if (location.hash.startsWith('#compete')) openCompete({ hash: location.hash }); else if (location.hash.startsWith('#review')) openReview(); else if (location.hash.startsWith('#plugins')) openPlugins(); });
  addEventListener('pagehide', () => { if (OB.b && page === 'board') OB.b.leave(); if (CP.b && page === 'compete') CP.b.leave(); });
  rail.addEventListener('click', e => { const b = e.target.closest('[data-page]'); if (!b) return; if (page === 'board' && OB.b && b.dataset.page === 'points') OB.b.footprints();
    else if (b.dataset.page === 'study') openStudy('study'); else if (b.dataset.page === 'competition') openCompete({ hash: '#compete/overview' }); else showPage(b.dataset.page); });
  document.addEventListener('keydown', e => { if (e.key !== 'Escape' || page === 'home' || e.isComposing) return; if (page === 'compete' && CP.b && CP.b.running) return; if (page !== 'board') showPage('home'); else if (OB.b && OB.b.steps) OB.b.footprints(); });
  // tooltips: 350 ms for the first, none while moving on to a neighbour. Listened for on the page, so that buttons made later have them too
  const tip = $('tip'); let tipTimer = null, tipGone = -1e9, tipOf = null;
  function hideTip() { clearTimeout(tipTimer); if (!tip.hidden) tipGone = performance.now(); tip.hidden = true; }
  function showTip(b) {
    const word = b.querySelector('.bd-w'), says = b.dataset.tip; if (!b.isConnected || !says || (word && word.offsetWidth && word.textContent === says)) return;   // its name is on it already
    tip.textContent = says + (b === railShot && ASK.keyText ? '  ' + ASK.keyText : ''); (b.closest('dialog[open]') || $('win')).append(tip); tip.hidden = false;   // an open dialog covers everything outside it
    const r = b.getBoundingClientRect(), t = tip.getBoundingClientRect(), inRail = rail.contains(b);
    tip.style.left = (inRail ? r.right + 4 : Math.max(8, Math.min(innerWidth - t.width - 8, r.left + r.width / 2 - t.width / 2))) + 'px';
    tip.style.top = (inRail ? r.top + (r.height - t.height) / 2 : r.top - t.height - 6 > 0 ? r.top - t.height - 6 : r.bottom + 6) + 'px';
  }
  document.addEventListener('pointerover', e => {
    const b = e.target.closest ? e.target.closest('[data-tip]') : null; if (b === tipOf) return; hideTip(); tipOf = b; if (!b) return;
    if (performance.now() - tipGone < 200) showTip(b); else tipTimer = setTimeout(() => showTip(b), 350);
  });
  document.documentElement.addEventListener('pointerleave', () => { hideTip(); tipOf = null; });
  document.addEventListener('pointerdown', () => { hideTip(); tipGone = -1e9; }, true);

  // ---- saved questions: the strip on Home, Footprints (all of them), Review (go through the new ones) -------------
  let waiting = 0;
  const points = q => getJSON('/api/stuck-points' + q).then(d => (d && Array.isArray(d.items) ? d.items : []));
  function setWaiting(counts) { waiting = counts.all; face(strip, `${waiting} review ${waiting === 1 ? 'card' : 'cards'} waiting`); layout(); }
  function loadWaiting() {
    if (DEMO) return; loadArena();
    getJSON('/api/review/cards').then(d => { if (d && d.ok) setWaiting(d.counts); }).catch(() => {});   // the cards that are due now
    Promise.all([getJSON('/study/status'), getJSON('/lock/status')]).then(([s, l]) => {
      const on = s.mode === 'study' || l.phase === 'locked'; if (on !== focusOn) { focusOn = on; layout(); }
    }).catch(() => {});
  }
  strip.addEventListener('click', () => showPage('review'));
  setInterval(() => { if (page === 'home' && !document.hidden) loadWaiting(); }, 60000);
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text) n.textContent = text; return n; };
  const titleOf = p => String(p.question || p.window_title || String(p.answer || '').split('\n')[0]).slice(0, 300);
  function whenOf(ts) {
    const d = new Date(ts); if (isNaN(d)) return '';
    return d.toDateString() === new Date().toDateString() ? d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
  }
  function pictureOf(p, box) {
    if (typeof p.image_path !== 'string' || !p.image_path) return;
    getJSON('/api/select-ask/image?name=' + encodeURIComponent(p.image_path.split('/').pop())).then(d => {
      if (!d || typeof d.src !== 'string' || !d.src.startsWith('data:image/jpeg;base64,')) return;
      const im = el('img', 'shotimg'); im.alt = 'Your screenshot'; im.src = d.src; box.prepend(im);
    }).catch(() => {});
  }
  function answerOf(p) { const a = el('div'), t = String(p.answer || '');   // an older one is plain text: each line stays a line
    MD.render(a, /^(?:#{1,6} |```|\||[-*] |\d+\. )/m.test(t) ? t : t.replace(/([^\n])\n(?=[^\n])/g, '$1  \n'), false); return a; }
  const topicOf = new Map();   // ref -> puts another topic on that question, while Footprints is on show
  function loadPoints() {
    const list = $('ptList');
    const played = getJSON('/api/competitive/matches?player=' + myPlayer()).then(d => (d && Array.isArray(d.matches) ? d.matches : [])).catch(() => []);   // COMPETITIVE: the replays, first
    const studied = getJSON('/study/sessions').then(d => (d && Array.isArray(d.sessions) ? d.sessions : [])).catch(() => []);   // STUDY-ROOM: the study sessions, before them
    Promise.all([points(''), played, studied]).then(([items, matches, sessions]) => {
      list.textContent = ''; topicOf.clear(); for (const s of sessions) { const w = window.AnagnoStudy.entry(s, whenOf(s.end)); if (s.topic) w.append(REV.tag(s.topic)); list.appendChild(w); }
      for (const m of matches) {
        const w = el('div', 'ptw'), b = el('button', 'pt'); b.type = 'button'; b.append(el('span', '', `${m.topic}, ${m.mode === 'deep' ? 'Deep' : 'Sprint'} against ${m.against.join(' and ')}`), el('time', '', whenOf(m.closed * 1000)));
        b.addEventListener('click', () => openCompete({ hash: '#compete/replay/' + m.id })); w.appendChild(b); list.appendChild(w);
      }
      if (!items.length && !matches.length && !sessions.length) { list.appendChild(el('p', 'quiet', 'Questions you ask about a screenshot are kept here.')); return; }
      for (const p of items) {
        const w = el('div', 'ptw'), b = el('button', 'pt'), t = el('span'); b.type = 'button'; b.setAttribute('aria-expanded', 'false');
        setRich(t, titleOf(p)); b.append(t, el('time', '', whenOf(p.ts))); w.appendChild(b); list.appendChild(w); const ref = window.AnagnoReview.pointRef(p.id); let tag = null, line = null;
        const setTopic = now => { p.topic = now; if (tag) tag.remove(); tag = now ? REV.tag(now) : null; if (tag) b.after(tag); if (line) line.set(now); }; setTopic(p.topic || null); topicOf.set(ref, setTopic);
        b.addEventListener('click', () => {
          const open = b.getAttribute('aria-expanded') !== 'true'; b.setAttribute('aria-expanded', open ? 'true' : 'false');
          if (!open) { w.lastChild.remove(); line = null; return; }
          const box = el('div', 'ans'); line = REV.topicLine(ref, p.topic, false); line.el.prepend(REV.button('util rv-keep', ref, () => ({ source: 'screenshot', id: p.id }))); box.append(answerOf(p), line.el); w.appendChild(box); pictureOf(p, box);
        });
        if (p.id === RV.point) { RV.point = ''; b.click(); w.scrollIntoView({ block: 'nearest' }); }   // its card asked for it
      }
    }).catch(() => { list.textContent = ''; list.appendChild(el('p', 'quiet', 'The core is not answering.')); });
  }
  // ONBOARDING (onboarding.js, core/onboarding.py): shown on a first run only, or after Settings > Introduction > Replay
  ONB = window.AnagnoOnboarding.create({ home: $('intro'), getJSON, postJSON, page: () => page, ready: () => { $('rowIntro').hidden = false; },
    go: step => { if (step === 'study') openStudy('study'); else if (step !== 'practice') showPage(step); else if (waiting) showPage('review'); else openBoard(); } });   // without a card that is due, Review is empty
  $('introAgain').addEventListener('click', () => { ONB.replay().then(id => showPage('curriculum', id)).catch(() => {}); });
  // REVIEW CARDS (review.js, core/review_cards.py). #review/session/<id>: the cards that were added in one study session;
  // #review/card/<id>: one card, due or not; #review/all: the list
  const RV = { session: '', point: '' };
  const REV = window.AnagnoReview.create({ root: $('rvBody'), getJSON, postJSON: ONB.watchPost(postJSON), rich: setRich, tex: texInto, md: t => answerOf({ answer: t }), picture: (name, box) => pictureOf({ image_path: name }, box), when: whenOf, visible: () => page === 'review',
    source: cardSource, board: () => loadBoard().then(() => window.AnagnoBoardCore), math: () => loadCurJs().then(() => window.AnagnoCurriculum.mathParts), at: h => { RV.session = ''; history.replaceState(null, '', h || location.pathname + location.search); }, counted: setWaiting, topic: openTopic, point: openPoint });
  function openTopic(t) { showPage('curriculum', t.curriculum_id); if (CUR) CUR.then(c => c.show({ curriculum_id: t.curriculum_id, topic_id: t.topic_id })).catch(() => {}); }
  function openPoint(id) { RV.point = id; showPage('points'); }
  function cardSource(c) {   // the link on a card: to the question on Footprints, the problem set, or the step on its board
    const at = c.link || {};
    if (c.source === 'screenshot') openPoint(at.point_id);
    else if (c.source === 'problem') { showPage('curriculum'); if (CUR) CUR.then(x => x.show({ curriculum_id: at.curriculum_id, topic_id: at.topic_id, task_kind: 'problem_set' })).catch(() => {}); }
    else openBoard({ id: at.board_id, key: at.key || 'free', title: at.title, statement: '' }).then(() => { if (OB.b && page === 'board') OB.b.step(Number(c.ref.split(':')[2])); }).catch(() => {});
  }
  function openReview() { if (page === 'review') loadReview(); else showPage('review'); }
  function loadReview() { const [, what, id] = /^#review\/(session|card)\/([0-9a-f]{12})$/.exec(location.hash) || []; RV.session = what === 'session' ? id : ''; REV.open({ session: RV.session, card: what === 'card' ? id : '', all: location.hash === '#review/all' }); }
  // PLUGINS (plugins.js, core/plugins/api.py): #plugins, or #plugins/browse for the catalog while a plugin is on
  const PLG = window.AnagnoPlugins.create({ root: PAGES.plugins, getJSON: ONB.watchGet(getJSON), postJSON, visible: () => page === 'plugins', look: () => (LOOK.over ? 'companion' : PREF.look), shell: () => showPage('interface'), reload: loadPlugins });
  function openPlugins() { if (page === 'plugins') PLG.open(location.hash === '#plugins/browse' ? 'browse' : ''); else showPage('plugins'); }
  $('rowPlugins').addEventListener('click', () => showPage('plugins')); $('rowShell').addEventListener('click', () => showPage('interface'));
  // STUDY-ROOM (study.js, core/study_room.py)
  STU = window.AnagnoStudy.create({ page: PAGES.study, home: stuHome, icon: stuBtn, cap: orbCap, getJSON, postJSON: ONB.watchPost(postJSON),
    open: () => openStudy('home'), close: () => showPage('home'), orb: toOrb, changed: layout,
    ended: () => { if (ORB.on) { requestOrb(false); showPage('points'); } else if (page === 'points') loadPoints(); loadWaiting(); } });
  function openStudy(from) {   // one slip, from the rail or from Home; a second click on the rail keeps what was typed
    const open = page === 'study'; showPage('study'); railMark(from); if (!open) STU.show();
  }
  stuBtn.addEventListener('click', () => openStudy('home'));

  // ---- Settings -------------------------------------------------------------------------------------------
  const PREF = { speak: store.get('anagno.speak') !== '0', listen: store.get('anagno.listen') === '1', calm: store.get('anagno.calm') === '1',
    look: store.get('anagno.look') === 'companion' ? 'companion' : 'paper' };
  const mqCalm = matchMedia('(prefers-reduced-motion: reduce)');
  const calm = () => PREF.calm || mqCalm.matches;
  function drawSpeak() {
    const toggle = $('setSpeak');
    toggle.disabled = $('setOut').dataset.silent === '1';   // nothing would speak: neither a plugin's voice, nor the core's, nor a tutorial
    toggle.setAttribute('aria-checked', String(PREF.speak && !toggle.disabled));
  }
  function applyPrefs() {
    const r = document.documentElement.classList; r.toggle('calm', calm()); r.toggle('companion', !!LOOK.over || (PREF.look === 'companion' && !LOOK.builtin)); ASK.listen = PREF.listen;
    drawSpeak();
    for (const [id, k] of [['setListen', 'listen'], ['setCalm', 'calm']]) $(id).setAttribute('aria-checked', PREF[k] ? 'true' : 'false');
    const own = $('setLook'); own.querySelector('[value="companion"]').disabled = LOOK.builtin; own.value = LOOK.builtin ? 'paper' : PREF.look; paint();
  }
  mqCalm.addEventListener('change', applyPrefs); mqDark.addEventListener('change', paint);
  function setPref(k, v) { PREF[k] = v; store.set('anagno.' + k, typeof v === 'boolean' ? (v ? '1' : '0') : v); applyPrefs(); }
  $('setSpeak').addEventListener('click', () => { setPref('speak', !PREF.speak); if (!PREF.speak && VOICE && VOICE.speaking && muted(VOICE.turn)) VOICE.stop(); });
  $('setListen').addEventListener('click', () => setPref('listen', !PREF.listen));
  $('setCalm').addEventListener('click', () => setPref('calm', !PREF.calm));
  $('setLook').addEventListener('change', e => { setPref('look', e.target.value); });
  // the preview is text only; sound comes from "Hear" alone
  const TONE = { value: 'natural', sample: '' }, setTone = $('setTone'), pvText = $('pvText'), hear = $('hear');
  const TONE_NAME = { natural: 'Natural', warm: 'Warm', direct: 'Direct' };
  const SAMPLE = {
    natural: { en: 'hello world', zh: '\u4f60\u597d\uff0c\u4e16\u754c', ja: '\u3053\u3093\u306b\u3061\u306f\u3001\u4e16\u754c' },
    warm: { en: 'Good question. Let’s see why ζ shows up in the envelope, one step at a time.',
      zh: '\u95ee\u5f97\u597d\u3002\u6211\u4eec\u4e00\u6b65\u4e00\u6b65\u6765\u770b\uff0cζ \u4e3a\u4ec0\u4e48\u4f1a\u51fa\u73b0\u5728\u5305\u7edc\u91cc\u3002',
      ja: '\u3044\u3044\u8cea\u554f\u3002ζ \u304c\u3069\u3053\u304b\u3089\u51fa\u3066\u304f\u308b\u304b\u3001\u4e00\u6b69\u305a\u3064\u898b\u3066\u3044\u3053\u3046\u3002' },
    direct: { en: 'Bigger ζ, faster decay.', zh: 'ζ \u8d8a\u5927\uff0c\u8870\u51cf\u8d8a\u5feb\u3002', ja: 'ζ \u304c\u5927\u304d\u3044\u307b\u3069\u3001\u65e9\u304f\u6e1b\u8870\u3059\u308b\u3002' } };
  const preview = () => (TONE.value === 'natural' && TONE.sample && scriptOf(TONE.sample) === langs.subtitle ? TONE.sample : (SAMPLE[TONE.value] || SAMPLE.natural)[langs.subtitle]);
  function drawPreview() {
    const t = preview(); if (pvText.textContent === t) return; pvText.lang = langTag(t);
    if (!pvText.textContent) { pvText.textContent = t; return; }
    pvText.classList.add('swap'); setTimeout(() => { pvText.textContent = preview(); pvText.classList.remove('swap'); }, 80);
  }
  function drawLangs() {
    $('setVoice').value = langs.voice;
    for (const b of $('setLang').children) { const on = b.dataset.v === langs.subtitle; b.setAttribute('aria-checked', on ? 'true' : 'false'); b.tabIndex = on ? 0 : -1; }
    drawPreview();
  }
  function takeTone(d) {
    if (!d || typeof d.tone !== 'string' || !Array.isArray(d.options)) return;   // an older core: no Tone row
    TONE.value = d.tone; TONE.sample = typeof d.sample === 'string' ? d.sample : ''; $('rowTone').hidden = false; setTone.textContent = '';
    for (const k of d.options) { const o = document.createElement('option'); o.value = String(k); o.textContent = TONE_NAME[k] || String(k); o.selected = k === d.tone; setTone.appendChild(o); }
    drawPreview();
  }
  function loadTone() { return getJSON('/settings/tone').then(takeTone).catch(() => {}); }
  setTone.addEventListener('change', () => { const was = TONE.value; TONE.value = setTone.value; drawPreview();
    postJSON('/settings/tone', { tone: TONE.value }).then(r => { if (r.status === 200) takeTone(r.body); else throw new Error(String(r.status)); }).catch(() => { TONE.value = setTone.value = was; drawPreview(); }); });
  const setTeach = $('setTeach'), TEACH_NAME = { claude: 'Local Claude CLI', codex: 'Local Codex CLI (6.2 Astra)' };
  function takeTeach(d) {
    if (!d || typeof d.model !== 'string' || !Array.isArray(d.options)) return;   // an older core: no row
    setTeach.textContent = '';
    for (const x of d.options) {
      const o = document.createElement('option'), off = x.status !== 'ready'; o.value = String(x.id);
      o.textContent = (TEACH_NAME[x.id] || `OpenRouter (${x.model})`) + (off ? ` (${x.status})` : ''); o.disabled = off; o.selected = x.id === d.model; setTeach.appendChild(o);
    }
    BOARD.on = DEMO || d.beats === true;
    setTeach.dataset.now = d.model; $('rowTeach').hidden = false;
  }
  function loadTeach() { return getJSON('/settings/teaching').then(takeTeach).catch(() => {}); }
  setTeach.addEventListener('change', () => {
    postJSON('/settings/teaching', { model: setTeach.value }).then(r => { if (r.status === 200) { takeTeach(r.body); loadModel(); } else throw new Error(String(r.status)); }).catch(() => { setTeach.value = setTeach.dataset.now; loadTeach(); }); });
  // the teaching model and its effort, beside the mic
  const mdl = $('mdl'), mdlBtn = $('mdlBtn'), mdlPop = $('mdlPop'), MDL = { d: null, n: 0, send: Promise.resolve(), again: null };
  const capital = s => s.charAt(0).toUpperCase() + s.slice(1);
  function drawModel() {
    const d = MDL.d, known = d.models.find(m => m.id === d.model), local = d.model.startsWith('local-cli:');   // an API model has no effort here
    const name = known ? known.name.replace(/^Claude /, '') : capital(d.model.split(/[/:]/).pop()), had = mdlPop.contains(document.activeElement) ? document.activeElement.dataset : null;
    face(mdlBtn, name + (local ? ' · ' + capital(d.effort) : '') + ' ▾');
    mdlBtn.setAttribute('aria-label', 'Teaching model: ' + name + (local ? ', ' + d.effort + ' effort' : ''));
    const radio = (box, key, id, text, on, off) => {
      const b = document.createElement('button'); b.type = 'button'; b.setAttribute('role', 'radio'); b.dataset[key] = id; b.className = key === 'effort' ? 'b tool' : 'b util'; face(b, text);
      b.setAttribute('aria-checked', on ? 'true' : 'false'); b.disabled = !!off; box.appendChild(b); return b;
    };
    const list = $('mdlList'), eff = $('mdlEff'); list.textContent = eff.textContent = '';
    for (const m of d.models) {
      const off = m.status && m.status !== 'ready', b = radio(list, 'model', m.id, m.name, m.id === d.model, off);   // '' = not checked yet
      if (off) { const s = document.createElement('span'); s.textContent = m.status; b.firstChild.prepend(s); }
    }
    for (const e of d.efforts) radio(eff, 'effort', e, capital(e), local && e === d.effort, !local);
    if (had) { const b = [...mdlPop.querySelectorAll('button')].find(x => x.dataset.model === had.model && x.dataset.effort === had.effort); if (b) b.focus(); }
    mdl.hidden = false;
  }
  function takeModel(d) { if (!d || typeof d.model !== 'string' || typeof d.effort !== 'string' || !Array.isArray(d.models) || !Array.isArray(d.efforts)) return; MDL.d = d; drawModel(); }   // an older core: no switcher
  function loadModel() {
    const n = MDL.n; clearTimeout(MDL.again);
    return getJSON('/api/teaching-model').then(d => {
      if (n !== MDL.n) return; takeModel(d);
      if (MDL.d && MDL.d.models.some(m => !m.status)) MDL.again = setTimeout(loadModel, 1500);
    }).catch(() => {});
  }
  function pickModel(v) {   // shown at once; sent in order; only the last answer counts
    const n = ++MDL.n; MDL.d = { ...MDL.d, ...v }; drawModel();
    MDL.send = MDL.send.then(() => postJSON('/api/teaching-model', v)).then(r => { if (r.status !== 200) throw new Error(String(r.status)); if (n === MDL.n) takeModel(r.body); }).catch(() => { if (n === MDL.n) loadModel(); });
  }
  function openModel(on) { if (mdlPop.hidden === !on) return; mdlPop.hidden = !on; mdlBtn.setAttribute('aria-expanded', on ? 'true' : 'false'); if (on) loadModel(); }
  mdlBtn.addEventListener('click', () => openModel(mdlPop.hidden));
  mdlPop.addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b || b.disabled || b.getAttribute('aria-checked') === 'true') return;
    pickModel(b.dataset.model ? { model: b.dataset.model } : { effort: b.dataset.effort });
  });
  mdlPop.addEventListener('keydown', e => {
    const by = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[e.key], b = e.target.closest('button'); if (!by || !b) return;
    e.preventDefault(); const a = [...b.parentNode.children].filter(x => !x.disabled); a[(a.indexOf(b) + by + a.length) % a.length].focus();
  });
  for (const k of ['pointerdown', 'focusin']) document.addEventListener(k, e => { if (!mdl.contains(e.target)) openModel(false); });   // the ask bar takes the focus when it opens
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !mdlPop.hidden) { e.preventDefault(); openModel(false); mdlBtn.focus(); } });
  function sendLangs(v) {
    const was = { voice: langs.voice, subtitle: langs.subtitle }, want = { ...was, ...v }; setLangs(want);
    postJSON('/settings/language', want).then(r => { if (r.status !== 200) throw new Error(String(r.status)); bridge({ type: 'language', ...want }); }).catch(() => setLangs(was));
  }
  $('setVoice').addEventListener('change', e => sendLangs({ voice: e.target.value }));
  $('setLang').addEventListener('click', e => { const b = e.target.closest('button'); if (b && b.dataset.v !== langs.subtitle) sendLangs({ subtitle: b.dataset.v }); });
  $('setLang').addEventListener('keydown', e => { const by = { ArrowRight: 1, ArrowLeft: -1 }[e.key]; if (!by) return; e.preventDefault();
    const a = [...$('setLang').children], b = a[(a.findIndex(x => x.dataset.v === langs.subtitle) + by + a.length) % a.length]; b.focus(); sendLangs({ subtitle: b.dataset.v }); });
  hear.addEventListener('click', () => {
    hear.disabled = true; setTimeout(() => { hear.disabled = false; }, 2500);
    postJSON('/voice/say', { text: preview() }).then(r => { if (r.status !== 200) throw new Error(String(r.status)); }).catch(() => { face(hear, 'No voice right now'); setTimeout(() => face(hear, 'Hear'), 2000); });
  });
  // the core voice (core/voice/router.py): what speaks when no plugin brings a voice of its own
  const setOut = $('setOut'), OUT_NAME = { off: 'Off, text only', system: 'macOS voice', openai: 'Local voice server', fish: 'Fish Audio' };
  function takeOut(d) {
    if (!d || typeof d.provider !== 'string' || !Array.isArray(d.providers)) return;   // no core voice here: no row
    setOut.textContent = '';
    for (const k of d.providers.includes(d.provider) ? d.providers : [d.provider, ...d.providers]) { const o = document.createElement('option'); o.value = k; o.textContent = OUT_NAME[k] || capital(k); o.selected = k === d.provider; o.disabled = !d.providers.includes(k); setOut.appendChild(o); }
    setOut.dataset.now = d.provider; setOut.dataset.silent = d.provider === 'off' && ![d.speaking, d.tutorial].some(v => Array.isArray(v) && v.length) ? '1' : ''; drawSpeak(); $('rowOut').hidden = $('secVoice').hidden = false;
    const none = d.provider !== 'off' && Array.isArray(d.speaking) && !d.speaking.length; outNote(none ? 'This voice is not available now, so replies are text only.' : '');
  }
  function outNote(t) { $('outNote').textContent = t; $('outNote').hidden = !t; }
  function loadOut() { return getJSON('/settings/voice').then(takeOut).catch(() => {}); }
  setOut.addEventListener('change', () => {
    postJSON('/settings/voice', { provider: setOut.value }).then(r => { if (r.status !== 200) throw new Error(String(r.status)); takeOut(r.body); }).catch(() => { setOut.value = setOut.dataset.now; outNote('The voice could not be changed.'); }); });
  const ankiFields = $('ankiFields'), ankiResult = $('ankiResult');
  const checked = button => button.getAttribute('aria-checked') === 'true';
  for (const button of [$('ankiEnabled'), $('ankiAuto')]) {
    button.addEventListener('click', () => button.setAttribute('aria-checked', String(!checked(button))));
  }
  let ankiRequest = 0;
  async function ankiSettings(action) {
    const request = ++ankiRequest;
    ankiFields.disabled = true;
    ankiResult.textContent = action === 'test' ? 'Connecting...' : '';
    try {
      if (action === 'test') {
        const status = await getJSON('/api/anki/status');
        if (request === ankiRequest) ankiResult.textContent = status.ok ? 'Connected' : status.error || 'Connection failed';
      } else {
        const data = action === 'save'
          ? (await postJSON('/api/anki/config', { enabled: checked($('ankiEnabled')), auto_sync: checked($('ankiAuto')),
              url: $('ankiUrl').value.trim(), deck_prefix: $('ankiDeck').value.trim() })).body
          : await getJSON('/api/anki/config');
        if (request !== ankiRequest) return;
        if (!data.ok) throw new Error(data.error || 'Settings unavailable');
        $('ankiEnabled').setAttribute('aria-checked', String(data.config.enabled));
        $('ankiAuto').setAttribute('aria-checked', String(data.config.auto_sync));
        $('ankiUrl').value = data.config.url;
        $('ankiDeck').value = data.config.deck_prefix;
        if (action === 'save') ankiResult.textContent = 'Saved';
      }
    } catch (error) {
      if (request === ankiRequest) ankiResult.textContent = error.message || 'The core is not answering.';
    } finally {
      if (request === ankiRequest) ankiFields.disabled = false;
    }
  }
  $('ankiSave').addEventListener('click', () => ankiSettings('save'));
  $('ankiTest').addEventListener('click', () => ankiSettings('test'));
  function openSettings() {
    ankiSettings('load');
    hear.hidden = $('secVoice').hidden = !CORE_VOICE; $('rowListen').hidden = !ASK.on; $('rowKey').hidden = !ASK.keyText; $('keyText').textContent = ASK.keyText;
    drawLangs(); loadTone(); loadTeach(); loadOut();
  }

  // ---- main loop --------------------------------------------------------------------------------------
  function tick(dt) {
    simT += dt; DT = Math.max(dt, 1 / 240); stepTw(); stepScroll();
    if (!calm()) { figT += dt; flowPh += dt; }
    if (dragging) {
      if (dt > 0) { const w = pend.map(x => x / dt), mx = 3.2; for (let k = 0; k < 3; k++) om[k] = 0.55 * om[k] + 0.45 * Math.max(-mx, Math.min(mx, w[k])); }
      Ru = limited(mul(Ry(pend[1]), mul(Rx(pend[0]), Rz(pend[2]))), Ru); pend = [0, 0, 0]; lastInput = simT;
    } else {
      const sp = Math.hypot(...om);
      if (sp > 0.002) { const D = mul(Ry(om[1] * dt), mul(Rx(om[0] * dt), Rz(om[2] * dt))); Ru = limited(D, Ru); const k = Math.exp(-dt / 0.6); om = om.map(x => x * k); } else om = [0, 0, 0];
      if (simT - lastDragEnd > 1.8 && sp < 0.15) { const ramp = Math.min((simT - lastDragEnd - 1.8) / 0.9, 1); Ru = shrink(Ru, Math.exp(-1.6 * ramp * ramp * (3 - 2 * ramp) * dt)); }
    }
    railShot.classList.toggle('busy', ASK.busy);
    updateMoon(dt); frame(); if (page === 'board' && OB.b) OB.b.frame(); if (page === 'compete' && CP.b) CP.b.frame(); orbTick(dt); mouthTick(); deckTick();
  }

  // ---- SSE --------------------------------------------------------------------------------------------
  function on(es, name, fn) { es.addEventListener(name, ev => { let d; try { d = JSON.parse(ev.data); } catch (_) { return; } if (d && typeof d === 'object') fn(d); }); }
  function connect() {
    if (DEMO || typeof EventSource === 'undefined') return;
    const es = new EventSource('/events');
    on(es, 'state', d => {   // the core has restarted and this page's cookie is an old one: /ui/ gives a new one
      if (d.auth === true) reloaded(false); if (d.auth !== false) return;
      es.close(); setTimeout(() => fetch('/ui/').catch(() => {}).then(connect), 1500);
    });
    on(es, 'reply.delta', d => { if (!ownLine(d)) onDelta(d); });
    on(es, 'reply.done', d => { if (!ownLine(d)) onDone(d); });
    on(es, 'board', d => { if (OB.b) OB.b.event(d); if (CP.b) CP.b.board(d); });   // OPEN-BOARD
    on(es, 'compete', d => { if (CP.b) CP.b.event(d); if (d.what === 'started' || d.what === 'closed' || d.arena) loadArena(); });
    on(es, 'study.room', () => { STU.load(); if (page === 'points') loadPoints(); });   // STUDY-ROOM
    on(es, 'review.cards', d => { REV.event(d); if (d.what === 'topic' && topicOf.has(d.ref)) topicOf.get(d.ref)(d.topic); if (CUR && page === 'curriculum') CUR.then(c => c.linked()).catch(() => {}); if (page === 'home') loadWaiting(); });   // REVIEW CARDS
    es.addEventListener('open', () => { STU.load(); REV.refs(); });
    on(es, 'memory', d => { if (d.op === 'write' || d.op === 'update') noted(); });
    on(es, 'plugin_changed', d => { applyTheme(d); loadPlugins(); loadTone(); PLG.event(); SHELL.sync(); });
    on(es, 'ui_shell', () => SHELL.sync());
    on(es, 'action', d => { if (/^phone_/.test(d.type)) SHELL.emit('call', d); });
    on(es, 'emotion', d => SHELL.emit('emotion', d.emotion));
    on(es, 'language_changed', setLangs);   // LANG
    on(es, 'formula', d => { if (Array.isArray(d.beats)) BOARD.on = true; if (BOARD.on) onFormula(d); });
    on(es, 'curriculum_topic', d => { if (CUR) CUR.then(c => c.event(d)).catch(() => {}); });
    on(es, 'screen.state', onScreenState);   // SCREEN FIX
    on(es, 'screen.ui', onScreenUi);   // BRIEF-C
    on(es, 'tool.pending', onToolPending);
    on(es, 'tool.resolved', onToolResolved);   // AMA-62
    on(es, 'voice.state', onVoiceState);
    on(es, 'voice.asr', onVoiceAsr);
    on(es, 'voice.mic', d => { if (!CORE_VOICE && typeof d.on === 'boolean') setMicQuiet(d.on); });   // no echo back to the app
    if (VOICE) { on(es, 'voice.audio', VOICE.audio); on(es, 'voice.done', VOICE.done); }   // V85S2: core voice
    on(es, 'voice.audio', onVoiceSub);   // LANG2: checked subtitles for the main view
    es.addEventListener('open', loadPlugins);   // (re)connected: resync the theme
    es.addEventListener('open', askLoad);   // SELECT-ASK
    es.addEventListener('open', loadWaiting);
    es.addEventListener('open', loadModel);
    if (!Q.has('scr') && !Q.has('ask')) es.addEventListener('open', ONB.load);   // not over a layout preview
    es.addEventListener('open', loadTeach);  // also says whether lessons use the board
  }

  // ---- ?demo: one local turn with a derivation (layout preview without the core) -------------------------
  const DEMO_STEPS = [
    { sec: 'Virtual ground' }, { tex: 'v_+ = 0,\\quad v_- - v_+ = 0 \\;\\Rightarrow\\; v_- = 0' }, { tex: 'i_1 = \\frac{v_{in} - v_-}{R_1} = \\frac{v_{in}}{R_1}' },
    { sec: 'Inverting amplifier' }, { tex: 'i_f = \\frac{v_- - v_{out}}{R_f} = -\\frac{v_{out}}{R_f}' }, { tex: 'i_1 + i_f = 0 \\;\\Rightarrow\\; \\frac{v_{in}}{R_1} = -\\frac{v_{out}}{R_f}' },
    { tex: 'G = \\frac{v_{out}}{v_{in}} = -\\frac{R_f}{R_1}' }];
  const DEMO_LINES = ['Start from the virtual ground. Negative feedback keeps both inputs at the same voltage, so the inverting input sits at zero volts.',
    'The current into the node is the input voltage divided by R one.', 'The feedback current is minus the output voltage over R f.',
    'No current enters the op-amp, so the two currents add to zero.', 'So the gain is minus R f over R one.'];
  let demoN = 0;
  function demoTurn() {
    const id = 'demo' + (++demoN), i = (demoN - 1) % DEMO_LINES.length;
    setTimeout(() => {   // real time, like a network event
      if (i === 0) onFormula({ topic: 'Inverting amplifier', steps: DEMO_STEPS, step: 0, turn_id: id }); else onFormula({ step: i, turn_id: id });
      onDelta({ text: DEMO_LINES[i], turn_id: id }); onDone({ text: DEMO_LINES[i], turn_id: id });
      if (i === 0) setTimeout(noted, 1000);
    }, 600);
  }

  // ---- start ------------------------------------------------------------------------------------------
  BOARD.on = DEMO;
  applyPrefs(); refreshInk(); syncOrbCtl(); syncWinMic(); layout(true);
  loadPlugins(); Promise.race([SHELL.sync(), new Promise(r => setTimeout(r, 3000))]).then(connect);   // a call that rings already finds its interface there
  if (DEMO) setTimeout(() => sendTurn('Can you derive the gain of an inverting amplifier, step by step?'), 300);
  if (Q.has('scr')) setTimeout(() => {   // SCREEN FIX layout preview: ?scr=looking|acting|ask[&orb]
    const v = Q.get('scr'), act = Q.get('ask') || 'Send this email to nobody@example.invalid?';
    if (Q.has('sub')) langs = { voice: langs.voice, subtitle: Q.get('sub'), mono: false };
    scr.style.transition = 'none';   // preview only: no fade, so a screenshot shows the settled card
    if (Q.has('orb')) setOrb(true);
    if (v === 'ask') { onScreenState({ state: 'awaiting_confirm', action: act }); onToolPending({ id: 'demo', name: 'screen_confirm', args: { action: 'click #4 (button "Send")', text: act } }); }
    else onScreenState({ state: v, action: 'open "Notes"' });
    if (Q.has('ui')) onScreenUi({ kind: Q.get('ui'), text: Q.get('text') || 'Opening Notes', final: Q.get('ui') !== 'progress' });   // BRIEF-C
  }, 300);
  if (Q.has('ask')) {   // SELECT-ASK layout preview, no core needed: ?ask=button|bar|answer|orb[&sub=zh|en|ja]
    if (Q.has('sub')) setLangs({ voice: Q.get('sub'), subtitle: Q.get('sub') });
    askSetup({ enabled: true });
    if (Q.get('ask') === 'orb') {   // settled, centred, buttons out
      setOrb(true); delete TW.orbM; V.orbM = 1; ORB.x = innerWidth / 2; ORB.y = innerHeight / 2; ORB.hideAt = Infinity;
      for (const b of orbHost.querySelectorAll('.ob')) b.style.transition = 'none';
    }
    if (Q.get('ask') === 'bar') askOpen({});
    if (Q.get('ask') === 'answer') setTimeout(() => { addUser(askT('label')); askShow(Q.get('text') || 'First, move $c$ to the other side.\nThen complete the square:\n$$x = \\frac{-b \\pm \\sqrt{b^2 - 4ac}}{2a}$$'); }, 300);
  }
  window.amadeusUI = { get board() { return OB.b; }, setMic, setOrb, requestOrb: toOrb, leaveCompact: () => SHELL.leave(), applyTheme, voice: VOICE, mic: MIC, info: () => ({ state, mic: ORB.mic, orb: ORB.on, page, formulas: panel.open && (!deck.on || hasBoard()) ? (atSide() ? 'column' : 'tray') : 'off', sky: sky(), plugin: activeId }) };
  if (location.hash === '#board') openBoard(); else if (location.hash.startsWith('#compete')) openCompete({ hash: location.hash }); else if (location.hash.startsWith('#review')) openReview(); else if (location.hash.startsWith('#plugins')) openPlugins();
  let last = performance.now();
  const loop = n => { const dt = Math.min((n - last) / 1000, 0.05); last = n; tick(Math.max(0, dt)); requestAnimationFrame(loop); };
  requestAnimationFrame(loop);
})();
