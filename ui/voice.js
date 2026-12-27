/* V85S2: WebAudio player for core-owned voice (SSE voice.audio / voice.done, only sent with voice.engine: core).
 *
 *   const p = AmadeusVoice.create({ post, onSpeaking, onIdle, log });
 *   p.audio(ev)  one voice.audio event: {turn_id, seq, sentence, part, audio (base64 pcm16 | null), sample_rate,
 *                volumes, slice_length}. Chunks are played strictly in seq order, back to back.
 *   p.done(ev)   voice.done: when the queue drains, POST /voice/state idle (source core) and onIdle().
 *   p.stop(q)    barge-in: stop now, clear the queue, ignore the rest of this turn, POST idle (q: POST thinking,
 *                a new turn follows; q 'barge' (V85S3): no POST, the page posts /voice/interrupt; returns the turn).
 *   p.level()    the mouth / orb level 0..1 from `volumes` at the current play position (0 when silent).
 *   p.beat()     Teaching Beats: {turn, beat} being heard now, or null. p.pause() / p.resume() / p.paused.
 *   p.stats()    {peak, gain, ctx, played, queued} for diagnostics.
 *   p.sinceOnset() V85S4: ms since the voice last started after silence (its onset; negative = about to start,
 *                Infinity = none yet). The mic's echo guard uses it.
 *
 * V85S4: a new turn that arrives after the current one got its voice.done (a fixed line the core queued behind a
 * reply) is chained after the audio still playing instead of cutting it.
 *
 * Loudness (Dec 13: the voice was barely audible): master GainNode at 1.0, never below it. A quiet sentence is
 * raised toward a peak of 0.7 (at most x4), and lowered again only as far as needed to stay under clipping, never
 * under 1.0. Each sentence logs `v85s2: play ... peak= gain=` (console, and the app bridge as a ui event).
 * The AudioContext is created / resumed on the first user gesture and again on every play.
 */
