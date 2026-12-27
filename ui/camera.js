/* The computer's camera: on or off, and the picture of this moment. While it is on, app.js sends that picture along with the
 * user's words (POST /turn `picture`). Nothing is recorded; the page keeps no picture.
 *
 *   const c = AnagnoCamera.create({ onChange: () => {} })
 *   c.toggle(), c.stop()   toggle() only from a click
 *   c.state   off | starting | on | denied | missing      c.on, c.stream
 *   c.frame() -> base64 JPEG, or null
 */
(() => {
  'use strict';
  const LONGEST = 960, QUALITY = 0.8, HAVE_FRAME = 2;
  function create(o) {
    let state = 'off', stream = null, video = null, n = 0;
    const set = s => { if (state !== s) { state = s; if (o.onChange) o.onChange(s); } };
    function release() { n++; if (stream) for (const t of stream.getTracks()) { t.onended = null; t.stop(); } stream = null; if (video) video.srcObject = null; video = null; }
    function stop() { release(); set('off'); }
    async function start() {
      const media = navigator.mediaDevices; release(); const mine = n;
      if (!media || !media.getUserMedia) { set('missing'); return; }
      set('starting');
      try {
        const s = await media.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false });
        if (mine !== n) { for (const t of s.getTracks()) t.stop(); return; }   // switched off while it was starting
        stream = s; for (const t of s.getTracks()) t.onended = stop;   // unplugged, or taken back in the system settings
        const v = video = document.createElement('video'); v.muted = v.playsInline = true; v.srcObject = s; await v.play(); if (mine === n) set('on');
      } catch (e) { if (mine !== n) return; release(); set(e && (e.name === 'NotAllowedError' || e.name === 'SecurityError') ? 'denied' : 'missing'); }
    }
    function frame() {
      if (state !== 'on' || !video || video.readyState < HAVE_FRAME || !video.videoWidth) return null;
      const w = video.videoWidth, h = video.videoHeight, k = Math.min(1, LONGEST / Math.max(w, h)), c = document.createElement('canvas');
      c.width = Math.round(w * k); c.height = Math.round(h * k); c.getContext('2d').drawImage(video, 0, 0, c.width, c.height);
      return c.toDataURL('image/jpeg', QUALITY).split(',')[1] || null;
    }
    return { get state() { return state; }, get on() { return state === 'on'; }, get stream() { return stream; }, frame, stop, toggle: () => (state === 'on' || state === 'starting' ? stop() : start()) };
  }
  window.AnagnoCamera = { create };
})();
