/* Amadeus compact orb, style B "Stipple Glass" (spec A.2). Dependency-free.
 *
 *   const orb = Orb.mount(container, {size:104, onMic, onCam, onExpand, onShot});
 *   orb.setState({mode:'idle'|'thinking'|'speaking', look:{x,y} (-1..1), blink:0..1, level:0..1, t, scale});
 *   orb.setControls({show, mic, cam, shot});   // shot = the screenshot button's label, '' = no such button
 *
 * Colours come from theme variables through CSS classes, so a plugin switch restyles the orb live.
 * "Warm Stone": the sphere is frosted stone glass (--orb-glass); the stipple dots and the ring are --orb-dot (darkest), --orb-mid
 * and --orb-edge (lightest); --orb-rim, the darkest tone, draws the rim and the glass edge. A theme can set glass, dot and edge
 * (core/plugins/theme.py); the values here are the same defaults. When dot or edge is not the default, mid becomes a mix of
 * the two and the rim follows --orb-edge. Eyes are --orb-eye, apart from the shadow's ink.
 */
(function () {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  const CX = 60, CY = 60, R = 44, VIEW = 120;

  const svgIcon = body => `<svg viewBox="0 0 24 24" width="100%" height="100%" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
  const icons = {
    mic: svgIcon('<rect x="9" y="3.25" width="6" height="11" rx="3"/><path d="M5.75 11.25a6.25 6.25 0 0 0 12.5 0"/><path d="M12 17.5v3"/>'),
    micOff: svgIcon('<path d="M15 9.5V6.25a3 3 0 0 0-5.6-1.5"/><path d="M9 9v2.25a3 3 0 0 0 4.9 2.3"/><path d="M5.75 11.25a6.25 6.25 0 0 0 10.4 4.7"/><path d="M18.25 11.25c0 .9-.2 1.8-.55 2.6"/><path d="M12 17.5v3"/><path d="M4 4l16 16"/>'),
    camera: svgIcon('<rect x="3.25" y="7" width="12.5" height="10" rx="2.5"/><path d="M15.75 10.5l5-2.75v8.5l-5-2.75"/>'),
    cameraOff: svgIcon('<path d="M9.5 7h3.75a2.5 2.5 0 0 1 2.5 2.5v3.75"/><path d="M15.75 15.5a2.5 2.5 0 0 1-2.5 1.5H5.75a2.5 2.5 0 0 1-2.5-2.5v-5A2.5 2.5 0 0 1 5.5 7"/><path d="M15.75 10.5l5-2.75v8.5l-2.4-1.3"/><path d="M4 4l16 16"/>'),
    collapse: svgIcon('<path d="M19.5 4.5L14 10"/><path d="M14 5.5V10h4.5"/><path d="M4.5 19.5L10 14"/><path d="M10 18.5V14H5.5"/>'),
    region: svgIcon('<path d="M4.5 9V4.5H9"/><path d="M15 4.5h4.5V9"/><path d="M19.5 15v4.5H15"/><path d="M9 19.5H4.5V15"/>'),
    expand: svgIcon('<path d="M14 4.5h5.5V10"/><path d="M19.5 4.5L13.5 10.5"/><path d="M10 19.5H4.5V14"/><path d="M4.5 19.5l6-6"/>'),
    swatch: svgIcon('<circle cx="12" cy="12" r="7.25"/><path d="M12 4.75v14.5" /><path d="M12 4.75a7.25 7.25 0 0 1 0 14.5z" fill="currentColor" stroke="none"/>')
  };

  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const f = n => (Math.round(n * 100) / 100);
  function el(tag, attrs, parent) {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function set(e, attrs) { for (const k in attrs) e.setAttribute(k, attrs[k]); }
  function norm(s) {
    s = s || {};
    const look = s.look || {}, mode = s.mode || 'idle';
    return {
      lx: clamp(+look.x || 0, -1, 1), ly: clamp(+look.y || 0, -1, 1),
      blink: clamp(+s.blink || 0, 0, 1),
      level: mode === 'speaking' ? clamp(s.level == null ? 0.5 : +s.level, 0, 1) : 0,
      sp: mode === 'speaking' ? 1 : 0, th: mode === 'thinking' ? 1 : 0,
      t: s.t == null ? performance.now() / 1000 : +s.t,
      scale: s.scale == null ? null : +s.scale
    };
  }
  const scaleOf = s => s.scale != null ? s.scale : (s.sp ? 1.04 + 0.035 * s.level : 1);
  const scaleT = k => `translate(${CX} ${CY}) scale(${f(k * 1000) / 1000}) translate(${-CX} ${-CY})`;

  function build(svg, id) {
    const d = el('defs', {}, svg);
    d.innerHTML = `<filter id="b-blur-${id}" x="-50%" y="-200%" width="200%" height="500%"><feGaussianBlur stdDeviation="2.6"/></filter>` +
      `<radialGradient id="b-glass-${id}" cx="42%" cy="36%" r="64%">` +
      `<stop offset="0" class="gs" stop-opacity=".35"/><stop offset=".6" class="gs" stop-opacity=".35"/>` +
      `<stop offset=".84" class="gs" stop-opacity=".34"/><stop offset="1" class="ge" stop-opacity=".35"/></radialGradient>`;
    const shadow = el('ellipse', { class: 'ink', cx: CX, cy: 108, rx: 24, ry: 2.8, opacity: .07, filter: `url(#b-blur-${id})` }, svg);
    const g = el('g', {}, svg);
    const ringBack = el('g', { class: 'dotc' }, g);
    el('circle', { class: 'glass', cx: CX, cy: CY, r: R, fill: `url(#b-glass-${id})` }, g);
    el('circle', { class: 'edge', cx: CX, cy: CY, r: R + .3, fill: 'none', 'stroke-width': 1.1, 'stroke-opacity': .42 }, g);
    el('circle', { class: 'rim', cx: CX, cy: CY, r: R - .6, fill: 'none', 'stroke-width': .8, 'stroke-opacity': .2 }, g);
    const sphere = el('g', { class: 'dotc' }, g);
    const N = 360, pts = [], dots = [], ga = Math.PI * (3 - Math.sqrt(5));
    for (let i = 0; i < N; i++) {
      const y = 1 - 2 * (i + .5) / N, r = Math.sqrt(1 - y * y), a = i * ga;
      pts.push([Math.cos(a) * r, y, Math.sin(a) * r]);
      dots.push(el('circle', { class: 'd' + i % 3 }, sphere));
    }
    const eyesG = el('g', { class: 'eyes' }, g);
    const eyes = [el('rect', {}, eyesG), el('rect', {}, eyesG)];
    const ringFront = el('g', { class: 'dotc' }, g);
    const M = 60, RR = 55, TILT = -14 * Math.PI / 180, RINC = Math.acos(13 / RR);
    const ring = [];
    for (let i = 0; i < M; i++) ring.push(el('circle', { class: 'd' + i % 3 }));
    return function update(s) {
      set(g, { transform: scaleT(scaleOf(s)) });
      set(shadow, { opacity: .07 - .01 * s.sp });
      const yaw = s.lx * .45 + s.t * .06, pitch = -s.ly * .3;
      const cy_ = Math.cos(yaw), sy = Math.sin(yaw), cp = Math.cos(pitch), spn = Math.sin(pitch);
      for (let i = 0; i < N; i++) {
        const [x, y, z] = pts[i];
        const x1 = x * cy_ + z * sy, z1 = -x * sy + z * cy_;
        const y1 = y * cp - z1 * spn, z2 = y * spn + z1 * cp;
        const rim = 1 - Math.abs(z2), front = z2 > 0;
        const op = front ? .42 + .52 * Math.pow(rim, 1.4) : .14 + .24 * Math.pow(rim, 2);
        set(dots[i], { cx: f(CX + x1 * (R - 1.2)), cy: f(CY + y1 * (R - 1.2)), r: f(front ? .85 + .4 * rim : .6), opacity: f(op) });
      }
      const ph = s.t * (s.sp ? .9 : .25);
      for (let i = 0; i < M; i++) {
        const a = i / M * Math.PI * 2 + ph;
        const x = Math.cos(a) * RR, zr = Math.sin(a) * RR;
        const y = zr * Math.cos(RINC), z = zr * Math.sin(RINC);
        const xr = x * Math.cos(TILT) - y * Math.sin(TILT), yr = x * Math.sin(TILT) + y * Math.cos(TILT);
        const behind = z < 0 && Math.hypot(xr, yr) < R + 1;
        const wave = s.sp ? Math.pow(.5 + .5 * Math.cos(i / M * Math.PI * 6 - s.t * 5), 3) * s.level : 0;
        const c = ring[i];
        const host = behind ? ringBack : ringFront;
        if (c.parentNode !== host) host.appendChild(c);
        set(c, { cx: f(CX + xr), cy: f(CY + yr), r: f(.95 + .3 * (z / RR + 1) / 2 + .7 * wave), opacity: f(Math.min(1, (behind ? .3 : .72 + .2 * (z / RR)) + .3 * wave)) });
      }
      const open = 1 - s.blink;
      eyes.forEach((e, i) => {
        const sx = i ? 1 : -1;
        const ex = CX + sx * 10 + s.lx * 7, ey = 58 + s.ly * 5 - 3.5 * s.th;
        let w = 6.6, h = 6.6;
        if (s.th) { w = 7.4; h = 2.6; }
        if (s.sp) { h = 6.6 + 1.2 * s.level; }
        h = Math.max(1.3, h * open);
        set(e, { x: f(ex - w / 2), y: f(ey - h / 2), width: f(w), height: f(h), rx: f(Math.min(w, h) / 2) });
      });
    };
  }

  const CSS = `
.orbw{position:relative;display:inline-block;user-select:none;-webkit-user-select:none}
/* stroke:none: the page draws every svg's outlines in ink, 1.5 wide, which buried each dot in grey-black */
.orbw>svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible;stroke:none}
/* registered as colours, so the query below compares colours, not spelling (#575149 = rgb(87,81,73)) */
@property --orb-dot{syntax:"<color>";inherits:true;initial-value:#575149}
@property --orb-edge{syntax:"<color>";inherits:true;initial-value:#A7A096}
.orbw{--orb-mid:#7D766D;--orb-rim:#575149;--orb-eye:#2B2925}
/* a theme with its own dot or edge colour: the other tones follow it */
@container not style((--orb-dot:#575149) and (--orb-edge:#A7A096)){
.orbw{--orb-mid:color-mix(in srgb,var(--orb-dot) 75%,var(--orb-edge));--orb-rim:var(--orb-edge)}}
.orbw .ink{fill:#2B2925}.orbw .eyes{fill:var(--orb-eye)}
.orbw .gs{stop-color:var(--orb-glass,#E6E1D8)}.orbw .ge{stop-color:var(--orb-rim)}
.orbw .rim{stroke:var(--orb-glass,#E6E1D8)}.orbw .edge{stroke:var(--orb-rim)}
.orbw .dotc{fill:var(--orb-dot,#575149)}.orbw .d1{fill:var(--orb-mid)}.orbw .d2{fill:var(--orb-edge,#A7A096)}
.orbw .ob{all:unset;box-sizing:border-box;position:absolute;border-radius:50%;background:var(--bg);color:var(--text);cursor:pointer;
  box-shadow:0 1px 3px color-mix(in srgb,var(--text) 14%,transparent);display:flex;align-items:center;justify-content:center;
  opacity:0;transform:scale(.86);transition:opacity .18s ease,transform .18s ease;pointer-events:none}
.orbw .ob::after{content:"";position:absolute;inset:-6px;border-radius:50%}
.orbw .ob>*{pointer-events:none}
.orbw.ctl .ob{opacity:1;transform:none;pointer-events:auto}
.orbw .ob .ic{width:56%;height:56%;display:block;flex:none;margin:0;line-height:0}
.orbw .ob .ic>svg{display:block;width:100%;height:100%}
.orbw .ob.x .ic{width:52%;height:52%}
.orbw .ob.x{color:var(--text-dim)}
.orbw .ob.off{color:var(--text-faint)}
.orbw .ob .dot{position:absolute;right:10%;top:10%;width:18%;height:18%;border-radius:50%;background:var(--accent);display:none}
.orbw .ob.cam.on .dot{display:block}
.orbw .ob:hover{background:var(--surface)}`;
  function injectCSS() {
    if (document.getElementById('orb-css')) return;
    const st = document.createElement('style'); st.id = 'orb-css'; st.textContent = CSS;
    document.head.appendChild(st);
  }

  let uid = 0;
  function mount(container, opts) {
    opts = opts || {};
    injectCSS();
    const D = opts.size || 104, W = Math.round(D * VIEW / (2 * R));
    const wrap = document.createElement('div');
    wrap.className = 'orbw';
    wrap.style.width = wrap.style.height = W + 'px';
    const svg = el('svg', { viewBox: `0 0 ${VIEW} ${VIEW}`, 'aria-hidden': 'true' });
    wrap.appendChild(svg);
    const update = build(svg, ++uid);
    const c = W / 2, r = D / 2, b = Math.round(D * .25), e = Math.round(D * .19);
    const mk = (cls, ang, dist, sz) => {
      const btn = document.createElement('button');
      btn.className = 'ob ' + cls; btn.type = 'button';
      btn.style.width = btn.style.height = sz + 'px';
      const a = ang * Math.PI / 180;
      btn.style.left = (c + Math.sin(a) * dist - sz / 2) + 'px';
      btn.style.top = (c - Math.cos(a) * dist - sz / 2) + 'px';
      btn.innerHTML = '<span class="ic"></span><i class="dot"></i>';
      wrap.appendChild(btn);
      return btn;
    };
    const bMic = mk('mic', 222, r + D * .05, b), bCam = mk('cam', 138, r + D * .05, b), bExp = mk('x', 45, r * .98, e);
    bExp.querySelector('.ic').innerHTML = icons.expand;
    bMic.setAttribute('aria-label', 'Microphone'); bCam.setAttribute('aria-label', 'Camera'); bExp.setAttribute('aria-label', 'Expand');
    bExp.title = 'Expand';
    const bShot = mk('x shot', 315, r * .98, e);   // the expand button's mirror image, top left
    bShot.querySelector('.ic').innerHTML = icons.region;
    let ctl = { show: false, mic: false, cam: false, shot: '' }, st = norm({});
    function setControls(next) {
      ctl = Object.assign({}, ctl, next || {});
      wrap.classList.toggle('ctl', !!ctl.show);
      bMic.querySelector('.ic').innerHTML = ctl.mic ? icons.mic : icons.micOff;
      bMic.classList.toggle('off', !ctl.mic); bMic.title = ctl.mic ? 'Mute' : 'Unmute';
      bCam.querySelector('.ic').innerHTML = ctl.cam ? icons.camera : icons.cameraOff;
      bCam.classList.toggle('off', !ctl.cam); bCam.classList.toggle('on', !!ctl.cam); bCam.title = ctl.cam ? 'Camera off' : 'Camera on';
      bShot.style.display = ctl.shot ? '' : 'none'; bShot.title = ctl.shot || ''; bShot.setAttribute('aria-label', ctl.shot || '');
      bMic.setAttribute('aria-pressed', !!ctl.mic); bCam.setAttribute('aria-pressed', !!ctl.cam);
    }
    function setState(s) { st = norm(s); update(st); }
    bMic.addEventListener('click', ev => { ev.stopPropagation(); setControls({ mic: !ctl.mic }); opts.onMic && opts.onMic(ctl.mic); });
    bCam.addEventListener('click', ev => { ev.stopPropagation(); setControls({ cam: !ctl.cam }); opts.onCam && opts.onCam(ctl.cam); });
    bExp.addEventListener('click', ev => { ev.stopPropagation(); opts.onExpand && opts.onExpand(); });
    bShot.addEventListener('click', ev => { ev.stopPropagation(); opts.onShot && opts.onShot(); });
    container.appendChild(wrap);
    setControls({}); setState({});
    return { el: wrap, setState, setControls, get controls() { return Object.assign({}, ctl); }, destroy() { wrap.remove(); } };
  }

  window.Orb = { icons, mount };
})();