(() => {
  'use strict';
  const TARGET = 0.7, QUIET = 0.35, MAX_BOOST = 4, CLIP = 0.98, LEAD = 0.04, STALL_MS = 12000;

  function b64ToInt16(b64) {
    const bin = atob(b64), n = bin.length >> 1, out = new Int16Array(n);
    for (let i = 0; i < n; i++) { const lo = bin.charCodeAt(2 * i), hi = bin.charCodeAt(2 * i + 1); let v = lo | (hi << 8); if (v >= 0x8000) v -= 0x10000; out[i] = v; }
    return out;
  }

  function create(opts) {
    opts = opts || {};
    const log = msg => { try { console.log(msg); } catch (_) { /* no console */ } try { opts.log && opts.log(msg); } catch (_) { /* ignore */ } };
    const post = (state) => { try { opts.post && opts.post('/voice/state', { state, source: 'core' }); } catch (_) { /* ignore */ } };
    let ctx = null, master = null, analyser = null;
    let paused = false;   // Teaching Beats: the user stopped on a step
    let turn = null, done = false, nextSeq = 0, nextT = 0, live = 0, speaking = false, stallTimer = null, onsetT = null;
    const dropped = new Set(), pending = new Map(), sources = new Set(), sentGain = new Map(), timeline = [];
    const st = { peak: 0, gain: 1, played: 0, analyserPeak: 0 };

    function ensure() {
      if (!ctx) {
        const AC = window.AudioContext || window.webkitAudioContext; if (!AC) return null;
        try { ctx = new AC(); } catch (_) { return null; }
        master = ctx.createGain(); master.gain.value = 1.0;
        analyser = ctx.createAnalyser(); analyser.fftSize = 1024;
        master.connect(analyser); analyser.connect(ctx.destination);
      }
      if (ctx.state === 'suspended' && !paused) ctx.resume().catch(() => {});
      return ctx;
    }
    const unlock = () => ensure();
    addEventListener('pointerdown', unlock, true); addEventListener('keydown', unlock, true);

    function pause() { if (!ctx || !speaking || paused) return false; paused = true; ctx.suspend().catch(() => {}); return true; }
    function resume() { if (!paused) return false; paused = false; ensure(); return true; }
    function beat() {   // the beat being heard now: {turn, beat}, or null when what plays has none
      if (!ctx || !speaking) return null;
      let cur = null; for (const s of timeline) if (ctx.currentTime >= s.t0) cur = s;
      return cur && Number.isInteger(cur.beat) ? { turn: cur.turn, beat: cur.beat } : null;
    }
    function reset(tid) {
      resume();
      for (const s of sources) { try { s.onended = null; s.stop(); } catch (_) { /* already stopped */ } }
      sources.clear(); pending.clear(); sentGain.clear(); timeline.length = 0;
      turn = tid; done = false; nextSeq = 0; nextT = 0; live = 0;
      if (stallTimer) { clearTimeout(stallTimer); stallTimer = null; }
    }
    function chain(tid) {   // V85S4: keep what is playing, queue the next turn behind it
      pending.clear(); sentGain.clear(); turn = tid; done = false; nextSeq = 0;
      if (stallTimer) { clearTimeout(stallTimer); stallTimer = null; }
    }
    function finish() {
      if (stallTimer) { clearTimeout(stallTimer); stallTimer = null; }
      const was = speaking; speaking = false; turn = null;
      let rest = 'idle'; try { rest = (opts.restState && opts.restState()) || 'idle'; } catch (_) { /* ignore */ }
      post(rest); try { opts.onIdle && opts.onIdle(was); } catch (_) { /* ignore */ }   // V85S3: mic on = listening
    }
    function maybeFinish() {
      if (turn === null) return;
      if (done && live === 0 && pending.size === 0) { finish(); return; }
      if (stallTimer) clearTimeout(stallTimer);   // no voice.done (core gone): end after a quiet spell
      if (live === 0) stallTimer = setTimeout(() => { stallTimer = null; if (live === 0 && turn !== null) { late = { turn, seq: nextSeq }; finish(); } }, STALL_MS);
    }
    let late = null;   // a turn that went quiet: when more of it comes after all (a slow lesson), it goes on from here

    function play(ev) {
      if (!ev.audio || typeof ev.audio !== 'string') return;   // subtitle only: nothing to play
      const c = ensure(); if (!c) return;
      const rate = ev.sample_rate | 0; if (rate < 8000 || rate > 96000) return;
      const pcm = b64ToInt16(ev.audio); if (!pcm.length) return;
      const buf = c.createBuffer(1, pcm.length, rate), ch = buf.getChannelData(0);
      let peak = 0;
      for (let i = 0; i < pcm.length; i++) { const v = pcm[i] / 32768; ch[i] = v; const a = v < 0 ? -v : v; if (a > peak) peak = a; }
      const key = ev.sentence | 0;
      let g = sentGain.get(key);
      if (g === undefined) g = peak > 0 && peak < QUIET ? Math.min(MAX_BOOST, TARGET / peak) : 1;
      if (peak * g > CLIP) g = Math.max(1, CLIP / peak);   // a louder part later in the sentence: no clipping
      sentGain.set(key, g);
      const sg = c.createGain(); sg.gain.value = g; sg.connect(master);
      const src = c.createBufferSource(); src.buffer = buf; src.connect(sg);
      const t0 = Math.max(c.currentTime + LEAD, nextT);
      if (live === 0 || t0 - nextT > 0.05) onsetT = t0;   // V85S4: playback starts after silence (echo guard)
      nextT = t0 + buf.duration;
      timeline.push({ t0, t1: nextT, turn: ev.turn_id, beat: ev.beat, vols: Array.isArray(ev.volumes) ? ev.volumes : [], slice: (ev.slice_length || 20) / 1000 });
      src.onended = () => { sources.delete(src); live--; try { sg.disconnect(); } catch (_) { /* ignore */ } maybeFinish(); };
      sources.add(src); live++;
      if (stallTimer) { clearTimeout(stallTimer); stallTimer = null; }
      src.start(t0);
      st.peak = Math.round(peak * 1000) / 1000; st.gain = Math.round(g * 100) / 100; st.played++;
      if ((ev.part | 0) === 0) log(`v85s2: play turn=${String(ev.turn_id).slice(0, 8)} sentence=${key} peak=${st.peak} gain=${st.gain} master=${master.gain.value} rate=${rate} ctx=${c.state}`);
      if (!speaking) { speaking = true; post('speaking'); try { opts.onSpeaking && opts.onSpeaking(); } catch (_) { /* ignore */ } }
    }

    function audio(ev) {
      if (!ev || typeof ev.turn_id !== 'string' || dropped.has(ev.turn_id)) return;
      if (ev.turn_id !== turn) { if (turn !== null && done && live > 0) chain(ev.turn_id); else reset(ev.turn_id); if (late && late.turn === ev.turn_id) nextSeq = late.seq; late = null; }
      const seq = ev.seq | 0; if (seq < nextSeq) return;
      pending.set(seq, ev);
      while (pending.has(nextSeq)) { const e = pending.get(nextSeq); pending.delete(nextSeq); nextSeq++; try { play(e); } catch (err) { log('v85s2: play error ' + (err && err.name)); } }
      maybeFinish();
    }
    function doneEv(ev) {
      if (!ev || ev.turn_id !== turn) return;
      done = true; pending.clear(); maybeFinish();
    }
    function stop(quiet) {   // quiet: a new turn follows (POST thinking, no onIdle)
      // V85S3 quiet === 'barge': the page posts /voice/interrupt itself (core sets the state); returns the cut turn
      const cut = turn;
      if (turn !== null) dropped.add(turn);
      if (dropped.size > 32) dropped.delete(dropped.values().next().value);
      const had = turn !== null || sources.size > 0;
      reset(null);
      if (quiet === 'barge') { speaking = false; turn = null; return cut; }
      if (quiet) { if (had) post('thinking'); speaking = false; turn = null; }
      else if (had) finish(); else speaking = false;
    }
    function level() {
      if (!ctx || !timeline.length) return 0;
      const t = ctx.currentTime;
      while (timeline.length && timeline[0].t1 < t - 0.5) timeline.shift();
      for (const s of timeline) if (t >= s.t0 && t < s.t1) { const v = s.vols[Math.floor((t - s.t0) / s.slice)]; return typeof v === 'number' ? Math.max(0, Math.min(1, v)) : 0; }
      return 0;
    }
    function analyserPeak() {
      if (!analyser) return 0;
      const a = new Float32Array(analyser.fftSize); analyser.getFloatTimeDomainData(a);
      let p = 0; for (let i = 0; i < a.length; i++) { const v = Math.abs(a[i]); if (v > p) p = v; }
      if (p > st.analyserPeak) st.analyserPeak = p;
      return p;
    }
    function sinceOnset() { if (!ctx || onsetT === null) return Infinity; return (ctx.currentTime - onsetT) * 1000; }
    function stats() { return { peak: st.peak, gain: st.gain, master: master ? master.gain.value : null, ctx: ctx ? ctx.state : 'none', played: st.played, queued: live, analyserPeak: Math.round(st.analyserPeak * 1000) / 1000, speaking }; }
    return { audio, done: doneEv, stop, pause, resume, beat, level, analyserPeak, stats, sinceOnset, get paused() { return paused; }, get speaking() { return speaking; }, get turn() { return turn; } };
  }

  window.AmadeusVoice = { create };
})();
