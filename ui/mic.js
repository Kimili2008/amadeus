/* V85S3: microphone capture + VAD for core-owned voice (only used with voice.engine: core).
 *
 *   const m = AmadeusMic.create({ post, isSpeaking, onState, onUtterance, onBargeIn, log });
 *   m.start()   call ONLY from a user gesture (the mic button): getUserMedia with echoCancellation,
 *               noiseSuppression and autoGainControl on. Resolves true when the mic is open.
 *   m.stop()    close the mic (tracks stopped, the OS mic indicator goes off).
 *   m.state     'off' | 'listening' | 'hearing' | 'thinking'
 *   m.stats()   {floor, rms, utterances, barge, dropped} for diagnostics.
 *
 * VAD: energy per 20 ms frame against an adaptive noise floor. Speech starts after START_MS of loud frames within
 * a short window and ends after HANG_MS of quiet (hangover); PRE_MS of audio before the start is kept. Utterances
 * with less than MIN_SPEECH_MS of loud frames are dropped (blips, clicks). Each utterance is resampled to 16 kHz
 * mono PCM16 and posted to /voice/asr (source ui); a non-empty transcript goes to onUtterance(text), which posts
 * it to /turn like a typed message.
 *
 * Barge-in: while the voice is playing (isSpeaking()), the bar is higher (BARGE_RMS and BARGE_K x floor) and the
 * speech must last BARGE_MS before onBargeIn() fires (the page stops the player and posts /voice/interrupt). The
 * browser's echo cancellation removes most of the voice from the mic; the higher bar covers the rest. There is no
 * blind window after playback starts: echo cancellation proved sufficient in the fake-mic test (see V85S3 report).
 *
 * V85S4 echo guard: for `guardMs` (GET /voice/engine echo_guard_ms, default 400, 0 = off) after the voice starts
 * after silence (opts.sinceOnset(), the player's onset), frames never count as loud: no barge-in and no utterance
 * start from the voice's own onset, where echo cancellation has not converged yet. Only used with voice.engine
 * core. m.setGuard(ms) sets it.
 *
 * V85FIX1 (live app: barge-in never fired; utterances over the voice were all "dropped"): the barge test needed
 * BARGE_MS of *unbroken* loud frames, and the noise floor kept adapting to the echo residue while the voice played,
 * raising the bar (5 x floor). Real speech has gaps between syllables, so the run kept resetting. Now: the floor is
 * frozen while the voice plays, and barge-in fires when BARGE_LOUD_MS of the last BARGE_WIN_MS frames (the onset
 * frames included) were loud. The utterance keeps its audio from before the onset (pre-roll) and goes to ASR as a
 * normal turn. Logs `v85fix1: vad speech start ...` (level, bar) and passes {onsetMs, at} to onBargeIn so the page
 * can log the onset-to-stop latency.
 */
