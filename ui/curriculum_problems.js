/* Curriculum: the real problems of a topic, the preview of a PDF with its crop box (crop_select.js), and the Answer library.
 * Part of curriculum.js, which gives it its helpers. The API is core/curriculum/problem_routes.py. An answer is not in the page
 * until it is revealed: the list says only that there is one.
 * The preview is drawn by PDF.js (pdfjs/), which loads with the first preview. If it cannot load or read a PDF, the core draws the pages.
 */
(() => {
  'use strict';
  const WIDTH = 850, ZOOMS = [1, 1.5, 2, 3], LONGEST = 2600;   // CSS pixels of a page at zoom 1; zoom steps; pixels of a saved crop
  const PAPER = 920;   // CSS pixels of the width of a page whose pieces stand in the text: 10 point type is about as large as the text here
  const DRAWN = 1700, BIG = 3200, AREA = 24e6;   // pixels: the core's normal page width; the width a crop is cut from; the most of one canvas

  // ---- PDF.js -----------------------------------------------------------------------------------------------------------
  let lib = null, worker = null;   // both stay for the next preview
  const pdfjs = () => (lib ||= import('./pdfjs/pdf.mjs').then(m => { m.GlobalWorkerOptions.workerSrc = new URL('pdfjs/pdf.worker.mjs', document.baseURI).href; return m; }).catch(x => { lib = null; throw x; }));
  async function parse(href) {   // -> { page(number, width in pixels) -> a canvas, close() }
    const [m, data] = await Promise.all([pdfjs(), fetch(href).then(r => { if (!r.ok) throw new Error('No PDF.'); return r.arrayBuffer(); })]);
    worker ||= new m.PDFWorker({ verbosity: 0 });
    const task = m.getDocument({ data, worker, verbosity: 0, isEvalSupported: false }), close = () => { task.destroy().catch(() => {}); };   // no eval: the page policy forbids it
    try {
      const doc = await task.promise;
      return { close, async page(n, px) {
        const p = await doc.getPage(n), one = p.getViewport({ scale: 1 }), viewport = p.getViewport({ scale: Math.min(px / one.width, Math.sqrt(AREA / (one.width * one.height))) }), c = document.createElement('canvas');
        c.width = Math.round(viewport.width); c.height = Math.round(viewport.height); await p.render({ canvasContext: c.getContext('2d'), viewport }).promise; return c;
      } };
    } catch (x) { close(); worker.destroy(); worker = null; throw x; }
  }

  function sourceOf(p) {   // "problem 3, p. 2"
    return [p.problem_no && `problem ${p.problem_no}`, p.page && `p. ${p.page}`].filter(Boolean).join(', ');
  }
  function doubt(p) {   // what the core could not confirm about a problem the user added
    if (p.verified) return '';
    return p.verification_status === 'unavailable' ? 'The page could not be read, so this was not checked.' : p.problem_no ? `Problem ${p.problem_no} was not found there.` : 'Without a problem number this was not checked.';
  }
  const PART = /^(?:\(?(?:\d{1,2}|[a-z]|[ivx]{2,4})\)|\d{1,2}\.|[•–])\s/;   // "1) ", "(b) ", "2. ": a part of a problem has its own line
  function said(p) {   // the words of a problem; the other line breaks are those of the page it was read from
    if (p.statement) return p.statement.split('\n').map(x => x.trim()).filter(Boolean).reduce((all, x) => all + (all && (PART.test(x) ? '\n' : ' ')) + x, '');
    return p.excerpt ? p.excerpt.replace(/([^.?!…])$/, '$1 …') : '';   // saved before statements were kept
  }
  const lines = t => (t.problems || []).map((p, i) => `${i + 1}. ${p.title} (${[p.source_title, sourceOf(p)].filter(Boolean).join(', ')})${p.excerpt ? `: ${p.excerpt}` : ''}`);

  function searched(t) {   // what the last search for problems came to; '' = there is nothing to say
    if (t.problems_status !== 'none') return '';
    const s = t.problems_search || {}, n = (k, one) => `${k} ${one}${k === 1 ? '' : 's'}`, read = `Read ${n(s.sources_read, 'source')}; `;
    return { no_sources: 'No readable problem sources found.', none_suitable: read + 'none had a suitable problem.', failed_verification: read + n(s.rejected, 'candidate') + ' failed verification.' }[s.outcome] || 'The search did not work. Try again.';
  }

  function create(o) {   // o: mk, btn, cross, dialog, call, url, safeUrl, refresh, redraw, exercise, md, doc(), passed(t), panel(fn)
    const { mk, btn, cross, call, url } = o, open = new Set(), closed = new Set(), read = new Map(), full = new Set();   // read: answers that were revealed, id -> content; full: problems shown to their end
    let form = null;   // the open "Add problem" {doc, id, el}
    const answers = () => o.doc().answers || [], asset = name => url(o.doc().id, 'assets', name);
    const busy = (b, work, say) => { b.disabled = true; return work().catch(x => say(x instanceof TypeError ? 'Not saved. Is the core running?' : x.message)).finally(() => { b.disabled = false; }); };
    const input = (hint, max, cls) => { const i = mk('input', cls); i.type = 'text'; i.placeholder = hint; i.setAttribute('aria-label', hint); i.maxLength = max; i.spellcheck = false; return i; };
    const whole = v => (/^\d+$/.test(v.trim()) ? Number(v) : undefined);

    // ---- an answer, only after "Reveal" ------------------------------------------------------------------------------
    const shown = (id, passed) => (passed ? !closed.has(id) : open.has(id));
    const flip = (id, passed) => { const on = !shown(id, passed); (on ? open : closed).add(id); (on ? closed : open).delete(id); };
    function foundAt(from) {   // the page that the text of an answer is from
      const says = mk('p', 'cu-ps', 'Answer found online'), href = o.safeUrl(from); if (!href) return says;
      const a = mk('a', '', new URL(href).hostname.replace(/^www\./, '')); a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer'; says.append(', ', a); return says;
    }
    function content(id) {
      const el = mk('div', 'cu-av'), fill = a => { if (a.image) { const i = mk('img'); i.src = asset(a.image); i.alt = a.title; el.append(i); } if (a.origin === 'web') el.append(foundAt(a.url)); if (a.origin === 'ai' || a.md) { const d = mk('div'); o.md(d, a.note); if (a.origin === 'ai') el.append(mk('p', 'cu-ps', a.online === 'none' ? 'No answer found online; written by AI.' : 'AI-written answer')); el.append(d); } else if (a.note) { const p = mk('p'); o.exercise(p, a.note); el.append(p); } };
      if (read.has(id)) fill(read.get(id)); else call('GET', url(o.doc().id, 'answers', id)).then(d => { read.set(id, d.answer); fill(d.answer); }).catch(() => el.append(mk('p', 'cu-e', 'The answer could not be loaded.')));
      return el;
    }

    // ---- the problems of a topic: cards beside the map, a sheet on their own page ----------------------------------------
    const remove = (t, p, ...rest) => call('DELETE', url(o.doc().id, 'topics', t.id, 'problems', p.id, ...rest)).then(o.refresh).catch(() => {});
    function words(el, p) {   // line by line; a "B2" from a page may be a square, so without such a sign it stays as it is
      said(p).split('\n').forEach((x, i) => { const row = mk('span'); el.append(i ? '\n' : '', row); if (/[\^_$\\]/.test(x)) o.exercise(row, x); else row.append(x); });
      return el;
    }
    function cropped(t, p) {
      const box = mk('div', 'cu-pc'), i = mk('img'); i.src = asset(p.crop_path); i.alt = p.title;
      box.append(i, cross('Remove the crop', () => { copied.delete(p.id); remove(t, p, 'crop'); })); return box;
    }
    /* A problem from a PDF is shown as it is printed: the core finds its place on the first look, and the whole page stands for it when that is
       not sure. The text a program took out of the PDF is broken in code and formulas, so it is only used when there is no PDF. */
    const looked = new Map(), copied = new Map(), copying = new Map(), asText = new Set(), pics = new Map();   // by problem: {shown, regions, official}; its text; true while that is read, false when it failed; pics: drawn once, so that a new drawing of the page does not load them again
    const printed = p => p.kind !== 'web' && !!p.page, textOf = p => p.statement_md || copied.get(p.id) || '';
    function pieces(t, p, which, regions, alt, failed) {
      const key = [o.doc().id, p.id, which, JSON.stringify(regions)].join(' ');
      if (!pics.has(key)) {
        const box = mk('div', 'cu-pg' + (regions.length ? '' : ' whole')); pics.set(key, box);
        (regions.length ? regions : [{ w: 1 }]).forEach((r, n) => { const i = mk('img'); i.alt = alt; i.style.width = Math.round(r.w * PAPER) + 'px'; if (failed) i.addEventListener('error', () => { pics.delete(key); failed(); }); i.src = url(o.doc().id, 'topics', t.id, 'problems', p.id, which, String(n)); box.append(i); });
      }
      return pics.get(key);
    }
    function look(t, p) {   // -> what is known of its place, or null while the core looks
      if (looked.has(p.id)) return looked.get(p.id);
      looked.set(p.id, null);
      call('POST', url(o.doc().id, 'topics', t.id, 'problems', p.id, 'view')).then(d => { looked.set(p.id, d); }, () => { looked.set(p.id, { shown: 'text' }); }).finally(o.redraw);
      return null;
    }
    function statement(t, p, li) {
      const md = asText.has(p.id) && textOf(p); if (md) { const d = mk('div', 'cu-xt'); o.md(d, md); li.append(d); return; }
      if (p.crop_path) li.append(cropped(t, p));
      else {
        const at = printed(p) ? look(t, p) : { shown: 'text' };
        if (!at) { const s = mk('p', 'cu-hint cu-wr', 'Opening the PDF...'); s.setAttribute('role', 'status'); li.append(s); }
        else if (at.shown !== 'text') li.append(pieces(t, p, 'image', at.regions || [], `${p.title}, as printed`, () => { looked.set(p.id, { shown: 'text' }); o.redraw(); }));
        else if (said(p)) li.append(words(mk('p', 'cu-xs'), p));
      }
      if (!asText.has(p.id)) return; const busy = copying.get(p.id);
      if (busy) { const s = mk('p', 'cu-hint cu-wr', 'Reading the text...'); s.setAttribute('role', 'status'); li.append(s); }
      else if (busy === false) li.append(retry('The text could not be read. ', () => copy(t, p)));
    }
    function retry(says, again) { const e = mk('p', 'cu-e cu-wr', says); e.setAttribute('role', 'alert'); e.append(btn('b util', 'Try again', () => { again(); o.redraw(); })); return e; }
    function copy(t, p) {
      if (textOf(p) || copying.get(p.id)) return; copying.set(p.id, true);
      call('POST', url(o.doc().id, 'topics', t.id, 'problems', p.id, 'text')).then(d => { copied.set(p.id, d.statement_md); copying.delete(p.id); }).catch(() => { copying.set(p.id, false); return o.refresh(); }).finally(o.redraw);
    }
    function toggle(t, p) {   // the picture, or the same as text that can be selected
      const on = asText.has(p.id) && !!textOf(p), b = btn('b util', on ? 'Original' : 'Text', () => { if (on) asText.delete(p.id); else { asText.add(p.id); copy(t, p); } o.redraw(); });
      b.dataset.v = 'tx-' + p.id; b.disabled = copying.get(p.id) === true; return b;
    }
    function problemText(t, id, later) {   // OPEN-BOARD: the words of a problem for the top of the board; a printed page is read when it was not yet
      const x = (t.practice || []).find(q => q.id === id), p = (t.problems || []).find(q => q.id === id); if (x) return String(x.text || ''); if (!p) return '';
      const now = textOf(p) || said(p); if (!now && printed(p)) call('POST', url(o.doc().id, 'topics', t.id, 'problems', p.id, 'text')).then(d => { copied.set(p.id, d.statement_md); later(d.statement_md || ''); }).catch(() => later('')); return now || '';
    }
    function review(t, id) {   // REVIEW CARDS: the problem, with the answer that is saved, as a card of Review
      const what = { curriculum_id: o.doc().id, topic_id: t.id, problem_id: id }, b = o.review.button('util cu-rv', o.review.ref(what), () => ({ source: 'problem', ...what }));
      b.dataset.v = 'rv-' + id; return b;
    }
    function actions(t, id, on, view) {   // under every problem of the sheet, real or not
      const acts = mk('div', 'cu-xa'), b = btn('b util', on ? 'Hide answer' : 'View answer', view);
      b.dataset.v = 'an-' + id; b.setAttribute('aria-expanded', String(!!on)); acts.append(b);
      if (o.board) { const w = btn('b card', 'Open board', () => o.board(t, id, later => problemText(t, id, later))); w.dataset.v = 'ob-' + id; acts.append(w); }
      const off = (t.practice || []).concat(t.problems || []).some(x => x.id === id && x.match); if (o.review && !off) acts.append(review(t, id));
      if (off) { b.disabled = true; acts.append(mk('span', 'cu-ps', 'Off for this problem until the match ends.')); }   // COMPETITIVE
      return acts;
    }
    /* The answer to a real problem: the user's own; else the core has the official solution or one that was kept, or looks for one online, and
       only when there is none does it have one written, now that it was asked for. `answer_phase` of the problem says which of these it does. */
    const MADE = ['ai', 'web'], DOING = { searching: 'Finding an answer online...', writing: 'Writing an answer...' };   // MADE: the origins of an answer that is not the user's
    const got = new Map(), asking = new Map();   // by problem: {official} or {answer}; true while it is asked for, false when that failed
    const saved = p => answers().find(x => x.id === p.answer_id), forget = id => { got.delete(id); asking.delete(id); };
    function ask(t, p) {
      if (got.has(p.id) || asking.get(p.id)) return; asking.set(p.id, true);
      call('POST', url(o.doc().id, 'topics', t.id, 'problems', p.id, 'answer')).then(d => { if (d.answer) read.set(d.answer.id, d.answer); got.set(p.id, d); asking.delete(p.id); return d.answer && o.refresh(); }).catch(() => { asking.set(p.id, false); return o.refresh(); }).finally(o.redraw);   // also when it failed: a new search may have replaced the problem, and then it goes
    }
    function official(t, p, at) {
      const el = mk('div', 'cu-av'), says = mk('p', 'cu-ps'), href = at.url ? o.safeUrl(at.url) : at.source_id ? url(o.doc().id, 'sources', at.source_id, 'file') : null, name = `Official solution, p. ${at.page}`;
      if (href) { const a = mk('a', '', name); a.href = `${href}#page=${at.page}`; a.target = '_blank'; a.rel = 'noopener noreferrer'; says.append(a); } else says.append(name);
      el.append(says, pieces(t, p, 'solution', at.regions || [], name)); return el;
    }
    function solved(t, p, li) {
      const a = saved(p), mine = a && !MADE.includes(a.origin); if (!mine && !got.has(p.id) && asking.get(p.id) === undefined) ask(t, p);
      const at = got.get(p.id) || {}, wait = !mine && asking.get(p.id);
      if (mine) li.append(content(a.id));
      else if (wait) { const s = mk('p', 'cu-hint cu-wr', DOING[p.answer_phase] || (p.official || (looked.get(p.id) || {}).official ? 'Opening the solution...' : 'Opening the answer...')); s.setAttribute('role', 'status'); li.append(s); return; }
      else if (at.official) li.append(official(t, p, at.official));
      else if (at.answer) li.append(content(at.answer.id));
      else li.append(retry('The answer could not be written. ', () => ask(t, p)));
      const acts = mk('div', 'cu-xa cu-un'), src = at.official && at.official.url ? { url: at.official.url } : printed(p) ? target(t, p).src : p.solution_url ? { url: p.solution_url } : null, shown = mine || at.official || at.answer;
      const change = btn('b util', shown ? 'Replace answer' : 'Add answer', () => addAnswer(t, p, shown)); change.dataset.v = 'ra-' + p.id; acts.append(change);
      if (src) acts.append(btn('b util', 'Crop from PDF', () => view({ title: p.title, src, page: (at.official && at.official.page) || p.solution_page || p.page || 1, tid: t.id, pid: p.id, answer: true })));
      li.append(acts);
    }
    const writing = new Map();   // the answers to AI exercises that are being written: exercise id -> true, or false when that failed
    function write(t, x) {
      const cid = o.doc().id; writing.set(x.id, true);
      call('POST', url(cid, 'topics', t.id, 'practice', x.id, 'answer')).then(d => { read.set(d.id, d.answer); x.answer_id = d.id; writing.delete(x.id); return o.refresh(); }).catch(() => { writing.set(x.id, false); }).finally(o.redraw);
    }
    function drill(t, x) {   // an exercise the AI wrote; its answer is written when it is first asked for, and then kept
      const li = mk('li', 'cu-ex'); o.exercise(li, String(x.text)); if (!x.id) return li;   // a core from before the ids
      const state = writing.get(x.id), on = open.has(x.id) && (state !== undefined || !!x.answer_id), ask = () => { if (!x.answer_id && !writing.get(x.id)) write(t, x); };
      li.append(actions(t, x.id, on, () => { if (on) open.delete(x.id); else { open.add(x.id); ask(); } o.redraw(); })); if (!on) return li;
      if (x.answer_id) li.append(content(x.answer_id));
      else if (state) { const s = mk('p', 'cu-hint cu-wr', 'Writing an answer...'); s.setAttribute('role', 'status'); li.append(s); }
      else li.append(retry('The answer could not be written. ', ask));
      return li;
    }
    function question(t, p) {   // on the sheet: all of it, and its answer hidden until it is asked for, also when the set is passed
      const li = mk('li', 'cu-ex'), top = mk('div', 'cu-pt'), src = mk('p', 'cu-ps'), href = o.safeUrl(p.url), at = sourceOf(p), on = open.has(p.id);   // open by the problem: its answer can change meanwhile
      top.append(mk('h3', '', p.title)); if (p.origin === 'user') top.append(cross(`Remove ${p.title}`, () => remove(t, p)));
      let from = p.source_title; if (href) { from = mk('a', '', p.source_title); from.href = href + (p.page ? `#page=${p.page}` : ''); from.target = '_blank'; from.rel = 'noopener noreferrer'; }
      src.append(from, at ? ', ' + at : '', p.license_note ? ' · ' + p.license_note : ''); li.append(top, src); if (doubt(p)) li.append(mk('p', 'cu-ps', doubt(p)));
      if (p.crop_path && !printed(p) && said(p)) li.append(words(mk('p', 'cu-xs'), p)); statement(t, p, li);
      const acts = actions(t, p.id, on, () => { flip(p.id, false); o.redraw(); });
      if (p.crop_path || printed(p) && (looked.get(p.id) || { shown: 'text' }).shown !== 'text') acts.prepend(toggle(t, p));
      if (p.kind !== 'web' && (p.page || !p.url)) { const b = btn('b util', 'View PDF', () => view(target(t, p))); b.dataset.v = 'pb-' + p.id; acts.prepend(b); }
      li.append(acts); if (on && !p.match) solved(t, p, li); return li;
    }
    function card(t, p) {
      const li = mk('li', 'cu-pb'), top = mk('div', 'cu-pt'), page = p.kind !== 'web' && (p.page || !p.url), href = o.safeUrl(p.url), src = mk('p', 'cu-ps');
      let title = page ? btn('cu-a', p.title, () => view(target(t, p))) : mk('a', 'cu-a', p.title); const link = (a, at) => { a.href = href + (at ? `#page=${at}` : ''); a.target = '_blank'; a.rel = 'noopener noreferrer'; return a; };
      if (!page) { if (href) link(title); else title = mk('span', '', p.title); }
      title.dataset.v = 'pb-' + p.id; top.append(title); if (p.origin === 'user') top.append(cross(`Remove ${p.title}`, () => remove(t, p)));
      src.append(href ? link(mk('a', '', p.source_title), p.page) : p.source_title); const at = sourceOf(p); if (at) src.append(', ' + at); if (p.license_note) src.append(' · ' + p.license_note);
      li.append(top, src); if (doubt(p)) li.append(mk('p', 'cu-ps', doubt(p)));
      if (p.crop_path) li.append(cropped(t, p));
      else if (said(p) && !printed(p)) {   // three lines of it, and the rest on request; a printed page is too wide for this column, its title opens it
        const e = mk('p', 'cu-px'), more = btn('b util cu-pm', '', () => { if (!full.delete(p.id)) full.add(p.id); fold(); });
        const fold = () => { const on = full.has(p.id); e.classList.toggle('all', on); more.face.textContent = on ? 'Show less' : 'Show more'; more.setAttribute('aria-expanded', String(on)); };
        more.dataset.v = 'st-' + p.id; more.hidden = true; fold(); li.append(e, more);
        words(e, p); new ResizeObserver(() => { more.hidden = !full.has(p.id) && e.scrollHeight < e.clientHeight + 10; }).observe(e);   // also when the width or the formulas change; 10: less than a line
      }
      const done = !!saved(p) && o.passed(t), on = shown(p.id, done);   // of a set that is passed, the answers that are there are open
      const b = btn('b util', on ? 'Hide answer' : 'View answer', () => { flip(p.id, done); o.redraw(); }); b.dataset.v = 'an-' + p.id; b.setAttribute('aria-expanded', String(on));
      if (p.match) { b.disabled = true; li.append(b, mk('p', 'cu-ps', 'Off for this problem until the match ends.')); return li; }   // COMPETITIVE
      li.append(b); if (o.review) li.append(review(t, p.id)); if (on) solved(t, p, li); return li;
    }
    const canFind = t => t.problems_status !== 'loading' && t.resources_status !== 'loading';
    function find(t) { t.problems_status = 'loading'; o.redraw(); call('POST', url(o.doc().id, 'topics', t.id, 'problems', 'search')).then(o.refresh).catch(() => { t.problems_status = 'none'; t.problems_search = { outcome: 'error' }; o.redraw(); }); }
    function section(t, box, sheet) {   // sheet: on its own page, where the bar above has "Find problems" as long as there is nothing to check
      const all = t.problems || [], practice = t.practice_prompts || [], list = mk('ol', sheet ? 'cu-xl' : 'cu-pl'), acts = mk('div', 'cu-go cu-pa'), state = t.problems_status;
      for (const p of all) list.append(sheet ? question(t, p) : card(t, p)); if (all.length) box.append(list); else if (sheet && !practice.length && state !== 'loading') box.append(mk('p', 'cu-x0', 'No problems yet'));
      if (form && form.id === t.id && form.doc === o.doc().id) box.append(form.el);
      else {
        acts.append(btn('b util cu-add', '+ Add problem', () => addProblem(t)));
        if (state === 'loading') { const s = mk('span', 'cu-hint', 'Looking for real problems and checking each one (usually under a minute).'); s.setAttribute('role', 'status'); acts.append(s); }
        else if (canFind(t)) { if (!sheet || all.length || practice.length) acts.append(btn('b util cu-add', all.some(p => p.origin !== 'user') ? 'Search again' : 'Find real problems', () => find(t))); if (searched(t)) { const s = mk('span', 'cu-hint', searched(t)); s.setAttribute('role', 'status'); acts.append(s); } }
        box.append(acts);
      }
      if (practice.length) { const ol = mk('ol', sheet ? 'cu-xp' : ''); practice.forEach((x, i) => { if (sheet) ol.append(drill(t, (t.practice || [])[i] || { text: x })); else { const li = mk('li'); o.exercise(li, String(x)); ol.append(li); } }); box.append(mk('p', 'cu-hint cu-pr', o.doc().starter_guide ? 'Try it' : 'Practice, written by AI'), ol); }
    }

    // ---- which PDF: a link or one of the user's own -------------------------------------------------------------------
    function place(hint, pdfOnly) {
      const el = mk('div', 'cu-pw'), link = input(hint, 2000), own = (o.doc().sources || []).filter(s => (pdfOnly ? /\.pdf$/i.test(s.filename || '') : s.status === 'ready' || /\.pdf$/i.test(s.filename || ''))), pick = mk('select'); el.append(link);
      if (own.length) { const l = mk('label', 'cu-pk'); pick.setAttribute('aria-label', 'One of your sources'); for (const [v, text] of [['', 'or one of your sources'], ...own.map(s => [s.id, s.name])]) { const x = mk('option', '', text); x.value = v; pick.append(x); } l.append(pick); el.append(l); }
      return { el, link, get: () => (own.length && pick.value ? { source_id: pick.value } : link.value.trim() ? { url: link.value.trim() } : null) };
    }
    function addProblem(t) {
      const doc = o.doc().id, el = mk('div', 'cu-ma cu-af'), from = place('Paste a link'), row = mk('div', 'cu-pn'), no = input('Problem no.', 40), page = input('Page', 4), title = input('Title', 100), acts = mk('div', 'cu-go'), err = mk('p', 'cu-e'); err.hidden = true;
      const shut = () => { form = null; o.redraw(); }, say = x => { err.textContent = x; err.hidden = false; };
      const add = btn('b card', 'Add', () => { const src = from.get(); if (!src) { from.link.focus(); return; } err.hidden = true; busy(add, async () => { await call('POST', url(doc, 'topics', t.id, 'problems'), { ...src, problem_no: no.value, title: title.value, page: whole(page.value) }); form = null; await o.refresh(); }, say); });
      row.append(no, page, title); acts.append(add, btn('b card cu-no2', 'Cancel', shut)); el.append(from.el, row, acts, err); form = { doc, id: t.id, el }; o.redraw(); from.link.focus();
    }

    // ---- the preview ------------------------------------------------------------------------------------------------------
    const target = (t, p) => ({ title: p.title, src: p.source_id && !p.url ? { source_id: p.source_id } : { url: p.url }, page: p.page || 1, tid: t.id, pid: p.id });
    function view(v) {   // v: title, src, page, tid?, pid?, answer? (only an answer can be saved)
      const doc = o.doc().id, bar = mk('div', 'cu-vb'), pane = mk('div', 'cu-vs'), stage = mk('div', 'cu-vp'), canvas = mk('canvas'), foot = mk('div', 'cu-vf'), say = mk('span', 'cu-hint'), num = input('Page', 4), of = mk('span', 'n'), size = mk('span', 'n');
      let key = '', pages = 0, now = v.page, zoom = 0, turn = 0, pdf = null, gone = false; say.setAttribute('role', 'status'); stage.append(canvas); pane.append(stage); pane.tabIndex = 0; stage.hidden = true;
      const image = (n, w) => new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = () => no(new Error('This page could not be drawn.')); i.src = url(doc, 'pdf', key, String(n), String(w)); });
      const drop = () => { if (pdf) pdf.close(); pdf = null; };
      async function paint(n, px) {   // by PDF.js, or else by the core
        if (pdf) try { return await pdf.page(n, px); } catch (x) { if (gone) throw x; drop(); }
        return image(n, px > DRAWN ? 2 : 1);
      }
      const small = (sign, name, fn) => { const b = btn('b card cu-vz', sign, fn); b.dataset.tip = name; b.setAttribute('aria-label', name); return b; };
      const prev = small('‹', 'Previous page', () => go(now - 1)), next = small('›', 'Next page', () => go(now + 1)), less = small('−', 'Smaller', () => scale(zoom - 1)), more = small('+', 'Larger', () => scale(zoom + 1));
      const thumb = mk('canvas', 'cu-vt'), asProblem = btn('b card', 'Save as problem crop', () => save('problem', asProblem)), asAnswer = btn('b card', 'Save to Answer', () => save('answer', asAnswer)), sel = window.AnagnoCrop.create(stage, { onChange: (r, dragging) => { if (!dragging) offer(r); } });
      function offer(r) {
        foot.textContent = ''; if (!r) { say.textContent = v.answer ? 'Drag a box around the answer.' : 'Drag a box around the problem or its answer.'; foot.append(say); return; }
        const c = window.AnagnoCrop.cut(canvas, r); thumb.width = c.width; thumb.height = c.height; thumb.getContext('2d').drawImage(c, 0, 0); say.textContent = ''; foot.append(thumb, ...(v.answer || !v.pid ? [] : [asProblem]), asAnswer, btn('b card', 'Clear', () => sel.clear()), say);
      }
      async function draw() {
        const mine = ++turn, wide = Math.min(WIDTH, pane.clientWidth - 48) * ZOOMS[zoom], i = await paint(now, Math.round(wide * (window.devicePixelRatio || 1))); if (mine !== turn) return;
        canvas.width = i.naturalWidth || i.width; canvas.height = i.naturalHeight || i.height; canvas.getContext('2d').drawImage(i, 0, 0); stage.style.width = wide + 'px'; stage.hidden = false; canvas.dataset.by = pdf ? 'pdfjs' : 'core'; canvas.setAttribute('role', 'img'); canvas.setAttribute('aria-label', `Page ${now}`);
        num.value = now; of.textContent = `of ${pages}`; size.textContent = `${ZOOMS[zoom] * 100}%`; prev.disabled = now <= 1; next.disabled = now >= pages; less.disabled = !zoom; more.disabled = zoom === ZOOMS.length - 1; canvas.dataset.page = now;
        if (!pdf && now < pages) image(now + 1, 1).catch(() => {});   // the next one is ready when it is asked for
      }
      const fail = x => { say.textContent = x.message; foot.textContent = ''; foot.append(say); };
      function go(n) { now = Math.min(pages, Math.max(1, n || now)); sel.clear(); pane.scrollTop = 0; draw().catch(fail); }
      function scale(z) { zoom = Math.min(ZOOMS.length - 1, Math.max(0, z)); draw().catch(fail); }
      const save = (to, b) => busy(b, async () => {
        const c = window.AnagnoCrop.cut(await paint(now, BIG), sel.rect), f = Math.min(1, LONGEST / Math.max(c.width, c.height)); let out = c;
        if (f < 1) { out = mk('canvas'); out.width = Math.round(c.width * f); out.height = Math.round(c.height * f); out.getContext('2d').drawImage(c, 0, 0, out.width, out.height); }
        const d = await call('POST', '/api/curriculum/crops', { curriculum_id: doc, for: to, data: out.toDataURL('image/png').split(',')[1], page: now, ...v.src, ...(v.pid ? { topic_id: v.tid, problem_id: v.pid } : { title: v.title }) });
        read.delete(d.id); if (v.pid) { if (to === 'answer') forget(v.pid); else { copied.delete(v.pid); copying.delete(v.pid); asText.delete(v.pid); } } sel.clear(); say.textContent = to === 'answer' ? 'Saved to Answer. It stays hidden until you reveal it.' : 'Saved as the problem crop.'; await o.refresh();
      }, x => { say.textContent = x; });
      num.addEventListener('keydown', e => { if (e.key === 'Enter') go(whole(num.value)); }); num.addEventListener('change', () => go(whole(num.value)));
      pane.addEventListener('keydown', e => { const by = { ArrowRight: 1, ArrowLeft: -1, PageDown: 1, PageUp: -1 }[e.key]; if (by && !zoom) { e.preventDefault(); go(now + by); } });
      const href = v.src.url ? o.safeUrl(v.src.url) : url(doc, 'sources', v.src.source_id, 'file'), orig = mk('a', 'cu-a', 'Open original'); if (href) { orig.href = `${href.split('#')[0]}#page=${v.page}`; orig.target = '_blank'; orig.rel = 'noopener noreferrer'; }
      const shut = cross('Close', () => d.close()); shut.dataset.tip = 'Close'; bar.append(mk('h2', 'cu-tt', v.title), prev, num, of, next, less, size, more, orig, shut);
      const d = o.dialog(v.title, [bar, pane, foot]); d.classList.add('cu-pv'); d.addEventListener('close', () => { gone = true; turn++; sel.destroy(); drop(); }); offer(null); say.textContent = 'Opening the PDF.'; pane.focus(); pdfjs().catch(() => {});   // it loads while the core gets the PDF
      return call('POST', url(doc, 'pdf'), { ...v.src, page: v.page }).then(async r => {
        key = r.key; pages = r.pages; now = Math.min(now, pages); pdf = await parse(url(doc, 'pdf', key, 'file')).catch(() => null);
        if (gone) { drop(); return; } await draw(); offer(null);
      }).catch(fail);
    }

    // ---- adding an answer, and the library ------------------------------------------------------------------------------------
    function note(hint) { const n = mk('textarea'); n.rows = 3; n.placeholder = hint; n.setAttribute('aria-label', hint); n.maxLength = 20000; n.spellcheck = false; return n; }
    function writer(t, p, saved) {   // a note, or a crop from a PDF
      const el = mk('div', 'cu-ma'), name = input('Title', 100), text = note('Paste the answer or a note'), from = place('Paste a link to a PDF to crop from', true), row = mk('div', 'cu-go'), err = mk('p', 'cu-e'), link = p ? { topic_id: t.id, problem_id: p.id } : {}; err.hidden = true;
      const say = x => { err.textContent = x; err.hidden = false; }, crop = v => { saved(true); view({ title: p ? p.title : name.value.trim() || 'Untitled answer', tid: t && t.id, pid: p && p.id, answer: true, page: 1, ...v }); };
      const add = btn('b pri', 'Save to Answer', () => { const src = from.get(); err.hidden = true; if (text.value.trim()) busy(add, async () => { const d = await call('POST', url(o.doc().id, 'answers'), { note: text.value, title: name.value, ...link }); read.delete(d.id); if (p) forget(p.id); text.value = name.value = ''; await o.refresh(); if (src) crop({ src }); else saved(); }, say); else if (src) crop({ src }); else text.focus(); });
      from.link.addEventListener('keydown', e => { if (e.key === 'Enter' && from.get()) crop({ src: from.get() }); });
      row.append(add, btn('b card', 'Crop from PDF', () => { const src = from.get(); if (src) crop({ src }); else if (p && p.solution_url) crop({ src: { url: p.solution_url }, page: p.solution_page || 1 }); else if (p && p.kind !== 'web') crop(target(t, p)); else from.link.focus(); }));
      if (!p) el.append(name); el.append(text, from.el, row, err); return { el, row, text };
    }
    function addAnswer(t, p, there) {
      const name = there ? 'Replace answer' : 'Add answer', w = writer(t, p, () => d.close()); w.row.append(btn('b card', 'Cancel', () => d.close())); const d = o.dialog(name, [mk('h2', '', name), mk('p', '', p.title), w.el]); d.classList.add('cu-sd'); w.text.focus();
    }
    function library() {
      const list = mk('ul', 'cu-src cu-lib'); let asking = null, editing = null; const seen = new Set();   // seen: revealed in this panel only
      const show = () => {
        if (editing && document.activeElement.tagName === 'TEXTAREA' && list.contains(document.activeElement)) return;   // the text that is being written stays
        list.textContent = ''; list.hidden = !answers().length;
        for (const a of answers()) {
          const li = mk('li'), t = o.doc().topics.find(x => x.id === a.topic_id), where = [{ ai: 'AI-written', web: 'found online' }[a.origin], t && t.title, a.page && `p. ${a.page}`].filter(Boolean).join(', ') || 'no problem'; li.append(mk('span', 'cu-tt', a.title));
          const redo = fn => () => { fn(); show(); };
          if (asking === a.id) { li.append(mk('span', 'n', 'Delete it?'), btn('b util', 'Delete', () => { asking = null; read.delete(a.id); forget(a.problem_id); call('DELETE', url(o.doc().id, 'answers', a.id)).then(o.refresh).catch(show); }), btn('b util', 'Keep', redo(() => { asking = null; }))); }
          else li.append(mk('span', 'n', where), cross(`Delete ${a.title}`, redo(() => { asking = a.id; })));
          if (!seen.has(a.id)) li.append(btn('b card cu-mask', 'Reveal answer', redo(() => { seen.add(a.id); })));
          else if (editing === a.id) {
            const n = note('Note'); n.value = (read.get(a.id) || {}).note || ''; const keep = btn('b util', 'Save note', () => { call('POST', url(o.doc().id, 'answers', a.id), { note: n.value }).then(() => { read.delete(a.id); editing = null; keep.blur(); return o.refresh(); }).catch(() => { keep.face.textContent = 'Not saved. Try again'; }); });
            const w = mk('div', 'cu-ma cu-av'); w.append(n, keep); li.append(w);
          } else { const row = mk('div', 'cu-go cu-av'); row.append(btn('b util', 'Hide', redo(() => { seen.delete(a.id); })), btn('b util', 'Edit note', redo(() => { editing = a.id; }))); li.append(content(a.id), row); }
          list.append(li);
        }
      };
      const w = writer(null, null, crop => { if (crop) d.close(); }); w.row.append(btn('b card', 'Close', () => d.close())); show(); o.panel(show);
      const d = o.dialog('Answers', [mk('h2', '', 'Answers'), list, w.el]); d.classList.add('cu-sd'); d.addEventListener('close', () => o.panel(null, show)); return d;
    }
    return { section, library, view, find, canFind, words: problemText };
  }

  const api = { create, lines, sourceOf, doubt, said, searched };
  if (typeof window !== 'undefined') window.AnagnoProblems = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