(() => {
  'use strict';
  const FRAME_MS = 20, PRE_MS = 300, START_MS = 100, START_WIN_MS = 200, HANG_MS = 1500, MIN_SPEECH_MS = 250, MAX_MS = 30000;
  const GUARD_MS = 400;
  const ABS_RMS = 0.010, FLOOR_K = 3.0, BARGE_RMS = 0.02, BARGE_K = 5.0, OUT_RATE = 16000;
  const BARGE_LOUD_MS = 180, BARGE_WIN_MS = 300;   // V85FIX1: loud ms within a sliding window, gaps allowed

  function int16ToB64(i16) {
    const u8 = new Uint8Array(i16.buffer, i16.byteOffset, i16.byteLength);
    let s = ''; for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000));
    return btoa(s);
  }
  function toPcm16(chunks, rate) {   // Float32Array chunks at `rate` -> Int16Array at 16 kHz (box-filter decimation)
    let n = 0; for (const c of chunks) n += c.length;
    const all = new Float32Array(n); let o = 0; for (const c of chunks) { all.set(c, o); o += c.length; }
    const ratio = rate / OUT_RATE, m = Math.floor(n / ratio), out = new Int16Array(m);
    for (let i = 0; i < m; i++) {
      const a = Math.floor(i * ratio), b = Math.max(a + 1, Math.floor((i + 1) * ratio)); let s = 0;
      for (let j = a; j < b && j < n; j++) s += all[j];
      const v = Math.max(-1, Math.min(1, s / (b - a))); out[i] = v < 0 ? v * 32768 : v * 32767;
    }
    return out;
  }

  function create(opts) {
    opts = opts || {};
    const log = msg => { try { console.log(msg); } catch (_) { /* no console */ } try { opts.log && opts.log(msg); } catch (_) { /* ignore */ } };
    const speakingNow = () => { try { return !!(opts.isSpeaking && opts.isSpeaking()); } catch (_) { return false; } };
    const sinceOnset = () => { try { return opts.sinceOnset ? Number(opts.sinceOnset()) : Infinity; } catch (_) { return Infinity; } };
    let guardMs = GUARD_MS, guarding = false;
    let stream = null, ctx = null, src = null, proc = null, sink = null, rate = 48000, state = 'off', opening = false;
    let floor = 0.004, lastRms = 0, frameLen = 960, carry = new Float32Array(0);
    let pre = [], preLen = 0, utter = null, recent = [], gen = 0, fno = 0;
    let vpk = 0, vbar = 0, vloud = 0, vframes = 0, wasSp = false;   // V85FIX1: mic level while the voice plays
    const st = { utterances: 0, barge: 0, dropped: 0, uploads: 0, guarded: 0 };

    let watchdog = null;
    function setState(s) {
      if (s === state) return; state = s;
      if (watchdog) { clearTimeout(watchdog); watchdog = null; }
      if (s === 'thinking') watchdog = setTimeout(() => { watchdog = null; if (state === 'thinking' && !speakingNow()) listening(); }, 45000);
      try { opts.onState && opts.onState(s); } catch (_) { /* ignore */ }
    }

    function frame(f) {   // one 20 ms frame
      let e = 0; for (let i = 0; i < f.length; i++) e += f[i] * f[i];
      const rms = Math.sqrt(e / f.length); lastRms = rms;
      const sp = speakingNow();
      const bar = sp ? Math.max(BARGE_RMS, floor * BARGE_K) : Math.max(ABS_RMS, floor * FLOOR_K);
      const guard = guardMs > 0 && sinceOnset() < guardMs;   // V85S4: the voice's own onset is never speech
      if (guard !== guarding) { guarding = guard; if (guard) log(`v85s4: echo guard ${guardMs} ms (voice onset)`); }
      if (guard && rms > bar) st.guarded++;
      const loud = !guard && rms > bar;
      fno++;
      if (sp && state !== 'off') { vframes++; if (rms > vpk) { vpk = rms; vbar = bar; } if (loud) vloud++; }
      if (wasSp && !sp && vframes) {   // one line per playback: did anything reach the barge bar?
        log(`v85fix1: mic during voice peak rms=${vpk.toFixed(3)} bar=${vbar.toFixed(3)} floor=${floor.toFixed(4)} loud=${vloud * FRAME_MS} ms of ${vframes * FRAME_MS} ms`);
        vpk = vbar = vloud = vframes = 0;
      }
      wasSp = sp;
      // adapt only in quiet, and never while the voice plays (V85FIX1: echo residue raised the barge bar)
      if (!utter && !loud && !guard && !sp) floor += (Math.min(rms, 0.05) - floor) * 0.05;
      if (state === 'off' || state === 'thinking') { keepPre(f); return; }
      if (!utter) {
        keepPre(f); recent.push(loud); if (recent.length > START_WIN_MS / FRAME_MS) recent.shift();
        if (recent.filter(Boolean).length * FRAME_MS >= START_MS) {
          const first = recent.indexOf(true), onsetF = fno - (recent.length - first) + 1;
          utter = { chunks: pre.slice(), loudMs: 0, quietMs: 0, ms: preLen * 1000 / rate, barged: false, duringVoice: sp,
                    win: recent.slice(first), onsetF };   // the onset frames count toward the barge window
          pre = []; preLen = 0; recent = [];
          log(`v85fix1: vad speech start rms=${rms.toFixed(3)} bar=${bar.toFixed(3)} floor=${floor.toFixed(4)} speaking=${sp}`);
          setState('hearing');
          if (sp) checkBarge(rms, bar);
        }
        return;
      }
      utter.chunks.push(f); utter.ms += FRAME_MS;
      if (loud) { utter.loudMs += FRAME_MS; utter.quietMs = 0; } else utter.quietMs += FRAME_MS;
      utter.win.push(loud); if (utter.win.length > BARGE_WIN_MS / FRAME_MS) utter.win.shift();
      if (sp) checkBarge(rms, bar);
      if (utter.quietMs >= HANG_MS || utter.ms >= MAX_MS) end();
    }
    function checkBarge(rms, bar) {   // V85FIX1: enough loud frames in the sliding window -> barge-in
      if (!utter || utter.barged) return;
      const loudMs = utter.win.filter(Boolean).length * FRAME_MS;
      if (loudMs < BARGE_LOUD_MS) return;
      utter.barged = true; st.barge++;
      const onsetMs = (fno - utter.onsetF + 1) * FRAME_MS;
      log(`v85s3: barge-in after ${onsetMs} ms (loud ${loudMs} ms, rms=${rms.toFixed(3)} bar=${bar.toFixed(3)} floor=${floor.toFixed(4)})`);
      const now = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
      try { opts.onBargeIn && opts.onBargeIn({ onsetMs, at: now }); } catch (_) { /* ignore */ }
    }
    function keepPre(f) { pre.push(f); preLen += f.length; while (preLen > rate * PRE_MS / 1000 && pre.length > 1) preLen -= pre.shift().length; }

    function end() {
      const u = utter; utter = null;
      // speech during the voice that never reached the barge bar: echo or a blip, never a turn
      if (u.loudMs < MIN_SPEECH_MS || (u.duringVoice && !u.barged && speakingNow())) {
        st.dropped++; log(`v85s3: utterance dropped (${u.loudMs} ms loud)`); setState('listening'); return;
      }
      st.utterances++; setState('thinking');
      try { opts.post('/voice/state', { state: 'thinking', source: 'ui' }); } catch (_) { /* ignore */ }
      const pcm = toPcm16(u.chunks, rate), my = ++gen;
      log(`v85s3: utterance ${Math.round(u.ms)} ms -> upload ${pcm.length} samples`);
      st.uploads++;
      Promise.resolve(opts.post('/voice/asr', { audio: int16ToB64(pcm), format: 'pcm16', sample_rate: OUT_RATE, source: 'ui' }))
        .then(r => {
          if (my !== gen || state === 'off') return;
          const b = (r && r.body) || {}, text = typeof b.text === 'string' ? b.text.trim() : '';
          log(`v85s3: asr ${r && r.status} ${text ? 'text' : 'empty' + (b.dropped ? ' (' + b.dropped + ')' : '')}`);
          if (!text) { listening(); return; }
          try { opts.onUtterance && opts.onUtterance(text); } catch (_) { /* ignore */ }
        })
        .catch(() => { if (my === gen && state !== 'off') { log('v85s3: asr upload failed'); listening(); } });
    }
    function listening() { if (!stream) return; setState('listening'); try { opts.post('/voice/state', { state: 'listening', source: 'ui' }); } catch (_) { /* ignore */ } }

    function onAudio(e) {
      const inp = e.inputBuffer.getChannelData(0);
      let buf = inp;
      if (carry.length) { buf = new Float32Array(carry.length + inp.length); buf.set(carry); buf.set(inp, carry.length); }
      let i = 0; for (; i + frameLen <= buf.length; i += frameLen) frame(buf.slice(i, i + frameLen));
      carry = buf.slice(i);
    }

    async function start() {
      if (stream || opening) return !!stream;
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { log('v85s3: no getUserMedia here'); return false; }
      opening = true;
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
        const AC = window.AudioContext || window.webkitAudioContext;
        ctx = new AC(); if (ctx.state === 'suspended') await ctx.resume().catch(() => {});
        rate = ctx.sampleRate; frameLen = Math.round(rate * FRAME_MS / 1000);
        src = ctx.createMediaStreamSource(stream);
        proc = ctx.createScriptProcessor(2048, 1, 1); proc.onaudioprocess = onAudio;
        sink = ctx.createGain(); sink.gain.value = 0;   // keep the processor pulled, never audible
        src.connect(proc); proc.connect(sink); sink.connect(ctx.destination);
        const set = (stream.getAudioTracks()[0] || { getSettings: () => ({}) }).getSettings();
        log(`v85s3: mic open rate=${rate} aec=${set.echoCancellation} ns=${set.noiseSuppression} agc=${set.autoGainControl}`);
        listening();
        return true;
      } catch (err) {
        log('v85s3: mic denied or failed ' + (err && err.name)); stop(); return false;
      } finally { opening = false; }
    }
    function stop() {
      gen++; utter = null; pre = []; preLen = 0; recent = []; carry = new Float32Array(0); fno = 0;
      try { proc && (proc.onaudioprocess = null); src && src.disconnect(); proc && proc.disconnect(); sink && sink.disconnect(); } catch (_) { /* ignore */ }
      if (stream) for (const t of stream.getTracks()) { try { t.stop(); } catch (_) { /* ignore */ } }
      if (ctx) ctx.close().catch(() => {});
      stream = ctx = src = proc = sink = null;
      const was = state !== 'off'; setState('off');
      if (was) { try { opts.post('/voice/state', { state: 'idle', source: 'ui' }); } catch (_) { /* ignore */ } }
    }
    // the voice started (local only: core says speaking) or ended / failed (post: core says listening)
    function resume(post) { if (!stream) return; if (post) listening(); else setState('listening'); }
    function stats() { return { state, floor: Math.round(floor * 10000) / 10000, rms: Math.round(lastRms * 10000) / 10000, ...st }; }
    function setGuard(ms) { const n = Number(ms); if (Number.isFinite(n) && n >= 0) guardMs = Math.min(2000, n); }
    return { start, stop, resume, stats, setGuard, get guardMs() { return guardMs; }, get state() { return state; }, get on() { return state !== 'off'; } };
  }

  window.AmadeusMic = { create };
})();
